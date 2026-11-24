"""B-192 (G-288): the writes a step's tools make count for the verifier.

Real turns on the fake model server with ``agent.step_tools: true``. The
commands are answered by a scripted runner that reports itself as a process
runner, so the verifier counts its runs; no command runs. Throwaway keys.

Only the harness's own runs count: each step's acceptance run of the grant's
test rule in the read-only check copy, after the step's last write. A run
the model asks for is progress only.

- A tool write after a passing acceptance run (a later step's, whose own
  check is declined) makes the turn ``stale``; so does a new file.
- The model's run before its edit does not decide: the acceptance run after
  the edit verifies the step. The apply that brings the worktree's files to
  the operator is not a second change.
- A test run that collects nothing (pytest's exit 5) makes the turn
  ``no-tests``, and the step is applied unchecked, not failed.
- The headless ``ract.result/1`` carries the same status.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ract import headless
from ract.session_events import EventStream, SessionEvent
from ract.session_turn import TurnRequest, run_turn
from ract.tools.command import ScriptedRunner
from tests.fixtures.fake_model_server import Scenario
from tests.test_j4_named_test_runs import _grant
from tests.test_session_turn import _repo
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_step_tools_wired import FIX_ARGS, _calls, _text, _workspace
from tests.ux import run_baseline as rb

RUN = ("run_tests", {"selectors": ["tests/test_calc.py"], "reason": "check"})
PASSED = {"exit_code": 0, "stdout": "1 passed in 0.01s"}
NO_TESTS = {"exit_code": 5, "stdout": "no tests ran in 0.01s"}


class _CountedRunner(ScriptedRunner):
    """Scripted, but its runs count for the verifier as a real runner's would."""

    name = "process"


def _plan(second_target: str) -> dict[str, Any]:
    return {
        "assumption": "add() subtracts.",
        "confidence": 0.9,
        "steps": [
            {
                "action": "Fix add() in src/calc.py so it adds",
                "provider_hint": "local",
                "expected_artifact": "src/calc.py",
            },
            {
                "action": f"Update {second_target}",
                "provider_hint": "local",
                "expected_artifact": second_target,
            },
        ],
    }


def _edit(digest: str) -> dict[str, Any]:
    return {**FIX_ARGS, "expected_digest": digest}


def _turn(ws: Path, monkeypatch, script: list[dict[str, Any]]) -> list[SessionEvent]:
    _grant(ws)
    runner = _CountedRunner(script)
    monkeypatch.setattr("ract.tools.command.default_runner", lambda rule=None: runner)
    # Every question is answered yes: the tier-3 run, then the review of hunks.
    monkeypatch.setattr("ract.approval_callback.read_line", lambda _p: "y")
    stream = EventStream(session="s-b192")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="make add add",
        session_id="s-b192",
        resume=False,
        auto=True,
    )
    run_turn(stream, request, turn=1, cancel=threading.Event())
    assert runner.calls, "the step did not run its tests"
    return events


def _status(events: list[SessionEvent]) -> str:
    return events[-1].data["verification"]["status"]


def test_a_tool_write_then_a_passing_run_is_verified(
    tmp_path: Path,
    fake_model_server,
    monkeypatch,
    env,  # noqa: F811
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        lambda digest: _calls(("edit_file", _edit(digest))),
        lambda _d: _calls(RUN),
    )
    events = _turn(ws, monkeypatch, [PASSED])
    assert events[-1].data["changed"] == ["src/calc.py"]
    assert _status(events) == "verified"


def _two_steps(
    tmp_path: Path,
    fake_model_server: Any,
    second: Callable[[str], dict[str, Any]],
    target: str = "README.md",
) -> Path:
    """Two steps with the tools: step 1 fixes src/calc.py, step 2 then writes.

    The model's own run in step 1 is progress only; step 1's acceptance run
    in the check copy is the receipt. *second* is step 2's tool turn, given
    the digest of README.md as written.
    """
    ws = _repo(tmp_path, "http://127.0.0.1:9/v1")
    calc = hashlib.sha256((ws / "src" / "calc.py").read_bytes()).hexdigest()
    readme = hashlib.sha256((ws / "README.md").read_bytes()).hexdigest()
    final = _text(json.dumps({"final": "done."}))
    turns = [
        _text(json.dumps(_plan(target))),
        _calls(("edit_file", _edit(calc))),
        _calls(RUN),
        final,
        second(readme),
        {**final, "repeat": True},
    ]
    server = fake_model_server(Scenario.from_dict({"name": "b192_two", "turns": turns}))
    rb._configure(ws, server.base_url, "fake-coder")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    return ws


