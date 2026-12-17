"""A loop whose model is cut off while it thinks stops as planning failed.

A thinking model can spend its whole reply on reasoning and be cut by the
provider's own output limit (finish_reason=length) before any plan. That
is a planning failure, not worse tests: the loop stops with exit 7, says the
model hit its output limit while thinking, and says what the user can do.
When the request for milestones is cut the same way, the loop says no plan
was made before iteration 1.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.fixtures.fake_model_server import Scenario
from tests.ux import run_baseline as rb

THOUGHT = "Let me think about the plan for this calculator. " * 80
GOAL = "Build a calculator package in src/ with a tests file for each operation"


def _cut_project(tmp_path: Path, fake_model_server: Any) -> Path:
    ws = rb._workspace(tmp_path, "cut", git=True, files={"README.md": "# demo\n"})
    cut = {
        "reply": {
            "kind": "text",
            "content": '{"milestones": [',
            "reasoning": THOUGHT,
            "finish_reason": "length",
        },
        "repeat": True,
    }
    server = fake_model_server(Scenario.from_dict({"name": "cut", "turns": [cut]}))
    rb._configure(ws, server.base_url, "fake-coder")
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "\nagent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    return ws


def _run(ws: Path, monkeypatch: pytest.MonkeyPatch) -> int:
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
            "--max-iterations",
            "3",
            GOAL,
        ]
    )


def test_a_cut_plan_stops_the_loop_as_planning_failed(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ws = _cut_project(tmp_path, fake_model_server)
    code = _run(ws, monkeypatch)
    seen = capsys.readouterr()
    flat = " ".join((seen.out + seen.err).split())
    assert code == 7, seen.out + seen.err
    assert "REGRESSED" not in flat and "regression" not in flat
    assert "the tests failed" not in flat
    # Before iteration 1: the milestone request was cut, and the loop says so.
    assert "no plan was made" in flat
    assert flat.index("no plan was made") < flat.index("iteration 1")
    # The stop block names the cut and what can help.
    assert (
        "stopped: planning failed; the model hit its output limit while thinking"
        in (flat)
    ), seen.out
    assert "characters of reasoning)" in flat.split("stopped:")[1]
    assert "a model that thinks less" in flat.split("stopped:")[1]
    # One piece of advice, true for a hosted provider: no doubled max_tokens line.
    assert "set max_tokens in that provider's block" not in flat
    assert "Remove or raise" not in flat
    assert "the provider's own" in flat


def _iteration_cut(reasoning: int) -> Any:
    from ract.loop_controller import LoopIteration
    from ract.manager import PLAN_CUT_HINT

    spent = (
        f" It had already produced {reasoning} characters of reasoning."
        if reasoning
        else ""
    )
    return LoopIteration(
        index=1,
        intent="go",
        report=None,
        test_returncode=None,
        test_summary="",
        test_output="",
        quality_score=0.0,
        reflection="",
        decision="stop",
        error=(
            "Planning failed: Could not parse JSON plan from model response. "
            "The model hit its output limit (finish_reason=length) before "
            f"finishing the JSON plan.{spent}"
        ),
        hint=PLAN_CUT_HINT,
    )


@pytest.mark.parametrize("reasoning", [3871, 0])
def test_the_stop_block_names_a_cut_plan(tmp_path: Path, reasoning: int) -> None:
    from ract.core.loop import TerminationCause
    from ract.loop_controller import LoopResult, stop_lines

    result = LoopResult(
        final_decision="stop",
        iterations=[_iteration_cut(reasoning)],
        summary="",
        handshake_milestones=[],
        cause=TerminationCause.PLANNING_FAILED,
    )
    lines = stop_lines(
        result, project_dir=tmp_path, test_command=["-m", "pytest"], provider="p"
    )
    text = " ".join(" ".join(lines).split())
    assert all(len(line) <= 40 for line in lines), lines
    if reasoning:
        assert "output limit while thinking (3871 characters of reasoning)" in text
    else:
        assert "output limit before the plan was whole" in text
        assert "thinking" not in text
    assert "next:" in text and "a model that thinks less" in text


def test_a_cut_plan_is_still_a_planning_failure(tmp_path: Path) -> None:
    from ract.loop_controller import LoopController
    from ract.manager import PLAN_CUT_HINT, PLAN_UNUSABLE_HINTS

    assert PLAN_CUT_HINT in PLAN_UNUSABLE_HINTS
    assert LoopController._planning_failed(_iteration_cut(10))


def test_the_cut_advice_says_whose_limit_it_is() -> None:
    from ract.model_output import describe_output_problem

    raw = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {"content": "{", "reasoning": "x" * 50},
            }
        ]
    }
    text = describe_output_problem(raw, wanted="JSON plan")
    assert "It had already produced 50 characters of reasoning." in text
    assert "Remove or raise" not in text
    assert "max_tokens" in text and "the provider's own" in text
    assert "api.anthropic.com" in text and "llama-server" in text
    assert "a model that thinks less" in text
