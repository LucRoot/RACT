"""V7-11 slice: the record of what the model saw (ADR-0051 D3, D5, D6).

Every model request of a real run leaves ``context.assembled`` and
``model.request`` before it and ``model.response`` after it; the request
digest covers the body exactly as sent; no key appears in any event; a run
whose trace has failed sends no further request.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from ract import redaction
from ract.trace import run_trace, sink
from ract.trace.writer import EventReader


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _run(tmp_path: Path, fake_model_server):  # noqa: ANN001, ANN202
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    [trace] = list(run_trace.repository_folder(ws).glob("*/events.jsonl"))
    return server, ws, EventReader.read_all_events(trace), trace


def test_every_model_request_is_recorded_around_the_call(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    server, _ws, events, trace = _run(tmp_path, fake_model_server)
    kinds = [
        e.kind
        for e in events
        if e.kind in ("context.assembled", "model.request", "model.response")
    ]
    sent = [r for r in server.chat_requests]
    assert sent, "the run made no model request"
    assert kinds == ["context.assembled", "model.request", "model.response"] * len(sent)
    assert EventReader.verify(trace)[0]


def test_the_request_digest_covers_the_body_as_sent(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    server, _ws, events, trace = _run(tmp_path, fake_model_server)
    digests = [e.payload["request_digest"] for e in events if e.kind == "model.request"]
    key = _project_key(trace)
    sent = [_mac(key, json.dumps(r.body).encode("utf-8")) for r in server.chat_requests]
    assert digests == sent


def _project_key(trace: Path) -> bytes:
    """The item key of the project the trace is filed under (read, never made)."""
    from ract.trace import item_key

    return item_key.load_for_trace(trace)


def _mac(key: bytes, data: bytes) -> str:
    import hmac

    return hmac.new(key, data, hashlib.sha256).hexdigest()


def test_the_record_holds_digests_and_counts_never_the_text(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    server, _ws, events, trace = _run(tmp_path, fake_model_server)
    text = trace.read_text(encoding="utf-8")
    for request in server.chat_requests:
        for message in request.body.get("messages", []):
            content = message.get("content")
            if isinstance(content, str) and len(content) > 40:
                assert content not in text, "message text was written to the trace"
    [assembled, *_] = [e for e in events if e.kind == "context.assembled"]
    item = assembled.payload["items"][0]
    assert set(item) == {
        "source",
        "pointer",
        "sha256",
        "alg",
        "key_id",
        "bytes",
        "trust",
        "attestation",
    }
    assert item["alg"] == "hmac-sha256/v1"
    assert not Path(item["pointer"]).is_absolute()
    [response, *_] = [e for e in events if e.kind == "model.response"]
    assert response.payload["finish_reason"] in (
        "stop",
        "length",
        "tool_calls",
        "content_filter",
        "error",
        "unknown",
    )
    assert set(response.payload["usage"]) == {
        "input_tokens",
        "output_tokens",
        "reported",
    }


def test_no_provider_key_reaches_the_trace(tmp_path: Path, fake_model_server) -> None:  # noqa: ANN001
    key = "throwaway-key-" + "z" * 28
    redaction.register_known(key)
    _server, _ws, events, trace = _run(tmp_path, fake_model_server)
    assert key not in trace.read_text(encoding="utf-8")
    assert all(key not in json.dumps(e.payload) for e in events)


def test_a_failed_trace_sends_no_further_request(
    tmp_path: Path, fake_model_server, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    from ract.providers.local_http_provider import LocalHttpProvider

    server = fake_model_server("baseline_j4_today")
    provider = LocalHttpProvider({"url": server.base_url, "model": "fake-coder"})
    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, "a" * 32) as writer,
    ):
        writer.failure = "trace size cap reached (64 MiB): somewhere"
        # The stop is raised past the adapter's handlers (D6), not returned as an error.
        with pytest.raises(run_trace.TraceUnavailable, match="trace size cap reached"):
            provider.complete([{"role": "user", "content": "hi"}])
    assert server.chat_requests == []


class _ByteStream:
    """A streamed reply whose bytes arrive in pieces that cut lines and characters."""

    def __init__(self, data: bytes, size: int) -> None:
        self._pieces = [data[i : i + size] for i in range(0, len(data), size)]
        self.is_error = False
        self.status_code = 200

    def __enter__(self) -> "_ByteStream":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def raise_for_status(self) -> None:
        return None

    def iter_bytes(self):  # noqa: ANN201
        yield from self._pieces


def test_a_streamed_reply_is_recorded_over_the_bytes_received(tmp_path: Path) -> None:
    from unittest.mock import patch

    from ract.providers.local_http_provider import LocalHttpProvider

    first = {
        "choices": [{"index": 0, "delta": {"content": "hé"}, "finish_reason": None}]
    }
    last = {
        "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 2},
    }
    data = (
        f"data: {json.dumps(first, ensure_ascii=False)}\r\n\r\n"
        f": keep-alive\n\ndata: {json.dumps(last)}\n\ndata: [DONE]\n\n"
    ).encode("utf-8")
    provider = LocalHttpProvider(
        {"url": "http://127.0.0.1:11434/v1", "model": "local-model"}
    )
    with run_trace.run_trace(tmp_path, "b" * 32) as writer:
        with patch.object(provider.client, "stream", return_value=_ByteStream(data, 5)):
            chunks = list(
                provider.complete_stream([{"role": "user", "content": "hello"}])
            )
    assert [c.value for c in chunks] == [first, last]
    events = EventReader.read_all_events(writer.path)
    assert [e.kind for e in events] == [
        "context.assembled",
        "model.request",
        "model.response",
    ]
    response = events[-1].payload
    assert response["response_digest"] == _mac(_project_key(writer.path), data)
    assert response["response_digest_alg"] == "hmac-sha256/v1"
    assert response["finish_reason"] == "stop"
    assert response["usage"] == {
        "input_tokens": 7,
        "output_tokens": 2,
        "reported": True,
    }


def test_the_internal_command_provider_is_recorded(tmp_path: Path) -> None:
    import sys

    from ract.providers.internal_provider import InternalProvider

    provider = InternalProvider(
        {
            "command": [
                sys.executable,
                "-c",
                "import sys; sys.stdout.write(sys.stdin.read().upper())",
            ]
        }
    )
    with run_trace.run_trace(tmp_path, "c" * 32) as writer:
        result = provider.complete([{"role": "user", "content": "hello"}])
    assert result.is_ok()
    events = EventReader.read_all_events(writer.path)
    assert [e.kind for e in events] == [
        "context.assembled",
        "model.request",
        "model.response",
    ]
    # Keyed under the project's item key: the body is the user's own text,
    # so a plain digest would confirm a guess at it.
    key = _project_key(writer.path)
    assert events[1].payload["request_digest"] == _mac(key, b"hello")
    assert events[1].payload["request_digest"] != hashlib.sha256(b"hello").hexdigest()
    assert events[2].payload["response_digest"] == _mac(key, b"HELLO")
    assert events[2].payload["usage"]["reported"] is False


def _record(tmp_path: Path, body: bytes, *, keep: bool) -> tuple[object, list]:
    from ract.trace import model_record

    run = "d" * 32
    with run_trace.run_trace(tmp_path, run, keep_prompts=keep) as writer:
        model_record.record_request(
            provider="p",
            model="m",
            adapter="A",
            body=body,
            messages=[{"role": "user", "content": "hello"}],
        )
    return writer, EventReader.read_all_events(writer.path)


def test_the_body_store_is_off_unless_the_run_asks(tmp_path: Path) -> None:
    _writer, events = _record(tmp_path, b'{"messages": []}', keep=False)
    request = events[1].payload
    assert (request["body_kept"], request["body_ref"], request["body_reason"]) == (
        False,
        None,
        None,
    )
    assert not run_trace.prompts_root().exists()


def test_a_kept_body_is_stored_and_matches_its_digest(tmp_path: Path) -> None:
    from ract.trace import model_record

    body = b'{"messages": [{"role": "user", "content": "hello"}]}'
    _writer, events = _record(tmp_path, body, keep=True)
    request = events[1].payload
    assert request["body_kept"] is True
    record = model_record.load_body("d" * 32, request["body_ref"])
    assert record["request_digest"] == request["request_digest"]
    assert model_record.body_matches(record, _project_key(_writer.path))
    # A plain check of a keyed record does not match.
    assert not model_record.body_matches(record)


def test_a_tampered_kept_body_no_longer_matches(tmp_path: Path) -> None:
    from ract.trace import model_record

    _writer, events = _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    ref = events[1].payload["body_ref"]
    path = run_trace.prompts_root() / ("d" * 32) / ref
    record = json.loads(path.read_text(encoding="utf-8"))
    record["body"] = record["body"].replace("a", "b")
    path.write_text(json.dumps(record), encoding="utf-8")
    assert not model_record.body_matches(
        model_record.load_body("d" * 32, ref), _project_key(_writer.path)
    )


def test_a_body_over_one_mib_is_not_kept(tmp_path: Path) -> None:
    from ract.trace import model_record

    body = b"x" * (model_record.MAX_KEPT_BODY_BYTES + 1)
    _writer, events = _record(tmp_path, body, keep=True)
    request = events[1].payload
    assert (request["body_kept"], request["body_reason"]) == (False, "over_cap")


def test_a_kept_body_has_no_key_in_it(tmp_path: Path) -> None:
    from ract.trace import model_record

    key = "throwaway-key-" + "q" * 28
    redaction.register_known(key)
    _writer, events = _record(tmp_path, json.dumps({"k": key}).encode(), keep=True)
    record = model_record.load_body("d" * 32, events[1].payload["body_ref"])
    assert key not in record["body"] and record["redacted"] is True
    assert not model_record.body_matches(record)
    # Redacted when kept is not tampering: ract verify does not fail on it.
    assert model_record.verify_kept_bodies(_writer.path) == []
    assert model_record.redacted_kept_bodies(_writer.path) == 1


@pytest.mark.parametrize("bad", ["../x.json", "z" * 64 + ".json", "a" * 64 + ".txt"])
def test_the_body_store_refuses_names_it_did_not_make(tmp_path: Path, bad: str) -> None:
    from ract.trace import model_record

    with pytest.raises(ValueError):
        model_record.load_body("d" * 32, bad)


def test_the_body_store_refuses_a_foreign_or_oversized_file(tmp_path: Path) -> None:
    from ract.trace import model_record

    folder = run_trace.prompts_root() / ("d" * 32)
    folder.mkdir(parents=True)
    foreign = folder / ("a" * 64 + ".json")
    foreign.write_text(json.dumps({"schema": "other", "x": 1}), encoding="utf-8")
    with pytest.raises(ValueError, match="not a"):
        model_record.load_body("d" * 32, foreign.name)
    big = folder / ("b" * 64 + ".json")
    big.write_bytes(b" " * (model_record.MAX_BODY_FILE_BYTES + 1))
    with pytest.raises(ValueError, match="size cap"):
        model_record.load_body("d" * 32, big.name)


def _kept_bodies() -> list[Path]:
    # Kept replies (``<event id>.reply.json``) sit beside the bodies.
    root = run_trace.prompts_root()
    if not root.exists():
        return []
    return [p for p in root.glob("*/*.json") if not p.name.endswith(".reply.json")]


@pytest.mark.parametrize("how", ["flag", "config", "neither"])
def test_a_run_keeps_its_bodies_only_when_asked(
    tmp_path: Path, fake_model_server, how: str
) -> None:  # noqa: ANN001
    import yaml

    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    if how == "config":
        config = yaml.safe_load((ws / "ract.yaml").read_text(encoding="utf-8"))
        config["trace"] = {"keep_prompts": True}
        (ws / "ract.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    run_ract(ws / "ract.yaml", "fix add", dry_run=True, keep_prompts=how == "flag")
    kept = _kept_bodies()
    if how == "neither":
        assert kept == []
    else:
        assert len(kept) == len(server.chat_requests) >= 1


def test_trace_keep_prompts_must_be_true_or_false() -> None:
    from ract.config_check import find_config_problems as config_problems

    problems = config_problems({"trace": {"keep_prompts": "yes"}})
    assert any("trace.keep_prompts" in p for p in problems)
    assert not any(
        "trace.keep_prompts" in p
        for p in config_problems({"trace": {"keep_prompts": True}})
    )


def test_json_passes_keep_prompts_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import cli, headless

    seen: list[list[str]] = []
    monkeypatch.setattr(headless, "run_headless", lambda argv: seen.append(argv) or 0)
    monkeypatch.chdir(tmp_path)
    for key in ("HOME", "USERPROFILE", "APPDATA", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    (tmp_path / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    cli.main(
        [
            "run",
            "fix add",
            "--json",
            "--config",
            str(tmp_path / "ract.yaml"),
            "--keep-prompts",
        ]
    )
    [argv] = seen
    assert "--keep-prompts" in argv


def test_a_trace_failure_stops_the_run_through_every_handler(
    tmp_path: Path, fake_model_server, monkeypatch: pytest.MonkeyPatch
) -> None:  # noqa: ANN001
    """the stop passes the retry policy and the adapter fallback (D6)."""
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    real_init = run_trace.RunTraceWriter.__init__

    def failing(self, path, run_id):  # noqa: ANN001, ANN202
        real_init(self, path, run_id)
        self.failure = f"the trace cannot be written to {self.path.parent}: disk full"

    monkeypatch.setattr(run_trace.RunTraceWriter, "__init__", failing)
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    result = run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert not result.is_ok()
    assert (result.error or "").startswith("Run stopped: the trace cannot be written")
    assert server.chat_requests == []
    assert not sink.has_writer()


def test_no_tool_runs_once_the_trace_has_failed(tmp_path: Path) -> None:
    from ract import tools as tool_layer
    import ract.tools.read  # noqa: F401

    (tmp_path / "a.txt").write_text("x", encoding="utf-8")
    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, "9" * 32) as writer,
    ):
        writer.failure = "trace size cap reached (64 MiB): somewhere"
        with pytest.raises(run_trace.TraceUnavailable):
            tool_layer.run_tool(tmp_path, "read_file", {"path": "a.txt"})


def test_a_transport_failure_leaves_an_error_reply(tmp_path: Path) -> None:
    from unittest.mock import patch

    import httpx

    from ract.providers.local_http_provider import LocalHttpProvider

    provider = LocalHttpProvider({"url": "http://127.0.0.1:11434/v1", "model": "m"})
    with run_trace.run_trace(tmp_path, "8" * 32) as writer:
        with patch.object(
            provider.client, "post", side_effect=httpx.ConnectError("reset")
        ):
            provider.complete([{"role": "user", "content": "hi"}])
    kinds = [e.kind for e in EventReader.read_all_events(writer.path)]
    assert kinds.count("model.request") == kinds.count("model.response") >= 1
    responses = [
        e
        for e in EventReader.read_all_events(writer.path)
        if e.kind == "model.response"
    ]
    assert all(r.payload["finish_reason"] == "error" for r in responses)


def test_editing_a_kept_body_and_its_digest_is_still_caught(tmp_path: Path) -> None:
    from ract.trace import model_record

    writer, events = _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    ref = events[1].payload["body_ref"]
    assert model_record.verify_kept_bodies(writer.path) == []
    path = run_trace.prompts_root() / ("d" * 32) / ref
    record = json.loads(path.read_text(encoding="utf-8"))
    record["body"] = '{"messages": ["b"]}'
    record["request_digest"] = hashlib.sha256(record["body"].encode()).hexdigest()
    path.write_text(json.dumps(record), encoding="utf-8")
    assert model_record.body_matches(model_record.load_body("d" * 32, ref))
    [problem] = model_record.verify_kept_bodies(writer.path)
    assert "does not match the body digest in the trace" in problem


def test_a_nested_run_asked_to_keep_turns_the_store_on(tmp_path: Path) -> None:
    from ract.trace import model_record

    with run_trace.run_trace(tmp_path, "d" * 32) as outer:
        with run_trace.run_trace(tmp_path, "e" * 32, keep_prompts=True):
            model_record.record_request(
                provider="p", model="m", adapter="A", body=b"{}", messages=[]
            )
    request = [
        e for e in EventReader.read_all_events(outer.path) if e.kind == "model.request"
    ][0]
    assert request.payload["body_kept"] is True
    assert not (run_trace.repository_folder(tmp_path) / ("e" * 32)).exists()


def test_a_store_write_error_stops_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace import model_record

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    # The failed trace also ends the run when it closes (D6).
    with (
        pytest.raises(run_trace.TraceUnavailable),
        run_trace.run_trace(tmp_path, "d" * 32, keep_prompts=True) as writer,
    ):
        monkeypatch.setattr(Path, "write_text", fail)
        with pytest.raises(
            run_trace.TraceUnavailable, match="prompt store cannot be written"
        ):
            model_record.record_request(
                provider="p", model="m", adapter="A", body=b"{}", messages=[]
            )
        assert writer.failure and "prompt store" in writer.failure


def test_the_store_does_not_write_through_a_link(tmp_path: Path) -> None:
    import os

    from ract.trace import model_record

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    run_trace.prompts_root().mkdir(parents=True)
    try:
        os.symlink(
            elsewhere, run_trace.prompts_root() / ("d" * 32), target_is_directory=True
        )
    except OSError:
        pytest.skip("links cannot be made here")
    with run_trace.run_trace(tmp_path, "d" * 32, keep_prompts=True) as writer:
        model_record.record_request(
            provider="p", model="m", adapter="A", body=b"{}", messages=[]
        )
    request = [
        e for e in EventReader.read_all_events(writer.path) if e.kind == "model.request"
    ][0]
    assert (request.payload["body_kept"], request.payload["body_reason"]) == (
        False,
        "link",
    )
    assert list(elsewhere.iterdir()) == []


def test_ract_verify_fails_on_a_tampered_kept_body(tmp_path: Path) -> None:
    from ract.verify_cli import VerifyReport, verify_run

    repo = tmp_path / "repo"
    repo.mkdir()
    from ract.trace import model_record

    run = "d" * 32
    with run_trace.run_trace(repo, run, keep_prompts=True):
        model_record.record_request(
            provider="p", model="m", adapter="A", body=b'{"x": 1}', messages=[]
        )
    good = VerifyReport()
    assert verify_run(repo, run, tmp_path / "evals" / "runs", good)
    assert not good.trace_failed
    [kept] = list((run_trace.prompts_root() / run).glob("*.json"))
    record = json.loads(kept.read_text(encoding="utf-8"))
    record["body"] = '{"x": 2}'
    record["request_digest"] = hashlib.sha256(record["body"].encode()).hexdigest()
    kept.write_text(json.dumps(record), encoding="utf-8")
    bad = VerifyReport()
    verify_run(repo, run, tmp_path / "evals" / "runs", bad)
    assert bad.trace_failed and "kept bodies" in (bad.trace_line or "")


def test_a_tampered_body_marked_redacted_is_still_caught(tmp_path: Path) -> None:
    """the stored file's redacted flag decides nothing."""
    from ract.trace import model_record

    writer, events = _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    assert events[1].payload["body_digest"]
    path = run_trace.prompts_root() / ("d" * 32) / events[1].payload["body_ref"]
    record = json.loads(path.read_text(encoding="utf-8"))
    record["body"] = "TAMPERED"
    record["redacted"] = True
    path.write_text(json.dumps(record), encoding="utf-8")
    [problem] = model_record.verify_kept_bodies(writer.path)
    assert "does not match" in problem


