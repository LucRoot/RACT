"""A plan that needs an answer nobody can give stops before it writes.

A step that changes an existing test, CI, build or control file is tier 2:
asked about in every mode. Under ``-p`` or ``--yolo`` nobody can answer, so
the step used to be refused after the steps before it had been applied,
leaving the files half changed. Now the whole plan is checked first, with
the tier rule the executor uses later (``path_tier``), and nothing is
written. A new test file is an ordinary write and is not stopped. When a
person can answer nothing changes. A turn that stops after steps applied
says so in its verdict, with the same outcome and exit code as before.
Fake model server; nothing runs.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest

from ract.executor.steps import Executor
from ract.manager import Plan, Step
from ract.session_events import EventStream, SessionEvent
from ract.session_turn import TurnRequest, _partly_done, run_turn
from tests.fixtures.fake_model_server import Scenario
from tests.test_session_turn import _repo
from tests.test_step_tools_wired import _text
from tests.ux import run_baseline as rb

CALC = "src/calc.py"
OLD_TEST = "tests/test_calc.py"
NEW_TEST = "tests/test_sub.py"


def _plan(*targets: str) -> Plan:
    return Plan(
        assumption="a",
        confidence=0.9,
        steps=[
            Step(action=f"change {t}", provider_hint="local", expected_artifact=t)
            for t in targets
        ],
    )


def _executor(project: Path, approver: Any = None) -> Any:
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    executor.tier_2_approver = approver
    executor.held_change = None
    return executor


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    for name, text in rb.CALC_FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def test_an_existing_test_in_a_later_step_stops_the_plan(project: Path) -> None:
    held = _executor(project)._hold_unanswerable_plan(_plan(CALC, OLD_TEST))
    assert held is not None and not held.is_ok()
    error = held.error or ""
    assert "Step 2" in error and OLD_TEST in error and "tier 2" in error
    assert "nobody can answer here" in error
    assert "Nothing was applied" in error
    assert held.hint == "run it at a terminal, or put the test in a new test file"


def test_a_new_test_file_and_plain_files_are_not_stopped(project: Path) -> None:
    assert _executor(project)._hold_unanswerable_plan(_plan(CALC, NEW_TEST)) is None
    answer = _plan(CALC, "")
    assert _executor(project)._hold_unanswerable_plan(answer) is None


def test_a_person_who_can_answer_changes_nothing(project: Path) -> None:
    executor = _executor(project, approver=lambda name, args: True)
    assert executor._hold_unanswerable_plan(_plan(CALC, OLD_TEST)) is None


def test_the_stop_is_recorded_as_a_denial(project: Path) -> None:
    from ract import turn_context

    seen: list[tuple[str, dict[str, Any]]] = []
    turn_context.bind(
        threading.Event(), lambda kind, data: seen.append((kind, data)), written=[]
    )
    try:
        _executor(project)._hold_unanswerable_plan(_plan(OLD_TEST))
    finally:
        turn_context.bind(None)
    assert any(OLD_TEST in json.dumps(data) for _kind, data in seen)


def _scripted(tmp_path: Path, fake_model_server: Any, target: str) -> Path:
    ws = _repo(tmp_path, "http://127.0.0.1:9/v1")
    plan = {
        "assumption": "add() subtracts.",
        "confidence": 0.9,
        "steps": [
            {
                "action": "Fix add() in src/calc.py",
                "provider_hint": "local",
                "expected_artifact": CALC,
            },
            {
                "action": f"Cover it in {target}",
                "provider_hint": "local",
                "expected_artifact": target,
            },
        ],
    }
    fixed = rb.CALC_FILES[CALC].replace(
        "return a - b\n\n\ndef sub", "return a + b\n\n\ndef sub"
    )
    turns = [
        _text(json.dumps(plan)),
        _text(fixed),
        _text("def test_new():\n    assert True\n"),
        {**_text(json.dumps({"final": "done."})), "repeat": True},
    ]
    server = fake_model_server(Scenario.from_dict({"name": "ft_guard", "turns": turns}))
    rb._configure(ws, server.base_url, "fake-coder")
    return ws


def _turn(ws: Path, **flags: Any) -> tuple[int, list[SessionEvent]]:
    stream = EventStream(session="s-ft")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="add a subtract function with a test",
        session_id="s-ft",
        resume=False,
        **flags,
    )
    return run_turn(stream, request, turn=1, cancel=threading.Event()), events


def test_a_headless_turn_stops_before_step_one_writes(
    tmp_path: Path, fake_model_server: Any, monkeypatch
) -> None:
    ws = _scripted(tmp_path, fake_model_server, OLD_TEST)
    before = (ws / CALC).read_bytes()
    code, events = _turn(ws, refuse_changes=False, auto=False)
    assert (ws / CALC).read_bytes() == before
    assert not [e for e in events if e.kind == "step.started"]
    errors = [e.data for e in events if e.kind == "error.surfaced"]
    assert errors and OLD_TEST in json.dumps(errors)
    assert events[-1].data["outcome"] == "failed"
    assert events[-1].data["verdict"] == "The turn failed."
    assert code == 1


def test_a_new_test_file_runs_both_steps(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _scripted(tmp_path, fake_model_server, NEW_TEST)
    code, events = _turn(ws, refuse_changes=False, auto=False)
    assert "tier 2" not in json.dumps([e.data for e in events])
    assert events[-1].data["changed"] == [CALC, NEW_TEST]


def test_the_verdict_names_the_steps_that_applied() -> None:
    assert _partly_done([], "failed") == "The turn failed."
    assert _partly_done([1], "failed") == (
        "The turn was partly done: step 1 applied, then the turn failed."
    )
    assert _partly_done([2, 1], "was refused") == (
        "The turn was partly done: steps 1, 2 applied, then the turn was refused."
    )
    assert "and 2 more" in _partly_done(list(range(1, 8)), "failed")
    assert all(len(line) <= 80 for line in _partly_done([1, 2], "failed").split("\n"))


def test_a_later_refusal_after_an_applied_step_is_called_partly_done(
    tmp_path: Path, fake_model_server: Any, monkeypatch
) -> None:
    # A person is at the terminal and says no to the tier-2 question: the
    # guard lets the plan start, step 1 applies, step 2 is declined.
    ws = _scripted(tmp_path, fake_model_server, OLD_TEST)
    monkeypatch.setattr(
        "ract.approval_callback.read_line",
        lambda prompt: "n" if "test_calc" in prompt or "tier" in prompt else "a",
    )
    code, events = _turn(ws, auto=True)
    verdict = events[-1].data["verdict"]
    assert verdict.startswith("The turn was partly done: step 1 applied")
    assert events[-1].data["outcome"] == "failed" and code == 1
