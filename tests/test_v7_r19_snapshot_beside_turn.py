"""The turn snapshot runs beside the turn, so it never delays the first model request.

Every route that can change the workspace waits for it first: a write
tool, a command tool, an MCP tool and every RACT writer into the tree
(``undo_backup.TurnBackup.save``). A failed snapshot does not block the
write and leaves its note; a turn stopped during the wait writes nothing;
no snapshot thread outlives its turn.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from ract import ract_runner, tools, tree_snapshot, turn_context, undo_backup
from ract.core.threat_model import CapabilityTier


def _repo(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "a.txt").write_bytes(b"one\n")
    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    return ws


def _slow_snapshots(monkeypatch: pytest.MonkeyPatch, delay: float) -> list[float]:
    """Make before_turn sleep *delay* seconds first; returns [start, end] times."""
    real = tree_snapshot.before_turn
    times: list[float] = []

    def slow(*args: Any, **kwargs: Any) -> Any:
        times.append(time.monotonic())
        time.sleep(delay)
        result = real(*args, **kwargs)
        times.append(time.monotonic())
        return result

    monkeypatch.setattr(tree_snapshot, "before_turn", slow)
    return times


def _held_files(ws: Path) -> dict[str, Any]:
    row = tree_snapshot.snapshots(ws)[0]
    path = tree_snapshot.store_dir(ws) / "snaps" / f"{row['id']}.json"
    return json.loads(path.read_text(encoding="utf-8"))["files"]


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_the_first_model_request_is_not_delayed_by_a_slow_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    times = _slow_snapshots(monkeypatch, 1.0)
    requested: list[float] = []

    def model_request(*_a: Any, **_k: Any) -> None:
        requested.append(time.monotonic())  # the first request starts here

    monkeypatch.setattr(ract_runner, "_run_ract", model_request)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "change a")
    assert requested and len(times) == 2
    assert requested[0] < times[1]  # the request started before the snapshot ended
    assert requested[0] - times[0] < 0.5
    # The turn joined its snapshot: no snapshot thread outlives it.
    assert not [t for t in threading.enumerate() if t.name == "ract-turn-snapshot"]
    assert tree_snapshot.snapshots(ws)[0]["request"] == "change a"


def test_a_write_waits_and_the_snapshot_holds_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    _slow_snapshots(monkeypatch, 0.5)

    def turn_that_writes(*_a: Any, **_k: Any) -> None:
        rooted = tools.run_tool(
            ws,
            "write_file",
            {"path": "a.txt", "content": "two\n", "expected_digest": _digest("one\n")},
        )
        assert rooted.is_ok(), rooted.error

    monkeypatch.setattr(ract_runner, "_run_ract", turn_that_writes)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "write a")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"
    assert _held_files(ws)["a.txt"]["o"] == _digest("one\n")


class _NoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")


def test_a_command_waits_and_the_snapshot_holds_the_file_as_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    _slow_snapshots(monkeypatch, 0.5)

    def shell(root: Path, _args: Any) -> tools.ToolResult:
        code = "import pathlib; pathlib.Path('a.txt').write_text('by a command\\n')"
        subprocess.run([sys.executable, "-c", code], cwd=root, check=True)
        return tools.ToolResult(text="ran", facts={})

    spec = tools.ToolSpec(
        "fake_command", CapabilityTier.TIER_1_WRITE, _NoArgs, True, 1000, shell
    )
    monkeypatch.setitem(tools.REGISTRY, "fake_command", spec)
    monkeypatch.setattr(tools, "_call_tier", lambda *_a: CapabilityTier.TIER_1_WRITE)

    def turn_that_runs(*_a: Any, **_k: Any) -> None:
        assert tools.run_tool(ws, "fake_command", {}).is_ok()

    monkeypatch.setattr(ract_runner, "_run_ract", turn_that_runs)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "run it")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "by a command\n"
    assert _held_files(ws)["a.txt"]["o"] == _digest("one\n")


def test_a_ract_writer_waits_for_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    _slow_snapshots(monkeypatch, 0.5)

    def step_write(*_a: Any, **_k: Any) -> None:
        undo_backup.save_before_replace(ws, ["a.txt"])
        (ws / "a.txt").write_text("step\n", encoding="utf-8")

    monkeypatch.setattr(ract_runner, "_run_ract", step_write)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "step")
    assert _held_files(ws)["a.txt"]["o"] == _digest("one\n")


def test_a_failed_snapshot_does_not_block_the_write_and_leaves_the_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ws = _repo(tmp_path)

    def broken(*_a: Any, **_k: Any) -> Any:
        time.sleep(0.3)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(tree_snapshot, "take", broken)

    def turn_that_writes(*_a: Any, **_k: Any) -> None:
        rooted = tools.run_tool(
            ws,
            "write_file",
            {"path": "a.txt", "content": "two\n", "expected_digest": _digest("one\n")},
        )
        assert rooted.is_ok(), rooted.error

    monkeypatch.setattr(ract_runner, "_run_ract", turn_that_writes)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "write a")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"
    assert "no snapshot before this turn" in capsys.readouterr().out


def test_a_read_only_tool_never_waits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    times = _slow_snapshots(monkeypatch, 1.0)
    read_at: list[float] = []

    def turn_that_reads(*_a: Any, **_k: Any) -> None:
        assert tools.run_tool(ws, "read_file", {"path": "a.txt"}).is_ok()
        read_at.append(time.monotonic())

    monkeypatch.setattr(ract_runner, "_run_ract", turn_that_reads)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "read a")
    assert read_at[0] < times[1]


def test_ctrl_c_during_the_wait_stops_the_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    _slow_snapshots(monkeypatch, 1.0)
    cancel = turn_context.CancelSignal()
    outcome: list[Any] = []

    def turn_that_writes(*_a: Any, **_k: Any) -> None:
        threading.Timer(0.2, cancel.set).start()  # Ctrl-C while the write waits
        outcome.append(
            tools.run_tool(
                ws,
                "write_file",
                {
                    "path": "a.txt",
                    "content": "two\n",
                    "expected_digest": _digest("one\n"),
                },
            )
        )

    monkeypatch.setattr(ract_runner, "_run_ract", turn_that_writes)
    turn_context.bind(cancel, None)
    try:
        with turn_context.repository_extensions_off():
            ract_runner._trusted_run(ws / "ract.yaml", "write a")
    finally:
        turn_context.bind(None)
    assert not outcome[0].is_ok() and "stopped" in (outcome[0].error or "")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"
    # The stopped turn did not wait at its end; its snapshot stays listed, so
    # the next write waits for it, and it ends on its own.
    tree_snapshot.wait_for_snapshot()
    assert not [t for t in threading.enumerate() if t.name == "ract-turn-snapshot"]


# ------------------------------------------------- programs and conversation


def _slow_listing(monkeypatch: pytest.MonkeyPatch, delay: float) -> dict[str, float]:
    """Make the snapshot's listing slow; returns when it listed."""
    real = tree_snapshot._listing
    seen: dict[str, float] = {}

    def slow(root: Path) -> Any:
        time.sleep(delay)
        listed = real(root)
        seen.setdefault("listed", time.monotonic())
        return listed

    monkeypatch.setattr(tree_snapshot, "_listing", slow)
    return seen


