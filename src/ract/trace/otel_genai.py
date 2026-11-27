"""The OpenTelemetry generative-AI attribute names, in one place.

The generative-AI semantic convention is still in development, so every
attribute name the export writes lives here and nowhere else; a rename in
the convention is a change to this file only. A test fails if the
``gen_ai.`` prefix appears in any other source file.

This module also says which value of which event fills each attribute.
Only these are read from the trace:

- ``model.request``: ``provider`` and ``model``;
- ``model.response``: ``finish_reason``, and ``usage.input_tokens`` and
  ``usage.output_tokens`` when ``usage.reported`` is true;
- ``tool.invocation.post``: ``tool_id``.

A value of the wrong type, a count below zero, or a text longer than
:data:`TEXT_LIMIT` characters is not exported, and the reason is added
to the caller's notes. In a text that is exported, each C0 or C1 control
character and each bidirectional control is replaced by U+FFFD, and that
is noted too. Nothing else in the trace is read: no digest, no
key id, no tool argument, no body reference and no prompt text.
"""

from __future__ import annotations

from typing import Any

# Resource and scope.
SERVICE_NAME_ATTRIBUTE = "service.name"
SERVICE_NAME = "ract"
SCOPE_NAME = "ract.trace"

# Span attributes.
OPERATION = "gen_ai.operation.name"
PROVIDER = "gen_ai.provider.name"
REQUEST_MODEL = "gen_ai.request.model"
FINISH_REASONS = "gen_ai.response.finish_reasons"
INPUT_TOKENS = "gen_ai.usage.input_tokens"
OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
TOOL_NAME = "gen_ai.tool.name"

ATTRIBUTE_NAMES = frozenset(
    {
        OPERATION,
        PROVIDER,
        REQUEST_MODEL,
        FINISH_REASONS,
        INPUT_TOKENS,
        OUTPUT_TOKENS,
        TOOL_NAME,
    }
)

# Values of gen_ai.operation.name.
CHAT = "chat"
EXECUTE_TOOL = "execute_tool"

# OTLP span kinds: a model request is a client call; a tool call is
# internal to the run.
KIND_INTERNAL = 1
KIND_CLIENT = 3

# A longer text (a model name, a tool name) is not exported.
TEXT_LIMIT = 256

Notes = dict[str, int]


def _note(notes: Notes, text: str) -> None:
    notes[text] = notes.get(text, 0) + 1


def _text(payload: dict[str, Any], field: str, kind: str, notes: Notes) -> str | None:
    value = payload.get(field)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        _note(notes, f"{kind} {field}: not a text")
        return None
    if len(value) > TEXT_LIMIT:
        _note(notes, f"{kind} {field}: longer than {TEXT_LIMIT} characters")
        return None
    cleaned = clean_text(value)
    if cleaned != value:
        _note(notes, f"{kind} {field}: control characters replaced")
    return cleaned


# C0 and C1 control characters, and the bidirectional controls, are
# replaced in every exported text: a viewer must not act on them.
_UNSAFE = frozenset(
    [*range(0x00, 0x20), *range(0x7F, 0xA0)]
    + [0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)]
)
REPLACEMENT = "�"


def clean_text(text: str) -> str:
    """*text* with every control character replaced by U+FFFD."""
    if not any(ord(c) in _UNSAFE for c in text):
        return text
    return "".join(REPLACEMENT if ord(c) in _UNSAFE else c for c in text)


def _count(usage: dict[str, Any], field: str, notes: Notes) -> int | None:
    value = usage.get(field)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        _note(notes, f"model.response usage.{field}: not a count")
        return None
    return value


def request_attributes(payload: dict[str, Any], notes: Notes) -> dict[str, Any]:
    """The attributes a ``model.request`` gives: operation, provider, model."""
    attrs: dict[str, Any] = {OPERATION: CHAT}
    provider = _text(payload, "provider", "model.request", notes)
    if provider is not None:
        attrs[PROVIDER] = provider
    model = _text(payload, "model", "model.request", notes)
    if model is not None:
        attrs[REQUEST_MODEL] = model
    return attrs


def response_attributes(payload: dict[str, Any], notes: Notes) -> dict[str, Any]:
    """The attributes a ``model.response`` gives: finish reason, token usage.

    The counts are written only when the provider reported them; an
    unreported count is left out, never written as zero.
    """
    attrs: dict[str, Any] = {}
    finish = _text(payload, "finish_reason", "model.response", notes)
    if finish is not None:
        attrs[FINISH_REASONS] = [finish]
    usage = payload.get("usage")
    if usage is None:
        return attrs
    if not isinstance(usage, dict):
        _note(notes, "model.response usage: not an object")
        return attrs
    if usage.get("reported") is not True:
        return attrs
    for field, name in (
        ("input_tokens", INPUT_TOKENS),
        ("output_tokens", OUTPUT_TOKENS),
    ):
        value = _count(usage, field, notes)
        if value is not None:
            attrs[name] = value
    return attrs


def tool_attributes(payload: dict[str, Any], notes: Notes) -> dict[str, Any]:
    """The attributes a ``tool.invocation.post`` gives: operation, tool name."""
    attrs: dict[str, Any] = {OPERATION: EXECUTE_TOOL}
    name = _text(payload, "tool_id", "tool.invocation.post", notes)
    if name is not None:
        attrs[TOOL_NAME] = name
    return attrs


def span_name(attrs: dict[str, Any]) -> str:
    """The span name the convention gives: the operation, then the model or tool."""
    operation = str(attrs.get(OPERATION, ""))
    target = attrs.get(REQUEST_MODEL) or attrs.get(TOOL_NAME)
    return f"{operation} {target}" if target else operation


__all__ = [
    "ATTRIBUTE_NAMES",
    "CHAT",
    "EXECUTE_TOOL",
    "FINISH_REASONS",
    "INPUT_TOKENS",
    "KIND_CLIENT",
    "KIND_INTERNAL",
    "OPERATION",
    "OUTPUT_TOKENS",
    "PROVIDER",
    "REQUEST_MODEL",
    "SCOPE_NAME",
    "SERVICE_NAME",
    "SERVICE_NAME_ATTRIBUTE",
    "TEXT_LIMIT",
    "TOOL_NAME",
    "clean_text",
    "request_attributes",
    "response_attributes",
    "span_name",
    "tool_attributes",
]
