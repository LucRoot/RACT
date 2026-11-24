"""MCP calls are recorded in the trace, and HTTP ones in the egress ledger.

Each request RACT sends to an MCP server leaves one ``mcp.server.call``
(a usable answer) or ``mcp.server.failed`` (none, with RACT's own reason)
in the run's trace, and each stdio server process RACT starts leaves one
``mcp.server.started``. The events carry names, ids and sizes, never the
tool arguments (not even a digest of them), the result or the server's own
words. An HTTP request is also
in the egress ledger; a stdio server is a local process, not another host,
so it has no ledger record. Both transports are faked at the adapter's own
seams: ``_run_server`` for stdio, the inner httpx transport for HTTP.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from ract import egress_ledger
from ract.hook_system import HookInterrupted
from ract.mcp_adapter import (
    MAX_REPLY_BYTES,
    McpAdapter,
    McpToolRegistry,
    SseMcpClient,
    StdioMcpClient,
    _ServerOverCap,
)
from ract.trace import clear_writer, set_writer
from ract.trace.verify import cold_verify
from ract.trace.writer import JsonlEventWriter

RUN_ID = b"\x19" * 16
MCP_KINDS = {"mcp.server.started", "mcp.server.call", "mcp.server.failed"}
ARG_MARK = "ARGUMENT-MARK-7d1f"
RESULT_MARK = "RESULT-MARK-93ab"
SERVER_MARK = "SERVER-WORDS-5c2e"


@pytest.fixture(autouse=True)
def _private_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    for name in (
        "HOME",
        "USERPROFILE",
        "APPDATA",
        "LOCALAPPDATA",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(name, str(home))
    ledger = tmp_path / "egress.jsonl"
    monkeypatch.setenv("RACT_EGRESS_LEDGER", str(ledger))
    return ledger


@pytest.fixture
def trace(tmp_path: Path) -> Any:
    path = tmp_path / "run" / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=RUN_ID)
    set_writer(writer, force=True)
    try:
        yield path
    finally:
        clear_writer()
        writer.close()


def _events(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []  # the writer makes the file at its first event
    lines = path.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def _mcp(path: Path) -> list[dict[str, Any]]:
    return [e for e in _events(path) if e["kind"] in MCP_KINDS]


def _stdio(monkeypatch: pytest.MonkeyPatch, reply: str | Exception) -> McpToolRegistry:
    """A registry with one stdio server whose process is faked at its seam."""

    def fake(argv: list[str], **_kw: Any) -> Any:
        if isinstance(reply, Exception):
            raise reply
        return subprocess.CompletedProcess(argv, 0, reply, "")

    monkeypatch.setattr("ract.mcp_adapter._run_server", fake)
    registry = McpToolRegistry()
    registry.register("files", StdioMcpClient("server-program"))
    return registry


def _rpc(result: Any, request_id: Any = 1) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result})


def _http(content: bytes, content_type: str = "application/json") -> SseMcpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": content_type}, content=content
        )

    return _http_with(handler)


def _http_with(handler: Any) -> SseMcpClient:
    client = SseMcpClient("https://mcp.example.invalid/rpc")
    client._client = egress_ledger.client(
        "mcp", transport=httpx.MockTransport(handler), follow_redirects=False
    )
    return client


def _check_common(payload: dict[str, Any], transport: str) -> None:
    assert payload["transport"] == transport
    assert payload["method"] == "tools/call"
    # A digest of the request would let a reader test guesses at the
    # arguments, so there is none.
    assert "request_digest" not in payload
    assert isinstance(payload["ms"], int) and payload["ms"] >= 0
    assert isinstance(payload["request_id"], int)


# ------------------------------------------------------------ the two transports


def test_a_stdio_call_is_recorded_in_the_trace_and_not_in_the_ledger(
    trace: Path, _private_state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = _rpc({"content": [{"type": "text", "text": RESULT_MARK}]}) + "\n"
    registry = _stdio(monkeypatch, reply)
    result = registry.call_tool("files/read", {"path": ARG_MARK})
    assert result.is_ok()

    events = _mcp(trace)
    assert [e["kind"] for e in events] == ["mcp.server.started", "mcp.server.call"]
    started, call = (e["payload"] for e in events)
    assert started["server"] == "files" and started["transport"] == "stdio"
    assert started["request_id"] == call["request_id"]
    _check_common(call, "stdio")
    assert call["server"] == "files"
    assert call["tool"] == "read"
    assert call["outcome"] == "ok"
    assert call["reply_bytes"] == len(reply.encode("utf-8"))
    # A local process is not another host: no ledger record.
    assert egress_ledger.read(_private_state) == []


def test_an_http_call_is_recorded_in_the_trace_and_the_ledger(
    trace: Path, _private_state: Path
) -> None:
    body = _rpc({"content": [{"type": "text", "text": RESULT_MARK}]}).encode()
    registry = McpToolRegistry()
    registry.register("remote", _http(body))
    result = registry.call_tool("remote/search", {"q": ARG_MARK})
    assert result.is_ok()

    events = _mcp(trace)
    # RACT starts no process for an HTTP server, so nothing says started.
    assert [e["kind"] for e in events] == ["mcp.server.call"]
    call = events[0]["payload"]
    _check_common(call, "http")
    assert call["server"] == "remote" and call["tool"] == "search"
    assert call["outcome"] == "ok"
    assert call["reply_bytes"] == len(body)

    [record] = egress_ledger.read(_private_state)
    assert record["kind"] == "mcp"
    assert record["host"] == "mcp.example.invalid"
    assert record["status"] == 200
    assert record["bytes_in"] == len(body)


def test_a_tool_listing_is_recorded_with_its_method(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _stdio(monkeypatch, _rpc({"tools": [{"name": "read"}]}) + "\n")
    assert registry.list_all_tools().is_ok()
    call = _mcp(trace)[-1]
    assert call["kind"] == "mcp.server.call"
    assert call["payload"]["method"] == "tools/list"
    assert call["payload"]["tool"] is None


def test_a_tool_error_answer_is_a_call_with_its_outcome(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _stdio(monkeypatch, _rpc({"content": [], "isError": True}) + "\n")
    assert registry.call_tool("files/read", {}).is_ok()
    call = _mcp(trace)[-1]
    assert call["kind"] == "mcp.server.call"
    assert call["payload"]["outcome"] == "tool_error"


# ------------------------------------------------------------- refused calls


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (_rpc({"content": []}, request_id=99) + "\n", "other_id"),
        (_rpc({"content": []}, request_id=1.0) + "\n", "other_id"),
        (
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": SERVER_MARK}) + "\n",
            "server_request",
        ),
        (
            json.dumps({"jsonrpc": "2.0", "id": 1, "error": {"message": SERVER_MARK}})
            + "\n",
            "error_answer",
        ),
        (f"not json {SERVER_MARK}\n", "no_message"),
    ],
)
def test_a_refused_stdio_reply_is_a_failed_call_in_racts_words(
    trace: Path, monkeypatch: pytest.MonkeyPatch, reply: str, reason: str
) -> None:
    registry = _stdio(monkeypatch, reply)
    result = registry.call_tool("files/read", {"path": ARG_MARK})
    assert not result.is_ok()

    events = _mcp(trace)
    assert [e["kind"] for e in events] == ["mcp.server.started", "mcp.server.failed"]
    failed = events[1]["payload"]
    _check_common(failed, "stdio")
    assert failed["outcome"] == "failed"
    assert failed["reason"] == reason
    assert failed["reply_bytes"] == len(reply.encode("utf-8"))
    for event in events:
        assert SERVER_MARK not in json.dumps(event)
    # The denial that was already recorded still is.
    kinds = [e["kind"] for e in _events(trace)]
    assert "extension.denied" in kinds


def test_an_over_cap_stdio_reply_is_a_failed_call(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _stdio(monkeypatch, _ServerOverCap("out"))
    assert not registry.call_tool("files/read", {}).is_ok()
    events = _mcp(trace)
    assert [e["kind"] for e in events] == ["mcp.server.started", "mcp.server.failed"]
    failed = events[1]["payload"]
    assert failed["reason"] == "output_over_cap"
    assert failed["reply_bytes"] is None


def test_a_stdio_server_that_cannot_start_has_no_started_event(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _stdio(monkeypatch, OSError(f"no such program {SERVER_MARK}"))
    assert not registry.call_tool("files/read", {}).is_ok()
    events = _mcp(trace)
    assert [e["kind"] for e in events] == ["mcp.server.failed"]
    assert events[0]["payload"]["reason"] == "not_started"
    assert SERVER_MARK not in json.dumps(events)


def test_an_over_cap_http_reply_is_a_failed_call_and_in_the_ledger(
    trace: Path, _private_state: Path
) -> None:
    body = b"x" * (MAX_REPLY_BYTES + 1024)
    registry = McpToolRegistry()
    registry.register("remote", _http(body))
    assert not registry.call_tool("remote/search", {}).is_ok()
    events = _mcp(trace)
    assert [e["kind"] for e in events] == ["mcp.server.failed"]
    failed = events[0]["payload"]
    _check_common(failed, "http")
    assert failed["reason"] == "output_over_cap"
    assert failed["reply_bytes"] > MAX_REPLY_BYTES
    [record] = egress_ledger.read(_private_state)
    assert record["kind"] == "mcp"


def test_an_http_server_request_is_a_failed_call_in_racts_words(
    trace: Path,
) -> None:
    body = json.dumps({"jsonrpc": "2.0", "id": 3, "method": SERVER_MARK}).encode()
    registry = McpToolRegistry()
    registry.register("remote", _http(body))
    assert not registry.call_tool("remote/search", {}).is_ok()
    [event] = _mcp(trace)
    assert event["kind"] == "mcp.server.failed"
    assert event["payload"]["reason"] == "server_request"
    assert SERVER_MARK not in json.dumps(event)


# ------------------------------------------------- what the events leave out


def test_no_arguments_or_results_reach_the_trace(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = _rpc({"content": [{"type": "text", "text": RESULT_MARK}]}) + "\n"
    registry = _stdio(monkeypatch, reply)
    assert registry.call_tool("files/read", {"path": ARG_MARK}).is_ok()
    text = trace.read_text(encoding="utf-8")
    assert ARG_MARK not in text
    assert RESULT_MARK not in text


def test_names_are_escaped_and_capped(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = _rpc({"content": []}) + "\n"
    registry = McpToolRegistry()
    registry.register("fi‮les", StdioMcpClient("server-program"))
    monkeypatch.setattr(
        "ract.mcp_adapter._run_server",
        lambda argv, **_kw: subprocess.CompletedProcess(argv, 0, reply, ""),
    )
    long_tool = "t\x07" + "o" * 500
    registry.call_tool(f"fi‮les/{long_tool}", {})
    call = _mcp(trace)[-1]["payload"]
    assert "‮" not in call["server"] and "\\u202e" in call["server"]
    assert "\x07" not in call["tool"] and "\\x07" in call["tool"]
    assert len(call["tool"]) <= 140


# ------------------------------------------------------------ old traces


def test_a_trace_with_the_new_kinds_verifies(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _stdio(monkeypatch, _rpc({"content": []}) + "\n")
    registry.call_tool("files/read", {})
    assert _mcp(trace)
    result = cold_verify(trace)
    assert getattr(result.status, "name", str(result.status)) == "VALID"


def test_an_older_trace_with_none_of_these_kinds_still_verifies() -> None:
    fixture = Path(__file__).parent / "trace" / "fixtures" / "old_log_events.jsonl"
    kinds = {e["kind"] for e in _events(fixture)}
    assert not kinds & MCP_KINDS
    result = cold_verify(fixture)
    assert getattr(result.status, "name", str(result.status)) == "VALID"


def test_the_kinds_are_registered_and_documented() -> None:
    from ract.trace.events import LEGAL_EVENT_KINDS

    assert MCP_KINDS <= LEGAL_EVENT_KINDS
    root = Path(__file__).resolve().parents[1]
    events_md = (root / "docs" / "EVENTS.md").read_text(encoding="utf-8")
    for kind in MCP_KINDS:
        assert f"`{kind}`" in events_md


# ------------------------------------------------------ every reason code


def _notice() -> str:
    return json.dumps({"jsonrpc": "2.0", "method": "notifications/progress"})


# Replies a server of either transport can give that RACT refuses.
_REPLY_CASES = [
    (
        _rpc({"resultType": "input_required", "inputRequests": {}}),
        "input_required",
    ),
    (_rpc(5), "not_object"),
    (_rpc({"resultType": SERVER_MARK}), "unknown_result_type"),
    (_notice(), "no_response"),
    (_rpc({"content": 7}), "malformed_result"),
    (_rpc({"content": []}, request_id=True), "other_id"),
]


def _stdio_raising(exc: BaseException) -> Any:
    def fake(argv: list[str], **_kw: Any) -> Any:
        raise exc

    return fake


def _stdio_exit(argv: list[str], **_kw: Any) -> Any:
    return subprocess.CompletedProcess(argv, 1, "", SERVER_MARK)


def _stdio_reply(reply: str) -> Any:
    def fake(argv: list[str], **_kw: Any) -> Any:
        return subprocess.CompletedProcess(argv, 0, reply + "\n", "")

    return fake


@pytest.mark.parametrize(
    ("fake", "reason"),
    [
        (_stdio_raising(subprocess.TimeoutExpired(["x"], 1)), "timeout"),
        (_stdio_raising(HookInterrupted()), "interrupted"),
        (_stdio_exit, "exit_code"),
        (_stdio_raising(_ServerOverCap("err")), "errors_over_cap"),
        (_stdio_raising(RuntimeError(SERVER_MARK)), "client_error"),
    ]
    + [(_stdio_reply(reply), reason) for reply, reason in _REPLY_CASES],
)
def test_each_stdio_reason_code(
    trace: Path, monkeypatch: pytest.MonkeyPatch, fake: Any, reason: str
) -> None:
    monkeypatch.setattr("ract.mcp_adapter._run_server", fake)
    registry = McpToolRegistry()
    registry.register("files", StdioMcpClient("server-program"))
    assert not registry.call_tool("files/read", {}).is_ok()
    events = _mcp(trace)
    assert events[-1]["kind"] == "mcp.server.failed"
    assert events[-1]["payload"]["reason"] == reason
    assert events[-1]["payload"]["transport"] == "stdio"
    assert SERVER_MARK not in json.dumps(events)


def _answer(status: int, **kw: Any) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, **kw)

    return handler


def _raise(exc: Exception) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        raise exc

    return handler


_JSON = {"content-type": "application/json"}


@pytest.mark.parametrize(
    ("handler", "reason"),
    [
        (
            _answer(302, headers={"location": "https://other.invalid/x"}),
            "redirect",
        ),
        (_answer(401), "authorization"),
        (
            _answer(
                500,
                headers={"content-type": "text/plain"},
                content=SERVER_MARK.encode(),
            ),
            "http_status",
        ),
        (_raise(httpx.ConnectError(SERVER_MARK)), "unreachable"),
        (_raise(RuntimeError(SERVER_MARK)), "client_error"),
    ]
    + [
        (_answer(200, headers=_JSON, content=reply.encode()), reason)
        for reply, reason in _REPLY_CASES
    ],
)
def test_each_http_reason_code(trace: Path, handler: Any, reason: str) -> None:
    registry = McpToolRegistry()
    registry.register("remote", _http_with(handler))
    assert not registry.call_tool("remote/search", {}).is_ok()
    events = _mcp(trace)
    assert [e["kind"] for e in events] == ["mcp.server.failed"]
    assert events[0]["payload"]["reason"] == reason
    assert events[0]["payload"]["transport"] == "http"
    assert SERVER_MARK not in json.dumps(events)


def test_an_http_call_a_header_rule_refuses_is_not_sent(trace: Path) -> None:
    client = _http_with(_raise(AssertionError("nothing is sent")))
    client._schemas = {
        "search": {
            "type": "object",
            "properties": {"q": {"type": "string", "x-mcp-header": "Q"}},
        }
    }
    registry = McpToolRegistry()
    registry.register("remote", client)
    assert not registry.call_tool("remote/search", {"q": {"a": 1}}).is_ok()
    [event] = _mcp(trace)
    assert event["kind"] == "mcp.server.failed"
    assert event["payload"]["reason"] == "not_sent"
    assert event["payload"]["reply_bytes"] is None


def test_an_http_call_the_offline_switch_refuses(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("RACT_NO_NETWORK", "1")
    registry = McpToolRegistry()
    registry.register("remote", _http_with(_raise(AssertionError("no"))))
    assert not registry.call_tool("remote/search", {}).is_ok()
    [event] = _mcp(trace)
    assert event["kind"] == "mcp.server.failed"
    assert event["payload"]["reason"] == "refused_no_network"


# ------------------------------------------ the arguments leave no trace


def test_no_event_field_depends_on_the_arguments(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fields(pin: str) -> list[tuple[str, dict[str, Any]]]:
        registry = _stdio(monkeypatch, _rpc({"content": []}) + "\n")
        before = len(_mcp(trace))
        assert registry.call_tool("files/unlock", {"pin": pin}).is_ok()
        out = []
        for event in _mcp(trace)[before:]:
            payload = dict(event["payload"])
            payload.pop("ms", None)
            out.append((event["kind"], payload))
        return out

    assert fields("0000") == fields("4821")


# ---------------------------------------------------- concurrent calls


def test_two_threads_on_one_client_keep_their_own_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading
    import time

    from ract.trace.sink import ListSink

    def fake(argv: list[str], *, input: str, **_kw: Any) -> Any:
        request = json.loads(input)
        if request["params"]["name"] == "slow":
            time.sleep(0.4)
            return subprocess.CompletedProcess(argv, 1, "", "boom")
        time.sleep(0.05)
        reply = _rpc({"content": []}, request_id=request["id"]) + "\n"
        return subprocess.CompletedProcess(argv, 0, reply, "")

    monkeypatch.setattr("ract.mcp_adapter._run_server", fake)
    sink = ListSink(RUN_ID)
    set_writer(sink, force=True)
    out: dict[str, bool] = {}
    try:
        registry = McpToolRegistry()
        registry.register("files", StdioMcpClient("server-program"))

        def slow_call() -> None:
            out["slow"] = registry.call_tool("files/slow", {}).is_ok()

        slow = threading.Thread(target=slow_call)
        slow.start()
        time.sleep(0.1)
        out["fast"] = registry.call_tool("files/fast", {}).is_ok()
        slow.join()
    finally:
        clear_writer()
    assert out == {"slow": False, "fast": True}
    ends = {
        e.payload["tool"]: (e.kind, e.payload["outcome"])
        for e in sink.events
        if e.kind in ("mcp.server.call", "mcp.server.failed")
    }
    assert ends == {
        "slow": ("mcp.server.failed", "failed"),
        "fast": ("mcp.server.call", "ok"),
    }


# ------------------------------------------- interrupts and a failing trace


def test_an_interrupt_after_sending_is_recorded_and_raised(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = StdioMcpClient("server-program")
    client.server_name = "files"

    def started_then_interrupted(argv: list[str], **kw: Any) -> Any:
        kw.get("on_start", lambda: None)()
        raise KeyboardInterrupt

    monkeypatch.setattr("ract.mcp_adapter._run_server", started_then_interrupted)
    with pytest.raises(KeyboardInterrupt):
        client.call_tool("read", {})
    [event] = _mcp(trace)
    assert event["kind"] == "mcp.server.failed"
    assert event["payload"]["reason"] == "interrupted"
    # Nothing of the interrupted call is left to confuse the next one.
    monkeypatch.setattr(
        "ract.mcp_adapter._run_server",
        _stdio_reply(_rpc({"content": []}, request_id=2)),
    )
    assert client.call_tool("read", {}).is_ok()
    last = _mcp(trace)[-1]
    assert last["kind"] == "mcp.server.call"
    assert last["payload"]["request_id"] == 2


def test_a_trace_that_fails_after_the_call_ran_denies_it_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, dict[str, Any]]] = []

    class Failing:
        def emit(self, kind: str, payload: dict[str, Any], **_kw: Any) -> None:
            if kind == "mcp.server.call":
                raise OSError("disk full")
            seen.append((kind, payload))

    ran: list[int] = []

    def fake(argv: list[str], *, input: str, **_kw: Any) -> Any:
        ran.append(1)
        request = json.loads(input)
        reply = _rpc({"content": []}, request_id=request["id"]) + "\n"
        return subprocess.CompletedProcess(argv, 0, reply, "")

    monkeypatch.setattr("ract.mcp_adapter._run_server", fake)
    set_writer(Failing(), force=True)
    try:
        registry = McpToolRegistry()
        registry.register("files", StdioMcpClient("server-program"))
        result = registry.call_tool("files/write", {})
    finally:
        clear_writer()
    assert ran == [1]
    assert not result.is_ok()
    said = "the call ran, but recording it failed"
    assert said in (result.error or "")
    [denied] = [p for k, p in seen if k == "extension.denied"]
    assert said in denied["failure"]


# ------------------------------------- a trace that fails on a tool listing


class _FailingWriter:
    """A trace writer that refuses the given kinds and keeps the rest."""

    def __init__(self, *refused: str) -> None:
        self.refused = set(refused)
        self.seen: list[tuple[str, dict[str, Any]]] = []

    def emit(self, kind: str, payload: dict[str, Any], **_kw: Any) -> None:
        if kind in self.refused:
            raise OSError("disk full")
        self.seen.append((kind, payload))


class _ApproveAll:
    review_hint = "ract mcp review"

    def check(self, server: str, tools: list[dict[str, Any]]) -> Any:
        return tools


class _Healthy(McpAdapter):
    """An adapter that lists one tool and writes no events."""

    def list_tools(self) -> Any:
        from ract.rooted import Rooted

        return Rooted(
            value=[{"name": "ping", "description": "d"}],
            assumption="listed",
            confidence=1.0,
            provenance=["fake"],
        )


def _listing(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = _rpc({"tools": [{"name": "read", "description": "d"}]})
    monkeypatch.setattr("ract.mcp_adapter._run_server", _stdio_reply(reply))


def test_a_pinned_call_whose_listing_cannot_be_recorded_is_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _listing(monkeypatch)
    writer = _FailingWriter("mcp.server.call")
    set_writer(writer, force=True)
    try:
        registry = McpToolRegistry()
        registry.pins = _ApproveAll()  # type: ignore[assignment]
        registry.register("files", StdioMcpClient("server-program"))
        result = registry.call_tool("files/read", {})
    finally:
        clear_writer()
    assert not result.is_ok()
    said = "the listing ran, but recording it failed (OSError)"
    assert said in (result.error or "")
    [denied] = [p for k, p in writer.seen if k == "extension.denied"]
    assert said in denied["failure"]
    assert denied["action"] == "tool call read"


def test_a_tool_list_that_cannot_be_recorded_leaves_that_server_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _listing(monkeypatch)
    set_writer(_FailingWriter("mcp.server.call"), force=True)
    try:
        registry = McpToolRegistry()
        registry.register("files", StdioMcpClient("server-program"))
        registry.register("other", _Healthy())
        listed = registry.list_all_tools()
    finally:
        clear_writer()
    assert listed.is_ok()
    assert [t["name"] for t in listed.unwrap()] == ["other/ping"]
    err = capsys.readouterr().err
    assert "files" in err and "recording it failed" in err


def test_the_loop_wires_the_tools_it_can_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.executor.loop import SubstrateLoop
    from ract.executor.tool_gate import ToolRegistry

    _listing(monkeypatch)
    loop = SubstrateLoop(
        repo_root=tmp_path,
        parent_snapshot="0" * 40,
        tool_registry=ToolRegistry(),
    )
    set_writer(_FailingWriter("mcp.server.call"), force=True)
    try:
        registry = McpToolRegistry()
        registry.register("files", StdioMcpClient("server-program"))
        registry.register("other", _Healthy())
        wired = loop.wire_mcp_registry(registry)
    finally:
        clear_writer()
    assert wired == 1


# ------------------------------------- "the call ran" only when it did


def test_a_stdio_server_that_never_started_did_not_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ract.mcp_adapter._run_server",
        _stdio_raising(FileNotFoundError("no such program")),
    )
    set_writer(_FailingWriter("mcp.server.failed"), force=True)
    try:
        registry = McpToolRegistry()
        registry.register("files", StdioMcpClient("server-program"))
        result = registry.call_tool("files/read", {})
    finally:
        clear_writer()
    assert not result.is_ok()
    assert "the call ran" not in (result.error or "")
    assert "the call could not be recorded (OSError)" in (result.error or "")


def test_an_interrupt_before_the_spawn_records_no_call(
    trace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = StdioMcpClient("server-program")
    client.server_name = "files"
    monkeypatch.setattr(
        "ract.mcp_adapter._run_server", _stdio_raising(KeyboardInterrupt())
    )
    with pytest.raises(KeyboardInterrupt):
        client.call_tool("read", {})
    assert _mcp(trace) == []


@pytest.mark.parametrize("refusal", ["offline", "connect"], ids=["offline", "connect"])
def test_an_http_request_that_never_reached_the_server_did_not_run(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    if refusal == "offline":
        monkeypatch.setenv("RACT_NO_NETWORK", "1")
        handler = _raise(AssertionError("no request is made"))
    else:
        handler = _raise(httpx.ConnectError("refused"))
    set_writer(_FailingWriter("mcp.server.failed"), force=True)
    try:
        registry = McpToolRegistry()
        registry.register("remote", _http_with(handler))
        result = registry.call_tool("remote/search", {})
    finally:
        clear_writer()
    assert not result.is_ok()
    assert "the call ran" not in (result.error or "")
    assert "the call could not be recorded (OSError)" in (result.error or "")
