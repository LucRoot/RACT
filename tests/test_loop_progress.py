"""A `--loop` run says what it is doing and why it stopped.

The loop prints one line when each iteration starts, the same "waiting on
model" heartbeat a single run prints while a model call runs long, and at the
end the reason it stopped in plain words with one next step, before the path
of the loop report. Output is plain here: captured, not a terminal.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from ract.core.loop import TerminationCause, outcome_for
from ract.loop_controller import LoopController, LoopIteration, LoopResult, stop_lines
from ract.loop_planner import Milestone
from ract.rooted import Rooted
from tests.fixtures.fake_model_server import Scenario
from tests.test_loop_controller import _make_report
from tests.test_session_turn import _repo

WRITES = {
    "assumption": "add() is wrong",
    "confidence": 0.8,
    "steps": [
        {
            "action": "Fix add() in src/calc.py so it adds",
            "provider_hint": "local",
            "expected_artifact": "src/calc.py",
        }
    ],
}
FIXED = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
MILESTONES = [
    {"id": "m1", "description": "Fix add so it adds", "acceptance": "tests pass"},
    {"id": "m2", "description": "Document the module", "acceptance": "a README"},
]


def _config(tmp_path: Path) -> Path:
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    return config


def _ok() -> Rooted[Any]:
    return Rooted(value=_make_report({}), assumption="ok", confidence=0.9)


def test_each_iteration_prints_a_line_when_it_starts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=2)
    controller.backlog = [
        Milestone(id="m1", description="Fix add so it adds", acceptance="a"),
        Milestone(id="m2", description="Document it\x1b[31m", acceptance="b"),
    ]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
    ):
        controller.run("add a feature")
    out = capsys.readouterr().out.splitlines()
    first = [line for line in out if line.startswith("iteration ")]
    assert first[0] == "iteration 1 of 2: Fix add so it adds"
    assert first[1].startswith("iteration 2 of 2: Document it")
    assert "\x1b" not in "".join(out)
    assert all(len(line) <= 40 for line in first)


def test_an_iteration_line_is_shortened_to_forty_columns(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    controller.backlog = [
        Milestone(id="m1", description="word " * 40, acceptance="a"),
    ]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
    ):
        controller.run("add a feature")
    line = [
        x for x in capsys.readouterr().out.splitlines() if x.startswith("iteration ")
    ][0]
    assert len(line) <= 40 and line.endswith("...")


def test_without_a_backlog_the_line_has_no_milestone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
    ):
        controller.run("add a feature")
    assert "iteration 1 of 1" in capsys.readouterr().out.splitlines()


def test_a_slow_model_call_in_an_iteration_prints_the_heartbeat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    monkeypatch.setattr("ract.loop_controller.HEARTBEAT_SECONDS", 0.1)
    controller = LoopController(_config(tmp_path), max_iterations=1)

    def slow(*_a: Any, **_kw: Any) -> Rooted[Any]:
        time.sleep(0.6)
        return _ok()

    with (
        patch("ract.loop_controller.run_ract", slow),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
    ):
        controller.run("add a feature")
    out = capsys.readouterr().out
    assert re.search(r"^  \.\.\. waiting on model \(\d+ s\)$", out, re.M)


def test_a_quick_iteration_prints_no_heartbeat(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
    ):
        controller.run("add a feature")
    assert "waiting on" not in capsys.readouterr().out


# ---------------------------------------------------------------- stop lines


def _result(cause: TerminationCause, summary: str = "s", **kw: Any) -> LoopResult:
    limit_question = kw.pop("limit_question", None)
    keys = ("applied", "applied_turns", "applied_undo_in_order")
    extra = {k: kw.pop(k) for k in keys if k in kw}
    iteration = LoopIteration(
        index=1,
        intent="i",
        report=None,
        test_returncode=kw.pop("returncode", None),
        test_summary=kw.pop("test_summary", ""),
        test_output="",
        quality_score=0.0,
        reflection="r",
        decision="stop",
        error=kw.pop("error", None),
        hint=kw.pop("hint", None),
    )
    return LoopResult(
        iterations=[iteration],
        final_decision="stop",
        summary=summary,
        handshake_milestones=[],
        cause=cause,
        limit_question=limit_question,
        **extra,
    )


def _say(cause: TerminationCause, summary: str = "s", **kw: Any) -> str:
    lines = stop_lines(
        _result(cause, summary, **kw),
        project_dir=Path("proj"),
        test_command=["-m", "pytest", "-q"],
        provider="local",
    )
    assert all(len(line) <= 40 for line in lines), lines
    assert all(line.isprintable() for line in lines)
    return "\n".join(lines)


CASES = {
    TerminationCause.PLANNING_FAILED: ("produce a plan", "plan"),
    TerminationCause.REPLY_REFUSED: ("refused", "run again"),
    TerminationCause.REGRESSED: ("python -m pytest -q", "failed"),
    TerminationCause.PROVIDER_TIMEOUT: ("local", "did not answer"),
    TerminationCause.COMPLETE: ("proj", "done"),
    TerminationCause.PROVENANCE_FAILURE: ("next:", "stopped:"),
    TerminationCause.ASSUMPTION_BURST: ("next:", "stopped:"),
    TerminationCause.HANDSHAKE_BLOCKED: ("next:", "stopped:"),
    TerminationCause.PROMPT_DRIFT: ("next:", "stopped:"),
    TerminationCause.PROMPT_DIGEST_MISSING: ("no recorded goal digest", "recompile"),
}


@pytest.mark.parametrize("cause", list(CASES), ids=lambda c: c.name)
def test_every_stop_has_a_reason_and_one_next_step(cause: TerminationCause) -> None:
    text = _say(cause)
    for word in CASES[cause]:
        assert word in " ".join(text.split()), text
    assert text.count("next:") == 1
    assert text.splitlines()[0].startswith("stopped:")


def test_planning_failed_says_what_to_check_without_naming_tools() -> None:
    text = _say(TerminationCause.PLANNING_FAILED, hint="plan_unusable")
    assert "check that the model can produce a plan" in " ".join(text.split())
    assert "agent.step_tools" not in text and "tools" not in text


def test_planning_failed_over_a_tool_step_names_the_tool_setting() -> None:
    text = _say(TerminationCause.PLANNING_FAILED, hint="mcp")
    assert "agent.step_tools" in text and "tools" in text


def test_a_long_detail_is_cut_to_three_lines() -> None:
    text = _say(TerminationCause.REPLY_REFUSED, error="word " * 80, hint="safety")
    detail = text.split("detail:", 1)[1].split("next:", 1)[0]
    assert text.count("\n") + 1 <= 9
    assert detail.count("\n") <= 3 and "..." in detail


def test_reply_refused_says_what_was_refused() -> None:
    text = _say(
        TerminationCause.REPLY_REFUSED,
        error="The patch is malformed. Nothing was written.",
        hint="diff",
    )
    assert "the patch check" in text


def test_budget_by_iterations_names_the_flag() -> None:
    text = _say(
        TerminationCause.BUDGET_EXHAUSTED, "words differ", limit_question="Go on?"
    )
    assert "iteration limit" in text and "--max-iterations" in text


def test_budget_by_novelty_names_the_setting_and_the_flag() -> None:
    text = _say(
        TerminationCause.BUDGET_EXHAUSTED, "words differ", hint="novelty-budget"
    )
    assert "novelty_budget" in text and "--allow-novelty-overrun" in text


def test_budget_by_tokens_names_the_token_setting() -> None:
    error = "Planning failed: Provider call failed: stopped: this run used 9 tokens"
    text = _say(TerminationCause.BUDGET_EXHAUSTED, "words differ", error=error)
    assert "token budget" in text and "token_budget" in text
    assert "progress" not in text


def test_a_token_stop_on_the_last_iteration_is_still_a_token_stop() -> None:
    error = "Planning failed: stopped: this run used 9 tokens"
    text = _say(
        TerminationCause.BUDGET_EXHAUSTED,
        "words differ",
        error=error,
        limit_question="Go on?",
    )
    assert "token budget" in text and "iteration limit" not in text


def test_budget_by_wall_clock_names_the_time_setting() -> None:
    error = "Planning failed: stopped: this run reached its wall-clock limit"
    text = _say(TerminationCause.BUDGET_EXHAUSTED, "words differ", error=error)
    assert "time limit" in text and "limits.wall_clock_minutes" in text


def test_the_wall_clock_words_come_from_the_run_that_writes_them() -> None:
    from ract.wall_clock import STOP_PREFIX

    error = f"Planning failed: {STOP_PREFIX} (reworded tail)"
    text = _say(TerminationCause.BUDGET_EXHAUSTED, "words differ", error=error)
    assert "time limit" in text


def test_a_broken_config_still_names_a_provider(tmp_path: Path) -> None:
    from ract.loop_controller import _provider_name

    config = tmp_path / "ract.yaml"
    config.write_text("manager: [unclosed\n", encoding="utf-8")
    assert _provider_name(config) == "the model provider"


def test_budget_by_no_progress_says_so() -> None:
    text = _say(TerminationCause.BUDGET_EXHAUSTED, "words differ")
    assert "progress" in text and "goal" in text


def test_a_step_that_hit_the_token_budget_is_not_called_a_test_failure() -> None:
    error = "stopped: this run used 9 tokens; token_budget is 1."
    text = _say(TerminationCause.REGRESSED, error=error, returncode=1)
    assert "token budget" in text and "token_budget" in text
    assert "tests failed" not in text


def test_regression_says_what_failed_and_the_test_command() -> None:
    text = _say(
        TerminationCause.REGRESSED,
        returncode=1,
        test_summary="1 failed, 3 passed\x1b[31m",
    )
    assert "1 failed, 3 passed" in text and "\x1b" not in text
    assert "python -m pytest -q" in text


PLAN_HELD_ERROR = (
    "Step 7 would change tests/test_calc.py, a test, CI, build or control "
    "file (tier 2), which needs the operator's approval in every mode; "
    "nobody can answer here. Nothing was applied to your files, and no "
    "step was run."
)


def test_a_plan_the_guard_held_is_a_refused_reply_not_a_regression() -> None:
    from ract.executor.steps import HINT_PLAN_HELD, REPLY_REFUSED_HINTS

    assert HINT_PLAN_HELD in REPLY_REFUSED_HINTS
    controller = LoopController(Path("unused.yaml"))
    iteration = _result(
        TerminationCause.REGRESSED, error=PLAN_HELD_ERROR, hint=HINT_PLAN_HELD
    ).iterations[0]
    assert controller._decide(iteration, 0, None, None) == "stop"
    cause = controller._cause_of("stop", iteration)
    assert cause is TerminationCause.REPLY_REFUSED
    assert outcome_for(cause) == ("reply refused", 8)


def test_a_plan_the_guard_held_names_the_step_the_file_and_the_way_out() -> None:
    from ract.executor.steps import HINT_PLAN_HELD

    text = _say(
        TerminationCause.REPLY_REFUSED, error=PLAN_HELD_ERROR, hint=HINT_PLAN_HELD
    )
    flat = " ".join(text.split())
    assert "stopped: the plan guard held step 7" in flat
    assert "tests/test_calc.py" in flat
    assert "nobody can approve that here" in flat
    assert "next: put new tests in a new test file" in flat
    assert "so a person can approve the change" in flat
    assert "failed" not in flat and "python -m pytest" not in flat
    assert text.count("next:") == 1


def test_a_plan_guard_stop_escapes_the_file_name() -> None:
    from ract.executor.steps import HINT_PLAN_HELD

    error = PLAN_HELD_ERROR.replace("tests/test_calc.py", "tests/a\x1b[31mb.py")
    text = _say(TerminationCause.REPLY_REFUSED, error=error, hint=HINT_PLAN_HELD)
    assert "\x1b" not in text


def test_a_stop_lists_the_files_the_loop_applied_and_the_undo_step() -> None:
    text = _say(
        TerminationCause.REGRESSED,
        returncode=1,
        applied=["src/calc.py", "src/cli.py"],
        applied_turns=1,
    )
    flat = " ".join(text.split())
    assert "applied: src/calc.py, src/cli.py" in flat
    assert "to take them back: ract undo" in flat
    assert "run it" not in flat
    assert text.count("next:") == 1
    assert text.index("applied:") < text.index("next:")


def test_a_stop_after_several_turns_says_undo_runs_once_per_turn() -> None:
    names = [f"src/m{n}.py" for n in range(6)]
    text = _say(
        TerminationCause.REPLY_REFUSED, applied=names, applied_turns=3, hint="diff"
    )
    flat = " ".join(text.split())
    assert "src/m0.py, src/m1.py, src/m2.py and 3 more" in flat
    assert "src/m5.py" not in flat
    assert "ract undo" in flat and "3 times" in flat and "one per turn" in flat
    assert text.count("next:") == 1


def test_a_stop_with_a_newer_outside_turn_does_not_say_run_undo_n_times() -> None:
    text = _say(
        TerminationCause.REGRESSED,
        returncode=1,
        applied=["a.py", "b.py"],
        applied_turns=2,
        applied_undo_in_order=False,
    )
    flat = " ".join(text.split())
    assert "applied: a.py, b.py" in flat
    assert "newest turn first" in flat and "/undo list" in flat
    assert "times" not in flat and "one per turn" not in flat
    assert text.count("next:") == 1


def test_the_loops_own_turns_are_found_by_id_and_sidecars_are_hidden(
    tmp_path: Path,
) -> None:
    from ract import undo_backup
    from ract.loop_controller import _applied_by
    from tests.test_undo import _turn

    own: list[str] = []
    with undo_backup.collect_turn_ids(own):
        _turn(tmp_path, {"a.py": "1", ".a.py.rootknot.json": "{}"})
    files, turns, in_order = _applied_by(tmp_path, own)
    assert (files, turns, in_order) == (["a.py"], 1, True)

    _turn(tmp_path, {"other.py": "x"})  # a turn from outside the loop
    with undo_backup.collect_turn_ids(own):
        _turn(tmp_path, {"b.py": "2"})
    files, turns, in_order = _applied_by(tmp_path, own)
    assert files == ["a.py", "b.py"] and turns == 2
    assert in_order is False


def test_a_stop_with_nothing_applied_says_so() -> None:
    text = _say(TerminationCause.REGRESSED, returncode=1, applied=[], applied_turns=0)
    flat = " ".join(text.split())
    assert "nothing was applied" in flat
    assert "ract undo" not in flat and "applied:" not in flat


def test_a_finished_loop_adds_no_applied_lines() -> None:
    text = _say(TerminationCause.COMPLETE, applied=["a.py"], applied_turns=1)
    assert "applied" not in text and "undo" not in text


def test_an_applied_file_name_is_escaped() -> None:
    text = _say(
        TerminationCause.REGRESSED,
        returncode=1,
        applied=["a\x1b[31m.py"],
        applied_turns=1,
    )
    assert "\x1b" not in text


def test_a_stop_line_escapes_model_text() -> None:
    text = _say(
        TerminationCause.REPLY_REFUSED,
        error="bad \x1b[31m reply‮",
        hint="safety",
    )
    assert "\x1b" not in text and "‮" not in text


# ------------------------------------------------- scripted fake-server loops


def _loop_workspace(
    tmp_path: Path, fake_model_server: Any, turns: list[dict[str, Any]]
) -> Path:
    scenario = Scenario.from_dict(
        {"turns": turns + [{"reply": {"kind": "text", "content": "Done."}}] * 4}
    )
    server = fake_model_server(scenario)
    ws = _repo(tmp_path, server.base_url)
    (ws / ".ract").mkdir(exist_ok=True)
    (ws / ".ract" / "backlog.json").write_text(
        json.dumps({"milestones": MILESTONES}), encoding="utf-8"
    )
    return ws


def _cli_loop(
    ws: Path,
    monkeypatch: pytest.MonkeyPatch,
    *extra: str,
) -> int:
    from ract import cli

    monkeypatch.setattr("ract.trust.confirm_loop", lambda *_a, **_kw: True)
    monkeypatch.chdir(ws)
    return cli.main(
        [
            "run",
            "--config",
            str(ws / "ract.yaml"),
            "--loop",
            "--yolo",
            *extra,
            "fix add",
        ]
    )


def _text(content: str, **extra: Any) -> dict[str, Any]:
    return {"reply": {"kind": "text", "content": content, **extra}}


def test_a_loop_that_finishes_names_where_the_work_is(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from ract import cli

    config = _config(tmp_path)

    class Controller:
        test_command = ["-m", "pytest", "-q"]

        def __init__(self, *_a: Any, **_kw: Any) -> None:
            pass

        def run(self, _intent: str) -> LoopResult:
            return _result(TerminationCause.COMPLETE, "All milestones completed.")

        def write_report(self, _result: LoopResult) -> Path:
            return tmp_path / "loop_report.json"

    monkeypatch.setattr("ract.loop_controller.LoopController", Controller)
    monkeypatch.setattr("ract.trust.confirm_loop", lambda *_a, **_kw: True)
    code = cli.main(["run", "--config", str(config), "--loop", "--yolo", "do it"])
    out = capsys.readouterr().out
    assert code == 0
    assert "stopped: the goal is done" in out
    assert "next: the work is in" in out and "git diff" in out
    assert out.index("next:") < out.index("loop report written to")


def test_a_loop_whose_plan_is_unusable_says_planning_failed(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _loop_workspace(tmp_path, fake_model_server, [_text("not a plan at all")] * 6)
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    out = seen.out
    assert code == 7, out + seen.err
    assert "stopped: planning failed" in out
    assert "next: check that the model can produce a" in out
    assert "agent.step_tools" not in out
    assert out.index("next:") < out.index("loop report written to")


def test_a_loop_at_its_iteration_limit_names_the_flag(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    turns = [_text(json.dumps(WRITES)), _text(FIXED)] * 2
    ws = _loop_workspace(tmp_path, fake_model_server, turns)
    code = _cli_loop(ws, monkeypatch, "--max-iterations", "1")
    out = capsys.readouterr().out
    assert code == 4, out
    assert "iteration 1 of 1" in out
    assert "stopped: the iteration limit was reached" in out
    assert "--max-iterations" in out


def test_a_loop_that_runs_out_of_tokens_says_so(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _loop_workspace(tmp_path, fake_model_server, [_text(json.dumps(WRITES))] * 6)
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\ntoken_budget: 1\n", encoding="utf-8"
    )
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    # The step, not the plan, hit the budget: the loop's exit stays 1.
    assert code == 1, seen.out + seen.err
    flat = " ".join(seen.out.split())
    assert "stopped: the token budget for this run ran out" in flat
    assert "tests failed" not in flat
    assert "token_budget" in seen.out and "progress" not in seen.out


def test_a_loop_whose_plan_would_change_a_test_says_the_plan_guard_held_it(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    plan = {
        "assumption": "add() is wrong",
        "confidence": 0.8,
        "steps": [
            WRITES["steps"][0],
            {
                "action": "Update the add test in tests/test_calc.py",
                "provider_hint": "local",
                "expected_artifact": "tests/test_calc.py",
            },
        ],
    }
    ws = _loop_workspace(tmp_path, fake_model_server, [_text(json.dumps(plan))] * 6)
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    out = seen.out
    flat = " ".join(out.split())
    assert code == 8, out + seen.err
    assert "stopped: the plan guard held step 2" in flat
    assert "tests/test_calc.py" in flat
    assert "next: put new tests in a new test file" in flat
    assert "tests failed" not in flat and "REGRESSED" not in out
    assert "python -m pytest" not in flat
    assert (ws / "src" / "calc.py").read_text(encoding="utf-8") != FIXED
    assert "nothing was applied" in flat and "ract undo" not in flat


def test_a_loop_that_applied_a_file_then_was_held_lists_it_and_undo(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    held = {
        "assumption": "the test needs a case",
        "confidence": 0.8,
        "steps": [
            {
                "action": "Add a case to tests/test_calc.py",
                "provider_hint": "local",
                "expected_artifact": "tests/test_calc.py",
            }
        ],
    }
    turns = [_text(json.dumps(WRITES)), _text(FIXED), _text(json.dumps(held))] * 3
    ws = _loop_workspace(tmp_path, fake_model_server, turns)
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    flat = " ".join(seen.out.split())
    assert code == 8, seen.out + seen.err
    assert "stopped: the plan guard held" in flat
    assert "applied: src/calc.py to take them back: ract undo next:" in flat
    assert "rootknot" not in flat.split("applied:", 1)[1].split("next:", 1)[0]
    assert flat.count("next:") == 1
    assert "nothing was applied" not in flat


def test_a_loop_names_only_its_own_files_when_another_turn_came_between(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import threading

    from ract import loop_controller, undo_backup

    held = {
        "assumption": "the test needs a case",
        "confidence": 0.8,
        "steps": [
            {
                "action": "Add a case to tests/test_calc.py",
                "provider_hint": "local",
                "expected_artifact": "tests/test_calc.py",
            }
        ],
    }
    turns = [_text(json.dumps(WRITES)), _text(FIXED), _text(json.dumps(held))] * 3
    ws = _loop_workspace(tmp_path, fake_model_server, turns)
    real = loop_controller.run_ract
    calls: list[int] = []

    def outside_turn() -> None:
        with undo_backup.turn(ws) as backup:
            backup.save([ws / "other.txt"])
            (ws / "other.txt").write_text("not the loop's\n", encoding="utf-8")

    def run_then_another_session(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        calls.append(1)
        if len(calls) == 1:
            # A second session records a turn in the same project, in a
            # thread of its own so it does not share the loop's context.
            worker = threading.Thread(target=outside_turn)
            worker.start()
            worker.join()
        return result

    monkeypatch.setattr(loop_controller, "run_ract", run_then_another_session)
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    flat = " ".join(seen.out.split())
    assert code == 8, seen.out + seen.err
    shown = flat.split("applied:", 1)[1].split("next:", 1)[0]
    assert "src/calc.py" in shown and "other.txt" not in shown
    assert "newest turn first" in shown and "/undo list" in shown
    assert "times" not in shown
    assert flat.count("next:") == 1


def test_a_loop_whose_tests_fail_still_says_the_tests_failed(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    broken = "def add(a, b):\n    return a - b\n\n\ndef sub(a, b):\n    return a - b\n"
    turns = [_text(json.dumps(WRITES)), _text(broken)] * 3
    ws = _loop_workspace(tmp_path, fake_model_server, turns)
    code = _cli_loop(ws, monkeypatch)
    seen = capsys.readouterr()
    flat = " ".join(seen.out.split())
    assert code == 1, seen.out + seen.err
    assert "stopped: the tests failed" in flat
    assert "plan guard" not in flat


def test_a_slow_fake_server_reply_prints_the_heartbeat_in_a_loop(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("ract.loop_controller.HEARTBEAT_SECONDS", 0.2)
    turns = [_text(json.dumps(WRITES), first_byte_delay=1.0), _text(FIXED)] * 2
    ws = _loop_workspace(tmp_path, fake_model_server, turns)
    _cli_loop(ws, monkeypatch)
    out = capsys.readouterr().out
    assert re.search(r"^  \.\.\. waiting on model \(\d+ s\)$", out, re.M), out
