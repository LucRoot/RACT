"""``ract eval replay <run>``: a recorded run's model requests built again by
the current provider code and answered from the recording.

Every test points the user state folder at a temporary folder. A recorded
run is made either by a real harness run against the scripted fake model
server (tests/fixtures/fake_model_server.py) or by the provider called
directly inside a run trace; the replay itself never reaches that server, a
socket or any HTTP client the egress ledger makes.
"""

from __future__ import annotations

import io
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import egress_ledger, redaction
from ract.trace import run_trace, sink

REPO = Path(__file__).resolve().parents[1]
STATE_KEYS = (
    "LOCALAPPDATA",
    "APPDATA",
    "HOME",
    "USERPROFILE",
    "XDG_STATE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
)
_HEX64 = re.compile(r"[0-9a-f]{64}")


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    state = tmp_path / "state"
    state.mkdir()
    for key in STATE_KEYS:
        monkeypatch.setenv(key, str(state))
    monkeypatch.delenv("NO_COLOR", raising=False)
    # The replay turns the offline switch on for its process; give it back.
    monkeypatch.setattr(egress_ledger, "_no_network", False)
    sink.clear_writer()
    yield state
    sink.clear_writer()
    redaction.clear_known()


def _recorded_harness_run(
    tmp_path: Path, fake_model_server: Any, *, keep: bool = True
) -> tuple[Any, Path, Path]:
    from ract.ract_runner import run_ract
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    run_ract(ws / "ract.yaml", "fix add", dry_run=True, keep_prompts=keep)
    [trace] = list(run_trace.repository_folder(ws).glob("*/events.jsonl"))
    return server, ws, trace


def _replay(ws: Path, run: str, *, json_output: bool = True, columns: int = 80):
    from ract.trace.replay_run import run_replay

    out, err = io.StringIO(), io.StringIO()
    cwd = Path.cwd()
    os.chdir(ws)
    try:
        code = run_replay(
            run, json_output=json_output, columns=columns, out=out, err=err
        )
    finally:
        os.chdir(cwd)
    return code, out.getvalue(), err.getvalue()


def _doc(text: str) -> dict[str, Any]:
    return json.loads(text)


def _replies(trace: Path) -> list[Path]:
    folder = run_trace.prompts_root() / trace.parent.name
    return sorted(folder.glob("*.reply.json"))


# ---------------------------------------------------------------------------
# The record side: a run that keeps request bodies keeps each reply too
# ---------------------------------------------------------------------------


