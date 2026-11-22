"""V7-X1d (stage two): the hard stop closes the model stream and stops the tool's tree.

The first Ctrl-C still lets the call or tool in hand finish and keeps its result
(stage one). The hard stop (a second Ctrl-C during the wait, or the harness
setting the cancel while a request or tool is in flight mid-step) closes the open
model stream at once, discards the partially received reply, marks the step
interrupted, and stops a running tool's whole process tree on both platforms.
"""

from __future__ import annotations

import json
import os
import sys
import textwrap
import threading
import time
from pathlib import Path

import httpx
import pytest

from ract import turn_context
from ract.rooted import Rooted

_TIMEOUT = 20.0

# The pid of the last tool process the tests spawned through the real runner
# (the runner result does not carry it; the spawn watcher records it).
_TREE_CHILD_PIDS: list[int] = []


def _sse(chunk: dict) -> bytes:
    return f"data: {json.dumps(chunk)}\n\n".encode()


def _chunk(text: str) -> dict:
    return {"choices": [{"delta": {"content": text}}]}


# --- the open model stream ----------------------------------------------------


def test_the_open_model_stream_is_closed_at_once() -> None:
    """A stop request leaves the open stream alone; the hard stop closes it at once."""
    from ract.providers.openai_provider import OpenAICompatibleProvider

    signal = turn_context.CancelSignal()
    provider = OpenAICompatibleProvider(
        {"url": "http://mock.local/v1", "model": "m", "api_key": "throwaway"}
    )

    def handler(request: httpx.Request) -> httpx.Response:
        def body():
            yield _sse(_chunk("first "))
            # The model keeps the stream open; the read ends when the client closes.
            while not (provider._client is not None and provider._client.is_closed):
                time.sleep(0.01)

        return httpx.Response(
            200, content=body(), headers={"content-type": "text/event-stream"}
        )

    provider._client = httpx.Client(transport=httpx.MockTransport(handler))
    finished = threading.Event()
    chunks: list[Rooted] = []

    def read() -> None:
        turn_context.bind(signal)
        try:
            for chunk in provider.complete_stream([{"role": "user", "content": "hi"}]):
                chunks.append(chunk)
        finally:
            turn_context.bind(None)
            finished.set()

    worker = threading.Thread(target=read, name="ract-stream", daemon=True)
    worker.start()
    deadline = time.monotonic() + _TIMEOUT
    while time.monotonic() < deadline and not any(
        chunk.is_ok() for chunk in chunks
    ):
        time.sleep(0.01)
    assert any(chunk.is_ok() for chunk in chunks), "the stream never opened"
    assert not provider._client.is_closed, "the stream was closed before any press"

    # The first press: nothing in flight is aborted, the stream stays open.
    signal.request_stop()
    time.sleep(0.2)
    assert not provider._client.is_closed, "a stop request closed the stream in flight"

    # The hard stop: a second Ctrl-C during the wait, or the flag set mid-request.
    signal.set()
    assert provider._client.is_closed, "the open stream was not closed at once"
    assert finished.wait(_TIMEOUT), "the blocked read did not end after the close"


# --- the reply in flight -------------------------------------------------------


def test_the_reply_is_discarded_and_the_step_marked_interrupted(tmp_path: Path) -> None:
    """A hard stop mid-reply: nothing is written and the step reads interrupted, never done.

    The step.finished event is suppressed once the hard stop has fired (an
    abandoned worker's late events must not appear), so the marking is read the
    way the session reads it: the executor's own error through the one reducer
    that decides a step's outcome.
    """
    from tests.test_executor import FakeAdapter, FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.executor.steps import unfinished_step_outcome
    from ract.manager import Step

    signal = turn_context.CancelSignal()

    class MidReply(FakeAdapter):
        def __init__(self) -> None:
            super().__init__("mock")
            self.opened = threading.Event()

        def capabilities(self) -> set[str]:
            return {"chat", "streaming"}

        def complete_stream(self, messages, **kwargs):  # noqa: ANN002, ANN003, ANN201
            yield Rooted(
                value={"choices": [{"delta": {"content": "partial reply text\n"}}]},
                assumption="a streaming chunk",
                confidence=1.0,
                provenance=["midreply.chunk"],
            )
            self.opened.set()
            # The reply keeps arriving until the hard stop closes the stream.
            while not signal.is_set():
                time.sleep(0.01)

    adapter = MidReply()
    step = Step(
        action="write the answer", provider_hint="mock", expected_artifact="out.txt"
    )

    def press() -> None:
        if adapter.opened.wait(_TIMEOUT):
            time.sleep(0.2)  # the reply is arriving
            signal.set()  # the hard stop while the reply is in flight

    pressing = threading.Thread(target=press, name="ract-press", daemon=True)
    pressing.start()
    turn_context.bind(signal, lambda kind, data: None)
    try:
        result = Executor(FakeRouter(adapter), project_dir=tmp_path).execute(
            intent="one step", plan=_make_plan([step]), stream=True
        )
    finally:
        turn_context.bind(None)
        pressing.join(5)

    assert adapter.opened.is_set(), "the reply never started arriving"
    assert not result.is_ok()
    assert "discarded" in (result.error or ""), result.error
    # The step's outcome, reduced the way the session reduces it: interrupted.
    assert (
        unfinished_step_outcome(
            result.error or "", cancelled=True, stop_requested=True
        )
        == "interrupted"
    )
    assert not (tmp_path / "out.txt").exists(), "the partial reply was written"