def _third_check_declined(prompt: str) -> str:
    """Yes to every question but the second tier-3 one (step 2's acceptance).

    The model's run in step 1 is the first tier-3 question, step 1's
    acceptance run the second, step 2's acceptance the third: that one is
    declined. The plan and each hunk are accepted ("a").
    """
    if prompt.startswith("Run it") and "[y" in prompt:
        _third_check_declined.asked += 1  # type: ignore[attr-defined]
        return "n" if _third_check_declined.asked == 3 else "y"  # type: ignore[attr-defined]
    if prompt.startswith("Allow this change"):
        return "y"
    return "a"


def _stale_turn(ws: Path, monkeypatch) -> list[SessionEvent]:
    _third_check_declined.asked = 0  # type: ignore[attr-defined]
    _grant(ws)
    runner = _CountedRunner([PASSED])
    monkeypatch.setattr("ract.tools.command.default_runner", lambda rule=None: runner)
    monkeypatch.setattr("ract.approval_callback.read_line", _third_check_declined)
    stream = EventStream(session="s-b192")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="make add add",
        session_id="s-b192",
        resume=False,
        auto=True,
    )
    run_turn(stream, request, turn=1, cancel=threading.Event())
    return events


def _edit_readme(digest: str) -> dict[str, Any]:
    return _calls(
        (
            "edit_file",
            {
                "path": "README.md",
                "old": "A tiny calculator library.",
                "new": "A small calculator library.",
                "expected_digest": digest,
            },
        )
    )


def test_a_tool_write_after_a_passing_run_is_stale(
    tmp_path: Path,
    fake_model_server,
    monkeypatch,
    env,  # noqa: F811
) -> None:
    # Step 1's acceptance run (in the copy) passes; step 2 then edits and its
    # own check is declined: the passing run came before a later change.
    ws = _two_steps(tmp_path, fake_model_server, _edit_readme)
    events = _stale_turn(ws, monkeypatch)
    assert events[-1].data["outcome"] == "done", events[-1].data
    assert _status(events) == "stale"


def test_a_new_file_written_after_the_run_is_stale(
    tmp_path: Path,
    fake_model_server,
    monkeypatch,
    env,  # noqa: F811
) -> None:
    ws = _two_steps(
        tmp_path,
        fake_model_server,
        lambda _d: _calls(
            (
                "write_file",
                {"path": "docs/notes.md", "content": "Notes.\n", "create": True},
            )
        ),
        target="docs/notes.md",
    )
    events = _stale_turn(ws, monkeypatch)
    assert events[-1].data["outcome"] == "done", events[-1].data
    assert _status(events) == "stale"


def test_the_model_run_before_an_edit_does_not_decide(
    tmp_path: Path,
    fake_model_server,
    monkeypatch,
    env,  # noqa: F811
) -> None:
    # The model ran the tests before its edit; the acceptance run in the
    # copy after the edit is what verifies the step.
    ws = _workspace(
        tmp_path,
        fake_model_server,
        lambda _d: _calls(RUN),
        lambda digest: _calls(("edit_file", _edit(digest))),
    )
    events = _turn(ws, monkeypatch, [PASSED])
    assert _status(events) == "verified"
    runs = events[-1].data["verification"]["runs"]
    assert len(runs) == 1  # the acceptance run only; the model's is not counted


def test_a_run_that_collects_no_tests_is_no_tests(
    tmp_path: Path,
    fake_model_server,
    monkeypatch,
    env,  # noqa: F811
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        lambda digest: _calls(("edit_file", _edit(digest))),
        lambda _d: _calls(RUN),
    )
    events = _turn(ws, monkeypatch, [NO_TESTS])
    # Collecting no tests is not a failed acceptance check: the step is
    # applied, unchecked (the model's own exit-5 run still reads as not done).
    assert events[-1].data["changed"] == ["src/calc.py"], events[-1].data
    assert _status(events) == "no-tests"
    not_run = [e.data for e in events if e.kind == "check.not_run"]
    assert not_run and "no tests" in not_run[0]["why"]


def test_the_headless_result_carries_stale(
    tmp_path: Path,
    fake_model_server,
    monkeypatch,
    env,  # noqa: F811
) -> None:
    # `ract -p` runs this same turn (headless._run calls run_turn) and builds
    # ract.result/1 from its events.
    ws = _two_steps(tmp_path, fake_model_server, _edit_readme)
    events = _stale_turn(ws, monkeypatch)
    result = headless.result_object(events, session="s-b192", exit_code=0)
    assert result["schema"] == "ract.result/1"
    assert result["verification"]["status"] == "stale"
