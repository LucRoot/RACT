"""V7-01: the trace and ledger gaps, each as a strict expected failure (v0.7 WP1).

The review note is docs/evidence/v07/V7-01_inventory.md. Each test here
states one gap the inventory found. A gap is an ``xfail(strict=True)``: the
gate stays green while the gap is open, and the mark must be removed when the
gap closes (strict means a test that starts to pass fails the gate).

Gap 1: a one-shot run writes no hash-chained trace (``events.jsonl``). No
production entry path registers a trace writer with ``trace.sink``.
Gap 2: a trace-writer failure does not halt a run, because a run has no
writer to fail. The test asks for the halt on an unwritable trace location.
Gap 3: a stdio MCP call leaves no record in the egress ledger or the trace.
Gap 4 (ledger records carry no run, step or role) is closed by V7-08 in 0.6.0 and is kept as a
passing regression test.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from ract import egress_ledger
from ract.mcp_adapter import StdioMcpClient
from tests.test_headless import _ract
from tests.test_session_turn import _repo


def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the home and state folders at a temporary folder; the real ones are never read or written."""
    state = tmp_path / "state"
    state.mkdir()
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(state))
    return state


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-01 gap 1: a one-shot run writes no events.jsonl; no entry path registers a writer",
)
def test_one_shot_run_writes_a_hash_chained_trace(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _isolate(tmp_path, monkeypatch)
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    result = _ract(ws, "-p", "--accept-edits", "fix add")
    assert result.returncode == 0, result.stderr
    traces = list(state.rglob("events.jsonl")) + list(ws.rglob("events.jsonl"))
    assert traces, "a successful one-shot run left no events.jsonl"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-01 gap 2: a trace location that cannot be written does not halt a run",
)
def test_a_trace_writer_failure_halts_the_one_shot_run(
    tmp_path: Path, fake_model_server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("a file where the state directory should be", encoding="utf-8")
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(blocked))
    result = _ract(ws, "-p", "--accept-edits", "fix add")
    assert result.returncode != 0
    assert re.search(r"\btrace\b", result.stderr) or "events.jsonl" in result.stderr, (
        result.stderr[-300:]
    )


def test_a_trace_writer_error_reaches_the_caller_of_emit() -> None:
    """Passes today: the sink does not swallow a writer error; the gap is above it."""
    from ract.trace import sink

    class _Broken:
        def emit(self, kind: str, payload: dict[str, Any], **_: Any) -> None:
            raise OSError("trace disk full")

    sink.set_writer(_Broken())
    try:
        with pytest.raises(OSError, match="trace disk full"):
            sink.emit("run.started", {})  # type: ignore[arg-type]
    finally:
        sink.clear_writer()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-01 gap 3: a stdio MCP call leaves no ledger record or trace event (C10, V7-19)",
)
def test_a_stdio_mcp_call_is_recorded() -> None:
    client = StdioMcpClient(command="echo")
    response = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {"content": [{"type": "text", "text": "hello"}]},
    }
    with egress_ledger.collecting() as records:
        with patch(
            "ract.mcp_adapter.subprocess.run",
            return_value=subprocess.CompletedProcess(
                args=["echo"],
                returncode=0,
                stdout=json.dumps(response) + "\n",
                stderr="",
            ),
        ):
            assert client.call_tool("read_file", {"path": "foo.txt"}).is_ok()
    assert records, "the stdio MCP call left no record"


def test_ledger_records_carry_run_step_and_role() -> None:
    # Closed by V7-08 (landed in 0.6.0): the keys are present, and a model call inside a run carries
    # its run id, step and role (docs/review/V7-01.md, the repro's ledger rows). Kept as a regression.
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    transport = egress_ledger.LedgerTransport(
        "model", inner=httpx.MockTransport(handler)
    )
    client = httpx.Client(transport=transport)
    with egress_ledger.collecting() as records:
        client.get("http://127.0.0.1:9/v1/models")
    assert records, "no record was written"
    assert {"run", "step", "role"} <= set(records[0])
