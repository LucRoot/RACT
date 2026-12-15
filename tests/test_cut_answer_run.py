"""A cut-off answer under `ract run`, in a tool loop, and in the history.

`ract run` returns the failed-run exit code (1) for a cut answer, with the
partial shown and the plain words, on the read-tools path and without it.
A stop that is not a length cut keeps its own words. A cut final answer
after a tool turn is a cut answer. The partial is marked in the history line.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ract.executor.steps import CUT_ANSWER_WORDS, StepResult
from ract.manager import Step
from tests.fixtures.fake_model_server import Scenario
from tests.test_cut_answer_notice import ANSWER_PLAN
from tests.test_cut_answer_verdict import PARTIAL, WORDS
from tests.test_headless import _ract
from tests.test_session_turn import _repo


def _workspace(
    tmp_path: Path,
    fake_model_server: Any,
    turns: list[dict[str, Any]],
    *,
    agent: str = "",
) -> Path:
    scenario = Scenario.from_dict(
        {"turns": turns + [{"reply": {"kind": "text", "content": "Done."}}] * 3}
    )
    server = fake_model_server(scenario)
    ws = _repo(tmp_path, server.base_url)
    if agent:
        config = ws / "ract.yaml"
        config.write_text(
            config.read_text(encoding="utf-8") + "\nagent:\n" + agent,
            encoding="utf-8",
        )
    return ws


def _plan_then(reply: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {"reply": {"kind": "text", "content": ANSWER_PLAN}},
        {"reply": reply},
    ]


def _run(ws: Path) -> Any:
    return _ract(ws, "--config", "ract.yaml", "--yolo", "explain it")


@pytest.mark.parametrize("agent", ["", "  read_tools: false\n"])
def test_ract_run_with_a_cut_answer_exits_one_and_says_so(
    agent: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        _plan_then({"kind": "truncated", "content": PARTIAL}),
        agent=agent,
    )
    result = _run(ws)
    shown = result.stdout + result.stderr
    assert result.returncode == 1, shown
    assert WORDS in shown
    assert PARTIAL in shown


@pytest.mark.parametrize("agent", ["", "  read_tools: false\n"])
def test_ract_run_with_a_complete_answer_still_exits_zero(
    agent: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        _plan_then({"kind": "text", "content": "The module does one thing."}),
        agent=agent,
    )
    result = _run(ws)
    assert result.returncode == 0, result.stdout + result.stderr
    assert WORDS not in result.stdout + result.stderr


def test_a_cut_final_answer_after_a_tool_turn_is_a_cut_answer(
    tmp_path: Path, fake_model_server: Any
) -> None:
    call = json.dumps({"tool": "read_file", "arguments": {"path": "src/calc.py"}})
    turns = _plan_then({"kind": "text", "content": call}) + [
        {"reply": {"kind": "truncated", "content": PARTIAL}}
    ]
    ws = _workspace(tmp_path, fake_model_server, turns)
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    assert result.returncode == 1, result.stdout + result.stderr
    doc = json.loads(result.stdout)
    assert doc["verdict"].startswith("Not done")
    assert WORDS in doc["verdict"]
    assert PARTIAL in doc["final_text"]


def test_a_step_token_stop_after_a_cut_reply_keeps_its_own_words(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        _plan_then({"kind": "truncated", "content": PARTIAL}),
        agent="  max_tokens_per_step: 1\n",
    )
    result = _ract(ws, "-p", "explain it", "--output-format", "json")
    doc = json.loads(result.stdout)
    assert result.returncode == 1, result.stdout + result.stderr
    assert WORDS not in doc["verdict"]
    assert "max_tokens_per_step" in result.stdout + result.stderr


@pytest.mark.parametrize("agent", ["", "  read_tools: false\n"])
def test_a_sketch_with_a_cut_answer_fails_and_holds_nothing(
    agent: str, tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        _plan_then({"kind": "truncated", "content": PARTIAL}),
        agent=agent,
    )
    result = _ract(ws, "sketch", "--yolo", "explain it", "--config", "ract.yaml")
    shown = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 1, shown
    assert f"failed: {WORDS}" in shown
    assert "nothing is held" in shown
    assert "held:" not in shown


def test_a_sketch_with_a_complete_answer_is_unchanged(
    tmp_path: Path, fake_model_server: Any
) -> None:
    ws = _workspace(
        tmp_path,
        fake_model_server,
        _plan_then({"kind": "text", "content": "The module does one thing."}),
    )
    result = _ract(ws, "sketch", "--yolo", "explain it", "--config", "ract.yaml")
    shown = result.stdout + result.stderr
    assert result.returncode == 0, shown
    assert WORDS not in shown
    assert "changed no file" in shown


def test_the_loop_controller_ends_as_regressed_on_a_cut_answer(
    tmp_path: Path,
) -> None:
    from unittest.mock import patch

    from ract.core.loop import TerminationCause, outcome_for
    from ract.executor import ExecutionReport
    from ract.loop_controller import LoopController
    from ract.manager import Plan
    from ract.rooted import Rooted

    step = Step(action="explain", provider_hint="chat", expected_artifact="")
    cut = StepResult(
        step=step,
        raw_response={
            "choices": [{"message": {"content": PARTIAL}, "finish_reason": "length"}]
        },
        content=PARTIAL,
    )
    report = ExecutionReport(
        intent="x",
        step_results=[cut],
        assumptions=["ok"],
        provenance={},
        artifacts={},
        plan=Plan(assumption="ok", confidence=0.9, steps=[step]),
    )
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    controller = LoopController(config, max_iterations=3)
    with patch(
        "ract.loop_controller.run_ract",
        return_value=Rooted(value=report, assumption="ok", confidence=0.9),
    ):
        with patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")):
            result = controller.run("explain it", done_callback=lambda _it: True)
    assert result.final_decision == "regression"
    assert result.cause is TerminationCause.REGRESSED
    assert outcome_for(result.cause) == ("failed", 1)
    assert len(result.iterations) == 1
    assert result.iterations[0].report is None
    assert result.iterations[0].error == WORDS


def test_the_history_line_of_a_cut_answer_is_marked() -> None:
    step = Step(action="explain", provider_hint="", expected_artifact="")
    cut = StepResult(
        step=step,
        raw_response={
            "choices": [{"message": {"content": PARTIAL}, "finish_reason": "length"}]
        },
        content=PARTIAL,
    )
    whole = StepResult(
        step=step,
        raw_response={
            "choices": [{"message": {"content": PARTIAL}, "finish_reason": "stop"}]
        },
        content=PARTIAL,
    )
    assert CUT_ANSWER_WORDS == WORDS
    assert WORDS in cut.outcome()
    assert WORDS not in whole.outcome()