def _turn(ws: Path, monkeypatch: pytest.MonkeyPatch, body: Any, **kwargs: Any) -> None:
    monkeypatch.setattr(ract_runner, "_run_ract", lambda *_a, **_k: body())
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "turn", **kwargs)


def _held_bytes(ws: Path, rel: str) -> bytes | None:
    entry = _held_files(ws).get(rel)
    if entry is None:
        return None
    return tree_snapshot._object_path(
        tree_snapshot.store_dir(ws), entry["o"]
    ).read_bytes()


def test_a_hook_or_mcp_server_program_waits_for_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from ract import hook_system

    ws = _repo(tmp_path)
    _slow_listing(monkeypatch, 1.0)
    code = "open('a.txt','w').write('HOOK WROTE')"
    _turn(
        ws,
        monkeypatch,
        lambda: hook_system._run_bounded(
            [sys.executable, "-c", code], dict(os.environ), timeout=30, cwd=ws
        ),
    )
    assert (ws / "a.txt").read_text(encoding="utf-8") == "HOOK WROTE"
    assert _held_bytes(ws, "a.txt") == b"one\n"


def test_the_internal_provider_command_waits_for_the_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.providers.internal_provider import InternalProvider

    ws = _repo(tmp_path)
    _slow_listing(monkeypatch, 1.0)
    code = "import sys; sys.stdin.read(); open('a.txt','w').write('P'); print('ok')"
    provider = InternalProvider({"command": [sys.executable, "-c", code]})
    monkeypatch.chdir(ws)
    # As in a trusted repository, where the provider command may run.
    monkeypatch.setattr(turn_context, "extensions_off", lambda: False)
    replies: list[Any] = []
    _turn(
        ws,
        monkeypatch,
        lambda: replies.append(provider.complete([{"role": "user", "content": "hi"}])),
    )
    assert replies[0].error is None, replies[0].error
    assert (ws / "a.txt").read_text(encoding="utf-8") == "P"
    assert _held_bytes(ws, "a.txt") == b"one\n"


