"""The record of what the model saw: three trace events per request (ADR-0051 D3, V7-11).

``context.assembled`` lists what went into a request, ``model.request`` digests
the request body exactly as sent (after the outbound secret scan), and
``model.response`` digests the reply exactly as received. Digests and counts
only: no prompt or response text is written. The message items of
``context.assembled`` are keyed digests (HMAC-SHA256 under the project's
item key, :mod:`ract.trace.item_key`), so a short message cannot be
guessed and confirmed from the trace. Every emit goes through the run's
trace sink, which redacts and caps it (``ract.trace.run_trace``); without a run
writer the events are dropped. :func:`ract.trace.run_trace.require_trace` is
called before each request, so a run whose trace failed sends nothing more.

The request encoder is total (V7-11): message content and tool schemas are
encoded, or refused with :class:`RequestRefused` in words, and never raise
anything else. A lone surrogate in message text, a NaN or Infinity anywhere
in message content, a deep nest, a non-BMP key or two keys equal after
Unicode normalisation are refused at the boundary, mark the trace failed,
and never become a traceback.
"""

from __future__ import annotations

import hashlib
import math as _math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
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

# The request walk refuses structures nested deeper than this, far below
# the interpreter's recursion limit (V7-11).
_REQUEST_WALK_LIMIT = 200
_LONE_SURROGATE = re.compile("[\ud800-\udfff]")


COMPACTION_PURPOSE = "compaction"
# V7-R17: the purpose the requests made inside ``purpose_for`` are recorded
# with, in place of the provider's own ("completion").
_purpose_override: ContextVar[str | None] = ContextVar(
    "ract_model_record_purpose", default=None
)


@contextmanager
def purpose_for(name: str) -> Iterator[None]:
    """Record the requests made inside the block with *name* as their purpose."""
    token = _purpose_override.set(name)
    try:
        yield
    finally:
        _purpose_override.reset(token)


class RequestRefused(ValueError):
    """A request (or a part of one) that cannot be recorded, in words.

    Raised by the request encoder for message content or tool schemas
    that have no canonical form: a lone surrogate, a non-finite number,
    a deep nest, a non-BMP key, two keys equal after Unicode
    normalisation. The provider paths turn it into a refusal in words
    and the trace failure is recorded; it is never a traceback.
    """


class RequestDenied(RequestRefused):
    """A request a before-request hook denied, or whose hooks failed (V7-R22, V7-R02).

    A refusal in words like :class:`RequestRefused`, so every provider path
    that turns a refusal into an error turns this one too; unlike it, the
    trace has not failed: the denial is recorded and the run goes on.
    """


def hostile_value_reason(value: Any) -> str | None:
    """Why *value* cannot be canonically encoded, in words; None when it can.

    The scan is cheap enough to run on every request: one compiled regex
    per string (never a Python loop over characters), one ``isfinite``
    per float, and an explicit stack instead of recursion.
    """
    stack: list[tuple[Any, int]] = [(value, 0)]
    while stack:
        current, depth = stack.pop()
        if depth > _REQUEST_WALK_LIMIT:
            return (
                f"a value nests more than {_REQUEST_WALK_LIMIT} levels deep, "
                "so it cannot be recorded"
            )
        if isinstance(current, str):
            if _LONE_SURROGATE.search(current):
                return (
                    "the text holds a lone surrogate (an unpaired UTF-16 "
                    "code unit), so it cannot be encoded"
                )
            continue
        if isinstance(current, float):
            if not _math.isfinite(current):
                return (
                    "a number is not finite (NaN or Infinity), so it cannot "
                    "be canonically encoded"
                )
            continue
        if isinstance(current, dict):
            for key, item in current.items():
                if not isinstance(key, str):
                    return (
                        "a dict key is not a string, so it cannot be "
                        "canonically encoded"
                    )
                if _LONE_SURROGATE.search(key):
                    return "a dict key holds a lone surrogate, so it cannot be encoded"
                stack.append((item, depth + 1))
            continue
        if isinstance(current, (list, tuple)):
            stack.extend((item, depth + 1) for item in current)
            continue
        if current is None or isinstance(current, (int, bool)):
            continue
        return (
            f"a value of type {type(current).__name__} is not JSON-native, "
            "so it cannot be canonically encoded"
        )
    return None


