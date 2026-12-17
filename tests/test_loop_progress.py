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

from ract.core.loop import TerminationCause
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
    TerminationCause.PLANNING_FAILED: ("agent.step_tools", "plan"),
    TerminationCause.REPLY_REFUSED: ("refused", "run again"),
    TerminationCause.REGRESSED: ("python -m pytest -q", "failed"),
    TerminationCause.PROVIDER_TIMEOUT: ("local", "did not answer"),
    TerminationCause.COMPLETE: ("proj", "done"),
    TerminationCause.PROVENANCE_FAILURE: ("next:", "stopped:"),
    TerminationCause.ASSUMPTION_BURST: ("next:", "stopped:"),
    TerminationCause.HANDSHAKE_BLOCKED: ("next:", "stopped:"),
    TerminationCause.PROMPT_DRIFT: ("next:", "stopped:"),
    TerminationCause.PROMPT_DIGEST_MISSING: ("next:", "stopped:"),
}


@pytest.mark.parametrize("cause", list(CASES), ids=lambda c: c.name)
def test_every_stop_has_a_reason_and_one_next_step(cause: TerminationCause) -> None:
    text = _say(cause)
    for word in CASES[cause]:
        assert word in text, text
    assert text.count("next:") == 1
    assert text.splitlines()[0].startswith("stopped:")


def test_planning_failed_says_what_to_check() -> None:
    text = _say(TerminationCause.PLANNING_FAILED)
    assert "plan" in text and "agent.step_tools" in text and "tools" in text


def test_reply_refused_says_what_was_refused() -> None:
    text = _say(
        TerminationCause.REPLY_REFUSED,
        error="The patch is malformed. Nothing was written.",
        hint="diff",
    )
    assert "the patch check" in text


def test_budget_by_iterations_names_the_flag() -> None:
    text = _say(TerminationCause.BUDGET_EXHAUSTED, "Reached max iterations (3).")
    assert "--max-iterations" in text


def test_budget_by_novelty_names_the_setting_and_the_flag() -> None:
    text = _say(
        TerminationCause.BUDGET_EXHAUSTED,
        "stopped by the novelty guard: 41 of 40 points",
    )
    assert "novelty_budget" in text and "--allow-novelty-overrun" in text


def test_budget_by_no_progress_says_so() -> None:
    text = _say(
        TerminationCause.BUDGET_EXHAUSTED,
        "Stopped after 3 iterations; no meaningful progress for 2 iterations.",
    )
    assert "progress" in text and "goal" in text


def test_regression_says_what_failed_and_the_test_command() -> None:
    text = _say(
        TerminationCause.REGRESSED,
        returncode=1,
        test_summary="1 failed, 3 passed\x1b[31m",
    )
    assert "1 failed, 3 passed" in text and "\x1b" not in text
    assert "python -m pytest -q" in text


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
    assert "next:" in out and "agent.step_tools" in out
    assert out.index("next:") < out.index("loop report written to")


def test_a_loop_at_its_iteration_limit_names_the_flag(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    answer = {
        "assumption": "a question",
        "confidence": 0.8,
        "steps": [
            {
                "action": "Explain add()",
                "provider_hint": "local",
                "expected_artifact": "",
            }
        ],
    }
    turns = [_text(json.dumps(answer)), _text("It adds.")] * 2
    ws = _loop_workspace(tmp_path, fake_model_server, turns)
    code = _cli_loop(ws, monkeypatch, "--max-iterations", "1")
    out = capsys.readouterr().out
    assert code in (1, 4), out
    assert "iteration 1 of 1" in out
    assert "stopped:" in out and "next:" in out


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
