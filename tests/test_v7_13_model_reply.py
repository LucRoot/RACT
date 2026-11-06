"""V7-13: ModelReply and its conformance rows (v0.7 WP3), written first.

An adapter should return a ModelReply (text, reasoning, tool calls with unparsed arguments, usage that says
whether it was reported, a closed finish reason and a raw digest). The raw dict stays inside the adapter.
The normalizer that turns an OpenAI-compatible body into a ModelReply is tested here; the adapters that do not
return one yet are strict expected failures (defect cards for the senior lane).
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from ract.providers import model_reply as mr

SRC = Path(__file__).resolve().parents[1] / "src" / "ract"


def _body(
    *, finish: str = "stop", usage: dict | None = None, extra: dict | None = None
) -> dict:
    body: dict = {
        "id": "x",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {
                    "role": "assistant",
                    "content": "hello",
                    "reasoning_content": "thinking",
                },
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    if extra:
        body.update(extra)
    return body


def test_finish_reason_mapping_is_closed() -> None:
    assert mr.normalize(_body(finish="stop")).finish_reason == "stop"
    assert mr.normalize(_body(finish="length")).finish_reason == "length"
    assert mr.normalize(_body(finish="tool_calls")).finish_reason == "tool_calls"
    assert (
        mr.normalize(_body(finish="content_filter")).finish_reason == "content_filter"
    )
    assert mr.normalize(_body(finish="something_new")).finish_reason == "unknown"
    assert set(mr.FINISH_REASONS) == {
        "stop",
        "length",
        "tool_calls",
        "content_filter",
        "error",
        "unknown",
    }


def test_missing_usage_is_unreported_not_zero() -> None:
    reply = mr.normalize(_body())
    assert reply.usage.reported is False
    assert reply.usage.input_tokens is None
    assert reply.usage.output_tokens is None


def test_reported_usage_is_carried() -> None:
    reply = mr.normalize(_body(usage={"prompt_tokens": 11, "completion_tokens": 3}))
    assert reply.usage.reported is True
    assert (reply.usage.input_tokens, reply.usage.output_tokens) == (11, 3)


def test_unknown_fields_are_ignored() -> None:
    plain = mr.normalize(_body())
    noisy = mr.normalize(
        _body(extra={"system_fingerprint": "fp", "vendor_only": {"a": 1}})
    )
    assert plain.text == noisy.text == "hello"
    assert plain.reasoning_text == noisy.reasoning_text == "thinking"
    assert plain.finish_reason == noisy.finish_reason


def test_tool_calls_keep_their_arguments_unparsed() -> None:
    body = _body(finish="tool_calls")
    body["choices"][0]["message"]["tool_calls"] = [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'},
        }
    ]
    reply = mr.normalize(body)
    assert reply.tool_calls == (
        mr.ToolCall(name="read_file", arguments='{"path": "a.txt"}'),
    )


def test_the_raw_digest_is_stable_and_covers_the_body() -> None:
    first = mr.normalize(_body())
    again = mr.normalize(_body())
    other = mr.normalize(_body(extra={"id": "y"}))
    assert first.raw_digest == again.raw_digest
    assert first.raw_digest != other.raw_digest


def test_an_oversized_body_is_refused_in_plain_words() -> None:
    with pytest.raises(mr.ModelReplyError, match="size"):
        mr.normalize_bytes(b"{" + b" " * (mr.MAX_BODY_BYTES + 1) + b"}")


def test_a_non_json_body_is_refused_in_plain_words() -> None:
    with pytest.raises(mr.ModelReplyError, match="not JSON"):
        mr.normalize_bytes(b"<html>gateway error</html>")


def test_a_streamed_and_a_whole_reply_normalize_alike() -> None:
    whole = mr.normalize(_body(usage={"prompt_tokens": 2, "completion_tokens": 1}))
    streamed = mr.from_stream_chunks(
        [
            {
                "choices": [
                    {"index": 0, "delta": {"content": "hel"}, "finish_reason": None}
                ]
            },
            {
                "choices": [
                    {"index": 0, "delta": {"content": "lo"}, "finish_reason": None}
                ]
            },
            {
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            },
        ]
    )
    assert streamed.text == whole.text == "hello"
    assert streamed.finish_reason == whole.finish_reason == "stop"
    assert streamed.usage == whole.usage


def test_a_streamed_tool_call_is_kept_as_the_whole_reply_has_it() -> None:
    whole = _body(finish="tool_calls")
    whole["choices"][0]["message"]["tool_calls"] = [
        {
            "id": "c1",
            "type": "function",
            "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'},
        }
    ]
    streamed = mr.from_stream_chunks(
        [
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "c1",
                                    "type": "function",
                                    "function": {"name": "read_file", "arguments": ""},
                                }
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            },
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": '{"path": '}}
                            ]
                        },
                        "finish_reason": None,
                    }
                ]
            },
            {
                "choices": [
                    {
                        "index": 0,
                        "delta": {
                            "tool_calls": [
                                {"index": 0, "function": {"arguments": '"a.txt"}'}}
                            ]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        ]
    )
    assert streamed.tool_calls == mr.normalize(whole).tool_calls
    assert streamed.finish_reason == "tool_calls"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-13 FOUND: the adapters' complete() returns Rooted[dict], not a ModelReply (defect card for the senior lane)",
)
def test_every_adapter_returns_a_model_reply() -> None:
    from ract.providers import internal_provider, openai_provider

    for module in (openai_provider, internal_provider):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "ModelReply" in source, f"{module.__name__} does not return a ModelReply"


def test_loop_modules_import_no_http_client() -> None:
    loop_modules = [
        SRC / "executor" / "steps.py",
        SRC / "session_turn.py",
        SRC / "tool_calls.py",
    ]
    for path in loop_modules:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                names.add(node.module)
        assert not [n for n in names if n == "httpx" or n.startswith("httpx.")], (
            path.name
        )
        adapters = [
            n
            for n in names
            if n
            in ("ract.providers.openai_provider", "ract.providers.internal_provider")
        ]
        assert not adapters, (
            f"{path.name} imports an adapter module directly: {adapters}"
        )


def test_an_odd_provider_body_is_refused_in_plain_words() -> None:
    with pytest.raises(mr.ModelReplyError, match="choices"):
        mr.normalize({"choices": {"not": "a list"}})
    with pytest.raises(mr.ModelReplyError, match="tool_calls"):
        mr.normalize({"choices": [{"message": {"role": "assistant", "tool_calls": 7}}]})


def test_a_streamed_body_over_the_size_limit_is_refused() -> None:
    big = "x" * (mr.MAX_BODY_BYTES + 1)
    with pytest.raises(mr.ModelReplyError, match="size"):
        mr.from_stream_chunks(
            [
                {
                    "choices": [
                        {"index": 0, "delta": {"content": big}, "finish_reason": None}
                    ]
                }
            ]
        )