def _encode_or_refuse(value: Any, what: str) -> bytes:
    """Canonical bytes for *value*, or a typed refusal in words. Never raises."""
    reason = hostile_value_reason(value)
    if reason is not None:
        raise RequestRefused(f"{what} cannot be recorded: {reason}")
    try:
        return dumps_jcs(value)
    except Exception as exc:  # noqa: BLE001 -- one refusal for every bad value
        raise RequestRefused(
            f"{what} cannot be recorded ({type(exc).__name__}: {exc})"
        ) from exc


def _text_bytes(text: str, what: str) -> bytes:
    """UTF-8 bytes for *text*, or a typed refusal in words."""
    if _LONE_SURROGATE.search(text):
        raise RequestRefused(
            f"{what} cannot be recorded: the text holds a lone surrogate "
            "(an unpaired UTF-16 code unit), so it cannot be encoded"
        )
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError as exc:  # pragma: no cover - regex catches it first
        raise RequestRefused(
            f"{what} cannot be recorded: the text is not encodable as UTF-8 ({exc})"
        ) from exc


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prefix_digest(
    system_parts: list[bytes], tool_bytes: bytes, key: bytes | None = None
) -> str:
    """The digest of the request's static prefix, each part length-prefixed.

    Each system part (a system message's content, already tagged by the
    caller: ``s`` and its text, or ``j`` and its canonical JSON), then the
    encoded tool schemas, is written as an 8-byte big-endian length
    followed by its bytes, after an 8-byte count of system parts. Two
    different splits of the same bytes give different input, so they
    cannot give the same digest. With *key* it is an HMAC-SHA256 under
    it (what the recorder writes); without, a plain SHA-256.
    """
    framed = [len(system_parts).to_bytes(8, "big")]
    for part in [*system_parts, tool_bytes]:
        framed.append(len(part).to_bytes(8, "big"))
        framed.append(part)
    if key is None:
        return _sha256(b"".join(framed))
    from ract.trace import item_key  # noqa: PLC0415

    return item_key.digest(key, b"".join(framed))


def redact_short(text: str, limit: int = 120) -> str:
    """An exception's text for a refusal line: redacted whole, then cut."""
    from ract import redaction  # noqa: PLC0415

    return redaction.body(" ".join(str(text).split()), limit)


def message_bytes(content: Any, what: str) -> bytes:
    """The bytes a message item digests: text as UTF-8, anything else as canonical JSON."""
    if isinstance(content, str):
        return _text_bytes(content, what)
    return _encode_or_refuse(content, what)


def context_items(messages: list[dict[str, Any]], key: bytes) -> list[dict[str, Any]]:
    """The manifest of one request's messages: a digest and a size each, never the text.

    Each digest is an HMAC-SHA256 under *key*, the project's item key
    (:mod:`ract.trace.item_key`), marked with ``alg`` and the key's id, so
    a short message cannot be guessed and confirmed from the trace. Hostile
    content (a lone surrogate, a NaN, a deep nest) is refused in words
    (:class:`RequestRefused`), never a traceback (V7-11).
    """
    from ract.trace import item_key  # noqa: PLC0415

    ident = item_key.key_id(key)
    items: list[dict[str, Any]] = []
    for index, message in enumerate(messages):
        role = str(message.get("role", ""))
        data = message_bytes(message.get("content", ""), f"message {index}'s content")
        items.append(
            {
                "source": _ROLE_SOURCE.get(role, "history"),
                "pointer": f"messages/{index}",
                "sha256": item_key.digest(key, data),
                "alg": item_key.ALG,
                "key_id": ident,
                "bytes": len(data),
                "trust": _ROLE_TRUST.get(role, "external"),
                "attestation": "unattested",
            }
        )
    return items


