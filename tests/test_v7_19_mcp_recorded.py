"""MCP calls are recorded in the trace, and HTTP ones in the egress ledger.

Each request RACT sends to an MCP server leaves one ``mcp.server.call``
(a usable answer) or ``mcp.server.failed`` (none, with RACT's own reason)
in the run's trace, and each stdio server process RACT starts leaves one
``mcp.server.started``. The events carry digests and sizes, never the tool
arguments, the result or the server's own words. An HTTP request is also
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
from ract.mcp_adapter import (
    MAX_REPLY_BYTES,
    McpToolRegistry,
    SseMcpClient,
    StdioMcpClient,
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

    client = SseMcpClient("https://mcp.example.invalid/rpc")
    client._client = egress_ledger.client(
        "mcp", transport=httpx.MockTransport(handler), follow_redirects=False
    )
    return client


def _check_common(payload: dict[str, Any], transport: str) -> None:
    assert payload["transport"] == transport
    assert payload["method"] == "tools/call"
    digest = payload["request_digest"]
    assert isinstance(digest, str) and len(digest) == 64
    int(digest, 16)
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
    from ract.mcp_adapter import _ServerOverCap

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
