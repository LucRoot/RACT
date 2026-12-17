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
import pytest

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


# ------------------------------------------------------------ planning failed


def _planning_run(error: str, hint: str | None = None):
    def failing_run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        return Rooted(
            value=None,
            assumption="Planning succeeded before execution could begin.",
            confidence=0.0,
            error=error,
            hint=hint,
        )

    return failing_run


def test_a_planning_failure_ends_as_planning_failed_not_regressed(
    tmp_path: Path,
) -> None:
    from ract.core.loop import TerminationCause, outcome_for

    controller = LoopController(_config(tmp_path), max_iterations=3)
    run = _planning_run("Planning failed: the plan had no steps", "plan_unusable")
    with patch("ract.loop_controller.run_ract", run):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.PLANNING_FAILED
    assert result.cause is not TerminationCause.REGRESSED
    assert outcome_for(result.cause) == ("planning failed", 7)
    assert result.final_decision == "stop"
    assert len(result.iterations) == 1
    assert result.summary == (
        "planning failed: the plan had no steps; nothing was changed"
    )


def test_a_planning_failure_that_timed_out_is_still_a_timeout(
    tmp_path: Path,
) -> None:
    from ract.core.loop import TerminationCause

    controller = LoopController(_config(tmp_path), max_iterations=3)
    run = _planning_run("Planning failed: Provider call failed: timed out")
    with patch("ract.loop_controller.run_ract", run):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.PROVIDER_TIMEOUT


def test_an_error_that_is_not_a_planning_failure_stays_regressed(
    tmp_path: Path,
) -> None:
    from ract.core.loop import TerminationCause

    controller = LoopController(_config(tmp_path), max_iterations=3)
    with patch("ract.loop_controller.run_ract", _planning_run("a step failed")):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REGRESSED


# ------------------------------------------------------------- reply refused


def _refused_run(error: str, hint: str | None):
    def refusing_run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        return Rooted(
            value=None,
            assumption="the reply is accepted",
            confidence=0.0,
            error=error,
            hint=hint,
        )

    return refusing_run


def test_a_reply_the_checks_refuse_ends_as_reply_refused(tmp_path: Path) -> None:
    from ract.core.loop import TerminationCause, outcome_for
    from ract.executor.steps import (
        HINT_PLAN_HELD,
        HINT_STEP_NO_CHANGE,
        REPLY_REFUSED_HINTS,
    )

    for hint in sorted(REPLY_REFUSED_HINTS - {HINT_PLAN_HELD, HINT_STEP_NO_CHANGE}):
        controller = LoopController(_config(tmp_path), max_iterations=3)
        error = "Step 1 refused to create a.py: not valid Python. Nothing was written."
        with patch("ract.loop_controller.run_ract", _refused_run(error, hint)):
            result = controller.run("add a feature")
        assert result.cause is TerminationCause.REPLY_REFUSED, hint
        assert outcome_for(result.cause) == ("reply refused", 8)
        assert result.final_decision == "stop"
        assert len(result.iterations) == 1
        assert result.summary.startswith("reply refused")
        assert "Step 1 refused to create a.py: not valid Python" in result.summary
        assert result.summary.endswith("; nothing that step proposed was applied")
        if hint == "safety":
            assert result.summary.startswith("reply refused by the safety guard: ")


def test_a_plan_the_guard_held_ends_as_reply_refused(tmp_path: Path) -> None:
    from ract.core.loop import TerminationCause, outcome_for
    from ract.executor.steps import HINT_PLAN_HELD

    controller = LoopController(_config(tmp_path), max_iterations=3)
    error = (
        "Step 2 would change tests/test_a.py, a test, CI, build or control "
        "file (tier 2), which needs the operator's approval in every mode; "
        "nobody can answer here. Nothing was applied to your files, and no "
        "step was run."
    )
    with patch("ract.loop_controller.run_ract", _refused_run(error, HINT_PLAN_HELD)):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.REPLY_REFUSED
    assert outcome_for(result.cause) == ("reply refused", 8)
    assert result.final_decision == "stop"
    assert len(result.iterations) == 1
    assert result.summary == (
        "plan guard held step 2: it would change tests/test_a.py; none of that plan ran"
    )


