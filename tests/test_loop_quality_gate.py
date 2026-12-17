"""What ends a loop for quality, and what it says.

A loop that plans to add features is not stopped for adding them. A loop
stops for quality only when its tests get worse. When it does stop on the
refactor ledger it names the ledger with numbers, never "the tests failed".
A stop block that lists applied files never says nothing was applied.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from ract.core.loop import TerminationCause
from ract.loop_controller import LoopController, stop_lines
from ract.loop_planner import Milestone
from ract.rooted import Rooted
from tests.fixtures.fake_model_server import Scenario
from tests.test_loop_controller import _make_report
from tests.test_loop_progress import _cli_loop, _text
from tests.test_session_turn import _repo

FEATURES = (
    "def add(a, b):\n    return a + b\n\n\n"
    "def sub(a, b):\n    return a - b\n\n\n"
    "def mul(a, b):\n    return a * b\n\n\n"
    "def div(a, b):\n    return a / b\n\n\n"
    "def _check(a, b):\n    if b == 0:\n        raise ValueError('zero')\n"
    "    if a == b:\n        return 1\n    return 0\n\n\n"
    "def _clamp(a, low, high):\n    if a < low:\n        return low\n"
    "    if a > high:\n        return high\n    return a\n"
)
WRITES = {
    "assumption": "add the calculator features",
    "confidence": 0.8,
    "steps": [
        {
            "action": "Write src/calc.py with add, sub, mul, div, neg, square",
            "provider_hint": "local",
            "expected_artifact": "src/calc.py",
        }
    ],
}
PLAN = [
    {"id": "m1", "description": "Add the features", "acceptance": "tests pass"},
    {"id": "m2", "description": "Document them", "acceptance": "a README"},
]


def _config(tmp_path: Path) -> Path:
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    return config


def _ok(report: Any) -> Rooted[Any]:
    return Rooted(value=report, assumption="ok", confidence=0.9)


def _writes(project: Path) -> Any:
    """A run_ract stand-in that writes eight new lines during the run."""

    def run(*_a: Any, **_kw: Any) -> Rooted[Any]:
        return _ok(_make_report({"src/foo.py": "# code\n" * 8}, project_dir=project))

    return run


def _workspace(
    tmp_path: Path, fake_model_server: Any, turns: list[dict[str, Any]], *, plan: bool
) -> Path:
    scenario = Scenario.from_dict(
        {"turns": turns + [{"reply": {"kind": "text", "content": "Done."}}] * 4}
    )
    ws = _repo(tmp_path, fake_model_server(scenario).base_url)
    if plan:
        (ws / ".ract").mkdir(exist_ok=True)
        (ws / ".ract" / "backlog.json").write_text(
            json.dumps({"milestones": PLAN}), encoding="utf-8"
        )
    return ws


def test_a_loop_on_its_saved_plan_is_not_stopped_for_adding_features(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    turns = [_text(json.dumps(WRITES)), _text(FEATURES)] * 3
    ws = _workspace(tmp_path, fake_model_server, turns, plan=True)
    code = _cli_loop(ws, monkeypatch, "--max-iterations", "1")
    out = capsys.readouterr().out
    flat = " ".join(out.split())
    assert (ws / "src" / "calc.py").read_text(encoding="utf-8") == FEATURES
    assert "stopped: refactor tax" not in flat
    assert "the work got worse" not in flat and "tests failed" not in flat
    assert "stopped: the iteration limit was reached" in flat
    assert code == 0 or "REGRESSED" not in out, out
    report = json.loads((ws / ".ract" / "loop_report.json").read_text("utf-8"))
    reflection = report["iterations"][0]["reflection"]
    assert "refactor tax" in reflection and "more than 3 to 1" in reflection
    assert any("refactor tax" in note for note in report["notes"])


def test_a_loop_without_a_plan_names_the_refactor_tax_with_numbers(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    turns = [_text("no plan here"), _text(json.dumps(WRITES)), _text(FEATURES)] * 3
    ws = _workspace(tmp_path, fake_model_server, turns, plan=False)
    code = _cli_loop(ws, monkeypatch, "--max-iterations", "1")
    out = capsys.readouterr().out
    flat = " ".join(out.split())
    assert code == 1, out
    assert "the loop runs without milestones" in flat
    assert "stopped: refactor tax: added " in flat
    assert " lines, kept " in flat and "(more than 3 to 1)" in flat
    assert (
        "next: pass --allow-debt for a feature that only adds code, "
        "or refactor as you add" in flat
    )
    assert "tests failed" not in flat and "run python" not in flat
    assert "the work got worse" not in flat
    assert all(len(line) <= 40 for line in out.splitlines() if "stopped" in line)


def test_a_refactor_tax_stop_block_fits_forty_columns(tmp_path: Path) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    with (
        patch("ract.loop_controller.run_ract", side_effect=_writes(tmp_path)),
        patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")),
    ):
        result = controller.run("add a feature")
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="x"
    )
    flat = " ".join(" ".join(lines).split())
    assert result.cause is TerminationCause.REGRESSED
    assert "stopped: refactor tax: added 8 lines, kept 0" in flat
    assert "(more than 3 to 1)" in flat
    assert all(len(line) <= 40 for line in lines)
    assert sum(1 for line in lines if line.startswith("next:")) == 1


def test_fewer_passing_tests_than_the_last_iteration_stops_the_loop(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=3)
    first = _make_report({"src/a.py": "a = 1\n"}, project_dir=tmp_path)
    second = _make_report({"src/a.py": "a = 2\n"}, project_dir=tmp_path)
    with (
        patch(
            "ract.loop_controller.run_ract",
            side_effect=[_ok(first), _ok(second)],
        ),
        patch.object(
            controller,
            "_run_tests",
            side_effect=[(0, "2 passed in 0.1s", ""), (0, "1 passed in 0.1s", "")],
        ),
        patch.object(controller, "_compute_quality_score", return_value=0.5),
    ):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REGRESSED
    assert len(result.iterations) == 2
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="x"
    )
    flat = " ".join(" ".join(lines).split())
    assert "stopped: the tests failed" in flat
    assert "refactor tax" not in flat


def test_a_dip_in_the_quality_score_alone_does_not_stop_the_loop(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=2)
    first = _make_report({"src/a.py": "a = 1\n"}, project_dir=tmp_path)
    second = _make_report({"src/a.py": "a = 2\n"}, project_dir=tmp_path)
    with (
        patch(
            "ract.loop_controller.run_ract",
            side_effect=[_ok(first), _ok(second)],
        ),
        patch.object(controller, "_run_tests", return_value=(0, "2 passed", "")),
        patch.object(controller, "_compute_quality_score", side_effect=[0.9, 0.4]),
    ):
        result = controller.run("add a feature")
    assert [it.decision for it in result.iterations] == ["continue", "stop"]
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED


def test_a_score_under_the_floor_alone_does_not_stop_the_loop(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1, quality_floor=0.99)
    report = _make_report({"src/a.py": "a = 1\n"}, project_dir=tmp_path)
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok(report)),
        patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")),
    ):
        result = controller.run("add a feature")
    assert result.final_decision == "stop"
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED


def test_a_test_that_passed_and_now_fails_still_stops_as_the_tests_failed(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=3)
    report = _make_report({"src/a.py": "a = 1\n"}, project_dir=tmp_path)
    with (
        patch("ract.loop_controller.run_ract", return_value=_ok(report)),
        patch.object(
            controller,
            "_run_tests",
            side_effect=[(0, "2 passed", ""), (1, "1 failed, 1 passed", "")],
        ),
    ):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REGRESSED
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="x"
    )
    assert "stopped: the tests failed" in " ".join(lines)


def test_the_plan_milestones_are_what_turns_the_tax_into_a_note(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=1)
    controller.backlog = [Milestone(id="m1", description="Add", acceptance="a")]
    with (
        patch("ract.loop_controller.run_ract", side_effect=_writes(tmp_path)),
        patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")),
    ):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED
    assert "refactor tax: added 8 lines, kept 0" in result.iterations[0].reflection


# ------------------------------------------- whose plan may lift the tax


def _git(project: Path, *args: str) -> None:
    import subprocess

    subprocess.run(
        ["git", "-c", "user.name=d", "-c", "user.email=d@example.invalid", *args],
        cwd=project,
        check=True,
        capture_output=True,
    )


def _project_with_backlog(tmp_path: Path, *, tracked: bool) -> LoopController:
    from ract.loop_planner import LoopPlanner

    config = _config(tmp_path)
    _git(tmp_path, "init", "-q")
    (tmp_path / ".ract").mkdir()
    (tmp_path / ".ract" / "backlog.json").write_text(
        json.dumps({"milestones": PLAN}), encoding="utf-8"
    )
    if tracked:
        _git(tmp_path, "add", "-f", ".ract/backlog.json", "ract.yaml")
    else:
        _git(tmp_path, "add", "ract.yaml")
    _git(tmp_path, "commit", "-q", "-m", "c")
    return LoopController(config, max_iterations=1, planner=LoopPlanner(config))


def _run_adding(controller: LoopController, tmp_path: Path) -> Any:
    with (
        patch("ract.loop_controller.run_ract", side_effect=_writes(tmp_path)),
        patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")),
    ):
        return controller.run("add a feature")


def test_a_resumed_plan_the_repository_ships_keeps_the_refactor_tax(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = _project_with_backlog(tmp_path, tracked=True)
    result = _run_adding(controller, tmp_path)
    out = " ".join(capsys.readouterr().out.split())
    assert "refactor tax kept: .ract/backlog.json is part of the repository" in out
    assert "refactor tax allowed" not in out
    assert result.cause is TerminationCause.REGRESSED
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="x"
    )
    flat = " ".join(" ".join(lines).split())
    assert "stopped: refactor tax: added 8 lines, kept 0" in flat


def test_a_resumed_plan_the_repository_does_not_ship_allows_the_tax(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = _project_with_backlog(tmp_path, tracked=False)
    result = _run_adding(controller, tmp_path)
    out = capsys.readouterr().out
    assert "refactor tax allowed: the loop follows" in out
    assert "refactor tax kept" not in out
    assert all(len(x) <= 40 for x in out.splitlines() if "tax" in x)
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED


def test_a_plan_made_by_this_run_allows_the_tax(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.loop_planner import LoopPlanner

    config = _config(tmp_path)
    planner = LoopPlanner(config)
    controller = LoopController(config, max_iterations=1, planner=planner)
    made = Rooted(
        value=[Milestone(id="m1", description="Add", acceptance="a")],
        assumption="x",
        confidence=0.9,
    )
    with patch.object(planner, "generate_backlog", return_value=made):
        result = _run_adding(controller, tmp_path)
    assert "refactor tax allowed: the loop follows" in capsys.readouterr().out
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED


def test_when_git_cannot_run_a_resumed_plan_keeps_the_tax(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    controller = _project_with_backlog(tmp_path, tracked=False)
    with patch("ract.git_run.run_git", side_effect=OSError("no git")):
        result = _run_adding(controller, tmp_path)
    assert "refactor tax kept: .ract/backlog.json" in capsys.readouterr().out
    assert result.cause is TerminationCause.REGRESSED