# --- a running tool's process tree ---------------------------------------------


_TREE_SCRIPT = textwrap.dedent(
    """
    import pathlib, subprocess, sys, time
    out = pathlib.Path(sys.argv[1])
    grand = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(240)"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    out.write_text(str(grand.pid), encoding="utf-8")
    time.sleep(240)
    """
)


@pytest.fixture(autouse=True)
def _watch_tree_spawns(monkeypatch):
    """Record the tool process the real runner spawns (its result carries no pid)."""
    from ract.executor import process_group

    real_spawn = process_group.spawn

    def watched(argv, *args, **kwargs):  # noqa: ANN002, ANN003, ANN201
        handle = real_spawn(argv, *args, **kwargs)
        if any(str(a).endswith("tree.py") for a in argv):
            _TREE_CHILD_PIDS.append(handle.popen.pid)
        return handle

    monkeypatch.setattr(process_group, "spawn", watched)
    yield


def _run_tree(tmp_path: Path):
    """Run a tool that spawned its own child, hard-stop it mid-run.

    Returns (result, child_pid, grand_pid, seconds it took).
    """
    from ract.tools.command import ProcessRunner

    signal = turn_context.CancelSignal()
    turn_context.bind(signal)
    script = tmp_path / "tree.py"
    script.write_text(_TREE_SCRIPT, encoding="utf-8")
    pid_file = tmp_path / "grand.pid"
    runner = ProcessRunner()

    def press() -> None:
        deadline = time.monotonic() + 60
        while not pid_file.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        time.sleep(0.5)  # the grandchild is up and the tool is mid-run
        signal.set()

    pressing = threading.Thread(target=press, name="ract-press", daemon=True)
    pressing.start()
    started = time.monotonic()
    try:
        result = runner.run(
            [sys.executable, str(script), str(pid_file)],
            cwd=tmp_path,
            env=dict(os.environ),
            timeout_s=15,
        )
    finally:
        turn_context.bind(None)
        pressing.join(5)
    took = time.monotonic() - started
    grand_pid = int(pid_file.read_text(encoding="utf-8"))
    return result, _TREE_CHILD_PIDS[-1], grand_pid, took


def _wait_gone(pid: int, alive, seconds: float = 10.0) -> bool:  # noqa: ANN001
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


def _pid_alive(pid: int) -> bool:
    """Is *pid* running, asked the way this platform answers."""
    if os.name == "nt":
        return _pid_alive_windows(pid)
    return _pid_alive_posix(pid)


def _pid_alive_windows(pid: int) -> bool:
    import ctypes

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False  # the pid is gone (or nothing answers for it)
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _pid_alive_posix(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # running, owned by someone else
    return True


def test_a_running_tool_and_its_children_are_stopped(tmp_path: Path) -> None:
    """The hard stop stops the tool and the child it spawned; the result says so."""
    result, _child, grand_pid, took = _run_tree(tmp_path)
    assert result.killed_by == "interrupted", result.killed_by
    assert took < 12, f"the runner waited out its timeout instead ({took:.1f} s)"
    assert _wait_gone(grand_pid, _pid_alive), "the spawned child survived the stop"


@pytest.mark.skipif(os.name != "nt", reason="the Windows process-tree stop")
def test_no_orphan_process_is_left_on_windows(tmp_path: Path) -> None:
    result, child_pid, grand_pid, took = _run_tree(tmp_path)
    assert result.killed_by == "interrupted", result.killed_by
    assert took < 12, f"the runner waited out its timeout instead ({took:.1f} s)"
    assert _wait_gone(child_pid, _pid_alive_windows), "the tool process survived"
    assert _wait_gone(grand_pid, _pid_alive_windows), "the grandchild survived"


@pytest.mark.skipif(os.name == "nt", reason="the POSIX process-tree stop")
def test_no_orphan_process_is_left_on_posix(tmp_path: Path) -> None:
    result, child_pid, grand_pid, took = _run_tree(tmp_path)
    assert result.killed_by == "interrupted", result.killed_by
    assert took < 12, f"the runner waited out its timeout instead ({took:.1f} s)"
    assert _wait_gone(child_pid, _pid_alive_posix), "the tool process survived"
    assert _wait_gone(grand_pid, _pid_alive_posix), "the grandchild survived"
