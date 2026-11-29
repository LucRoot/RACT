"""A single ``ract run`` (no --loop) ends its trace with one end event.

The end event is the registered ``run.completed`` (the run finished) or
``run.aborted`` (it did not), with the outcome word a session turn uses as its
cause. ``ract trace inspect`` and ``ract eval compare`` then show the halt
cause, and a trace written before this, with no end event, still verifies.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ract import ract_runner, redaction
from ract.rooted import Rooted
from ract.trace import run_trace, sink
from ract.trace.writer import EventReader

END_KINDS = ("run.completed", "run.aborted")


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def _ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    return ws


def _trace(ws: Path) -> Path:
    [trace] = list(run_trace.repository_folder(ws).glob("*/events.jsonl"))
    return trace


def _ends(trace: Path) -> list:
    return [e for e in EventReader.read_all_events(trace) if e.kind in END_KINDS]


def _fake_run(monkeypatch: pytest.MonkeyPatch, result: object) -> None:
    def body(config_path: Path, intent: str, **kwargs: object) -> object:
        sink.emit("prompt.sent", {"n": 1})
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(ract_runner, "_trusted_run", body)


@pytest.mark.parametrize(
    ("error", "word"),
    [
        ("Interrupted at the next checkpoint. Run resumes later.", "interrupted"),
        ("stopped: this run used its token budget", "budget"),
        ("Provider call failed: something odd", "failed"),
    ],
)
def test_a_run_that_did_not_finish_ends_with_run_aborted_and_its_word(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: str, word: str
) -> None:
    ws = _ws(tmp_path)
    _fake_run(monkeypatch, Rooted(value=None, error=error, confidence=0.0))
    ract_runner.run_ract(ws / "ract.yaml", "x")
    [end] = _ends(_trace(ws))
    assert end.kind == "run.aborted"
    assert end.payload["termination_cause"] == word
    # The error text itself is not recorded in the end event.
    assert error not in str(end.payload)


def test_a_refused_run_ends_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import plan_gate

    ws = _ws(tmp_path)
    _fake_run(monkeypatch, Rooted(value=None, error=plan_gate.CANCELLED))
    ract_runner.run_ract(ws / "ract.yaml", "x")
    [end] = _ends(_trace(ws))
    assert (end.kind, end.payload["termination_cause"]) == ("run.aborted", "refused")


def test_a_run_that_raises_ends_and_the_error_still_reaches_the_caller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _ws(tmp_path)
    _fake_run(monkeypatch, KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        ract_runner.run_ract(ws / "ract.yaml", "x")
    [end] = _ends(_trace(ws))
    assert end.payload["termination_cause"] == "interrupted"


def test_a_nested_run_writes_no_end_of_its_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _ws(tmp_path)
    _fake_run(monkeypatch, Rooted(value="ok"))
    outer_id = "0123456789abcdef0123456789abcdef"
    with run_trace.run_trace(ws, outer_id) as outer:
        ract_runner.run_ract(ws / "ract.yaml", "x")
    assert _ends(outer.path) == []


def test_a_real_single_run_ends_once_with_done_and_inspect_and_compare_show_it(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    from ract.trace.checklist import cold_checklist
    from ract.trace.compare import load_side
    from ract.trace.inspect import load_run
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    result = ract_runner.run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    assert result.is_ok(), result.error
    trace = _trace(ws)
    assert EventReader.verify(trace)[0]
    [end] = _ends(trace)
    assert end.kind == "run.completed"
    assert end.payload["reason"] == "done"
    assert EventReader.read_all_events(trace)[-1].kind == "run.completed"
    view = load_run(trace)
    assert view.ended and view.halt_cause == "done"
    assert load_side(trace, "a").halt_cause == "done"
    lines = {line.check: line for line in cold_checklist(trace)}
    assert lines["termination cause"].result == "pass"


def test_a_resumed_run_keeps_one_end_per_invocation_and_passes_the_checklist(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    """A resume appends to the run's trace: each invocation ends once."""
    from ract.trace.checklist import cold_checklist
    from ract.trace.inspect import load_run
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    name = "run-20261107T100000Z-abc123"
    for _ in range(2):
        ract_runner.run_ract(ws / "ract.yaml", "fix add", dry_run=True, run_id=name)
    trace = _trace(ws)
    ends = _ends(trace)
    assert len(ends) == 2
    kinds = [e.kind for e in EventReader.read_all_events(trace)]
    assert kinds.count("run.started") == 2
    lines = {line.check: line for line in cold_checklist(trace)}
    assert lines["termination cause"].result == "pass", lines["termination cause"]
    last = ends[-1].payload
    assert load_run(trace).halt_cause == last.get("termination_cause", last["reason"])


def _repair_says_coherent(ws: Path, trace: Path) -> None:
    import os
    import subprocess
    import sys

    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    done = subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", "repair", str(trace)],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert "already coherent: True" in done.stdout, done.stdout + done.stderr


def _starts(trace: Path) -> list:
    return [e for e in EventReader.read_all_events(trace) if e.kind == "run.started"]


def test_a_run_that_executes_has_one_start_with_the_suite_and_one_end(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    ract_runner.run_ract(ws / "ract.yaml", "fix add", yolo=True)
    trace = _trace(ws)
    [start] = _starts(trace)
    assert "suite_digest" in start.payload  # the compile's start, with its fields
    assert len(_ends(trace)) == 1
    _repair_says_coherent(ws, trace)


def test_a_resumed_executing_run_has_one_start_and_one_end_per_invocation(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    name = "run-20261107T100000Z-def456"
    ract_runner.run_ract(ws / "ract.yaml", "fix add", yolo=True, run_id=name)
    ract_runner.run_ract(
        ws / "ract.yaml", "fix add", yolo=True, run_id=name, resume=True
    )
    trace = _trace(ws)
    assert len(_starts(trace)) == 2 and len(_ends(trace)) == 2
    _repair_says_coherent(ws, trace)


def test_a_session_turn_writes_one_start_and_one_end(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    """Session turns (the interactive session and ract -p) go through run_ract."""
    import threading

    from ract.session_events import EventStream
    from ract.session_turn import TurnRequest, run_turn
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="fix add in src/calc.py",
        session_id="s-ends",
        resume=False,
        auto=False,
    )
    run_turn(EventStream(session="s-ends"), request, turn=1, cancel=threading.Event())
    trace = _trace(ws)
    assert len(_starts(trace)) == 1 and len(_ends(trace)) == 1
    _repair_says_coherent(ws, trace)


def test_a_dry_run_has_its_start_first(tmp_path: Path, fake_model_server) -> None:  # noqa: ANN001
    from tests.test_session_turn import _repo

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    ract_runner.run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    events = EventReader.read_all_events(_trace(ws))
    assert events[0].kind == "run.started" and events[0].payload == {}
    assert [e.kind for e in events].count("run.started") == 1


def test_an_old_trace_with_no_end_event_still_verifies(tmp_path: Path) -> None:
    from ract.trace.inspect import load_run

    with run_trace.run_trace(tmp_path, "f" * 32) as writer:
        sink.emit("prompt.sent", {"n": 1})
    assert EventReader.verify(writer.path)[0]
    view = load_run(writer.path)
    assert not view.ended