def _item_key_for_record() -> bytes:
    """The key this request's digests are made under.

    With a run writer, the item key of the project the trace is filed
    under (the same project digest as its run folder; for a writer with no
    such file, the folder the run was started for, else the current
    folder), made on first use and kept on the writer for its replies. A
    key that cannot be made or read stops the request before anything is
    kept or written (D6), and the reason names the key's path. With no
    writer nothing is recorded, so a key used once and dropped is enough,
    and no key is made on disk.
    """
    import secrets  # noqa: PLC0415

    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.run_trace import TraceUnavailable  # noqa: PLC0415

    writer = sink.current_writer()
    if writer is None:
        return secrets.token_bytes(item_key.KEY_BYTES)
    try:
        return writer_item_key(writer)
    except item_key.ItemKeyUnavailable as exc:
        # Masked whole, then cut long enough to keep the key's path.
        reason = f"the trace's item key cannot be used: {redact_short(str(exc), 600)}"
        if hasattr(writer, "failure"):
            writer.failure = reason
        raise TraceUnavailable(reason) from None


def keyed_digest_fields(items: dict[str, bytes], error_field: str) -> dict[str, str]:
    """Event fields for keyed digests of *items* under the run's item key.

    For each name in *items*: the name holds HMAC-SHA256 of its bytes and
    ``<name>_alg`` holds ``hmac-sha256/v1``; ``key_id`` names the key. When
    no run trace is open or no item key can be had, every digest, form
    and key id is empty and *error_field* says why in plain, masked words
    (the key's path, never the key). A plain digest is never returned.
    """
    from ract import redaction  # noqa: PLC0415
    from ract.trace import item_key  # noqa: PLC0415

    def empty(why: str) -> dict[str, str]:
        fields = {name: "" for name in items}
        fields.update({f"{name}_alg": "" for name in items})
        fields["key_id"] = ""
        fields[error_field] = why
        return fields

    writer = sink.current_writer()
    if writer is None:
        return empty("no run trace is open, so no key is used")
    try:
        key = writer_item_key(writer)
    except item_key.ItemKeyUnavailable as exc:
        return empty(redaction.body(f"no item key: {exc}", 300))
    except OSError as exc:
        # A belt: the key helper turns these into ItemKeyUnavailable.
        return empty(redaction.body(f"no item key: it could not be read ({exc})", 300))
    fields = {name: item_key.digest(key, data) for name, data in items.items()}
    fields.update({f"{name}_alg": item_key.ALG for name in items})
    fields["key_id"] = item_key.key_id(key)
    fields[error_field] = ""
    return fields


def writer_item_key(writer: Any) -> bytes:
    """The item key of the project *writer*'s trace is filed under.

    The key of the project named by the trace's folder; for a writer with
    no such file, the folder the run was started for, else the current
    folder. It is made on first use and kept on the writer, so every
    keyed digest in one run is made under one key. Raises
    :class:`ract.trace.item_key.ItemKeyUnavailable` (naming the key's
    path, never the key) when it cannot be made or read.
    """
    from pathlib import Path  # noqa: PLC0415

    from ract.trace import item_key  # noqa: PLC0415

    held = getattr(writer, "_ract_item_key", None)
    if isinstance(held, bytes):
        return held
    trace = getattr(writer, "path", None)
    path = item_key.key_path_for_trace(trace) if trace is not None else None
    if path is None:
        path = item_key.key_path(getattr(writer, "repo_root", None) or Path.cwd())
    key = item_key.create_key(path)
    try:
        writer._ract_item_key = key
    except AttributeError as exc:
        # A writer that takes no attribute reads the key again next time.
        print(f"[model_record] the item key is not kept: {exc}", flush=True)
    return key


def _reply_key() -> bytes:
    """The key a reply's digest is made under: the one its request used.

    Never raises: a reply is recorded in error paths too. When the run's
    key cannot be had here (no request was recorded first), a key used
    once is enough, since nothing can then check the reply's digest.
    """
    import secrets  # noqa: PLC0415

    from ract.trace import item_key  # noqa: PLC0415

    held = getattr(sink.current_writer(), "_ract_item_key", None)
    if isinstance(held, bytes):
        return held
    return secrets.token_bytes(item_key.KEY_BYTES)


