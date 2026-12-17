"""A stop block that lists applied files never says nothing was applied.

The step's own error says "Nothing was applied to your files." That is true
for the step that failed, but the loop's block also lists files an earlier
step or iteration applied. The block then says which step did not apply.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

from ract.core.loop import TerminationCause
from ract.loop_controller import LoopController, LoopResult, stop_lines
from ract.rooted import Rooted
from tests.test_loop_controller import _make_report
from tests.test_loop_progress import _result

SENTENCE = "Nothing was applied to your files."


def _refused(applied: list[str]) -> LoopResult:
    return _result(
        TerminationCause.REPLY_REFUSED,
        "reply refused by the safety guard: Step 2 fails: no. " + SENTENCE,
        error="Step 2 fails: the reply was unsafe. " + SENTENCE,
        hint="safety",
        applied=applied,
        applied_turns=1,
    )


def _lines(result: LoopResult) -> list[str]:
    return stop_lines(
        result,
        project_dir=Path("proj"),
        test_command=["-m", "pytest"],
        provider="x",
    )


def test_a_stop_with_applied_files_never_says_nothing_was_applied() -> None:
    lines = _lines(_refused(["src/calc.py"]))
    flat = " ".join(" ".join(lines).split())
    assert "Nothing was applied" not in flat
    assert "applied: src/calc.py" in flat
    assert "step 2 did not apply its change" in flat
    assert all(len(line) <= 40 for line in lines)


def test_a_stop_with_nothing_applied_keeps_the_steps_sentence() -> None:
    flat = " ".join(" ".join(_lines(_refused([]))).split())
    assert SENTENCE in flat
    assert "did not apply its change" not in flat


def test_the_loop_summary_drops_the_sentence_when_files_were_applied(
    tmp_path: Path,
) -> None:
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    controller = LoopController(config, max_iterations=2)
    report = _make_report({"src/a.py": "a = 1\n"}, project_dir=tmp_path)
    failed: Rooted[Any] = Rooted(
        value=None,
        assumption="x",
        confidence=0.0,
        error="Step 2 fails: the reply was unsafe. " + SENTENCE,
        hint="safety",
    )
    ok: Rooted[Any] = Rooted(value=report, assumption="ok", confidence=0.9)
    with (
        patch("ract.loop_controller.run_ract", side_effect=[ok, failed]),
        patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")),
        patch(
            "ract.loop_controller._applied_by",
            return_value=(["src/a.py"], 1, True),
        ),
    ):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REPLY_REFUSED
    assert "Nothing was applied" not in result.summary
    assert "step 2 did not apply its change" in result.summary


def test_the_plan_held_sentence_is_removed_whole() -> None:
    from ract.loop_controller import _without_nothing_applied

    text = (
        "Step 2 would change x, a test. "
        "Nothing was applied to your files, and no step was run."
    )
    out = _without_nothing_applied(text, ["src/a.py"])
    assert out == "Step 2 would change x, a test."
    assert "no step was run" not in out
    assert _without_nothing_applied(text, []) == text
