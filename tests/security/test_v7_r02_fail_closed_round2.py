"""V7-R02 and V7-R22, second read: the gaps a fresh reader found.

Overlapping runs keep their own model-hook binding; a stdio MCP server is
bounded in time and size with its whole process tree stopped; an answer to
another JSON-RPC id is refused; observer hooks cannot stall a run; the trace
keeps no hook output; a hanging policy hook yields to the turn's cancel; and
the plain words for a flood and for a stream with no result.
"""

from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path
from typing import Any, Iterator

import httpx
import pytest

from ract import egress_ledger, hook_system, model_hooks, turn_context
from ract.executor import Executor
from ract.hook_system import HookManager
from ract.manager import Step
from ract.mcp_adapter import McpToolRegistry, SseMcpClient, StdioMcpClient
from ract.trace.model_record import RequestDenied
from tests.test_executor import FakeAdapter, FakeRouter, _make_plan


def _hook(
    hooks_dir: Path, phase: str, name: str, code: str, *, can_block: bool = True
) -> None:
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / f"{phase}_{name}.json").write_text(
        json.dumps(
            {
                "phase": phase,
                "name": name,
                "command": [sys.executable, "-c", code],
                "can_block": can_block,
                "permissions": {"env": [], "executes": True},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "ract.trace.sink.emit",
        lambda kind, payload, **kw: seen.append((kind, payload)),
    )
    return seen


def _of(seen: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for k, payload in seen if k == kind]


def _request() -> None:
    model_hooks.before_request(
        provider="local", model="m", attempt=1, request_digest="ab" * 32, body=b"{}"
    )


_DENY = 'print(\'{"decision": "deny", "reason": "guard"}\')'


# ------------------------------------------------- overlapping runs (P0)


def test_overlapping_runs_keep_their_own_binding(tmp_path: Path) -> None:
    """The first run ending does not unbind the second, and nothing is left bound."""
    _hook(tmp_path / "hooks", "before-request", "guard", _DENY)
    first_in, second_in, first_out = (threading.Event() for _ in range(3))
    outcome: dict[str, Any] = {}

    def first() -> None:
        with model_hooks.bound(HookManager(tmp_path / "hooks")):
            first_in.set()
            second_in.wait(10)
        first_out.set()

    def second() -> None:
        first_in.wait(10)
        with model_hooks.bound(HookManager(tmp_path / "hooks")):
            second_in.set()
            first_out.wait(10)
            try:
                _request()
                outcome["second"] = "sent"
            except RequestDenied:
                outcome["second"] = "denied"

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert outcome == {"second": "denied"}
    _request()  # both runs ended: nothing stays bound


def test_a_worker_thread_of_a_run_meets_its_hooks(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    """A request from a thread that did not copy a run's context is denied, never routed."""
    allow = 'print(\'{"decision": "allow"}\')'
    _hook(tmp_path / "hooks", "before-request", "guard", allow)
    outcome: list[str] = []

    def worker() -> None:
        try:
            _request()
            outcome.append("sent")
        except RequestDenied as exc:
            outcome.append(str(exc))

    with model_hooks.bound(HookManager(tmp_path / "hooks")):
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(30)
    assert len(outcome) == 1 and "outside its run's context" in outcome[0]
    [verdict] = _of(events, "model.hook")
    assert verdict["verdict"] == "deny" and "outside" in verdict["failure"]


# ------------------------------------------------------ stdio MCP (P1-a, c)


def _grandchild(pid_file: Path) -> str:
    """A server that starts a grandchild, writes its pid, and hangs."""
    return (
        "import pathlib, subprocess, sys, time; "
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"pathlib.Path({str(pid_file)!r}).write_text(str(child.pid)); "
        "time.sleep(60)"
    )


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # query limited information
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # still active
        finally:
            kernel32.CloseHandle(handle)
    import os

    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def test_a_stdio_mcp_timeout_stops_the_whole_tree(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    client = StdioMcpClient(sys.executable, ["-c", _grandchild(pid_file)])
    # The server must start two interpreters and write the pid before the
    # timeout; on a loaded machine that took over 3 s, so the margin is wide.
    # The server never answers, so the call still ends by the timeout.
    client.timeout_seconds = 15
    registry = McpToolRegistry()
    registry.register("srv", client)
    started = time.monotonic()
    result = registry.call_tool("srv/echo", {})
    assert time.monotonic() - started < 45
    assert pid_file.exists(), "the server did not start its child within the timeout"
    assert not result.is_ok() and "timed out" in (result.error or "")
    assert len(_of(events, "extension.denied")) == 1
    grandchild = int(pid_file.read_text())
    deadline = time.monotonic() + 5
    while _alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert not _alive(grandchild)


def test_a_stdio_mcp_error_flood_is_stopped_and_named(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    flood = (
        "import sys, time; "
        "sys.stderr.write('e' * (200 * 1024)); sys.stderr.flush(); time.sleep(60)"
    )
    registry = McpToolRegistry()
    registry.register("srv", StdioMcpClient(sys.executable, ["-c", flood]))
    started = time.monotonic()
    result = registry.call_tool("srv/echo", {})
    assert time.monotonic() - started < 20
    error = result.error or ""
    assert not result.is_ok()
    assert "errors" in error and "65536 bytes" in error
    assert "answer is larger" not in error


def test_a_stdio_mcp_answer_past_the_cap_stops_the_server(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    flood = (
        "import sys, time; "
        "sys.stdout.write('x' * (9 * 1024 * 1024)); sys.stdout.flush(); time.sleep(60)"
    )
    client = StdioMcpClient(sys.executable, ["-c", flood])
    registry = McpToolRegistry()
    registry.register("srv", client)
    started = time.monotonic()
    result = registry.call_tool("srv/echo", {})
    assert time.monotonic() - started < 20
    assert not result.is_ok() and "is not read" in (result.error or "")


# --------------------------------------------------------- MCP ids (P1-b)


def test_a_stdio_answer_to_another_id_is_refused(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    reply = json.dumps({"jsonrpc": "2.0", "id": 99, "result": {"content": []}})
    registry = McpToolRegistry()
    registry.register(
        "srv", StdioMcpClient(sys.executable, ["-c", f"print({reply!r})"])
    )
    result = registry.call_tool("srv/echo", {})
    assert not result.is_ok() and "another request" in (result.error or "")
    assert len(_of(events, "extension.denied")) == 1


def _sse(lines: bytes | Iterator[bytes]) -> SseMcpClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=lines
        )

    client = SseMcpClient("https://mcp.example.invalid/rpc")
    client._client = egress_ledger.client("mcp", transport=httpx.MockTransport(handler))
    return client


def test_an_sse_answer_to_another_id_is_refused(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    registry = McpToolRegistry()
    registry.register(
        "srv",
        _sse(b'data: {"jsonrpc":"2.0","id":7,"result":{"content":[]}}\n\n'),
    )
    result = registry.call_tool("srv/echo", {})
    assert not result.is_ok() and "another request" in (result.error or "")
    assert len(_of(events, "extension.denied")) == 1


def test_an_sse_answer_past_the_cap_is_not_read_on(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    chunks: list[int] = []

    def endless() -> Iterator[bytes]:
        for index in range(20):
            chunks.append(index)
            yield b"x" * (1024 * 1024)

    registry = McpToolRegistry()
    registry.register("srv", _sse(endless()))
    result = registry.call_tool("srv/echo", {})
    assert not result.is_ok() and "is not read" in (result.error or "")
    assert len(chunks) <= 10


def test_an_sse_stream_with_no_result_says_so(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    registry = McpToolRegistry()
    registry.register("srv", _sse(b": keep-alive\n\n"))
    result = registry.call_tool("srv/echo", {})
    assert not result.is_ok() and "no response to the request" in (result.error or "")


# ------------------------------------------------- observer hooks (P1-d)


def test_a_slow_observer_cannot_stall_the_run_and_its_timeout_is_recorded(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    _hook(
        tmp_path / "hooks",
        "after-request",
        "slow",
        "import time; time.sleep(25)",
        can_block=False,
    )
    with model_hooks.bound(HookManager(tmp_path / "hooks")):
        _request()
        started = time.monotonic()
        model_hooks.after_request(
            response_digest="cd" * 32, usage={"input_tokens": 1}, raw=b"{}"
        )
    assert time.monotonic() - started < 15
    [verdict] = _of(events, "model.hook")
    assert verdict["verdict"] == "observed"
    assert "timed out" in verdict["failure"]


def test_the_observer_timeout_can_only_be_lowered(tmp_path: Path) -> None:
    assert HookManager(tmp_path, observer_timeout=60).observer_timeout == (
        hook_system.OBSERVER_TIMEOUT_SECONDS
    )
    assert HookManager(tmp_path, observer_timeout=1).observer_timeout == 1


# ------------------------------------------------- no hook output (P2-a)


def test_the_trace_keeps_no_hook_output(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    said = 'print(\'{"decision": "deny", "reason": "COPIED-BODY-TEXT"}\')'
    _hook(tmp_path / "hooks", "before-request", "guard", said)
    with (
        model_hooks.bound(HookManager(tmp_path / "hooks")),
        pytest.raises(RequestDenied),
    ):
        _request()
    [verdict] = _of(events, "model.hook")
    assert verdict["verdict"] == "deny"
    assert "COPIED-BODY-TEXT" not in json.dumps(verdict)


# ------------------------------------------------- cancel a hook (P2-b)


def test_a_hanging_policy_hook_yields_to_the_turns_cancel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hook(tmp_path / "hooks", "before-request", "slow", "import time; time.sleep(60)")
    start = time.monotonic()
    monkeypatch.setattr(turn_context, "cancelled", lambda: time.monotonic() - start > 1)
    asked: list[str] = []
    with (
        model_hooks.bound(
            HookManager(tmp_path / "hooks"), lambda q: asked.append(q) or True
        ),
        pytest.raises(RequestDenied, match="interrupted"),
    ):
        _request()
    assert time.monotonic() - start < 15
    assert asked == []  # an interrupted turn is not offered an override


# --------------------------------------------- headless with a tty (P2-c)


class _Tty:
    def isatty(self) -> bool:
        return True


def test_a_reporter_at_a_tty_is_never_offered_the_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    _hook(tmp_path / "hooks", "pre", "guard", "raise SystemExit(3)")
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr(sys, "stdout", _Tty())
    monkeypatch.setattr(turn_context, "has_reporter", lambda: True)
    read: list[str] = []
    from ract import console_interrupt

    monkeypatch.setattr(
        console_interrupt, "read_answer", lambda q: read.append(q) or "y"
    )
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")),
        hook_manager=HookManager(tmp_path / "hooks"),
    )
    plan = _make_plan(
        [Step(action="one", provider_hint="mock", expected_artifact="one.txt")]
    )
    assert not executor.execute(intent="i", plan=plan).is_ok()
    assert read == []
    assert _of(events, "extension.allowed_once") == []


# ------------------------------------------------------- plain words (P3)


def test_a_flood_says_it_printed_past_the_cap(tmp_path: Path) -> None:
    _hook(
        tmp_path / "hooks",
        "pre",
        "flood",
        "import sys; sys.stdout.write('x' * 200000); sys.stdout.flush()",
    )
    [result] = HookManager(tmp_path / "hooks").run_hooks("pre", {})
    assert result["decision"] == "deny"
    assert "more than the output cap" in result["failure"]
    assert "exited" not in result["failure"]