def test_a_non_streamed_http_error_is_recorded_as_an_error(tmp_path: Path) -> None:
    from unittest.mock import patch

    import httpx

    from ract.providers.local_http_provider import LocalHttpProvider

    provider = LocalHttpProvider({"url": "http://127.0.0.1:11434/v1", "model": "m"})
    request = httpx.Request("POST", "http://127.0.0.1:11434/v1/chat/completions")
    reply = httpx.Response(500, json={"error": {"message": "boom"}}, request=request)
    with run_trace.run_trace(tmp_path, "7" * 32) as writer:
        with patch.object(provider.client, "post", return_value=reply):
            provider.complete([{"role": "user", "content": "hi"}])
    responses = [
        e
        for e in EventReader.read_all_events(writer.path)
        if e.kind == "model.response"
    ]
    assert responses and all(r.payload["finish_reason"] == "error" for r in responses)


def test_a_junctioned_prompt_folder_keeps_no_body(tmp_path: Path) -> None:
    """the body store refuses a junction as it refuses a link."""
    from tests.test_v7_11_run_trace import _junction

    outside = tmp_path / "outside"
    _junction(run_trace.prompts_root() / ("d" * 32), outside)
    _writer, events = _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    assert events[1].payload["body_kept"] is False
    assert events[1].payload["body_reason"] == "link"
    assert not any(outside.iterdir())