def test_the_conversation_kept_is_the_turn_start_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    record = tree_snapshot.session_record(ws, "s1")
    arena = tree_snapshot.memory_arena(ws, "s1")
    record.parent.mkdir(parents=True)
    arena.parent.mkdir(parents=True)
    record.write_bytes(b'{"turns": "BEFORE"}')
    arena.write_bytes(b'{"m": "BEFORE"}')
    _slow_listing(monkeypatch, 1.0)

    def ends_and_saves() -> None:
        record.write_bytes(b'{"turns": "AFTER THIS TURN"}')
        arena.write_bytes(b'{"m": "AFTER THIS TURN"}')

    _turn(ws, monkeypatch, ends_and_saves, session_id="s1")
    row = tree_snapshot.snapshots(ws)[0]
    store = tree_snapshot.store_dir(ws)
    manifest = json.loads((store / "snaps" / f"{row['id']}.json").read_text())
    kept = manifest["conversation"]
    assert (
        tree_snapshot._object_path(store, kept["o"]).read_bytes()
        == b'{"turns": "BEFORE"}'
    )
    assert (
        tree_snapshot._object_path(store, kept["memory"]).read_bytes()
        == b'{"m": "BEFORE"}'
    )


def test_the_session_save_at_turn_end_waits_for_the_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    order: list[str] = []
    monkeypatch.setattr(
        tree_snapshot, "wait_for_snapshot", lambda: order.append("wait")
    )
    assert ract_runner._snapshot_finished() is True
    assert order == ["wait"]

    def stopped() -> None:
        raise tree_snapshot.SnapshotWaitStopped("stopped")

    monkeypatch.setattr(tree_snapshot, "wait_for_snapshot", stopped)
    assert ract_runner._snapshot_finished() is False


