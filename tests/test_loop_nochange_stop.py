"""A loop step that ends without changing its file is its own stop.

The step answered but wrote nothing, so the project's tests failing is not
why the loop stopped. The stop is decided from the hint the step carries,
never from the words of the message, and ends as a refused reply (exit 8).
A step that did change its file and then failed the tests still ends as
"the tests failed" (exit 1).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from ract.core.loop import TerminationCause, outcome_for
from ract.loop_controller import LoopController
from tests.fixtures.fake_model_server import Scenario
from tests.test_loop_progress import MILESTONES, _cli_loop, _result, _say
from tests.test_session_turn import _repo
from tests.test_step_tools_wired import FIX_ARGS, PLAN, _calls, _text
from tests.ux import run_baseline as rb

NO_CHANGE_ERROR = (
    "Step 1 ended without changing src/calc.py. Nothing was applied to your files."
)
NO_CHANGE_HINT = "ask again, or set agent.step_tools to false in ract.yaml"


def test_a_step_that_changed_no_file_is_a_refused_reply_not_a_regression() -> None:
    from ract.executor.steps import HINT_STEP_NO_CHANGE, REPLY_REFUSED_HINTS

    assert HINT_STEP_NO_CHANGE in REPLY_REFUSED_HINTS
    controller = LoopController(Path("unused.yaml"))
    iteration = _result(
        TerminationCause.REGRESSED,
        error=NO_CHANGE_ERROR,
        hint=HINT_STEP_NO_CHANGE,
        returncode=1,
        test_summary="1 failed",
    ).iterations[0]
    assert controller._decide(iteration, 0, None, None) == "stop"
    cause = controller._cause_of("stop", iteration)
    assert cause is TerminationCause.REPLY_REFUSED
    assert outcome_for(cause) == ("reply refused", 8)


def test_the_stop_names_the_step_the_file_and_the_way_out() -> None:
    from ract.executor.steps import HINT_STEP_NO_CHANGE

    text = _say(
        TerminationCause.REPLY_REFUSED,
        error=NO_CHANGE_ERROR,
        hint=HINT_STEP_NO_CHANGE,
        applied=[],
    )
    flat = " ".join(text.split())
    assert (
        "stopped: step 1 changed no file: the model did not write src/calc.py" in flat
    )
    assert "nothing was applied" in flat
    assert (
        "next: ask again and name the file to change, or run the step alone "
        "with ract -p"
    ) in flat
    assert text.count("next:") == 1 and text.count("stopped:") == 1
    assert "failed" not in flat and "python -m pytest" not in flat


def test_the_stop_escapes_the_file_name_and_caps_a_long_one() -> None:
    from ract.executor.steps import HINT_STEP_NO_CHANGE

    error = NO_CHANGE_ERROR.replace("src/calc.py", "src/a\x1b[31mb‮.py")
    text = _say(TerminationCause.REPLY_REFUSED, error=error, hint=HINT_STEP_NO_CHANGE)
    assert "\x1b" not in text and "‮" not in text
    long_error = NO_CHANGE_ERROR.replace("src/calc.py", "x" * 400 + ".py")
    text = _say(
        TerminationCause.REPLY_REFUSED, error=long_error, hint=HINT_STEP_NO_CHANGE
    )
    assert len(text) < 400


def test_an_unreadable_message_still_stops_with_the_same_advice() -> None:
    from ract.executor.steps import HINT_STEP_NO_CHANGE

    text = _say(
        TerminationCause.REPLY_REFUSED, error="odd words", hint=HINT_STEP_NO_CHANGE
    )
    flat = " ".join(text.split())
    assert "stopped: a step changed no file" in flat
    assert "next: ask again and name the file" in flat


def test_the_executor_gives_the_step_that_wrote_nothing_this_hint() -> None:
    from ract.executor.steps import HINT_STEP_NO_CHANGE

    assert HINT_STEP_NO_CHANGE == NO_CHANGE_HINT


# ------------------------------------------------- scripted fake-server loops


def _loop_workspace(
    tmp_path: Path, fake_model_server: Any, step_turns: list[Any]
) -> Path:
    """A project with step_tools on and a backlog; *step_turns* get the digest."""
    ws = _repo(tmp_path, "http://127.0.0.1:9/v1")
    digest = hashlib.sha256((ws / "src" / "calc.py").read_bytes()).hexdigest()
    turns = [_text(json.dumps(PLAN))]
    turns += [turn(digest) for turn in step_turns]
    turns.append({**_text(json.dumps({"final": "done."})), "repeat": True})
    server = fake_model_server(
        Scenario.from_dict({"name": "loop_nochange", "turns": turns})
    )
    rb._configure(ws, server.base_url, "fake-coder")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    (ws / ".ract").mkdir(exist_ok=True)
    (ws / ".ract" / "backlog.json").write_text(
        json.dumps({"milestones": MILESTONES}), encoding="utf-8"
    )
    return ws


def test_a_loop_whose_step_wrote_nothing_says_so_and_not_the_tests(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _loop_workspace(
        tmp_path,
        fake_model_server,
        [lambda _d: _calls(("read_file", {"path": "src/calc.py"}))],
    )
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    flat = " ".join(seen.out.split())
    assert code == 8, seen.out + seen.err
    assert (
        "stopped: step 1 changed no file: the model did not write src/calc.py" in flat
    )
    assert "next: ask again and name the file to change" in flat
    assert "ract -p" in flat
    assert "tests failed" not in flat and "REGRESSED" not in seen.out
    assert "detail:" not in flat and "python -m pytest" not in flat
    assert "nothing was applied" in flat
    assert flat.count("next:") == 1


def test_a_loop_whose_step_wrote_the_file_and_failed_the_tests_still_says_so(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    wrong = {**FIX_ARGS, "new": "    return a * b\n\n\ndef sub"}
    ws = _loop_workspace(
        tmp_path,
        fake_model_server,
        [
            lambda _d: _calls(("read_file", {"path": "src/calc.py"})),
            lambda digest: _calls(("edit_file", {**wrong, "expected_digest": digest})),
        ],
    )
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    flat = " ".join(seen.out.split())
    assert code == 1, seen.out + seen.err
    assert "stopped: the tests failed" in flat
    assert "changed no file" not in flat
