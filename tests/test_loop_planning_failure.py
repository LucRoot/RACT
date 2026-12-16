"""A loop iteration whose planning failed after a model call.

The planner offers tool_call steps only when MCP tools are configured, and
the loop counts the tokens of every model call it made, also when the
plan was refused afterwards.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx

from ract.loop_controller import LoopController
from ract.manager import Manager
from ract.providers.openai_provider import OpenAICompatibleProvider
from ract.rooted import Rooted

BASE_PROMPT = (
    "Plan the work.\n"
    "- action: what to do\n"
    '- tool_call (optional): {"name": "server/tool"} for MCP tool steps\n'
    "CRITICAL: If no MCP tools are configured, do not emit tool_call steps.\n"
    "When an MCP tool IS available, prefer a tool_call step first.\n"
    "Respond with ONLY a JSON object.\n"
)


class _Silent:
    """A provider stand-in; the prompt tests never call it."""


def _manager(tools: str | None) -> Manager:
    return Manager(_Silent(), BASE_PROMPT, tools_description=tools)  # type: ignore[arg-type]


def test_no_tools_means_the_prompt_does_not_offer_tool_calls() -> None:
    prompt = _manager(None)._full_system_prompt()
    assert "tool_call (optional)" not in prompt
    assert "prefer a tool_call" not in prompt
    assert "CRITICAL" not in prompt
    # Only the one notice that says tool_call steps are not available.
    assert prompt.count("tool_call") == 1
    assert "No MCP tools are configured" in prompt
    assert "Respond with ONLY a JSON object." in prompt


def test_with_tools_the_prompt_still_offers_tool_calls() -> None:
    prompt = _manager("Tools:\n- srv/read")._full_system_prompt()
    assert "tool_call (optional)" in prompt
    assert "prefer a tool_call" in prompt
    assert "- srv/read" in prompt


def test_the_shipped_prompt_has_no_tool_call_offer_without_tools() -> None:
    import ract

    text = (Path(ract.__file__).parent / "default_prompts" / "manager.txt").read_text(
        encoding="utf-8"
    )
    prompt = Manager(_Silent(), text)._full_system_prompt()  # type: ignore[arg-type]
    assert prompt.count("tool_call") == 1


def _config(tmp_path: Path) -> Path:
    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    return config


def _provider() -> OpenAICompatibleProvider:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 30},
            },
        )

    provider = OpenAICompatibleProvider(
        {"url": "http://127.0.0.1:9/v1", "model": "m", "api_key": "k"}
    )
    provider._client = httpx.Client(transport=httpx.MockTransport(handler))
    return provider


def test_a_failed_planning_iteration_reports_the_tokens_it_used(
    tmp_path: Path,
) -> None:
    provider = _provider()

    def failing_run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        provider.complete([{"role": "user", "content": "plan"}])
        return Rooted(
            value=None,
            assumption="Planning succeeded before execution could begin.",
            confidence=0.0,
            error="Planning failed: Plan contains a tool_call step, but no "
            "MCP tools are configured.",
        )

    controller = LoopController(_config(tmp_path), max_iterations=3)
    with patch("ract.loop_controller.run_ract", failing_run):
        result = controller.run("add a feature")
    metrics = result.iterations[0].metrics
    assert metrics["total_input_tokens"] == 120
    assert metrics["total_output_tokens"] == 30
    assert metrics["total_tokens"] == 150

    import json

    report = controller.write_report(result)
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["metrics"]["total_tokens"] == 150


def test_an_iteration_that_made_no_model_call_reports_zero(tmp_path: Path) -> None:
    def failing_run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        return Rooted(value=None, assumption="x", confidence=0.0, error="no")

    controller = LoopController(_config(tmp_path), max_iterations=3)
    with patch("ract.loop_controller.run_ract", failing_run):
        result = controller.run("add a feature")
    assert result.iterations[0].metrics.get("total_tokens", 0) == 0


# ---------------------------------------------------------------- novelty guard


def test_the_novelty_guard_message_names_the_key_and_the_flag(tmp_path: Path) -> None:
    from tests.test_novelty_budget import FakeAdapter, FakeRouter, _make_plan
    from ract.executor import Executor
    from ract.manager import Step
    from ract.novelty_budget import NoveltyBudget

    (tmp_path / "module.py").write_text("def old():\n    pass\n", encoding="utf-8")
    adapter = FakeAdapter(
        "mock", response_content="def a():\n    pass\n\ndef b():\n    pass\n"
    )
    executor = Executor(
        FakeRouter(adapter),
        project_dir=tmp_path,
        novelty_budget=NoveltyBudget(tmp_path, budget=5),
    )
    plan = _make_plan(
        [Step(action="add", provider_hint="mock", expected_artifact="module.py")]
    )
    result = executor.execute(intent="x", plan=plan)
    assert result.hint == "novelty-budget"
    error = result.error or ""
    assert "this step adds 2 new public names (12 points); budget 5, 5 left" in error
    assert "Novelty budget exhausted" in error
    assert "`novelty_budget: {budget: <n>}` in ract.yaml" in error
    assert "`--allow-novelty-overrun` for this run" in error


def test_a_step_over_the_novelty_budget_ends_the_loop_as_budget(
    tmp_path: Path,
) -> None:
    from ract.core.loop import TerminationCause, outcome_for

    words = "this step adds 3 new public names (18 points); budget 15, 15 left"

    def refused(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        return Rooted(
            value=None,
            assumption="x",
            confidence=0.0,
            error=(
                f"Novelty budget exhausted: {words}. Set `novelty_budget: "
                "{budget: <n>}` in ract.yaml, or pass `--allow-novelty-overrun` "
                "for this run."
            ),
            hint="novelty-budget",
        )

    controller = LoopController(_config(tmp_path), max_iterations=3)
    with patch("ract.loop_controller.run_ract", refused):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED
    assert outcome_for(result.cause) == ("budget", 4)
    assert result.summary == f"stopped by the novelty guard: {words}"
    assert len(result.iterations) == 1


def test_another_failure_is_still_a_regression(tmp_path: Path) -> None:
    from ract.core.loop import TerminationCause

    def failing(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        return Rooted(value=None, assumption="x", confidence=0.0, error="no")

    controller = LoopController(_config(tmp_path), max_iterations=3)
    with patch("ract.loop_controller.run_ract", failing):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REGRESSED


def test_a_preflight_repair_iteration_keeps_its_tokens(tmp_path: Path) -> None:
    from ract.loop_controller import LoopController as Controller
    from tests.test_loop_controller import _make_report

    provider = _provider()
    calls = [0]

    def run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        calls[0] += 1
        provider.complete([{"role": "user", "content": "plan"}])
        return Rooted(
            value=_make_report({"a.py": "x = 1\n"}, project_dir=tmp_path),
            assumption="ok",
            confidence=0.9,
        )

    controller = Controller(_config(tmp_path), max_iterations=2)
    controller.repair_attempts_remaining = 1
    issue = object()
    with (
        patch("ract.loop_controller.run_ract", run),
        patch.object(
            controller,
            "_preflight_validate_tests",
            side_effect=lambda report: [issue] if calls[0] == 1 else [],
        ),
        patch.object(controller, "_format_preflight_issues", return_value="bad"),
        patch.object(controller, "_build_preflight_repair_prompt", return_value="fix"),
        patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")),
    ):
        result = controller.run("add a feature")
    first = result.iterations[0]
    assert first.test_summary == "preflight validation failed"
    assert first.metrics["total_tokens"] == 150
