"""The record of what the model saw: three trace events per request (ADR-0051 D3, V7-11).

``context.assembled`` lists what went into a request, ``model.request`` digests
the request body exactly as sent (after the outbound secret scan), and
``model.response`` digests the reply exactly as received. Digests and counts
only: no prompt or response text is written. Every emit goes through the run's
trace sink, which redacts and caps it (``ract.trace.run_trace``); without a run
writer the events are dropped. :func:`ract.trace.run_trace.require_trace` is
called before each request, so a run whose trace failed sends nothing more.
"""

from __future__ import annotations

import hashlib
from typing import Any

from ract.canonical import dumps_jcs
from ract.trace import sink
from ract.trace.run_trace import require_trace
from ract.workspace_path import _is_link_or_junction as _is_link

ADAPTER_RECORD_VERSION = "1"
# ADR-0051 D4: the largest request body the body store keeps.
MAX_KEPT_BODY_BYTES = 1024 * 1024
# A kept body's file: the body JSON-escaped (up to six bytes per byte, as a control
# byte becomes \u00XX) plus its few other keys.
MAX_BODY_FILE_BYTES = 6 * MAX_KEPT_BODY_BYTES + 4096
BODY_SCHEMA = "ract.prompt_body/1"
_BODY_KEYS = {"schema", "request_digest", "redacted", "body"}
_ROLE_SOURCE = {"system": "system", "tool": "tool_result"}
_ROLE_TRUST = {
    "system": "owned",
    "user": "owned",
    "assistant": "model",
    "tool": "external",
}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def context_items(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The manifest of one request's messages: a digest and a size each, never the text."""
    items: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        role = str(message.get("role", ""))
        content = message.get("content", "")
        data = (
            content if isinstance(content, str) else dumps_jcs(content).decode()
        ).encode("utf-8")
        items.append(
            {
                "source": _ROLE_SOURCE.get(role, "history"),
                "pointer": f"messages/{index}",
                "sha256": _sha256(data),
                "bytes": len(data),
                "trust": _ROLE_TRUST.get(role, "external"),
                "attestation": "unattested",
            }
        )
    return items


def _keep_body(
    body: bytes, digest: str
) -> tuple[bool, str | None, str | None, str | None]:
    """Keep *body* in the body store when the run asked for it.

    Returns (kept, ref, reason, body_digest); ``body_digest`` is the digest of the
    body exactly as stored (after the redactor), which the trace records so that
    a later check never trusts the stored file for anything.
    """
    import json  # noqa: PLC0415

    from ract.redaction import redact  # noqa: PLC0415
    from ract.trace.run_trace import prompts_root  # noqa: PLC0415

    writer = sink.current_writer()
    if not getattr(writer, "keep_prompts", False):
        return False, None, None, None
    if len(body) > MAX_KEPT_BODY_BYTES:
        return False, None, "over_cap", None
    import os  # noqa: PLC0415

    from ract.trace.run_trace import TraceUnavailable  # noqa: PLC0415

    text = body.decode("utf-8", errors="replace")
    clean = redact(text)
    root = prompts_root()
    folder = root / writer.run_id.hex()
    name = f"{digest}.json"
    if _is_link(root) or _is_link(folder) or _is_link(folder / name):
        return False, None, "link", None
    record = {
        "schema": BODY_SCHEMA,
        "request_digest": digest,
        "redacted": clean != text,
        "body": clean,
    }
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            # Kept bodies are the run's own words: readable by the user only.
            os.chmod(root, 0o700)
            os.chmod(folder, 0o700)
        if _is_link(folder):
            return False, None, "link", None
        # One temporary name per write, so two writers never share one.
        temp = folder / f".{name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
        if _is_link(temp):
            return False, None, "link", None
        temp.write_text(json.dumps(record), encoding="utf-8")
        try:
            os.replace(temp, folder / name)
        except OSError:
            temp.unlink(missing_ok=True)
            raise
    except OSError as exc:
        writer.failure = f"the prompt store cannot be written to {folder}: {exc}"
        raise TraceUnavailable(writer.failure) from exc
    return True, name, None, _sha256(clean.encode("utf-8"))


def load_body(run_id_hex: str, name: str) -> dict[str, Any]:
    """A kept body, read as untrusted data (D4): checked name, no link, size cap, closed schema."""
    import json  # noqa: PLC0415
    import re  # noqa: PLC0415

    from ract.trace.run_trace import prompts_root  # noqa: PLC0415

    if not re.fullmatch(r"[0-9a-f]{32}", run_id_hex) or not re.fullmatch(
        r"[0-9a-f]{64}\.json", name
    ):
        raise ValueError("a kept body is named by a run id and a request digest")
    path = prompts_root() / run_id_hex / name
    if _is_link(path.parent) or _is_link(path) or not path.is_file():
        raise ValueError(f"no kept body {name}")
    if path.stat().st_size > MAX_BODY_FILE_BYTES:
        raise ValueError(f"the kept body {name} is over the size cap")
    record = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(record, dict)
        or set(record) != _BODY_KEYS
        or record["schema"] != BODY_SCHEMA
    ):
        raise ValueError(f"the kept body {name} is not a {BODY_SCHEMA} record")
    return record