def test_other_failures_are_not_reply_refused(tmp_path: Path) -> None:
    from ract.core.loop import TerminationCause

    for error, hint in (
        ("a step failed", None),
        ("Novelty budget exhausted: x", "novelty-budget"),
        ("Step 1 not written: a path", "policy"),
    ):
        controller = LoopController(_config(tmp_path), max_iterations=3)
        with patch("ract.loop_controller.run_ract", _refused_run(error, hint)):
            result = controller.run("add a feature")
        assert result.cause is not TerminationCause.REPLY_REFUSED, hint
        assert result.cause in {
            TerminationCause.REGRESSED,
            TerminationCause.BUDGET_EXHAUSTED,
        }


# ------------------------------------------------- the plan is saved and shown


def _backlog_loop(tmp_path: Path, generated):
    from ract.loop_planner import LoopPlanner

    config = _config(tmp_path)
    planner = LoopPlanner(config)
    controller = LoopController(config, max_iterations=2, planner=planner)
    return (
        controller,
        planner,
        patch.object(planner, "generate_backlog", return_value=generated),
    )


def test_the_plan_is_saved_and_shown_before_iteration_one(
    tmp_path: Path, capsys: Any
) -> None:
    import json

    from ract.loop_planner import Milestone

    milestones = [
        Milestone(id="m1", description="Parse the input file", acceptance="a"),
        Milestone(
            id="m2",
            description="Write a much longer description of the second step",
            acceptance="b",
        ),
    ]
    controller, _planner, gen = _backlog_loop(
        tmp_path, Rooted(value=milestones, assumption="ok", confidence=1.0)
    )
    seen: dict[str, Any] = {}

    def failing_run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        seen["file"] = (tmp_path / ".ract" / "backlog.json").is_file()
        seen["out"] = capsys.readouterr().out
        return Rooted(
            value=None,
            assumption="x",
            confidence=0.0,
            error="Planning failed: no good",
        )

    with gen, patch("ract.loop_controller.run_ract", failing_run):
        controller.run("add features")
    assert seen["file"] is True
    lines = [x for x in seen["out"].splitlines() if x.strip()]
    plan = [x for x in lines if x.startswith(("plan:", "[ ]", "[x]"))]
    assert plan[0] == "plan: 2 milestones saved"
    assert len(plan) == 3
    assert plan[1] == "[ ] 1. Parse the input file"
    assert all(len(x) <= 40 for x in plan)
    # The failed first iteration leaves the saved plan as it was.
    data = json.loads((tmp_path / ".ract" / "backlog.json").read_text("utf-8"))
    assert [m["id"] for m in data["milestones"]] == ["m1", "m2"]


def test_a_plan_that_could_not_be_made_is_said_not_dropped(
    tmp_path: Path, capsys: Any
) -> None:
    controller, _planner, gen = _backlog_loop(
        tmp_path,
        Rooted(
            value=None,
            assumption="x",
            confidence=0.0,
            error="Failed to generate milestones: not JSON",
        ),
    )
    with gen, patch("ract.loop_controller.run_ract", _planning_run("no")):
        controller.run("add features")
    out = capsys.readouterr().out
    lines = [x for x in out.splitlines() if x.strip() and "[loop]" not in x]
    assert "no plan was made" in lines
    assert "the loop runs without milestones" in lines
    assert all(len(x) <= 40 for x in lines)
    assert "Failed to generate milestones: not JSON" in " ".join(
        x.strip() for x in lines
    )


# ------------------------------------------- a wrapped error keeps its cause


def _cause_for(tmp_path: Path, error: str, hint: str | None = None):
    controller = LoopController(_config(tmp_path), max_iterations=3)
    with patch("ract.loop_controller.run_ract", _planning_run(error, hint)):
        return controller.run("add a feature").cause


def test_a_wrapped_planning_error_is_classified_by_its_cause(
    tmp_path: Path,
) -> None:
    from ract.core.loop import TerminationCause as T

    wrapped = "Planning failed: Provider call failed: "
    cases = {
        "token budget": (
            wrapped + "stopped: this run used its token budget",
            T.BUDGET_EXHAUSTED,
        ),
        "wall clock": (
            wrapped + "stopped: this run reached its wall-clock limit",
            T.BUDGET_EXHAUSTED,
        ),
        "connect error": (wrapped + "ConnectError: refused", T.PROVIDER_TIMEOUT),
        "server error": (wrapped + "HTTP 503", T.PROVIDER_TIMEOUT),
        "rate limit": (wrapped + "HTTP 429", T.PROVIDER_TIMEOUT),
        "interrupt": (
            "Planning failed: Interrupted at the next checkpoint",
            T.REGRESSED,
        ),
        "denied": (
            wrapped + "the model request was denied by a hook",
            T.REGRESSED,
        ),
        "bad plan": ("Planning failed: the plan had no steps", T.PLANNING_FAILED),
    }
    for name, (error, expected) in cases.items():
        hint = "plan_unusable" if expected is T.PLANNING_FAILED else None
        assert _cause_for(tmp_path, error, hint) is expected, name