def test_a_full_size_body_that_json_escaping_grows_still_reads_back(
    tmp_path: Path,
) -> None:
    """a 1 MiB body of control bytes is about 6 MiB as JSON."""
    from ract.trace import model_record

    body = b"\x01" * (model_record.MAX_KEPT_BODY_BYTES - 64)
    writer, events = _record(tmp_path, body, keep=True)
    assert events[1].payload["body_kept"] is True
    record = model_record.load_body("d" * 32, events[1].payload["body_ref"])
    assert len(record["body"]) == len(body)
    assert model_record.verify_kept_bodies(writer.path) == []


def test_each_kept_body_write_uses_its_own_temporary_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    temps: list[str] = []
    real = os.replace

    def replace(src, dst):  # noqa: ANN001, ANN202
        temps.append(Path(src).name)
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
    _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    sink.clear_writer()
    _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    tmp = [n for n in temps if n.endswith(".tmp")]
    assert len(tmp) == 2 and tmp[0] != tmp[1], tmp
    assert not list(run_trace.prompts_root().rglob("*.tmp"))


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_prompts_folder_is_private_on_posix(tmp_path: Path) -> None:
    import stat

    _writer, events = _record(tmp_path, b'{"messages": ["a"]}', keep=True)
    folder = run_trace.prompts_root() / ("d" * 32)
    for path in (run_trace.prompts_root(), folder):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700, path
