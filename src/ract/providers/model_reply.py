"""ModelReply: what a provider answered, normalized (v0.7 WP3, V7-13).

The adapter keeps the raw dict; the loop reads this type. Usage is either reported or unreported, and an
unreported count is None, never zero. The finish reason is a closed set; anything else is ``unknown``.
Tool-call arguments stay the unparsed string the model sent, for the tool-call ladder to read.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from ract import redaction
from ract.canonical import dumps_jcs

FINISH_REASONS: tuple[str, ...] = (
    "stop",
    "length",
    "tool_calls",
    "content_filter",
    "error",
    "unknown",
)
MAX_BODY_BYTES = 1024 * 1024
_FINISH_ALIASES = {
    "function_call": "tool_calls",
    "max_tokens": "length",
    "max_output_tokens": "length",
}


def alias_finish(value: object) -> str:
    """A provider's finish word in lower case with the alias map applied.

    ``max_tokens`` and ``max_output_tokens`` read as ``length`` everywhere a cut reply is judged. A
    missing or non-text value is "". Other words are kept, not judged here.
    """
    if not isinstance(value, str):
        return ""
    word = value.strip().lower()
    return _FINISH_ALIASES.get(word, word)


@dataclass(frozen=True)
class ChatJudgement:
    """What one bounded chat reply shows; setup and the doctor both read it.

    ``verdict`` is one of: ``answered`` (text), ``answered_cut`` (text, cut by
    the output limit), ``reasoning_only`` (reasoning text and no answer),
    ``cut`` (no text, cut by the limit), ``empty`` (no text and no reasoning)
    and ``not_chat`` (not the chat format).
    """

    verdict: str
    detail: str

    @property
    def spoke(self) -> bool:
        """True when the server answered in the chat format, whatever it said."""
        return self.verdict != "not_chat"


class ModelReplyError(ValueError):
    """A provider body was refused. The message says why in plain words."""


@dataclass(frozen=True)
class Usage:
    reported: bool
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: str


@dataclass(frozen=True)
class ModelReply:
    text: str
    reasoning_text: str
    tool_calls: tuple[ToolCall, ...]
    usage: Usage
    finish_reason: str
    raw_digest: str


def _finish(value: object) -> str:
    if not isinstance(value, str):
        return "unknown"
    word = alias_finish(value)
    return word if word in FINISH_REASONS else "unknown"


def _usage(body: dict[str, Any]) -> Usage:
    usage = body.get("usage")
    if isinstance(usage, dict):
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        if isinstance(prompt, int) and isinstance(completion, int):
            return Usage(reported=True, input_tokens=prompt, output_tokens=completion)
    return Usage(reported=False, input_tokens=None, output_tokens=None)


def _tool_calls(message: dict[str, Any]) -> tuple[ToolCall, ...]:
    calls: list[ToolCall] = []
    raw_calls = message.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise ModelReplyError("the provider's tool_calls is not a list")
    for item in raw_calls:
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            continue
        arguments = function.get("arguments", "")
        if not isinstance(arguments, str):
            arguments = dumps_jcs(arguments).decode("utf-8")
        calls.append(ToolCall(name=function["name"], arguments=arguments))
    return tuple(calls)


def normalize(body: dict[str, Any]) -> ModelReply:
    """The ModelReply of one whole (non-streamed) OpenAI-compatible response body."""
    choices = body.get("choices") or []
    if not isinstance(choices, list):
        raise ModelReplyError("the provider's choices is not a list")
    first = choices[0] if choices else None
    choice: dict[str, Any] = first if isinstance(first, dict) else {}
    raw_message = choice.get("message")
    message: dict[str, Any] = raw_message if isinstance(raw_message, dict) else {}
    content = message.get("content")
    reasoning = message.get("reasoning_content")
    return ModelReply(
        text=content if isinstance(content, str) else "",
        reasoning_text=reasoning if isinstance(reasoning, str) else "",
        tool_calls=_tool_calls(message),
        usage=_usage(body),
        finish_reason=_finish(choice.get("finish_reason")),
        raw_digest=hashlib.sha256(dumps_jcs(body)).hexdigest(),
    )


def judge_chat_reply(raw: object) -> ChatJudgement:
    """Judge a chat reply made with a tiny output limit; the one rule for all.

    The reply is read by ``normalize``. The check only passes a reply that
    every part of a run can read: planning reads string content only, so
    content sent as a list of parts is not an answer here. Text of only
    blanks counts as no text, and a reply that cannot be read is not the chat
    format (both stricter than a run, so the check fails closed).
    """
    try:
        if not isinstance(raw, dict):
            raise ModelReplyError("not a mapping")
        reply = normalize(raw)
    except (ModelReplyError, ValueError, TypeError, RecursionError) as exc:
        # A body the run's reader refuses, or cannot encode (NaN, a lone
        # surrogate, nesting too deep), is not a chat reply; say so once. The
        # error can quote the reply, so it is masked whole before it is cut.
        print(
            f"[model_reply] the reply could not be read as a chat reply: "
            f"{type(exc).__name__}: {redaction.body(str(exc), 120)}",
            flush=True,
        )
        return ChatJudgement(
            "not_chat", "the server answered but not in the chat format"
        )
    cut = reply.finish_reason == "length"
    if reply.text.strip():
        return ChatJudgement("answered_cut" if cut else "answered", "")
    if reply.tool_calls:
        return ChatJudgement("answered", "")
    if cut:
        return ChatJudgement("cut", "the reply was cut off before any text")
    if reply.reasoning_text.strip():
        return ChatJudgement(
            "reasoning_only",
            "the reply had reasoning text only and no answer within the "
            "check's small token limit",
        )
    return ChatJudgement("empty", "the reply had no text and no reasoning text")


def normalize_bytes(raw: bytes) -> ModelReply:
    """Refuse an oversized or non-JSON body in plain words, then normalize it."""
    if len(raw) > MAX_BODY_BYTES:
        raise ModelReplyError(
            f"the provider's body is over the size limit of {MAX_BODY_BYTES} bytes"
        )
    try:
        body = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelReplyError(
            f"the provider's body is not JSON: {exc.__class__.__name__}"
        ) from exc
    if not isinstance(body, dict):
        raise ModelReplyError("the provider's body is not a JSON object")
    return normalize(body)


def from_stream_chunks(chunks: list[dict[str, Any]]) -> ModelReply:
    """The ModelReply of a streamed response, assembled from its chunks (text, reasoning, usage, finish)."""
    text: list[str] = []
    reasoning: list[str] = []
    finish: object = None
    usage_body: dict[str, Any] = {}
    calls: dict[int, dict[str, str]] = {}
    for chunk in chunks:
        for choice in chunk.get("choices") or []:
            if not isinstance(choice, dict):
                continue
            raw_delta = choice.get("delta")
            delta: dict[str, Any] = raw_delta if isinstance(raw_delta, dict) else {}
            if isinstance(delta.get("content"), str):
                text.append(delta["content"])
            if isinstance(delta.get("reasoning_content"), str):
                reasoning.append(delta["reasoning_content"])
            for call in delta.get("tool_calls") or []:
                if not isinstance(call, dict):
                    continue
                index = call.get("index")
                slot = calls.setdefault(
                    index if isinstance(index, int) else 0,
                    {"name": "", "arguments": ""},
                )
                function = call.get("function")
                if isinstance(function, dict):
                    if isinstance(function.get("name"), str):
                        slot["name"] += function["name"]
                    if isinstance(function.get("arguments"), str):
                        slot["arguments"] += function["arguments"]
            if (
                choice.get("finish_reason") is not None
                and alias_finish(finish) != "length"
            ):
                # A cut-off finish word is sticky across later chunks.
                finish = choice["finish_reason"]
        if isinstance(chunk.get("usage"), dict):
            usage_body["usage"] = chunk["usage"]
    streamed_size = sum(len(x) for x in text) + sum(len(x) for x in reasoning)
    streamed_size += sum(len(c["arguments"]) + len(c["name"]) for c in calls.values())
    if streamed_size > MAX_BODY_BYTES:
        raise ModelReplyError(
            f"the streamed reply is over the size limit of {MAX_BODY_BYTES} bytes"
        )
    streamed_calls = [
        {
            "function": {
                "name": calls[index]["name"],
                "arguments": calls[index]["arguments"],
            }
        }
        for index in sorted(calls)
    ]
    assembled: dict[str, Any] = {
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {
                    "role": "assistant",
                    "content": "".join(text),
                    "reasoning_content": "".join(reasoning),
                    "tool_calls": streamed_calls,
                },
            }
        ],
        **usage_body,
    }
    return normalize(assembled)