def _keep_body(
    body: bytes, digest: str, key: bytes
) -> tuple[bool, str | None, str | None, str | None]:
    """Keep *body* in the body store when the run asked for it.

    Returns (kept, ref, reason, body_digest); ``body_digest`` is the keyed
    digest (under *key*) of the body exactly as stored (after the redactor),
    which the trace records so that a later check never trusts the stored
    file for anything.
    """
    from ract.trace import item_key  # noqa: PLC0415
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
    return True, name, None, item_key.digest(key, clean.encode("utf-8"))


REPLY_SCHEMA = "ract.reply_body/1"
_REPLY_KEYS = {
    "schema",
    "status",
    "failure",
    "retry_after",
    "omitted",
    "redacted",
    "body",
    "mac",
}
# A failure is the name of the exception that ended the attempt, nothing more.
_FAILURE_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
# Why a reply's text is not in its file: the only reason is its size.
REPLY_OVER_CAP = "over_cap"


def reply_mac_bytes(
    *,
    run_id: str,
    event_id: str,
    status: int | None,
    failure: str | None,
    retry_after: float | None,
    omitted: str | None,
    response_digest: str,
) -> bytes:
    """The bytes a kept reply's ``mac`` is the keyed digest of (under the run's item key).

    The canonical JSON of the run id and the id of the ``model.request``
    event the reply answers (its place), its status, failure, asked wait
    and omission, with the trace's ``response_digest`` of its text: none of
    them can be changed, and the file cannot be moved to another request or
    another run, without the run's item key.
    """
    return dumps_jcs(
        {
            "run_id": run_id,
            "event_id": event_id,
            "status": status,
            "failure": failure,
            "retry_after": retry_after,
            "omitted": omitted,
            "body_digest": response_digest,
        }
    )