def test_the_stop_summary_escapes_text_the_model_could_shape(
    tmp_path: Path,
) -> None:
    controller = LoopController(_config(tmp_path), max_iterations=3)
    run = _planning_run("Planning failed: bad \x1b[31mred\x1b[0m plan", "plan_unusable")
    with patch("ract.loop_controller.run_ract", run):
        result = controller.run("add a feature")
    assert "\x1b" not in result.summary
    assert "planning failed:" in result.summary


# ------------------------------- model prose never steers the label (real producers)

TRIGGERS = [
    "the file was refused",
    "the request timed out",
    "the server is unreachable",
    "check the api key",
    "HTTP 401 Unauthorized",
    "stopped: this run used its token budget",
    "Interrupted at the next checkpoint",
    "ConnectError HTTP 503",
]


@pytest.mark.parametrize("trigger", TRIGGERS)
def test_model_prose_in_an_unusable_plan_stays_planning_failed(
    trigger: str, tmp_path: Path, fake_model_server: Any
) -> None:
    """Through the real manager and harness, with the model's own words."""
    from ract.core.loop import TerminationCause
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _repo

    prose = {"reply": {"kind": "text", "content": f"Sure: {trigger}."}}
    server = fake_model_server(Scenario.from_dict({"turns": [prose] * 6}))
    ws = _repo(tmp_path, server.base_url)
    controller = LoopController(ws / "ract.yaml", max_iterations=2)
    with patch.object(controller, "_run_tests", return_value=(0, "ok", "")):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.PLANNING_FAILED, result.summary


def test_the_real_producers_mark_an_unusable_plan(tmp_path: Path) -> None:
    from ract.manager import PLAN_UNUSABLE_HINTS

    class Replies:
        def __init__(self, text: str) -> None:
            self.text = text

        def complete(self, messages: Any, **kwargs: Any) -> Rooted[Any]:
            return Rooted(
                value={
                    "choices": [
                        {
                            "message": {"content": self.text},
                            "finish_reason": "stop",
                        }
                    ]
                },
                assumption="ok",
                confidence=1.0,
            )

    for text in (
        "refused timed out unreachable",
        '{"assumption": "a", "confidence": 0.9, "steps": []}',
        '{"assumption": "a", "confidence": 0.1, "steps": [{"action": "x"}]}',
        '{"assumption": "a", "confidence": 0.9, "steps": [{"action": "x", '
        '"tool_call": {"name": "s/t"}}]}',
    ):
        rooted = Manager(Replies(text), BASE_PROMPT).plan("do it")  # type: ignore[arg-type]
        assert not rooted.is_ok(), text
        assert rooted.hint in PLAN_UNUSABLE_HINTS, text


def test_other_planning_errors_keep_their_label(tmp_path: Path) -> None:
    from ract.core.loop import TerminationCause as T

    wrapped = "Planning failed: Provider call failed: "
    cases = {
        "http 400": (wrapped + "HTTP 400 bad request", T.REGRESSED),
        "http 404": (wrapped + "HTTP 404 not found", T.REGRESSED),
        "malformed": (wrapped + "the response had no choices", T.REGRESSED),
        "transport": (wrapped + "ConnectError: refused", T.PROVIDER_TIMEOUT),
        "budget": (
            wrapped + "stopped: this run used its token budget",
            T.BUDGET_EXHAUSTED,
        ),
    }
    for name, (error, expected) in cases.items():
        assert _cause_for(tmp_path, error) is expected, name


def test_a_marked_unusable_plan_is_planning_failed(tmp_path: Path) -> None:
    from ract.core.loop import TerminationCause as T
    from ract.manager import PLAN_UNUSABLE_HINT

    controller = LoopController(_config(tmp_path), max_iterations=3)

    def run(config: Path, intent: str, **kwargs: Any) -> Rooted[Any]:
        return Rooted(
            value=None,
            assumption="x",
            confidence=0.0,
            error="Planning failed: it began: HTTP 401 refused",
            hint=PLAN_UNUSABLE_HINT,
        )

    with patch("ract.loop_controller.run_ract", run):
        assert controller.run("x").cause is T.PLANNING_FAILED
