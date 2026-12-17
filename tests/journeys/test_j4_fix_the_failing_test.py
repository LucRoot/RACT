"""J4 (FT-06): fix the failing test.

The model runs the project's tests, sees the failure, reads the file, edits it
with the digest it read, runs the tests again, and then the harness runs the
granted test once more after the last write. The verdict is verified, and
/undo puts the file back. A real turn on the fake model server with
``agent.step_tools: true``; the command is answered by a counted scripted
runner that executes nothing, and the grant is a throwaway test grant.

The skip that stood here said the test verifier was not wired. It is: the
harness's acceptance run is what makes a turn verified (test_b192), and the
model's own run_tests call goes through the same tier-3 question.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from ract import undo_backup
from ract.session_events import EventStream, SessionEvent
from ract.session_turn import TurnRequest, run_turn
from tests.test_b192_step_writes import RUN, _CountedRunner, _grant
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_step_tools_wired import CALC, FIX_ARGS, _calls, _text_of, _workspace

FAILED = {"exit_code": 1, "stdout": "1 failed in 0.01s"}
PASSED = {"exit_code": 0, "stdout": "1 passed in 0.01s"}
READ = ("read_file", {"path": "src/calc.py"})


def _journey(tmp_path: Path, fake_model_server: Any) -> Path:
    return _workspace(
        tmp_path,
        fake_model_server,
        lambda _d: _calls(RUN),  # 1: the model runs the failing test
        lambda _d: _calls(READ),  # 2: it reads the file
        lambda digest: _calls(  # 3: it edits with the digest it read
            ("edit_file", {**FIX_ARGS, "expected_digest": digest})
        ),
        lambda _d: _calls(RUN),  # 4: it runs the test again
    )


def _turn(ws: Path, monkeypatch: Any) -> tuple[list[SessionEvent], _CountedRunner]:
    _grant(ws)
    runner = _CountedRunner([FAILED, PASSED])  # the last answer repeats
    monkeypatch.setattr("ract.tools.command.default_runner", lambda rule=None: runner)
    monkeypatch.setattr("ract.approval_callback.read_line", lambda _p: "y")
    stream = EventStream(session="s-j4-fix")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="fix the failing test",
        session_id="s-j4-fix",
        resume=False,
        auto=True,
    )
    run_turn(stream, request, turn=1, cancel=threading.Event())
    return events, runner


def test_j4_the_failing_test_is_fixed_verified_and_undone(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: Any,
    env: None,  # noqa: F811
) -> None:
    ws = _journey(tmp_path, fake_model_server)
    events, runner = _turn(ws, monkeypatch)

    # The model's own run came first and failed; the harness ran the grant's test
    # after the last write as well. Both are tier-3 runs of the same test.
    assert len(runner.calls) >= 2, runner.calls
    assert events[-1].data["changed"] == ["src/calc.py"]
    assert events[-1].data["verification"]["status"] == "verified"
    assert "a + b" in _text_of(ws / "src" / "calc.py")

    # /undo takes the file back to the version the user had.
    undone = undo_backup.undo(ws)
    assert _text_of(ws / "src" / "calc.py") == CALC, undone