def test_a_run_that_keeps_bodies_keeps_one_reply_per_request(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from ract.trace.model_record import load_reply
    from ract.trace.writer import EventReader

    _server, _ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    events = EventReader.read_all_events(trace)
    requests = [e for e in events if e.kind == "model.request"]
    assert requests
    assert len(_replies(trace)) == len(requests)
    for event in requests:
        record = load_reply(event.run_id.hex(), event.id.hex())
        assert record["status"] == 200
        assert record["redacted"] is False
        assert isinstance(record["body"], str) and record["body"]


def test_a_run_that_keeps_no_bodies_keeps_no_reply(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, _ws, trace = _recorded_harness_run(tmp_path, fake_model_server, keep=False)
    assert _replies(trace) == []


# ---------------------------------------------------------------------------
# Replay
# ---------------------------------------------------------------------------


def test_a_recorded_run_replays_with_no_divergence_and_sends_nothing(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    sent_before = len(server.chat_requests)
    recorded_bytes = trace.read_bytes()
    run_id = trace.parent.name

    code, out, err = _replay(ws, run_id)

    assert code == 0, err
    doc = _doc(out)
    assert doc["schema"] == "ract.eval.replay/1"
    assert doc["divergence"] is None
    assert doc["requests_recorded"] == doc["requests_replayed"] > 0
    assert doc["exit"] == 0
    # The replay writes its own trace, never into the recorded one.
    assert trace.read_bytes() == recorded_bytes
    replayed = run_trace.trace_path(ws, doc["replay_run"])
    assert replayed.is_file() and replayed != trace
    assert doc["compare"] == f"ract eval compare {run_id} {doc['replay_run']}"
    # The fake server was never asked again.
    assert len(server.chat_requests) == sent_before


def test_the_replayed_run_records_the_same_request_digests(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from ract.trace.writer import EventReader

    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    code, out, err = _replay(ws, trace.parent.name)
    assert code == 0, err
    replayed = run_trace.trace_path(ws, _doc(out)["replay_run"])

    def digests(path: Path) -> list[str]:
        return [
            e.payload["request_digest"]
            for e in EventReader.read_all_events(path)
            if e.kind == "model.request"
        ]

    assert digests(replayed) == digests(trace)


def test_compare_reads_the_recorded_and_the_replayed_run(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from ract.trace.compare import run_compare

    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    code, out, _err = _replay(ws, trace.parent.name)
    assert code == 0
    doc = _doc(out)
    cwd = Path.cwd()
    os.chdir(ws)
    shown = io.StringIO()
    try:
        result = run_compare(
            trace.parent.name,
            doc["replay_run"],
            json_output=True,
            out=shown,
            err=io.StringIO(),
        )
    finally:
        os.chdir(cwd)
    assert result == 0
    compared = json.loads(shown.getvalue())
    recorded, replayed = compared["runs"]
    assert compared["failing"] == []
    assert replayed["requests_by_purpose"] == recorded["requests_by_purpose"]
    assert replayed["tokens_in"] == recorded["tokens_in"] > 0
    assert replayed["tokens_out"] == recorded["tokens_out"]
    # The replay's own end event gives the halt cause.
    assert replayed["halt_cause"] == "replay: no divergence"


def test_a_change_to_the_request_code_is_a_divergence(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    config = ws / "ract.yaml"
    # The current provider code now caps output: every request it builds differs.
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "    model: fake-coder\n", "    model: fake-coder\n    max_tokens: 77\n"
        ),
        encoding="utf-8",
    )
    code, out, err = _replay(ws, trace.parent.name)
    assert code == 1, err
    doc = _doc(out)
    assert doc["divergence"]["request"] == 1
    assert doc["divergence"]["kind"] == "not_in_recording"
    assert doc["requests_replayed"] == 0
    assert doc["exit"] == 1


def test_a_divergence_screen_names_the_request_and_prints_no_digest(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "    model: fake-coder\n", "    model: fake-coder\n    max_tokens: 77\n"
        ),
        encoding="utf-8",
    )
    code, out, _err = _replay(ws, trace.parent.name, json_output=False)
    assert code == 1
    assert "divergence (not_in_recording): request 1" in out
    assert "never asked of a model" in out
    assert not _HEX64.search(out)


def test_a_provider_the_config_no_longer_has_is_a_divergence(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "model: fake-coder", "model: another-model"
        ),
        encoding="utf-8",
    )
    code, out, _err = _replay(ws, trace.parent.name)
    assert code == 1
    doc = _doc(out)
    assert doc["divergence"]["kind"] == "not_asked"
    assert doc["divergence"]["request"] == 1


def test_the_replay_reaches_no_socket_and_makes_no_http_client(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    tried: list[str] = []

    def no_connect(self: Any, *args: Any, **kwargs: Any) -> None:
        tried.append("connect")
        raise OSError("the replay must not connect")

    def no_client(*args: Any, **kwargs: Any) -> Any:
        tried.append("client")
        raise AssertionError("the replay must not make an HTTP client")

    monkeypatch.setattr(socket.socket, "connect", no_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", no_connect)
    monkeypatch.setattr(egress_ledger, "client", no_client)

    code, out, err = _replay(ws, trace.parent.name)

    assert code == 0, err
    assert tried == []
    # The offline switch is on for the rest of the replay's process.
    assert egress_ledger.network_off() == "--no-network"


def test_a_run_with_no_kept_replies_cannot_be_replayed(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server, keep=False)
    code, out, err = _replay(ws, trace.parent.name)
    assert code == 2
    assert out == ""
    assert "no reply was kept" in err
    assert "Traceback" not in err


def test_a_missing_item_key_is_refused(tmp_path: Path, fake_model_server: Any) -> None:
    from ract.trace import item_key

    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    path = item_key.key_path_for_trace(trace)
    assert path is not None and path.is_file()
    path.unlink()
    code, out, err = _replay(ws, trace.parent.name)
    assert code == 2
    assert "item key" in err
    assert out == ""


def test_a_changed_kept_reply_is_refused(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    reply = _replies(trace)[0]
    record = json.loads(reply.read_text(encoding="utf-8"))
    record["body"] = record["body"] + " "
    reply.write_text(json.dumps(record), encoding="utf-8")
    code, _out, err = _replay(ws, trace.parent.name)
    assert code == 2
    assert "does not match the reply digest" in err


def test_a_hostile_reply_file_is_refused_in_words(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    reply = _replies(trace)[0]
    reply.write_text("[" * 5000, encoding="utf-8")
    code, _out, err = _replay(ws, trace.parent.name)
    assert code == 2
    assert "the kept reply is refused" in err
    assert "Traceback" not in err


def test_a_trace_with_a_refused_line_is_not_replayed(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    lines = trace.read_bytes().splitlines(keepends=True)
    lines.insert(1, b"\x00not an event\x1b[31m\n")
    trace.write_bytes(b"".join(lines))
    code, _out, err = _replay(ws, trace.parent.name)
    assert code == 2
    assert "\x1b" not in err
    assert "Traceback" not in err


def test_a_trace_whose_chain_is_broken_is_not_replayed(
    tmp_path: Path, fake_model_server: Any
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    lines = trace.read_bytes().splitlines(keepends=True)
    del lines[1]
    trace.write_bytes(b"".join(lines))
    code, _out, err = _replay(ws, trace.parent.name)
    assert code == 2
    assert "chain" in err


@pytest.mark.parametrize("form", [["not", "text"], "sha3/v9", {"a": 1}])
def test_a_written_trace_with_a_hostile_digest_form_is_refused(
    tmp_path: Path, form: Any
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    run_id = "cd" * 16
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        sink.emit(
            "model.request",
            {
                "provider": "local_http\x1b[31m",
                "model": "m",
                "adapter": {"name": "LocalHttpProvider", "version": "1"},
                "request_digest": "0" * 64,
                "request_digest_alg": form,
                "attempt": 1,
                "body_kept": False,
            },
        )
        sink.emit("model.response", {"finish_reason": "stop"})
    code, out, err = _replay(ws, run_id)
    assert code == 2
    assert out == ""
    assert "Traceback" not in err and "\x1b" not in err


def test_a_run_that_cannot_be_found_is_refused(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    code, out, err = _replay(ws, "f" * 32)
    assert code == 2
    assert "no trace found" in err
    assert out == ""


# ---------------------------------------------------------------------------
# The provider called directly: a stream, and a recorded retry
# ---------------------------------------------------------------------------


def _direct_project(tmp_path: Path, base_url: str, extra: str = "") -> Path:
    ws = tmp_path / "direct"
    ws.mkdir()
    (ws / "ract.yaml").write_text(
        "providers:\n"
        "  local:\n"
        "    adapter: local_http\n"
        f"    url: {base_url}\n"
        "    model: fake-coder\n"
        "    retry_delay: 0\n"
        "    retry_max_delay: 0\n" + extra,
        encoding="utf-8",
    )
    return ws


def _record_direct(ws: Path, base_url: str, *, stream: bool) -> str:
    from ract.providers.local_http_provider import LocalHttpProvider

    run_id = "ab" * 16
    provider = LocalHttpProvider(
        {
            "url": base_url,
            "model": "fake-coder",
            "retry_delay": 0,
            "retry_max_delay": 0,
        }
    )
    messages = [{"role": "user", "content": "say hello"}]
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        if stream:
            list(provider.complete_stream(messages, temperature=0.2))
        else:
            provider.complete(messages, temperature=0.2)
    provider.close()
    return run_id


def test_a_streamed_request_replays(tmp_path: Path, fake_model_server: Any) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=True)
    sent = len(server.chat_requests)
    code, out, err = _replay(ws, run_id)
    assert code == 0, err
    assert _doc(out)["requests_replayed"] == 1
    assert len(server.chat_requests) == sent


def test_a_recorded_retry_replays_its_error_reply_then_its_answer(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from tests.fixtures.fake_model_server import Scenario

    scenario = Scenario.from_dict(
        {
            "model": "fake-coder",
            "turns": [
                {"reply": {"kind": "fault", "fault": "http_500"}},
                {"reply": {"kind": "text", "content": "hello"}},
            ],
        }
    )
    server = fake_model_server(scenario)
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    assert len(server.chat_requests) == 2
    code, out, err = _replay(ws, run_id)
    assert code == 0, err
    doc = _doc(out)
    assert doc["requests_recorded"] == doc["requests_replayed"] == 2


def test_a_retry_the_current_code_no_longer_makes_is_a_divergence(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from tests.fixtures.fake_model_server import Scenario

    scenario = Scenario.from_dict(
        {
            "model": "fake-coder",
            "turns": [
                {"reply": {"kind": "fault", "fault": "http_500"}},
                {"reply": {"kind": "text", "content": "hello"}},
            ],
        }
    )
    server = fake_model_server(scenario)
    ws = _direct_project(tmp_path, server.base_url, extra="    max_retries: 0\n")
    run_id = _record_direct(ws, server.base_url, stream=False)
    code, out, _err = _replay(ws, run_id)
    assert code == 1
    doc = _doc(out)
    # A run with no step events is read as one step, as trace inspect reads it.
    assert doc["divergence"] == {
        "kind": "not_asked",
        "request": 2,
        "step": 1,
        "detail": doc["divergence"]["detail"],
    }
    assert doc["requests_replayed"] == 1


def test_a_reply_masked_when_kept_is_not_replayed(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from tests.fixtures.fake_model_server import Scenario
    from tests.security.test_egress_scan import SHAPES

    secret = SHAPES["AWS access key id"]
    scenario = Scenario.from_dict(
        {
            "model": "fake-coder",
            "turns": [{"reply": {"kind": "text", "content": f"the key is {secret}"}}],
        }
    )
    server = fake_model_server(scenario)
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    [reply] = sorted((run_trace.prompts_root() / run_id).glob("*.reply.json"))
    assert secret not in reply.read_text(encoding="utf-8")
    code, out, err = _replay(ws, run_id)
    assert code == 2
    assert out == ""
    assert "masked when kept" in err


def test_a_stream_that_broke_mid_reply_replays_as_it_broke(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from tests.fixtures.fake_model_server import Scenario

    scenario = Scenario.from_dict(
        {
            "model": "fake-coder",
            "turns": [
                {
                    "reply": {
                        "kind": "fault",
                        "fault": "reset_mid_stream",
                        "content": "hello there, this is a longer reply",
                    }
                },
                {"reply": {"kind": "text", "content": "hello"}, "repeat": True},
            ],
        }
    )
    server = fake_model_server(scenario)
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=True)
    # The reset lands after text reached the caller (no retry) or, on a slow
    # read, before any chunk parsed (one retry): either way one attempt broke.
    recorded = len(server.chat_requests)
    assert recorded in (1, 2)
    kept = [
        json.loads(p.read_text(encoding="utf-8"))
        for p in (run_trace.prompts_root() / run_id).glob("*.reply.json")
    ]
    assert len(kept) == recorded
    broken = [k for k in kept if k["failure"] is not None]
    # The status comes from the response headers. A reset can drop the headers
    # before the client reads them: then no status and no body reached the
    # caller, which the record must say. Otherwise the headers arrived: status 200.
    assert broken
    for k in broken:
        if k["status"] is None:
            assert k["body"] == "", "a body reached the caller but no status was kept"
        else:
            assert k["status"] == 200, k["status"]
    code, out, err = _replay(ws, run_id)
    assert code == 0, err + out
    assert _doc(out)["requests_replayed"] == recorded
    assert len(server.chat_requests) == recorded


def test_a_kept_reply_is_named_by_its_request_event_not_a_digest(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    [reply] = sorted((run_trace.prompts_root() / run_id).glob("*.reply.json"))
    assert re.fullmatch(r"[0-9a-f]{32}\.reply\.json", reply.name)


# ---------------------------------------------------------------------------
# Review round 1: the reply record, downgrades, refusals, config, reading
# ---------------------------------------------------------------------------


def _retry_scenario() -> Any:
    from tests.fixtures.fake_model_server import Scenario

    return Scenario.from_dict(
        {
            "model": "fake-coder",
            "turns": [
                {"reply": {"kind": "fault", "fault": "http_500"}},
                {"reply": {"kind": "text", "content": "hello"}},
            ],
        }
    )


def _reply_of(ws: Path, run_id: str, number: int) -> Path:
    from ract.trace.writer import EventReader

    trace = run_trace.trace_path(ws, run_id)
    requests = [
        e for e in EventReader.read_all_events(trace) if e.kind == "model.request"
    ]
    name = f"{requests[number - 1].id.hex()}.reply.json"
    return run_trace.prompts_root() / run_id / name


@pytest.mark.parametrize(
    ("number", "change"),
    [
        (1, {"status": 200}),
        (1, {"status": 503}),
        (2, {"status": 500}),
        (2, {"failure": "ReadError"}),
        (2, {"omitted": "over_cap", "body": ""}),
    ],
)
def test_a_changed_reply_status_or_failure_is_refused(
    tmp_path: Path, fake_model_server: Any, number: int, change: dict[str, Any]
) -> None:
    server = fake_model_server(_retry_scenario())
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    path = _reply_of(ws, run_id, number)
    record = json.loads(path.read_text(encoding="utf-8"))
    record.update(change)
    path.write_text(json.dumps(record), encoding="utf-8")
    code, out, err = _replay(ws, run_id)
    assert code == 2, out
    assert out == ""
    assert "under the run's item key" in err


def _forged_project(tmp_path: Path) -> Path:
    ws = tmp_path / "forged"
    ws.mkdir()
    (ws / "ract.yaml").write_text(
        "providers:\n  local:\n    adapter: local_http\n"
        "    url: http://127.0.0.1:9/v1\n    model: fake-coder\n",
        encoding="utf-8",
    )
    return ws


def test_a_status_that_disagrees_with_the_finish_reason_is_refused(
    tmp_path: Path,
) -> None:
    from ract.trace.model_record import record_request, record_response

    ws = _forged_project(tmp_path)
    run_id = "e2" * 16
    body = json.dumps(
        {
            "model": "fake-coder",
            "messages": [{"role": "user", "content": "q"}],
            "temperature": 0.2,
            "stream": False,
        }
    ).encode()
    reply = b'{"choices": [{"message": {"role": "assistant", "content": "x"}, "finish_reason": "stop"}]}'
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        record_request(
            provider="local_http",
            model="fake-coder",
            adapter="LocalHttpProvider",
            body=body,
            messages=[{"role": "user", "content": "q"}],
        )
        # A 500 recorded with a reply the trace reads as a stop.
        record_response(reply, json.loads(reply), status=500)
    code, out, err = _replay(ws, run_id)
    assert code == 2
    assert "does not agree with the finish reason" in err


def _forge_plain(ws: Path, run_id: str, *, keyed_too: bool) -> None:
    import hashlib

    from ract.trace.model_record import (
        BODY_SCHEMA,
        record_request,
        record_response,
    )

    body = json.dumps(
        {
            "model": "fake-coder",
            "messages": [{"role": "user", "content": "forged"}],
            "temperature": 0.2,
            "stream": False,
        }
    ).encode()
    answer = {"role": "assistant", "content": "F"}
    reply = json.dumps({"choices": [{"message": answer, "finish_reason": "stop"}]})

    def h(data: bytes) -> str:
        return hashlib.sha256(data).hexdigest()

    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        if keyed_too:
            record_request(
                provider="local_http",
                model="fake-coder",
                adapter="LocalHttpProvider",
                body=body,
                messages=[{"role": "user", "content": "forged"}],
            )
            record_response(reply.encode(), json.loads(reply), status=200)
        sink.emit(
            "model.request",
            {
                "provider": "local_http",
                "model": "fake-coder",
                "adapter": {"name": "LocalHttpProvider", "version": "1"},
                "request_digest": h(body),
                "request_digest_alg": None,
                "key_id": None if keyed_too else "0" * 16,
                "purpose": "completion",
                "attempt": 1,
                "body_kept": True,
                "body_ref": h(body) + ".json",
            },
        )
        sink.emit(
            "model.response",
            {
                "finish_reason": "stop",
                "response_digest": h(reply.encode()),
                "response_digest_alg": None,
            },
        )
    folder = run_trace.prompts_root() / run_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / (h(body) + ".json")).write_text(
        json.dumps(
            {
                "schema": BODY_SCHEMA,
                "request_digest": h(body),
                "redacted": False,
                "body": body.decode(),
            }
        ),
        encoding="utf-8",
    )


@pytest.mark.parametrize("keyed_too", [False, True])
def test_a_plain_digest_in_a_keyed_run_is_refused(
    tmp_path: Path, keyed_too: bool
) -> None:
    from ract.trace.replay_run import DOWNGRADE

    ws = _forged_project(tmp_path)
    run_id = "a3" * 16
    _forge_plain(ws, run_id, keyed_too=keyed_too)
    code, out, err = _replay(ws, run_id)
    assert code == 2
    assert out == ""
    assert DOWNGRADE in err


def test_a_request_refused_before_sending_is_a_divergence(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace import model_record

    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    # The current code's encoder is now stricter: it refuses before sending.
    monkeypatch.setattr(
        model_record, "hostile_value_reason", lambda value: "a new rule refuses it"
    )
    code, out, err = _replay(ws, run_id)
    assert code == 1, err
    doc = _doc(out)
    assert doc["divergence"]["kind"] == "not_asked"
    assert doc["divergence"]["request"] == 1
    assert "a new rule" not in out
    assert any("trace also failed" in note for note in doc["notes"])


@pytest.mark.parametrize(
    "config",
    [
        "providers:\n  local: 5\n",
        "providers:\n  local:\n    adapter: local_http\n    url: [1]\n"
        "    model: fake-coder\n",
        "providers: [1, 2]\n",
        "providers:\n  local:\n    adapter: local_http\n"
        "    url: http://127.0.0.1:9/v1\n    model: fake-coder\n    timeout: abc\n",
    ],
)
def test_a_malformed_config_is_refused_in_words(
    tmp_path: Path, fake_model_server: Any, config: str
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    (ws / "ract.yaml").write_text(config, encoding="utf-8")
    code, out, err = _replay(ws, run_id)
    assert code == 2
    assert out == ""
    assert "Traceback" not in err
    assert "provider" in err


def test_no_recorded_reply_text_reaches_the_output(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server(_retry_scenario())
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "    max_retries: 0\n", encoding="utf-8"
    )
    for as_json in (True, False):
        code, out, _err = _replay(ws, run_id, json_output=as_json)
        assert code == 1
        assert "fake server error" not in out
        assert "server_error" not in out
        assert "status 500" in out


def test_the_reasoning_effort_of_a_kept_body_is_replayed(tmp_path: Path) -> None:
    import httpx

    from ract.providers import reasoning
    from ract.providers.openai_provider import OpenAICompatibleProvider

    ws = tmp_path / "effort"
    ws.mkdir()
    (ws / "ract.yaml").write_text(
        "providers:\n  cloud:\n    adapter: openai\n"
        "    url: https://api.openai.com/v1\n    api_key: test-not-a-key\n"
        "    model: m1\n    reasoning_effort: high\n",
        encoding="utf-8",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    provider = OpenAICompatibleProvider(
        {
            "url": "https://api.openai.com/v1",
            "api_key": "test-not-a-key",
            "model": "m1",
            "reasoning_effort": "high",
        }
    )
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))
    run_id = "a7" * 16
    reasoning.reset_session_effort("high")
    try:
        with run_trace.run_trace(ws, run_id, keep_prompts=True):
            provider.complete([{"role": "user", "content": "hi"}])
    finally:
        reasoning.reset_session_effort("off")
    code, out, err = _replay(ws, run_id)
    assert code == 0, err + out
    # The replay sets the effort per call and gives the session's back.
    assert reasoning.session_effort() == "off"


def test_a_reply_read_differently_is_a_divergence(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.providers import openai_provider

    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    original = openai_provider.OpenAICompatibleProvider._send_recorded

    def reads_nothing(self: Any, payload: Any, headers: Any) -> Any:
        original(self, payload, headers)
        return {"no": "choices"}

    # The current code now reads every reply as having no choices.
    monkeypatch.setattr(
        openai_provider.OpenAICompatibleProvider, "_send_recorded", reads_nothing
    )
    code, out, err = _replay(ws, run_id)
    assert code == 1, err
    divergence = _doc(out)["divergence"]
    assert divergence["kind"] == "read_differently"
    assert divergence["request"] == 1


def test_a_recorded_run_and_its_replay_each_have_one_start_and_one_end(
    tmp_path: Path, fake_model_server: Any
) -> None:
    """run_ract writes the recorded run's start and end; the replay writes its
    own, and nothing writes a second of either."""
    from ract.trace.writer import EventReader

    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    code, out, err = _replay(ws, trace.parent.name)
    assert code == 0, err
    replayed = run_trace.trace_path(ws, _doc(out)["replay_run"])
    for path in (trace, replayed):
        kinds = [e.kind for e in EventReader.read_all_events(path)]
        assert kinds.count("run.started") == 1, (path, kinds)
        ends = [k for k in kinds if k in ("run.completed", "run.aborted")]
        assert ends == ["run.completed"], (path, kinds)


def test_the_replay_trace_starts_and_ends_like_a_run(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from ract.trace.writer import EventReader

    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    code, out, _err = _replay(ws, run_id)
    assert code == 0
    events = EventReader.read_all_events(
        run_trace.trace_path(ws, _doc(out)["replay_run"])
    )
    assert events[0].kind == "run.started"
    assert events[0].payload["run_id"] == run_id
    assert events[-1].kind == "run.completed"
    assert events[-1].payload["reason"] == "replay: no divergence"
    assert "keeps a copy" in _doc(out)["keeps"]


def test_an_internal_provider_run_is_refused_by_its_adapter_first(
    tmp_path: Path,
) -> None:
    ws = _forged_project(tmp_path)
    run_id = "e3" * 16
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        sink.emit(
            "model.request",
            {
                "provider": "internal",
                "model": "internal",
                "adapter": {"name": "InternalProvider", "version": "1"},
                "request_digest": "0" * 64,
                "request_digest_alg": "hmac-sha256/v1",
                "purpose": "completion",
                "attempt": 1,
                "body_kept": False,
            },
        )
        sink.emit("model.response", {"finish_reason": "stop"})
    code, _out, err = _replay(ws, run_id)
    assert code == 2
    assert "InternalProvider adapter" in err
    assert "no reply was kept" not in err


def test_a_reply_over_the_cap_has_its_own_refusal(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.trace import model_record

    server = fake_model_server("baseline_j4_today")
    ws = _direct_project(tmp_path, server.base_url)
    cap = model_record.MAX_KEPT_BODY_BYTES
    monkeypatch.setattr(model_record, "MAX_KEPT_BODY_BYTES", 8)
    run_id = _record_direct(ws, server.base_url, stream=False)
    monkeypatch.setattr(model_record, "MAX_KEPT_BODY_BYTES", cap)
    code, _out, err = _replay(ws, run_id)
    assert code == 2
    assert "over the body store's 1 MiB cap" in err
    assert "--keep-prompts" not in err


def test_recorded_retries_are_replayed_without_waiting(
    tmp_path: Path, fake_model_server: Any
) -> None:
    import time

    server = fake_model_server(_retry_scenario())
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8")
        .replace("retry_delay: 0", "retry_delay: 30")
        .replace("retry_max_delay: 0", "retry_max_delay: 30"),
        encoding="utf-8",
    )
    started = time.monotonic()
    code, _out, err = _replay(ws, run_id)
    assert code == 0, err
    assert time.monotonic() - started < 20


def test_the_compare_command_names_the_run_as_given() -> None:
    from ract.trace.replay_run import Outcome

    outcome = Outcome(
        label="run",
        recorded=1,
        replayed=1,
        replay_run="cd" * 16,
        divergence=None,
        given="my runs/events.jsonl",
    )
    assert outcome.compare == f'ract eval compare "my runs/events.jsonl" {"cd" * 16}'
    plain = Outcome(
        label="ab" * 16, recorded=1, replayed=1, replay_run="cd" * 16, divergence=None
    )
    assert plain.compare == f"ract eval compare {'ab' * 16} {'cd' * 16}"


# ---------------------------------------------------------------------------
# Review round 3: the mac's place, stopped streams, Retry-After, empty object
# ---------------------------------------------------------------------------


def _record_messages(ws: Path, base_url: str, run_id: str, calls: list[Any]) -> str:
    from ract.providers.local_http_provider import LocalHttpProvider

    provider = LocalHttpProvider(
        {"url": base_url, "model": "fake-coder", "retry_delay": 0, "retry_max_delay": 0}
    )
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        for messages in calls:
            provider.complete(messages, temperature=0.2)
    provider.close()
    return run_id


def _request_events(ws: Path, run_id: str) -> list[Any]:
    from ract.trace.writer import EventReader

    return [
        e
        for e in EventReader.read_all_events(run_trace.trace_path(ws, run_id))
        if e.kind == "model.request"
    ]


def test_a_reply_moved_to_another_request_with_the_same_text_is_refused(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server(
        _scenario([{"reply": {"kind": "text", "content": "same"}, "repeat": True}])
    )
    ws = _direct_project(tmp_path, server.base_url)
    same = [{"role": "user", "content": "same"}]
    run_id = _record_messages(ws, server.base_url, "d1" * 16, [same, same])
    first, second = _request_events(ws, run_id)
    assert first.payload["request_digest"] == second.payload["request_digest"]
    folder = run_trace.prompts_root() / run_id
    a = folder / f"{first.id.hex()}.reply.json"
    b = folder / f"{second.id.hex()}.reply.json"
    assert _replay(ws, run_id)[0] == 0
    # The same text and digest, at the other request's place.
    held = a.read_bytes()
    a.write_bytes(b.read_bytes())
    b.write_bytes(held)
    code, out, err = _replay(ws, run_id)
    assert code == 2, out
    assert "place" in err


def test_a_reply_copied_to_another_run_of_the_project_is_refused(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server(
        _scenario([{"reply": {"kind": "text", "content": "same"}, "repeat": True}])
    )
    ws = _direct_project(tmp_path, server.base_url)
    same = [{"role": "user", "content": "same"}]
    one = _record_messages(ws, server.base_url, "d2" * 16, [same])
    two = _record_messages(ws, server.base_url, "d3" * 16, [same])
    [event_one] = _request_events(ws, one)
    [event_two] = _request_events(ws, two)
    source = run_trace.prompts_root() / one / f"{event_one.id.hex()}.reply.json"
    target = run_trace.prompts_root() / two / f"{event_two.id.hex()}.reply.json"
    assert _replay(ws, two)[0] == 0
    target.write_bytes(source.read_bytes())
    code, out, err = _replay(ws, two)
    assert code == 2, out
    assert "place" in err


def _scenario(turns: list[Any]) -> Any:
    from tests.fixtures.fake_model_server import Scenario

    return Scenario.from_dict({"model": "fake-coder", "turns": turns})


@pytest.mark.parametrize("fault", ["non_json", "missing_choices"])
def test_a_stream_the_harness_stopped_at_an_error_replays(
    tmp_path: Path, fake_model_server: Any, fault: str
) -> None:
    from ract.executor.steps import Executor
    from ract.providers.local_http_provider import LocalHttpProvider

    server = fake_model_server(
        _scenario([{"reply": {"kind": "fault", "fault": fault}, "repeat": True}])
    )
    ws = _direct_project(tmp_path, server.base_url)
    provider = LocalHttpProvider(
        {"url": server.base_url, "model": "fake-coder", "retry_delay": 0}
    )
    run_id = "e4" * 16
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        # The harness's own stream reader, which stops at the first error chunk.
        result = Executor._stream_completion(
            object.__new__(Executor),
            provider,
            [{"role": "user", "content": "hi"}],
            None,
        )
    provider.close()
    assert not result.is_ok()
    code, out, err = _replay(ws, run_id)
    assert code == 0, err + out


def test_a_retry_after_over_the_cap_replays_as_recorded(
    tmp_path: Path, fake_model_server: Any
) -> None:
    import time

    server = fake_model_server(
        _scenario(
            [
                {"reply": {"kind": "fault", "fault": "http_429", "retry_after": 500}},
                {"reply": {"kind": "text", "content": "late"}, "repeat": True},
            ]
        )
    )
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    # The recording stopped retrying: the wait asked for was over the cap.
    assert len(server.chat_requests) == 1
    [reply] = sorted((run_trace.prompts_root() / run_id).glob("*.reply.json"))
    assert json.loads(reply.read_text(encoding="utf-8"))["retry_after"] == 500.0
    started = time.monotonic()
    code, out, err = _replay(ws, run_id)
    assert code == 0, err + out
    assert time.monotonic() - started < 20


def test_a_retry_after_under_the_cap_is_retried_without_waiting(
    tmp_path: Path, fake_model_server: Any
) -> None:
    import time

    server = fake_model_server(
        _scenario(
            [
                {"reply": {"kind": "fault", "fault": "http_429", "retry_after": 60}},
                {"reply": {"kind": "text", "content": "ok"}, "repeat": True},
            ]
        )
    )
    ws = _direct_project(tmp_path, server.base_url)
    from ract.providers.local_http_provider import LocalHttpProvider

    provider = LocalHttpProvider({"url": server.base_url, "model": "fake-coder"})
    # Recorded without sleeping the asked minute.
    provider._retry_policy.wait_before = lambda attempt, asked: 0.0  # type: ignore[method-assign]
    run_id = "e5" * 16
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        provider.complete([{"role": "user", "content": "say hello"}], temperature=0.2)
    provider.close()
    assert len(server.chat_requests) == 2
    started = time.monotonic()
    code, out, err = _replay(ws, run_id)
    assert code == 0, err + out
    assert _doc(out)["requests_replayed"] == 2
    assert time.monotonic() - started < 20


def test_a_changed_retry_after_is_refused(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server(
        _scenario(
            [
                {"reply": {"kind": "fault", "fault": "http_429", "retry_after": 500}},
                {"reply": {"kind": "text", "content": "late"}, "repeat": True},
            ]
        )
    )
    ws = _direct_project(tmp_path, server.base_url)
    run_id = _record_direct(ws, server.base_url, stream=False)
    [reply] = sorted((run_trace.prompts_root() / run_id).glob("*.reply.json"))
    record = json.loads(reply.read_text(encoding="utf-8"))
    record["retry_after"] = 1.0
    reply.write_text(json.dumps(record), encoding="utf-8")
    code, _out, err = _replay(ws, run_id)
    assert code == 2
    assert "under the run's item key" in err


def test_an_empty_object_reply_replays(tmp_path: Path) -> None:
    import httpx

    from ract.providers.local_http_provider import LocalHttpProvider

    ws = _forged_project(tmp_path)
    provider = LocalHttpProvider(
        {"url": "http://127.0.0.1:9/v1", "model": "fake-coder", "max_retries": 0}
    )

    def empty(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{}")

    provider._client = httpx.Client(transport=httpx.MockTransport(empty))
    run_id = "e6" * 16
    with run_trace.run_trace(ws, run_id, keep_prompts=True):
        provider.complete([{"role": "user", "content": "q"}], temperature=0.2)
    code, out, err = _replay(ws, run_id)
    assert code == 0, err + out


# ---------------------------------------------------------------------------
# The command line
# ---------------------------------------------------------------------------


def _env(width: int) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env["PYTHONPATH"] = str(REPO / "src")
    env["COLUMNS"] = str(width)
    env["NO_COLOR"] = "1"
    return env


@pytest.mark.parametrize("width", [80, 60, 40])
def test_the_screen_fits_and_is_plain(
    tmp_path: Path, fake_model_server: Any, width: int
) -> None:
    _server, ws, trace = _recorded_harness_run(tmp_path, fake_model_server)
    result = subprocess.run(
        [sys.executable, "-m", "ract.cli", "eval", "replay", trace.parent.name],
        cwd=ws,
        env=_env(width),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith("eval replay:")
    assert "\x1b" not in result.stdout
    assert all(len(line) <= width for line in lines), lines
    text = " ".join(" ".join(lines).split())
    assert "result: no divergence (exit 0)" in text
    assert "ract eval compare" in text


def test_the_verb_and_its_flag_are_registered() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "ract.cli", "eval", "replay", "--help"],
        env=_env(80),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0
    assert "--json" in result.stdout
    assert "RUN" in result.stdout
