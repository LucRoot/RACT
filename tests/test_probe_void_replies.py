"""A cut or empty reply is void for the bounded calls (output limits).

The capability probe reports "unknown", not "not supported" or "failed"; the
setup health check says the model replied, but the reply was cut.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from ract.providers.capability_probe import ProviderProbe, probe_provider
from ract.setup import wizard
from tests.test_capability_probe import MODEL, URL, _finding, _provider, _reply, _sse

CUT = {
    "choices": [
        {"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}
    ]
}
EMPTY = {
    "choices": [
        {"message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}
    ]
}
CUT_CALL = {
    "choices": [
        {
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "echo", "arguments": '{"text": "h'},
                    }
                ],
            },
            "finish_reason": "length",
        }
    ]
}


def _cut_stream() -> bytes:
    chunk = {"choices": [{"delta": {}, "finish_reason": "length"}]}
    return f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n".encode()


def _probe(
    *, chat: Any, stream: bytes | None = None, tools: Any = None
) -> ProviderProbe:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": MODEL}]})
        body = json.loads(request.content)
        if body.get("stream"):
            return httpx.Response(200, content=stream or _sse("ok"), request=request)
        if "tools" in body:
            return httpx.Response(200, json=tools or _reply("ok"))
        return httpx.Response(200, json=chat)

    return probe_provider("local", _provider(handler), url=URL, model=MODEL)


def test_a_chat_cut_before_any_text_is_unknown_and_the_other_checks_run() -> None:
    probe = _probe(chat=CUT)
    chat = _finding(probe, "chat")
    assert chat.status == "unknown" and "cut off" in chat.detail
    assert "not a missing feature" in chat.next_step
    assert _finding(probe, "streaming").status == "works"
    assert not probe.chat_works


def test_an_empty_reply_that_stopped_is_a_failure_in_doctor_and_setup() -> None:
    probe = _probe(chat=EMPTY)
    chat = _finding(probe, "chat")
    assert chat.status == "failed"
    assert "no text and no reasoning" in chat.detail
    assert "check that the model name is right" in chat.next_step
    assert "not a missing feature" not in chat.next_step


def test_a_reasoning_only_reply_has_its_own_next_step() -> None:
    reply = {
        "choices": [
            {
                "message": {"content": "", "reasoning_content": "hmm"},
                "finish_reason": "stop",
            }
        ]
    }
    chat = _finding(_probe(chat=reply), "chat")
    assert chat.status == "unknown"
    assert "reasoning only" in chat.next_step
    assert "cut the reply" not in chat.next_step
    assert "cut the reply" in _finding(_probe(chat=CUT), "chat").next_step


def test_list_content_is_empty_for_the_judge_as_for_the_run_path() -> None:
    from ract.providers.model_reply import judge_chat_reply, normalize

    body = {
        "choices": [
            {
                "message": {"content": [{"type": "text", "text": "ok"}]},
                "finish_reason": "stop",
            }
        ]
    }
    assert normalize(body).text == ""
    assert judge_chat_reply(body).verdict == "empty"


def test_a_stream_cut_before_any_text_is_unknown_not_failed() -> None:
    probe = _probe(chat=_reply("ok"), stream=_cut_stream())
    assert _finding(probe, "streaming").status == "unknown"


def test_a_tool_reply_cut_with_no_call_is_unknown_not_unsupported() -> None:
    probe = _probe(chat=_reply("ok"), tools=CUT)
    tools = _finding(probe, "tool calling")
    assert tools.status == "unknown"
    assert "not a missing feature" in tools.next_step


def test_an_empty_tool_reply_is_unknown_not_unsupported() -> None:
    assert (
        _finding(_probe(chat=_reply("ok"), tools=EMPTY), "tool calling").status
        == "unknown"
    )


def test_a_tool_call_cut_in_its_arguments_is_unknown() -> None:
    probe = _probe(chat=_reply("ok"), tools=CUT_CALL)
    assert _finding(probe, "tool calling").status == "unknown"


def test_a_reply_with_text_and_no_call_is_still_not_supported() -> None:
    probe = _probe(chat=_reply("ok"))
    assert _finding(probe, "tool calling").status == "not supported"


def test_the_health_check_says_the_model_replied_but_for_a_cut_or_empty_reply() -> None:
    assert wizard._void_reply(CUT) is True
    assert wizard._void_reply(EMPTY) is True
    assert wizard._void_reply(_reply("ready")) is False
    assert wizard._void_reply(None) is False
    # A server that says max_tokens means length.
    cut = {"choices": [{"message": {"content": "re"}, "finish_reason": "max_tokens"}]}
    assert wizard._void_reply(cut) is True


def test_max_tokens_is_a_length_stop_for_the_probe_and_the_diagnosis() -> None:
    from ract.model_output import describe_output_problem

    chat = {"choices": [{"message": {"content": ""}, "finish_reason": "max_tokens"}]}
    assert _finding(_probe(chat=chat), "chat").status == "unknown"
    assert "output limit" in describe_output_problem(chat, wanted="JSON plan")


def test_the_health_check_text_for_a_cut_reply(tmp_path, monkeypatch) -> None:
    config = tmp_path / "ract.yaml"
    config.write_text(
        "manager_provider: p\nproviders:\n  p:\n    adapter: local_http\n"
        "    url: http://127.0.0.1:9/v1\n    model: m\n",
        encoding="utf-8",
    )
    from ract.providers.local_http_provider import LocalHttpProvider
    from ract.rooted import Rooted

    def complete(self, messages, **_kwargs):
        return Rooted(value=CUT, assumption="a", confidence=1.0)

    monkeypatch.setattr(LocalHttpProvider, "complete", complete)
    health = wizard.health_check(config)
    assert health.ok and health.detail.startswith("the model replied, but")

    def whole(self, messages, **_kwargs):
        return Rooted(value=_reply("ready"), assumption="a", confidence=1.0)

    monkeypatch.setattr(LocalHttpProvider, "complete", whole)
    assert wizard.health_check(config).detail == "the model answered"
