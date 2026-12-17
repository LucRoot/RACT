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
    assert status["m2"] != "done"
