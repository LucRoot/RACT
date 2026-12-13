"""The request encoder is total: encode or refuse in words (V7-11).

``record_request`` and the provider streaming paths are total over
message content and tool schemas (lone surrogates, NaN, deep nesting,
non-BMP keys): refuse in words, fail the trace in words, no traceback.
The stream path's chunk parse catches every exception. The doctor
probe's requests go through the same encoder.
"""

from __future__ import annotations

import json
import time

import httpx
from pathlib import Path

import pytest

from ract import redaction
from ract import run_token_budget
from ract.providers.capability_probe import probe_provider
from ract.providers.openai_provider import OpenAICompatibleProvider
from ract.trace import run_trace, sink
from ract.trace.model_record import (
    RequestRefused,
    hostile_value_reason,
    record_request,
)
from ract.trace.writer import EventReader

RUN = "ef" * 16
URL = "http://127.0.0.1:9/v1"
MODEL = "m"
KEY = "sk-test" + "0" * 24
BLANK = "\n\n"


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _record(messages: list[dict], tools: object = None) -> None:
    record_request(
        provider="openai_compatible",
        model=MODEL,
        adapter="OpenAICompatibleProvider",
        body=b"{}",
        messages=messages,
        tools=tools,
    )


def test_a_lone_surrogate_in_message_text_is_refused_in_words(
    tmp_path: Path,
) -> None:
    with (
        pytest.raises(run_trace.TraceUnavailable, match="recorded"),
        run_trace.run_trace(tmp_path / "repo", RUN) as writer,
    ):
        with pytest.raises(RequestRefused, match="surrogate"):
            _record([{"role": "user", "content": "before\ud800after"}])
        assert writer.failure is not None
        assert "surrogate" in writer.failure
        run_trace.require_trace()


def test_a_nan_in_message_content_is_refused_in_words(tmp_path: Path) -> None:
    with (
        pytest.raises(run_trace.TraceUnavailable, match="recorded"),
        run_trace.run_trace(tmp_path / "repo", RUN) as writer,
    ):
        with pytest.raises(RequestRefused, match="not finite"):
            _record([{"role": "user", "content": {"score": float("nan")}}])
        assert writer.failure is not None
        assert "not finite" in writer.failure


def test_a_deep_nest_is_refused_in_words(tmp_path: Path) -> None:
    value: object = {"leaf": 1}
    for _ in range(2000):
        value = {"n": [value]}
    with (
        pytest.raises(run_trace.TraceUnavailable, match="recorded"),
        run_trace.run_trace(tmp_path / "repo", RUN) as writer,
    ):
        with pytest.raises(RequestRefused, match="deep"):
            _record([{"role": "user", "content": value}])
        assert writer.failure is not None
        assert "deep" in writer.failure


def test_a_non_bmp_tool_schema_key_is_refused_in_words(tmp_path: Path) -> None:
    tools = [{"type": "function", "function": {"\U0001f600": "emoji key"}}]
    with (
        pytest.raises(run_trace.TraceUnavailable, match="recorded"),
        run_trace.run_trace(tmp_path / "repo", RUN) as writer,
    ):
        with pytest.raises(RequestRefused, match="tool schemas"):
            _record([{"role": "user", "content": "hi"}], tools=tools)
        assert writer.failure is not None
        assert "tool schemas" in writer.failure


def test_hostile_value_reason_is_fast() -> None:
    text = "plain words " * 40_000  # about half a megabyte
    start = time.monotonic()
    assert hostile_value_reason([{"role": "user", "content": text}]) is None
    elapsed = time.monotonic() - start
    assert elapsed < 5.0, f"scanning a large request took {elapsed:.1f}s"
    assert hostile_value_reason("bad\ud800text") is not None


def test_a_large_request_records_fast(tmp_path: Path) -> None:
    text = "plain words " * 40_000
    with run_trace.run_trace(tmp_path / "repo", RUN):
        start = time.monotonic()
        _record([{"role": "user", "content": text}])
        elapsed = time.monotonic() - start
    assert elapsed < 5.0, f"recording a large request took {elapsed:.1f}s"


def _provider(handler: object) -> OpenAICompatibleProvider:
    provider = OpenAICompatibleProvider(
        {"url": URL, "model": MODEL, "api_key": KEY, "max_retries": 0}
    )
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[attr-defined]
    return provider


def test_the_stream_path_yields_a_refusal_not_a_traceback() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("the request must be refused before it is sent")

    provider = _provider(handler)
    chunks = list(
        provider.complete_stream([{"role": "user", "content": "bad\ud800text"}])
    )
    assert len(chunks) == 1
    assert not chunks[0].is_ok()
    assert "surrogate" in str(chunks[0].error)


def test_the_stream_path_skips_hostile_chunks_without_raising() -> None:
    deep = "data: " + '{"choices": ' + "[" * 5000 + "1" + "]" * 5000 + "}"
    bad = "data: {not json at all"
    good = 'data: {"choices": [{"delta": {"content": "ok"}}]}'
    sse = ("\n\n".join([bad, deep, good]) + "\n\n").encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse, request=request)

    provider = _provider(handler)
    chunks = list(provider.complete_stream([{"role": "user", "content": "hi"}]))
    ok = [item for item in chunks if item.is_ok()]
    assert any(
        isinstance(item.value, dict)
        and item.value.get("choices", [{}])[0].get("delta", {}).get("content") == "ok"
        for item in ok
    )