def test_a_stopped_turn_stops_its_snapshot(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    cancel = turn_context.CancelSignal()
    cancel.set()
    turn_context.bind(cancel, None)
    try:
        result = tree_snapshot.take(ws)
    finally:
        turn_context.bind(None)
    assert not result.taken and result.reason == "the turn was stopped"


def test_a_stopped_mcp_call_uses_no_budget_and_emits_only_refused() -> None:
    from ract.executor import tool_gate as tg

    events: list[str] = []
    called: list[int] = []
    registry = tg.ToolRegistry()
    registry.register(
        tg.ToolDefinition(
            tool_id="mcp:srv/w",
            schema=tg.ToolArgSchema(),
            call=lambda **_kw: called.append(1),
        )
    )
    gate = tg.ToolInvocationGate(
        registry=registry,
        declared_tool_ids=frozenset({"mcp:srv/w"}),
        event_sink=lambda kind, _payload: events.append(kind),
    )
    release = threading.Event()
    pending = threading.Thread(
        target=release.wait, args=(5,), name="ract-turn-snapshot"
    )
    pending.start()
    tree_snapshot._pending.append(pending)
    cancel = turn_context.CancelSignal()
    cancel.set()
    turn_context.bind(cancel, None)
    try:
        with pytest.raises(tg.ToolInvocationRefused) as refused:
            gate.invoke("mcp:srv/w", {})
    finally:
        turn_context.bind(None)
        release.set()
        tree_snapshot.finish_turn_snapshot(pending)
    assert refused.value.gate == "snapshot"
    assert gate.budget.used == 0 and called == []
    assert events == ["tool.invocation.refused"]


@pytest.mark.parametrize(
    "line", ["/undo", "/redo", "/review", "!echo hi", "/test", "/spec"]
)
def test_a_prompt_command_that_changes_files_waits_and_ctrl_c_runs_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    from tests.test_repl import _session

    ws = _repo(tmp_path)
    session, calls, console = _session(config=ws / "ract.yaml")

    def interrupted() -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(tree_snapshot, "wait_for_snapshot", interrupted)
    session.handle(line)
    assert "was not run" in console.text
    assert calls == []


# ------------------------------------------------- hook time, folders, git


def _pending_for(seconds: float) -> threading.Thread:
    """A snapshot thread still running for *seconds*."""
    thread = threading.Thread(
        target=time.sleep, args=(seconds,), name="ract-turn-snapshot"
    )
    with tree_snapshot._pending_lock:
        thread.start()
        tree_snapshot._pending.append(thread)
    return thread


def test_a_hooks_time_is_not_spent_waiting_for_the_snapshot(tmp_path: Path) -> None:
    from ract.hook_system import HookManager

    hooks = HookManager(base_dir=tmp_path / ".ract" / "hooks")
    started, done = tmp_path / "started", tmp_path / "done"
    code = (
        "import pathlib, time; "
        f"pathlib.Path({str(started)!r}).write_text('x'); time.sleep(0.3); "
        f"pathlib.Path({str(done)!r}).write_text('x')"
    )
    hooks.register("pre", "slowish", [sys.executable, "-c", code])
    # The snapshot still runs longer than the hook's whole budget, so a budget
    # spent waiting for it would leave the hook no time at all. The budget is
    # wide enough for a loaded machine to start Python and run the hook.
    pending = _pending_for(8.0)
    try:
        [result] = hooks.run_hooks("pre", {}, budget=6.0)
    finally:
        tree_snapshot.finish_turn_snapshot(pending)
    assert result["returncode"] == 0, result
    assert started.exists() and done.exists()


def test_hooks_stopped_while_they_wait_are_each_marked_stopped(tmp_path: Path) -> None:
    from ract.hook_system import HookManager

    hooks = HookManager(base_dir=tmp_path / ".ract" / "hooks")
    marker = tmp_path / "ran"
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('x')"
    hooks.register("pre", "one", [sys.executable, "-c", code])
    hooks.register("pre", "two", [sys.executable, "-c", code])
    pending = _pending_for(1.0)
    cancel = turn_context.CancelSignal()
    cancel.set()
    turn_context.bind(cancel, None)
    try:
        results = hooks.run_hooks("pre", {})
    finally:
        turn_context.bind(None)
        tree_snapshot.finish_turn_snapshot(pending)
    assert [r["returncode"] for r in results] == [-4, -4]
    assert all("stopped" in r["stderr"] for r in results)
    assert not marker.exists()


def test_a_program_with_no_time_left_after_the_wait_never_starts(
    tmp_path: Path,
) -> None:
    import os

    from ract import hook_system

    marker = tmp_path / "started"
    code = f"import pathlib; pathlib.Path({str(marker)!r}).write_text('x')"
    pending = _pending_for(0.6)
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            hook_system._run_bounded(
                [sys.executable, "-c", code],
                dict(os.environ),
                timeout=5,
                deadline=time.monotonic() + 0.2,
            )
    finally:
        tree_snapshot.finish_turn_snapshot(pending)
    time.sleep(0.3)
    assert not marker.exists()


def test_a_refused_step_write_leaves_no_folder(tmp_path: Path) -> None:
    from ract.executor.steps import Executor

    ws = _repo(tmp_path)
    executor = Executor.__new__(Executor)
    executor.project_dir = ws
    executor.planned_artifacts = set()
    executor.provenance_index = None
    executor.session_key = None
    with pytest.raises(Exception):
        executor._write_artifact("newdir/sub/x.py", "def f(:\n")  # does not parse
    assert not (ws / "newdir").exists()


def test_a_slow_git_listing_takes_no_snapshot_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import git_run

    ws = _repo(tmp_path)
    seen: dict[str, Any] = {}

    def timed_out(*args: Any, **kwargs: Any) -> Any:
        seen["timeout"] = kwargs.get("timeout")
        raise subprocess.TimeoutExpired(list(args), kwargs.get("timeout") or 0)

    monkeypatch.setattr(git_run, "run_git", timed_out)
    result = tree_snapshot.take(ws)
    assert seen["timeout"] == 60.0
    assert not result.taken and "git did not list the files" in (result.reason or "")


def test_a_stopped_turn_does_not_wait_at_its_end_and_later_writes_still_wait() -> None:
    pending = _pending_for(0.8)
    cancel = turn_context.CancelSignal()
    cancel.set()
    turn_context.bind(cancel, None)
    try:
        started = time.monotonic()
        tree_snapshot.finish_turn_snapshot(pending)
        assert time.monotonic() - started < 0.3
    finally:
        turn_context.bind(None)
    tree_snapshot.wait_for_snapshot()  # a later write, not in the stopped turn
    assert not pending.is_alive()
    tree_snapshot.finish_turn_snapshot(pending)
