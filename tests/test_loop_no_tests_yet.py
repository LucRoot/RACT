"""A loop on a project with no tests yet is not a failed loop.

pytest exits 5 when it collects no tests. On an empty project the first
milestone often writes only package files, so that run says nothing about the
work. The loop reads the exit code (never the words): exit 5 from pytest is
"no tests yet", not a failure, so it neither repairs nor stops the loop, the
milestone is judged on its own acceptance, and the screen and the report say
"none yet". Tests that were passing and are now not collected did get worse.
Exit 1 (a test failed) and exits 2, 3 and 4 (errors) are failures as before.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from ract.core.loop import TerminationCause
from ract.loop_controller import LoopController, LoopIteration, stop_lines
from ract.loop_planner import Milestone
from ract.rooted import Rooted
from tests.fixtures.fake_model_server import Scenario
from tests.test_loop_controller import _make_report
from tests.test_loop_progress import _cli_loop, _config
from tests.test_step_tools_wired import _calls, _text
from tests.ux import run_baseline as rb

NONE_YET = "no tests ran in 0.40s"


def _iteration(code: int | None, summary: str = "") -> LoopIteration:
    return LoopIteration(
        index=1,
        intent="i",
        report=_make_report({}),
        test_returncode=code,
        test_summary=summary,
        test_output="out",
        quality_score=0.5,
        reflection="r",
        decision="pending",
    )


def _controller(tmp_path: Path, **kw: Any) -> LoopController:
    controller = LoopController(_config(tmp_path), **kw)
    controller.repair_attempts_remaining = 0
    return controller


# ------------------------------------------------------------ the decision


@pytest.mark.parametrize(
    ("code", "expected"),
    [(0, "continue"), (1, "regression"), (2, "regression"), (5, "continue")],
)
def test_the_decision_by_pytest_exit_code(
    tmp_path: Path, code: int, expected: str
) -> None:
    controller = _controller(tmp_path, max_iterations=5)
    assert controller._decide(_iteration(code), 0, None, None) == expected


@pytest.mark.parametrize("code", [3, 4])
def test_internal_and_usage_errors_are_failures(tmp_path: Path, code: int) -> None:
    controller = _controller(tmp_path, max_iterations=5)
    assert controller._decide(_iteration(code), 0, None, None) == "regression"


def test_exit_5_from_a_runner_that_is_not_pytest_keeps_today_behaviour(
    tmp_path: Path,
) -> None:
    controller = _controller(
        tmp_path, max_iterations=5, test_command=["-m", "unittest", "-q"]
    )
    assert controller._decide(_iteration(5), 0, None, None) == "regression"


def test_a_repair_is_not_attempted_for_no_tests_yet(tmp_path: Path) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=5)
    controller.repair_attempts_remaining = 3
    with patch.object(controller, "_attempt_repair") as repair:
        decision = controller._decide(_iteration(5, NONE_YET), 0, None, None)
    assert decision == "continue"
    repair.assert_not_called()


def test_exit_5_after_passing_tests_is_worse(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    earlier = _iteration(0, "2 passed in 0.1s")
    assert controller._fewer_tests(NONE_YET, 5, [earlier]) == (2, 0)
    # An earlier run that had none yet does not count as a baseline.
    none_yet = _iteration(5, NONE_YET)
    assert controller._fewer_tests(NONE_YET, 5, [none_yet]) is None
    assert controller._fewer_tests(NONE_YET, 5, [earlier, none_yet]) == (2, 0)
    # Not pytest: the same words are not read as zero passing tests.
    other = _controller(tmp_path, test_command=["-m", "unittest"])
    assert other._fewer_tests(NONE_YET, 5, [earlier]) is None


def test_the_reflection_says_none_yet(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    text = controller._reflect(1, None, 5, 0.5, None)
    assert "tests: none yet (pytest collected no tests)" in text
    assert "failed" not in text
    assert "tests failed" in controller._reflect(1, None, 1, 0.5, None)
    assert "tests passed" in controller._reflect(1, None, 0, 0.5, None)


# ------------------------------------------------------ the words of a stop


def _stop(result_code: int | None, **kw: Any) -> list[str]:
    from ract.loop_controller import LoopResult

    last = LoopIteration(
        index=2,
        intent="i",
        report=None,
        test_returncode=result_code,
        test_summary=kw.pop("summary", NONE_YET),
        test_output="",
        quality_score=0.0,
        reflection="r",
        decision="regression",
        tests_fewer=kw.pop("fewer", None),
    )
    result = LoopResult(
        iterations=[last],
        final_decision="regression",
        summary="s",
        handshake_milestones=[],
        cause=TerminationCause.REGRESSED,
    )
    lines = stop_lines(
        result,
        project_dir=Path("proj"),
        test_command=kw.pop("command", ["-m", "pytest", "-q"]),
        provider="local",
    )
    assert all(len(line) <= 40 for line in lines), lines
    return lines


def test_a_real_test_failure_still_stops_as_the_tests_failed() -> None:
    flat = " ".join(" ".join(_stop(1, summary="1 failed in 0.1s")).split())
    assert "stopped: the tests failed" in flat


def test_tests_that_vanished_stop_as_worse_and_never_as_failed() -> None:
    flat = " ".join(" ".join(_stop(5, fewer=(2, 0))).split())
    assert "the tests got worse" in flat
    assert "none collected now, 2 before" in flat
    assert "failed" not in flat


def test_a_stop_for_another_reason_does_not_call_none_yet_a_failure() -> None:
    flat = " ".join(" ".join(_stop(5)).split())
    assert "tests failed" not in flat


def test_fewer_tests_with_a_runner_that_is_not_pytest_keeps_the_old_words() -> None:
    flat = " ".join(
        " ".join(
            _stop(1, summary="1 failed", fewer=(3, 1), command=["-m", "unittest"])
        ).split()
    )
    assert "the tests failed" in flat and "fewer tests pass: 1 now, 3 before" in flat


# ------------------------------------------------- a scripted loop, in steps


def _ok() -> Rooted[Any]:
    return Rooted(value=_make_report({}), assumption="ok", confidence=0.9)


def test_tests_gone_after_passing_stop_the_loop_as_worse(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=3)
    controller.repair_attempts_remaining = 0
    runs = iter([(0, "2 passed in 0.1s", ""), (5, NONE_YET, "")])
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", side_effect=lambda: next(runs)),
    ):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REGRESSED
    assert len(result.iterations) == 2
    assert result.iterations[-1].tests_fewer == (2, 0)
    flat = " ".join(capsys.readouterr().out.split())
    assert "tests: none yet" in flat


def test_no_tests_yet_does_not_end_the_loop_and_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=2)
    controller.repair_attempts_remaining = 3
    controller.backlog = [
        Milestone(id="m1", description="Create src", acceptance="a"),
        Milestone(id="m2", description="Add more", acceptance="b"),
    ]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(5, NONE_YET, "")),
    ):
        result = controller.run("add a feature")
    assert result.cause is not TerminationCause.REGRESSED
    assert result.iterations[0].decision == "continue"
    assert controller.backlog[0].status == "done"
    out = capsys.readouterr().out
    assert "tests: none yet" in out
    assert all(len(line) <= 40 for line in out.splitlines() if "tests:" in line)
    path = controller.write_report(result, tmp_path / "report.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert all(it["no_tests_yet"] is True for it in data["iterations"])
    assert "none yet" in data["iterations"][0]["reflection"]
    from ract import run_reporter

    assert "tests=none yet" in run_reporter.render_markdown(data)


# ------------------------------------- a milestone that needs tests (oracle)


def _verdict(
    tmp_path: Path, description: str, acceptance: str, *, none_yet: bool
) -> str:
    from ract.milestone_oracle import MilestoneContext, MilestoneOracle

    context = MilestoneContext(
        milestone=Milestone(id="m", description=description, acceptance=acceptance),
        report=_make_report({}),
        test_returncode=None,
        project_dir=tmp_path,
        no_tests_yet=none_yet,
    )
    rooted = MilestoneOracle().evaluate({"milestone_context": context})
    return rooted.unwrap().verdict


def test_a_test_file_that_collects_nothing_does_not_finish_a_tests_milestone(
    tmp_path: Path,
) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_add.py").write_text(
        "def helper():\n    return 1\n", encoding="utf-8"
    )
    assert _verdict(tmp_path, "Add tests", "tests for add pass", none_yet=True) == (
        "retry"
    )
    # The same milestone is judged as before when tests were collected.
    assert _verdict(tmp_path, "Add tests", "tests for add pass", none_yet=False) == (
        "proceed"
    )


def test_the_retry_says_why_in_plain_words(tmp_path: Path) -> None:
    from ract.milestone_oracle import MilestoneContext, MilestoneOracle

    context = MilestoneContext(
        milestone=Milestone(id="m", description="Run the Suite", acceptance="a"),
        report=_make_report({}),
        test_returncode=None,
        project_dir=tmp_path,
        no_tests_yet=True,
    )
    verdict = MilestoneOracle().evaluate({"milestone_context": context}).unwrap()
    assert verdict.verdict == "retry"
    assert verdict.reason == (
        "the milestone needs passing tests, but pytest collected none"
    )


@pytest.mark.parametrize(
    "text",
    [
        "tests/test_add.py passes",
        "test_add.py passes",
        "add_test.py passes",
        "tests/helpers.py exists",
        "testing add",
        "add is tested",
        "unittest cases for add",
        "coverage above 80%",
        "the specs pass",
        "unit-tests for add",
        "a test-suite for add",
        "TDD for add",
    ],
)
def test_a_milestone_about_tests_stays_open_with_no_tests_yet(
    tmp_path: Path, text: str
) -> None:
    assert _verdict(tmp_path, text, "done when it is", none_yet=True) == "retry"
    assert _verdict(tmp_path, "Do it", text, none_yet=True) == "retry"


@pytest.mark.parametrize(
    "description",
    [
        "Create the package folders",
        "Create src/ and tests/",
        "src/ and tests/ exist",
        "create the tests folder",
        "tests/__init__.py exists",
        "create src/__init__.py and tests/__init__.py",
        "tests/conftest.py exists",
        "tests/unit/__init__.py exists",
    ],
)
def test_a_milestone_that_does_not_ask_for_tests_is_done_with_no_tests_yet(
    tmp_path: Path, description: str
) -> None:
    for word in description.split():  # a file the text names exists already
        if word.endswith(".py"):
            (tmp_path / word).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / word).write_text("", encoding="utf-8")
    assert _verdict(tmp_path, description, "the folders exist", none_yet=True) == (
        "proceed"
    )


def test_a_loop_does_not_mark_a_tests_milestone_done_on_exit_5(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=3)
    controller.backlog = [
        Milestone(id="m1", description="Add tests", acceptance="tests for add pass"),
    ]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(5, NONE_YET, "")),
    ):
        controller.run("add a feature")
    assert controller.backlog[0].status == "open"


# ------------------------------------------------ complete with no tests


def test_a_loop_is_not_complete_while_its_goal_wants_tests_and_none_ran(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=2)
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(5, NONE_YET, "")),
    ):
        result = controller.run("add tests for add", done_callback=lambda _i: True)
    assert result.cause is not TerminationCause.COMPLETE
    assert len(result.iterations) == 2


def test_a_milestone_that_wants_tests_blocks_complete_too(tmp_path: Path) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=2)
    controller.backlog = [
        Milestone(id="m1", description="Create src", acceptance="a"),
        Milestone(id="m2", description="Add tests", acceptance="b"),
    ]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(5, NONE_YET, "")),
    ):
        result = controller.run("add a feature", done_callback=lambda _i: True)
    assert result.cause is not TerminationCause.COMPLETE


def test_a_loop_that_wants_no_tests_may_complete_with_none_yet(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=2)
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(5, NONE_YET, "")),
    ):
        result = controller.run("add a feature", done_callback=lambda _i: True)
    assert result.cause is TerminationCause.COMPLETE


# --------------------------------------- a milestone finished at the limit


def test_a_milestone_finished_in_the_last_iteration_is_kept(tmp_path: Path) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    controller.backlog = [
        Milestone(id="m1", description="Create src", acceptance="a"),
        Milestone(id="m2", description="Add more", acceptance="b"),
    ]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
    ):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED
    assert [m.status for m in controller.backlog] == ["done", "open"]


def test_a_failed_last_iteration_marks_nothing_done(tmp_path: Path) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    controller.repair_attempts_remaining = 0
    controller.backlog = [Milestone(id="m1", description="Create src", acceptance="a")]
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok()),
        patch.object(controller, "_run_tests", return_value=(1, "1 failed", "")),
    ):
        controller.run("add a feature")
    assert controller.backlog[0].status == "open"


# ------------------------------------------------------ the loop memory


def test_the_loop_memory_says_none_yet_not_false(tmp_path: Path) -> None:
    controller = _controller(tmp_path)
    memory = controller._augment_intent("go", [_iteration(5, NONE_YET)], None)
    assert "tests_passed=none yet" in memory
    assert "tests_passed=False" not in memory
    failed = controller._augment_intent("go", [_iteration(1, "1 failed")], None)
    assert "tests_passed=False" in failed


# --------------------------------------------- the real loop, a fake model


def _empty_project(tmp_path: Path, fake_model_server: Any) -> Path:
    ws = rb._workspace(tmp_path, "empty", git=True, files={"README.md": "# demo\n"})
    plan = {
        "assumption": "the package folders are missing.",
        "confidence": 0.9,
        "steps": [
            {
                "action": "Create src/__init__.py",
                "provider_hint": "local",
                "expected_artifact": "src/__init__.py",
            }
        ],
    }
    write = _calls(
        (
            "write_file",
            {"path": "src/__init__.py", "content": "# the package\n", "create": True},
        )
    )
    turns = [
        _text(json.dumps(plan)),
        write,
        {**_text(json.dumps({"final": "done."})), "repeat": True},
    ]
    server = fake_model_server(
        Scenario.from_dict({"name": "no_tests_yet", "turns": turns})
    )
    rb._configure(ws, server.base_url, "fake-coder")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    (ws / ".ract").mkdir(exist_ok=True)
    (ws / ".ract" / "backlog.json").write_text(
        json.dumps(
            {
                "milestones": [
                    {
                        "id": "m1",
                        "description": "Create the src package",
                        "acceptance": "src/__init__.py exists",
                    },
                    {
                        "id": "m2",
                        "description": "Document the project",
                        "acceptance": "a README",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    return ws


def test_the_last_iteration_of_an_empty_project_loop_keeps_its_milestone(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _empty_project(tmp_path, fake_model_server)
    _cli_loop(ws, monkeypatch, "--max-iterations", "1")
    seen = capsys.readouterr()
    assert "the tests failed" not in " ".join(seen.out.split())
    saved = json.loads((ws / ".ract" / "backlog.json").read_text(encoding="utf-8"))
    status = {m["id"]: m.get("status") for m in saved["milestones"]}
    assert status["m1"] == "done", (saved, seen.out)
    assert status["m2"] != "done"


def test_a_loop_on_an_empty_project_marks_the_milestone_done(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _empty_project(tmp_path, fake_model_server)
    _cli_loop(ws, monkeypatch, "--max-iterations", "2")
    seen = capsys.readouterr()
    flat = " ".join(seen.out.split())
    assert (ws / "src" / "__init__.py").is_file(), seen.out + seen.err
    assert "no tests ran" not in flat or "none yet" in flat
    assert "the tests failed" not in flat and "REGRESSED" not in seen.out
    assert "tests: none yet" in flat, seen.out + seen.err
    saved = json.loads((ws / ".ract" / "backlog.json").read_text(encoding="utf-8"))
    status = {m["id"]: m.get("status") for m in saved["milestones"]}
    assert status["m1"] == "done", (saved, seen.out)


@pytest.mark.parametrize(
    "text",
    [
        "a" * 100_000,
        "a_" * 50_000,
        "tests/" + "a" * 100_000,
        "tests\\" * 20_000,
    ],
)
def test_a_very_long_milestone_text_is_judged_quickly(text: str) -> None:
    # Milestone text comes from the model: a long one must never stall the loop.
    import time

    from ract.milestone_oracle import mentions_tests

    started = time.perf_counter()
    mentions_tests(text)
    assert time.perf_counter() - started < 1.0