def _wait_value(value: Any) -> float | None:
    """An asked wait as kept: a finite, non-negative number of seconds, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not _math.isfinite(value) or value < 0:
        return None
    return float(value)


def _pending_reply(writer: Any, event: Any) -> None:
    """Name the request whose reply comes next, when the run keeps bodies."""
    if not getattr(writer, "keep_prompts", False):
        return
    event_id = getattr(event, "id", None)
    try:
        writer._ract_reply_for = event_id.hex() if isinstance(event_id, bytes) else None
    except AttributeError as exc:
        print(f"[model_record] the reply will not be kept: {exc}", flush=True)


def _keep_reply(
    raw: bytes,
    status: int | None,
    failure: str | None,
    key: bytes,
    response_digest: str,
    retry_after: float | None = None,
) -> None:
    """Keep the reply of the request recorded last, when the run keeps bodies.

    The reply is kept beside the request bodies, masked as they are, and
    named by the ``model.request`` event it answers (an event id, never a
    digest of anything sent). Its ``mac`` is the keyed digest, under *key*
    (the run's item key), of :func:`reply_mac_bytes`. ``ract eval replay``
    answers a request again with it, only when the mac holds and its text
    still digests to the trace's ``response_digest``. A reply over the body
    cap is kept as a file with no text that says so (``omitted``); one a
    link stands in the way of is not kept.
    """
    from ract.trace import item_key  # noqa: PLC0415

    import json  # noqa: PLC0415
    import os  # noqa: PLC0415

    from ract.redaction import redact  # noqa: PLC0415
    from ract.trace.run_trace import TraceUnavailable, prompts_root  # noqa: PLC0415

    writer = sink.current_writer()
    if not getattr(writer, "keep_prompts", False):
        return
    ref = getattr(writer, "_ract_reply_for", None)
    if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{32}", ref):
        return
    try:
        writer._ract_reply_for = None
    except AttributeError as exc:
        print(f"[model_record] the reply is not kept: {exc}", flush=True)
        return
    omitted = REPLY_OVER_CAP if len(raw) > MAX_KEPT_BODY_BYTES else None
    text = "" if omitted else raw.decode("utf-8", errors="replace")
    clean = redact(text)
    root = prompts_root()
    folder = root / writer.run_id.hex()
    name = f"{ref}.reply.json"
    if _is_link(root) or _is_link(folder) or _is_link(folder / name):
        return
    kept_status = status if type(status) is int else None
    kept_failure = (
        failure
        if isinstance(failure, str) and _FAILURE_NAME.fullmatch(failure)
        else None
    )
    kept_wait = _wait_value(retry_after)
    mac = item_key.digest(
        key,
        reply_mac_bytes(
            run_id=writer.run_id.hex(),
            event_id=ref,
            status=kept_status,
            failure=kept_failure,
            retry_after=kept_wait,
            omitted=omitted,
            response_digest=response_digest,
        ),
    )
    record = {
        "schema": REPLY_SCHEMA,
        "status": kept_status,
        "failure": kept_failure,
        "retry_after": kept_wait,
        "omitted": omitted,
        "redacted": clean != text,
        "body": clean,
        "mac": mac,
    }
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(root, 0o700)
            os.chmod(folder, 0o700)
        if _is_link(folder):
            return
        temp = folder / f".{name}.{os.getpid()}.{os.urandom(4).hex()}.tmp"
        if _is_link(temp):
            return
        temp.write_text(json.dumps(record), encoding="utf-8")
        try:
            os.replace(temp, folder / name)
        except OSError:
            temp.unlink(missing_ok=True)
            raise
    except OSError as exc:
        writer.failure = f"the prompt store cannot be written to {folder}: {exc}"
        raise TraceUnavailable(writer.failure) from exc


class ReplyMissing(ValueError):
    """No kept reply file is in this machine's body store for that request."""


def load_reply(run_id_hex: str, request_event_hex: str) -> dict[str, Any]:
    """A kept reply, read as untrusted data: checked name, no link, size cap, closed schema."""
    import json  # noqa: PLC0415

    from ract.trace.run_trace import prompts_root  # noqa: PLC0415

    if not re.fullmatch(r"[0-9a-f]{32}", run_id_hex) or not re.fullmatch(
        r"[0-9a-f]{32}", request_event_hex
    ):
        raise ValueError("a kept reply is named by a run id and a request event id")
    root = prompts_root()
    path = root / run_id_hex / f"{request_event_hex}.reply.json"
    linked = _is_link(root) or _is_link(path.parent) or _is_link(path)
    if not linked and not path.exists():
        raise ReplyMissing("no reply was kept")
    if linked or not path.is_file():
        raise ValueError("the kept reply is not a plain file")
    if path.stat().st_size > MAX_BODY_FILE_BYTES:
        raise ValueError("the kept reply is over the size cap")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 -- an unread reply is a refusal in words
        raise ValueError(
            f"the kept reply could not be read ({type(exc).__name__}); it is refused"
        ) from exc
    if (
        not isinstance(record, dict)
        or set(record) != _REPLY_KEYS
        or record["schema"] != REPLY_SCHEMA
        or not isinstance(record["body"], str)
        or record["redacted"] not in (True, False)
        or not (
            record["status"] is None
            or (type(record["status"]) is int and 100 <= record["status"] <= 599)
        )
        or not (
            record["failure"] is None
            or (
                isinstance(record["failure"], str)
                and _FAILURE_NAME.fullmatch(record["failure"])
            )
        )
        or _LONE_SURROGATE.search(record["body"]) is not None
        or (
            record["retry_after"] is not None
            and _wait_value(record["retry_after"]) is None
        )
        or record["omitted"] not in (None, REPLY_OVER_CAP)
        or not isinstance(record["mac"], str)
        or not re.fullmatch(r"[0-9a-f]{64}", record["mac"])
    ):
        raise ValueError(f"the kept reply is not a {REPLY_SCHEMA} record")
    return record


class BodyMissing(ValueError):
    """No kept body file is in this machine's body store (no link, nothing there)."""


def load_body(run_id_hex: str, name: str) -> dict[str, Any]:
    """A kept body, read as untrusted data (D4): checked name, no link, size cap, closed schema."""
    import json  # noqa: PLC0415
    import re  # noqa: PLC0415

    from ract.trace.run_trace import prompts_root  # noqa: PLC0415

    if not re.fullmatch(r"[0-9a-f]{32}", run_id_hex) or not re.fullmatch(
        r"[0-9a-f]{64}\.json", name
    ):
        raise ValueError("a kept body is named by a run id and a request digest")
    root = prompts_root()
    path = root / run_id_hex / name
    linked = _is_link(root) or _is_link(path.parent) or _is_link(path)
    # The messages never name the file: its name is the digest of what was
    # sent, and the caller names the request instead.
    if not linked and not path.exists():
        # Nothing there at all: a trace read away from its state folder.
        raise BodyMissing("no kept body file is here")
    if linked or not path.is_file():
        raise ValueError("the kept body is not a plain file")
    if path.stat().st_size > MAX_BODY_FILE_BYTES:
        raise ValueError("the kept body is over the size cap")
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 -- an unread body is a refusal in words
        raise ValueError(
            f"the kept body could not be read ({type(exc).__name__}); it is refused"
        ) from exc
    if (
        not isinstance(record, dict)
        or set(record) != _BODY_KEYS
        or record["schema"] != BODY_SCHEMA
    ):
        raise ValueError(f"the kept body is not a {BODY_SCHEMA} record")
    return record


# The closed key sets of the model events (EVENTS.md, schema 12): a payload with
# any other key is reported by ``ract verify --run``.
MODEL_EVENT_KEYS = {
    "context.assembled": frozenset(
        {
            "step_id",
            "items",
            "template_digest",
            "template_digest_alg",
            "prefix_digest",
            "prefix_digest_alg",
            "total_bytes",
        }
    ),
    "model.request": frozenset(
        {
            "provider",
            "model",
            "adapter",
            "request_digest",
            "request_digest_alg",
            "key_id",
            "context_digest",
            "tool_schema_digest",
            "purpose",
            "attempt",
            "body_kept",
            "body_ref",
            "body_reason",
            "body_digest",
            "body_digest_alg",
        }
    ),
    "model.response": frozenset(
        {"finish_reason", "usage", "response_digest", "response_digest_alg"}
    ),
    "model.hook": frozenset(
        {
            "phase",
            "hook",
            "request_id",
            "attempt",
            "request_digest",
            "request_digest_alg",
            "response_digest",
            "response_digest_alg",
            "verdict",
            "reason",
            "failure",
            "body_given",
        }
    ),
}


@dataclass
class KeptBodyReport:
    """What the check of a trace's kept bodies found.

    ``matched`` counts the bodies whose digest matches the trace's record.
    ``mismatched`` holds each failure in words: a body that does not match
    or cannot be read as a body record, and a model event with keys outside
    its record. ``not_checked`` holds each body that could not be checked,
    with the reason: its key is missing, unreadable, not found for the
    trace or not the run's, its digest form is not known, or no body file
    is there (a trace copied away from its state folder). A body not
    checked is never a pass and never a mismatch.
    """

    matched: int = 0
    mismatched: list[str] = field(default_factory=list)
    not_checked: list[str] = field(default_factory=list)


def verify_kept_bodies(trace: Any) -> list[str]:
    """The failures of :func:`check_kept_bodies`, in words; empty when none.

    A body that could not be checked is not a failure, so it is not here.
    """
    return check_kept_bodies(trace).mismatched


def check_kept_bodies(trace: Any) -> KeptBodyReport:
    """Each kept body of a run's trace against the trace's own digest.

    For every ``model.request`` that says a body was kept, the body is read as
    untrusted data and its digest compared with ``body_digest`` in the trace, the
    digest of the body as it was stored (redacted or not); nothing in the stored
    file, its ``redacted`` flag included, decides whether it is checked.

    A digest marked ``hmac-sha256/v1`` is checked under the item key of the
    project the trace is filed under; when that key is missing, cannot be
    read or is not the run's, the body is not checked, never a pass. A
    digest with no mark is a plain SHA-256 (a log written before keyed
    digests).
    """
    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.writer import EventReader  # noqa: PLC0415

    report = KeptBodyReport()
    problems = report.mismatched
    not_checked = report.not_checked
    key: bytes | None = None
    key_problem = ""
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
        if event.payload.get("body_digest"):
            expected = str(event.payload.get("body_digest"))
            form = event.payload.get("body_digest_alg")
        else:
            expected = str(event.payload.get("request_digest"))
            form = event.payload.get("request_digest_alg")
        if form is not None and form != item_key.ALG:
            not_checked.append(
                f"{ref}: not checked (the body digest's form "
                f"{redact_short(str(form), 40)} is not known)"
            )
            continue
        if form is not None and key is None:
            if not key_problem:
                try:
                    key = item_key.load_for_trace(trace)
                except item_key.ItemKeyUnavailable as exc:
                    key_problem = redact_short(str(exc), 600)
            if key is None:
                not_checked.append(f"{ref}: not checked ({key_problem})")
                continue
        recorded_id = event.payload.get("key_id")
        if key is not None and form is not None and recorded_id is not None:
            if str(recorded_id) != item_key.key_id(key):
                not_checked.append(
                    f"{ref}: not checked (the item key of this project is not "
                    "the one the run used)"
                )
                continue
        # V7-11: every exception from a kept body is a refusal for that
        # body, in words -- the body file is untrusted (a file of 5000
        # "[" must not surface as a RecursionError traceback), and the
        # other findings survive.
        try:
            record = load_body(event.run_id.hex(), ref)
            data = str(record["body"]).encode("utf-8")
            if form is not None and key is not None:
                matched = item_key.matches(key, data, expected)
            else:
                matched = _sha256(data) == expected
        except BodyMissing:
            not_checked.append(
                f"{ref}: not checked (no kept body file is in this machine's "
                "body store)"
            )
            continue
        except Exception as exc:  # noqa: BLE001 -- one refusal per kept body
            # Only load_body's own words are passed on (they name no file);
            # any other error, which may carry a path, gives its type alone.
            said = str(exc) if type(exc) is ValueError else type(exc).__name__
            problems.append(f"{ref}: refused ({redact_short(said)})")
            continue
        if matched:
            report.matched += 1
        else:
            problems.append(f"{ref}: does not match the body digest in the trace")
    return report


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


def body_matches(record: dict[str, Any], key: bytes | None = None) -> bool:
    """True when a kept, unredacted body still digests to its request digest.

    With *key*, the keyed digest the recorder writes; without, a plain
    SHA-256 (a body kept before keyed digests).
    """
    if record.get("redacted"):
        return False
    data = str(record["body"]).encode("utf-8")
    recorded = str(record["request_digest"])
    if key is None:
        return _sha256(data) == recorded
    from ract.trace import item_key  # noqa: PLC0415

    return item_key.matches(key, data, recorded)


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
    """Emit ``context.assembled`` and ``model.request`` for one request about to be sent.

    Total over message content and tool schemas (V7-11): the request is
    encoded first, and a hostile payload (a lone surrogate, a NaN, a
    deep nest, a non-BMP key) is refused with :class:`RequestRefused`
    in words BEFORE anything is kept or written, the trace failure is
    recorded, and nothing else raises.
    """
    require_trace()
    purpose = _purpose_override.get() or purpose
    # The item key first: without it nothing is kept or written.
    key = _item_key_for_record()
    # Encode (or refuse) first: a refused request keeps no body and
    # writes no event.
    try:
        items = context_items(messages, key)
        context_digest = _sha256(_encode_or_refuse(items, "the request manifest"))
        tool_schema_digest: str | None = None
        tool_bytes = b""
        if tools:
            tool_bytes = _encode_or_refuse(tools, "the tool schemas")
            tool_schema_digest = _sha256(tool_bytes)
        system_parts: list[bytes] = []
        # The prefix parts carry every system content: text as its bytes
        # behind an "s" byte, anything else as its canonical JSON behind a
        # "j" byte, so any change to the content changes the digest.
        prefix_parts: list[bytes] = []
        for m in messages:
            if m.get("role") == "system":
                content = m.get("content", "")
                text = _text_bytes(
                    content if isinstance(content, str) else "",
                    "a system message's content",
                )
                system_parts.append(text)
                if isinstance(content, str):
                    prefix_parts.append(b"s" + text)
                else:
                    prefix_parts.append(
                        b"j" + _encode_or_refuse(content, "a system message's content")
                    )
        system = b"".join(system_parts)
        # V7-R18: the static prefix (system text, then the tool schemas in the order
        # given). Appended conversation does not change it; a prefix change does.
        prefix_digest = _prefix_digest(prefix_parts, tool_bytes, key)
    except RequestRefused as exc:
        writer = sink.current_writer()
        if writer is not None and hasattr(writer, "failure"):
            writer.failure = f"the request could not be recorded: {exc}"
        raise
    from ract.trace import item_key  # noqa: PLC0415

    # Keyed: for the internal provider the body is the user's last message,
    # which a plain digest would let anyone holding the trace confirm.
    digest = item_key.digest(key, body)
    # V7-R22: the before-request hooks see a copy, after the digest is taken;
    # a denial (RequestDenied) stops here, before anything is kept or sent.
    from ract import model_hooks  # noqa: PLC0415

    model_hooks.before_request(
        provider=provider,
        model=model,
        attempt=attempt,
        request_digest=digest,
        body=body,
    )
    from ract import turn_context  # noqa: PLC0415

    if turn_context.cancelled():
        # Cancelled (a turn's hard stop, or a review given up) before it was
        # sent: nothing is kept, recorded or sent.
        raise RequestDenied(model_hooks.CANCELLED)
    kept, ref, reason, body_digest = _keep_body(body, digest, key)
    try:
        sink.emit(
            "context.assembled",
            {
                "step_id": None,
                "items": items,
                "template_digest": item_key.digest(key, system),
                "template_digest_alg": item_key.ALG,
                "prefix_digest": prefix_digest,
                "prefix_digest_alg": item_key.ALG,
                "total_bytes": sum(item["bytes"] for item in items),
            },
        )
        request_event = sink.emit(
            "model.request",
            {
                "provider": provider,
                "model": model,
                "adapter": {"name": adapter, "version": ADAPTER_RECORD_VERSION},
                "request_digest": digest,
                "request_digest_alg": item_key.ALG,
                # Names the key without revealing it, so a check under
                # another key says unavailable, not a mismatch.
                "key_id": item_key.key_id(key),
                "context_digest": context_digest,
                "tool_schema_digest": tool_schema_digest,
                "purpose": purpose,
                "attempt": attempt,
                "body_kept": kept,
                "body_ref": ref,
                "body_reason": reason,
                "body_digest": body_digest,
                "body_digest_alg": item_key.ALG if body_digest else None,
            },
        )
        _pending_reply(sink.current_writer(), request_event)
    except Exception as exc:
        writer = sink.current_writer()
        if writer is not None and hasattr(writer, "failure"):
            writer.failure = f"the request could not be recorded: {exc}"
        raise


def record_response(
    raw: bytes,
    parsed: Any,
    *,
    status: int | None = None,
    failure: str | None = None,
    retry_after: float | None = None,
) -> None:
    """Emit ``model.response`` for one reply as received (or an error reply).

    When the run keeps request bodies, the reply is kept too, for ``ract
    eval replay``: its HTTP *status* (None when no reply came), the name of
    the exception that ended the attempt (*failure*, None when none did) and
    the seconds its ``Retry-After`` header asked for (*retry_after*, None
    when it asked for none).
    """
    from ract.providers.model_reply import _finish, _usage  # noqa: PLC0415

    body: dict[str, Any] = parsed if isinstance(parsed, dict) else {}
    choices = body.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    finish = _finish(first.get("finish_reason") if isinstance(first, dict) else None)
    if not body:
        finish = "error"
    usage = _usage(body)
    counts = {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "reported": usage.reported,
    }
    from ract.trace import item_key  # noqa: PLC0415

    # Keyed under the request's key, so a short reply cannot be confirmed.
    reply_key = _reply_key()
    response_digest = item_key.digest(reply_key, raw)
    sink.emit(
        "model.response",
        {
            "finish_reason": finish,
            "usage": dict(counts),
            "response_digest": response_digest,
            "response_digest_alg": item_key.ALG,
        },
    )
    _keep_reply(raw, status, failure, reply_key, response_digest, retry_after)
    # V7-R22: the after-request hooks observe a copy, after the record is written.
    from ract import model_hooks  # noqa: PLC0415

    model_hooks.after_request(response_digest=response_digest, usage=counts, raw=raw)