# The closed key sets of the model events (EVENTS.md, schema 12): a payload with
# any other key is reported by ``ract verify --run``.
MODEL_EVENT_KEYS = {
    "context.assembled": frozenset(
        {"step_id", "items", "template_digest", "total_bytes"}
    ),
    "model.request": frozenset(
        {
            "provider",
            "model",
            "adapter",
            "request_digest",
            "context_digest",
            "tool_schema_digest",
            "purpose",
            "attempt",
            "body_kept",
            "body_ref",
            "body_reason",
            "body_digest",
        }
    ),
    "model.response": frozenset({"finish_reason", "usage", "response_digest"}),
}


def verify_kept_bodies(trace: Any) -> list[str]:
    """Problems with the kept bodies of a run's trace: each against the trace's own digest.

    For every ``model.request`` that says a body was kept, the body is read as
    untrusted data and its digest compared with ``body_digest`` in the trace, the
    digest of the body as it was stored (redacted or not); nothing in the stored
    file, its ``redacted`` flag included, decides whether it is checked. Empty
    when all match.
    """
    from ract.trace.writer import EventReader  # noqa: PLC0415

    problems: list[str] = []
    for event in EventReader.read_all_events(trace):
        allowed = MODEL_EVENT_KEYS.get(event.kind)
        if allowed is not None:
            extra = sorted(set(event.payload) - allowed - {"step_id_hex"})
            if extra:
                problems.append(
                    f"{event.kind} has keys outside its record: {', '.join(extra)}"
                )
        if event.kind != "model.request" or not event.payload.get("body_kept"):
            continue
        ref = str(event.payload.get("body_ref"))
        # The digest of the body as stored, from the trace (not the file); a log
        # written before body_digest existed falls back to the request digest.
        expected = str(
            event.payload.get("body_digest") or event.payload.get("request_digest")
        )
        try:
            record = load_body(event.run_id.hex(), ref)
        except (ValueError, OSError) as exc:
            problems.append(f"{ref}: {exc}")
            continue
        if _sha256(str(record["body"]).encode("utf-8")) != expected:
            problems.append(f"{ref}: does not match the request digest in the trace")
    return problems


def redacted_kept_bodies(trace: Any) -> int:
    """How many kept bodies of a run's trace were redacted when kept (not comparable)."""
    from ract.trace.writer import EventReader  # noqa: PLC0415

    count = 0
    for event in EventReader.read_all_events(trace):
        if event.kind == "model.request" and event.payload.get("body_kept"):
            try:
                record = load_body(
                    event.run_id.hex(), str(event.payload.get("body_ref"))
                )
            except (ValueError, OSError):
                continue
            count += bool(record.get("redacted"))
    return count


def body_matches(record: dict[str, Any]) -> bool:
    """True when a kept, unredacted body still digests to its request digest."""
    if record.get("redacted"):
        return False
    return _sha256(str(record["body"]).encode("utf-8")) == record["request_digest"]


def record_request(
    *,
    provider: str,
    model: str,
    adapter: str,
    body: bytes,
    messages: list[dict[str, Any]],
    tools: Any = None,
    purpose: str = "completion",
    attempt: int = 1,
) -> None:
    """Emit ``context.assembled`` and ``model.request`` for one request about to be sent."""
    require_trace()
    digest = _sha256(body)
    kept, ref, reason, body_digest = _keep_body(body, digest)
    items = context_items(messages)
    system = b"".join(
        str(m.get("content", "")).encode("utf-8")
        for m in messages
        if m.get("role") == "system"
    )
    sink.emit(
        "context.assembled",
        {
            "step_id": None,
            "items": items,
            "template_digest": _sha256(system),
            "total_bytes": sum(item["bytes"] for item in items),
        },
    )
    sink.emit(
        "model.request",
        {
            "provider": provider,
            "model": model,
            "adapter": {"name": adapter, "version": ADAPTER_RECORD_VERSION},
            "request_digest": digest,
            "context_digest": _sha256(dumps_jcs(items)),
            "tool_schema_digest": _sha256(dumps_jcs(tools)) if tools else None,
            "purpose": purpose,
            "attempt": attempt,
            "body_kept": kept,
            "body_ref": ref,
            "body_reason": reason,
            "body_digest": body_digest,
        },
    )


def record_response(raw: bytes, parsed: Any) -> None:
    """Emit ``model.response`` for one reply as received (or an error reply)."""
    from ract.providers.model_reply import _finish, _usage  # noqa: PLC0415

    body: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    choices = body.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    finish = _finish(first.get("finish_reason") if isinstance(first, dict) else None)
    if not body:
        finish = "error"
    usage = _usage(body)
    sink.emit(
        "model.response",
        {
            "finish_reason": finish,
            "usage": {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "reported": usage.reported,
            },
            "response_digest": _sha256(raw),
        },
    )