@pytest.mark.parametrize("usage", ["[1, 2]", "5", '"many"', "null"])
def test_a_chunk_usage_that_is_not_an_object_is_not_counted(usage: str) -> None:
    first = 'data: {"choices": [{"delta": {"content": "a"}}], "usage": %s}' % usage
    last = (
        'data: {"choices": [{"delta": {}, "finish_reason": "stop"}], '
        '"usage": {"prompt_tokens": 3, "completion_tokens": 4}}'
    )
    sse = (BLANK.join([first, last]) + BLANK).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse, request=request)

    provider = _provider(handler)
    with run_token_budget.run_budget(1000) as budget:
        assert budget is not None
        chunks = list(provider.complete_stream([{"role": "user", "content": "hi"}]))
        assert all(item.is_ok() for item in chunks)
        # Only the real usage object counts; the odd one is skipped, so the
        # provider is not even noted as one that reports no counts.
        assert budget.used == 7
        assert budget.unreported == set()


@pytest.mark.parametrize(
    "data",
    [
        "[1]",
        "5",
        "null",
        '"text"',
        "true",
        '{"choices": 5}',
        '{"choices": "abc"}',
        '{"choices": {"a": 1}}',
        '{"choices": [5]}',
        '{"choices": [{"delta": 5}]}',
        '{"choices": [{"delta": {"tool_calls": 5}}]}',
        '{"choices": [{"delta": {"content": 5}}]}',
        '{"choices": [{"delta": {"reasoning_content": 5}}]}',
        '{"choices": [{"delta": {"reasoning_content": ["a"]}}]}',
        '{"choices": [{"delta": {"reasoning_content": {"a": 1}}}]}',
    ],
)
def test_the_stream_path_skips_a_chunk_of_the_wrong_shape(data: str) -> None:
    from ract.providers.model_reply import from_stream_chunks

    good = 'data: {"choices": [{"delta": {"content": "ok"}}]}'
    sse = ("\n\n".join([f"data: {data}", good]) + "\n\n").encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse, request=request)

    provider = _provider(handler)
    chunks = list(provider.complete_stream([{"role": "user", "content": "hi"}]))
    passed_on = [item.value for item in chunks if item.is_ok()]
    # Only the good chunk is passed on; the bad one never reaches a reader.
    assert passed_on and all(_says_ok(value) for value in passed_on)
    # A reader of the stream takes what was passed on without raising.
    assert from_stream_chunks(passed_on).text == "ok"


@pytest.mark.parametrize("usage", ["7", "[1, 2]", '"x"'])
def test_a_usage_of_the_wrong_type_is_ignored_and_the_text_kept(usage: str) -> None:
    from ract.providers.model_reply import from_stream_chunks

    sse = (
        f'data: {{"choices": [{{"delta": {{"content": "ok"}}}}], "usage": {usage}}}\n\n'
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse, request=request)

    provider = _provider(handler)
    chunks = list(provider.complete_stream([{"role": "user", "content": "hi"}]))
    passed_on = [item.value for item in chunks if item.is_ok()]
    assert from_stream_chunks(passed_on).text == "ok"


def _says_ok(value: object) -> bool:
    """The good chunk, found without trusting the shape of the others."""
    if not isinstance(value, dict) or not isinstance(value.get("choices"), list):
        return False
    first = value["choices"][0] if value["choices"] else None
    delta = first.get("delta") if isinstance(first, dict) else None
    return isinstance(delta, dict) and delta.get("content") == "ok"


def test_probe_requests_go_through_the_encoder(tmp_path: Path) -> None:
    """The doctor probe's chat, streaming and tool requests are recorded
    like any other request when a run writer is bound; its models
    listing (a GET with no body) is not recorded."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": MODEL}]}, request=request)
        body = json.loads(request.content)
        if body.get("stream"):
            sse = (
                b'data: {"choices": [{"delta": {"content": "ok"}}]}\n\ndata: [DONE]\n\n'
            )
            return httpx.Response(200, content=sse, request=request)
        if "tools" in body:
            reply = {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {
                                        "name": "echo",
                                        "arguments": '{"text": "hi"}',
                                    },
                                }
                            ],
                        }
                    }
                ]
            }
            return httpx.Response(200, json=reply, request=request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "ok"}}]},
            request=request,
        )

    with run_trace.run_trace(tmp_path / "repo", RUN) as writer:
        probe = probe_provider("local", _provider(handler), url=URL, model=MODEL)
        assert probe.chat_works
        events = EventReader.read_all_events(writer.path)
    requests = [e for e in events if e.kind == "model.request"]
    purposes = {e.payload.get("purpose") for e in requests}
    assert purposes == {"probe", "completion"}
    assert len(requests) == 3  # chat, streaming, tool calling; the GET is not recorded
