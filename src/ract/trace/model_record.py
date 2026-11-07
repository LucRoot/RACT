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

ADAPTER_RECORD_VERSION = "1"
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
            "request_digest": _sha256(body),
            "context_digest": _sha256(dumps_jcs(items)),
            "tool_schema_digest": _sha256(dumps_jcs(tools)) if tools else None,
            "purpose": purpose,
            "attempt": attempt,
            "body_kept": False,
            "body_ref": None,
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
