"""Tests for the novelty budget anti-rot guard."""

from __future__ import annotations

import json

import pytest

from ract.executor import Executor
from ract.manager import Plan, Step
from ract.novelty_budget import NoveltyBudget
from ract.rooted import Rooted


class FakeAdapter:
    """Minimal fake provider adapter."""

    def __init__(self, name: str, response_content: str = "ok") -> None:
        self._name = name
        self._response_content = response_content

    @property
    def name(self) -> str:
        return self._name

    def capabilities(self) -> set[str]:
        return {"chat"}

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.3,
    ) -> Rooted[dict]:
        return Rooted(
            value={"choices": [{"message": {"content": self._response_content}}]},
            assumption="fake adapter responds",
            confidence=1.0,
            provenance=["fake_adapter.complete"],
        )


class FakeRouter:
    """Fake router that always returns the configured adapter."""

    def __init__(self, adapter: FakeAdapter) -> None:
        self._adapter = adapter

    def select_for_hint(self, hint: str) -> Rooted:
        return Rooted(
            value=self._adapter,
            assumption="fake router has an adapter",
            confidence=1.0,
            provenance=["fake_router.select_for_hint"],
        )

    def fallback_chain(self, hint: str, max_attempts: int = 3) -> list[Rooted]:
        return []


def _make_plan(steps: list[Step]) -> Plan:
    return Plan(assumption="test assumption", confidence=0.9, steps=steps)


def test_novelty_budget_charges_new_file(tmp_path):
    budget = NoveltyBudget(tmp_path, budget=10)
    charges = budget.assess("new.py", "def f():\n    pass\n")

    assert any(c.category == "new_file" and c.points == 3 for c in charges)


def test_novelty_budget_charges_new_public_symbol(tmp_path):
    (tmp_path / "module.py").write_text("def existing():\n    pass\n", encoding="utf-8")
    budget = NoveltyBudget(tmp_path, budget=10)
    charges = budget.assess(
        "module.py", "def existing():\n    pass\n\ndef added():\n    pass\n"
    )

    assert any(
        c.category == "new_public_symbol" and c.points == 6 and "added" in c.detail
        for c in charges
    )


def test_novelty_budget_records_spending_but_does_not_read_it_back(tmp_path):
    budget = NoveltyBudget(tmp_path, budget=5)
    charges = budget.assess("new.py", "def f():\n    pass\n")
    budget.spend(charges)

    stored = json.loads(
        (tmp_path / ".ract" / "novelty_budget.json").read_text(encoding="utf-8")
    )
    assert stored["spent"] == 9
    assert NoveltyBudget(tmp_path, budget=5).remaining == 5


def test_executor_blocks_when_budget_exhausted(tmp_path):
    (tmp_path / "module.py").write_text("def existing():\n    pass\n", encoding="utf-8")
    budget = NoveltyBudget(tmp_path, budget=5)
    adapter = FakeAdapter("mock", response_content="def new_one():\n    pass\n")
    executor = Executor(
        FakeRouter(adapter), project_dir=tmp_path, novelty_budget=budget
    )
    plan = _make_plan(
        [Step(action="add symbol", provider_hint="mock", expected_artifact="module.py")]
    )

    result = executor.execute(intent="test intent", plan=plan)

    assert not result.is_ok()
    assert result.hint == "novelty-budget"
    assert "Novelty budget exhausted" in (result.error or "")


def test_executor_allows_write_with_overrun_override(tmp_path):
    (tmp_path / "module.py").write_text("def existing():\n    pass\n", encoding="utf-8")
    budget = NoveltyBudget(tmp_path, budget=5)
    adapter = FakeAdapter("mock", response_content="def new_one():\n    pass\n")
    executor = Executor(
        FakeRouter(adapter),
        project_dir=tmp_path,
        novelty_budget=budget,
        allow_novelty_overrun=True,
    )
    plan = _make_plan(
        [Step(action="add symbol", provider_hint="mock", expected_artifact="module.py")]
    )

    result = executor.execute(intent="test intent", plan=plan)

    assert result.is_ok()


def test_executor_does_not_charge_unmodified_file(tmp_path):
    (tmp_path / "module.txt").write_text("existing content\n", encoding="utf-8")
    budget = NoveltyBudget(tmp_path, budget=5)
    adapter = FakeAdapter("mock", response_content="existing content\n")
    executor = Executor(
        FakeRouter(adapter), project_dir=tmp_path, novelty_budget=budget
    )
    plan = _make_plan(
        [Step(action="keep file", provider_hint="mock", expected_artifact="module.txt")]
    )

    result = executor.execute(intent="test intent", plan=plan)

    assert result.is_ok()
    assert budget.remaining == 5


def test_novelty_budget_summary_after_spending(tmp_path):
    budget = NoveltyBudget(tmp_path, budget=15)
    charges = budget.assess("new.py", "def f():\n    pass\n")
    budget.spend(charges)

    summary = budget.summary()
    assert summary["budget"] == 15
    assert summary["spent"] == 9  # new_file 3 + new_public_symbol 6
    assert summary["remaining"] == 6


# RACT 0.1.1 - Trust and tooling


# ------------------------------------------- the budget starts fresh per milestone


def _names(prefix: str, count: int) -> str:
    return "def old():\n    pass\n\n" + "".join(
        f"def {prefix}{i}():\n    pass\n\n" for i in range(count)
    )


def _iteration(tmp_path, budget, artifact, content):
    """One run as the harness runs it: a budget read from disk, the write
    charged before it is made, and a refusal when the charge does not fit."""
    from tests.test_loop_controller import _make_report

    guard = NoveltyBudget(tmp_path, budget=budget)
    charges = guard.assess(artifact, content)
    if guard.would_exceed(charges):
        return Rooted(
            value=None,
            assumption="the write fits the novelty budget",
            confidence=0.0,
            error="Novelty budget exhausted: " + guard.exhausted_words(charges),
            hint="novelty-budget",
        )
    guard.spend(charges)
    report = _make_report({artifact: content}, project_dir=tmp_path)
    return Rooted(value=report, assumption="ok", confidence=0.9)


def _loop(tmp_path, milestones, contents, budget):
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from ract.loop_controller import MILESTONE_KNOT, LoopController
    from ract.loop_planner import Milestone
    from ract.milestone_oracle import MilestoneOracle

    config = tmp_path / "ract.yaml"
    config.write_text("project:\n  name: test\n", encoding="utf-8")
    for name in {artifact for artifact, _ in contents}:
        (tmp_path / name).write_text("def old():\n    pass\n", encoding="utf-8")
    planner = MagicMock()
    planner.load.return_value = [
        Milestone(id=f"m{i}", description=f"d{i}", acceptance=f"a{i}")
        for i in range(1, milestones + 1)
    ]
    oracle = MagicMock(spec=MilestoneOracle)
    oracle.evaluate.return_value = Rooted(
        value=SimpleNamespace(
            verdict="proceed", reason="ok", confidence=1.0, knot=MILESTONE_KNOT
        ),
        assumption="ok",
        confidence=1.0,
    )
    scripted = iter(contents)

    def run(config_path, intent, **kwargs):
        artifact, content = next(scripted)
        return _iteration(tmp_path, budget, artifact, content)

    controller = LoopController(
        config,
        max_iterations=6,
        planner=planner if milestones else None,
        milestone_oracle=oracle,
    )
    with patch("ract.loop_controller.run_ract", run):
        with patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")):
            return controller.run("add features")


def test_each_loop_milestone_starts_with_a_fresh_budget(tmp_path):
    from ract.core.loop import TerminationCause

    contents = [
        ("one.py", _names("a", 2)),  # milestone 1 spends 12 of 20
        ("two.py", _names("b", 3)),  # milestone 2 adds 18 more
    ]
    result = _loop(tmp_path, 2, contents, budget=20)
    assert result.final_decision == "done"
    assert result.cause is TerminationCause.COMPLETE
    assert len(result.iterations) == 2
    # The second milestone's own spending is all that is on record.
    state = json.loads(
        (tmp_path / ".ract" / "novelty_budget.json").read_text(encoding="utf-8")
    )
    assert state["spent"] == 18
    assert state["budget"] == 20


def test_two_single_runs_each_start_with_the_whole_budget(tmp_path):
    for name in ("one.py", "two.py"):
        (tmp_path / name).write_text("def old():\n    pass\n", encoding="utf-8")
    first = _iteration(tmp_path, 20, "one.py", _names("a", 2))
    second = _iteration(tmp_path, 20, "two.py", _names("b", 3))
    assert first.is_ok()
    assert second.is_ok()


def test_a_loop_without_milestones_refuses_a_step_over_its_budget(tmp_path):
    from ract.core.loop import TerminationCause

    contents = [("one.py", _names("a", 4))]
    result = _loop(tmp_path, 0, contents, budget=20)
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED
    assert "novelty guard" in result.summary


# ------------------------------------------ the budget is per run, not per project


def _project_config(tmp_path, budget=None):
    """A project whose ract.yaml the real harness can load."""
    import yaml

    prompts = tmp_path / "prompts"
    prompts.mkdir(exist_ok=True)
    (prompts / "manager.txt").write_text("You are the manager.", encoding="utf-8")
    config = {
        "manager_provider": "local",
        "providers": {
            "local": {
                "adapter": "local_http",
                "url": "http://127.0.0.1:11434/v1",
                "model": "local-model",
            },
        },
        "prompts_dir": "prompts",
    }
    if budget is not None:
        config["novelty_budget"] = {"budget": budget}
    path = tmp_path / "ract.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return path


def _harness_budget(tmp_path, budget=None, **kwargs):
    from ract.harness import Harness

    rooted = Harness.from_config_path(_project_config(tmp_path, budget), **kwargs)
    assert rooted.is_ok(), rooted.error
    return rooted.unwrap().novelty_budget


def _state_file(tmp_path, **state):
    path = tmp_path / ".ract" / "novelty_budget.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state), encoding="utf-8")
    return path


def _harness_loop(tmp_path, config_budget):
    """A two-milestone loop whose iterations build the real harness's budget
    (as run_ract does, with what the loop passes) and check the write
    against it before making it."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch

    from ract.harness import Harness
    from ract.loop_controller import MILESTONE_KNOT, LoopController
    from ract.loop_planner import Milestone
    from ract.milestone_oracle import MilestoneOracle
    from tests.test_loop_controller import _make_report

    config = _project_config(tmp_path, config_budget)
    (tmp_path / "one.py").write_text("def old():\n    pass\n", encoding="utf-8")
    planner = MagicMock()
    planner.load.return_value = [Milestone(id="m1", description="d1", acceptance="a1")]
    oracle = MagicMock(spec=MilestoneOracle)
    oracle.evaluate.return_value = Rooted(
        value=SimpleNamespace(
            verdict="proceed", reason="ok", confidence=1.0, knot=MILESTONE_KNOT
        ),
        assumption="ok",
        confidence=1.0,
    )
    content = _names("a", 4)  # four new public names cost 24 points

    def run(config_path, intent, **kwargs):
        extra = {k: v for k, v in kwargs.items() if k == "novelty_default_budget"}
        harness = Harness.from_config_path(config_path, **extra).unwrap()
        guard = harness.novelty_budget
        charges = guard.assess("one.py", content)
        if guard.would_exceed(charges):
            return Rooted(
                value=None,
                assumption="the write fits the novelty budget",
                confidence=0.0,
                error="Novelty budget exhausted: " + guard.exhausted_words(charges),
                hint="novelty-budget",
            )
        guard.spend(charges)
        return Rooted(
            value=_make_report({"one.py": content}, project_dir=tmp_path),
            assumption="ok",
            confidence=0.9,
        )

    controller = LoopController(
        config, max_iterations=4, planner=planner, milestone_oracle=oracle
    )
    with patch("ract.loop_controller.run_ract", run):
        with patch.object(controller, "_run_tests", return_value=(0, "1 passed", "")):
            return controller.run("add features")


def test_a_loop_milestone_with_four_new_names_passes_on_the_loop_default(tmp_path):
    from ract.core.loop import TerminationCause

    result = _harness_loop(tmp_path, config_budget=None)
    assert result.cause is TerminationCause.COMPLETE


def test_a_loop_milestone_is_refused_when_ract_yaml_sets_15(tmp_path):
    from ract.core.loop import TerminationCause

    result = _harness_loop(tmp_path, config_budget=15)
    assert result.cause is TerminationCause.BUDGET_EXHAUSTED


def test_the_loop_default_is_forty_and_a_single_run_keeps_fifteen(tmp_path):
    from ract.harness import LOOP_MILESTONE_BUDGET

    assert LOOP_MILESTONE_BUDGET == 40
    assert NoveltyBudget.DEFAULT_BUDGET == 15


def test_a_single_run_with_no_config_keeps_fifteen(tmp_path):
    guard = _harness_budget(tmp_path)
    assert guard.summary()["budget"] == 15
    assert guard.remaining == 15


def test_a_stored_smaller_budget_does_not_override_ract_yaml(tmp_path):
    _state_file(tmp_path, budget=3, spent=0, charges=[])
    guard = _harness_budget(tmp_path, budget=30)
    assert guard.summary()["budget"] == 30
    assert guard.remaining == 30


def test_a_stored_budget_does_not_override_the_default(tmp_path):
    _state_file(tmp_path, budget=3, spent=0, charges=[])
    assert _harness_budget(tmp_path).summary()["budget"] == 15


def test_spending_from_an_earlier_run_is_not_read_back(tmp_path):
    first = NoveltyBudget(tmp_path, budget=15)
    first.spend(first.assess("new.py", "def f():\n    pass\n"))
    assert first.remaining == 6
    again = NoveltyBudget(tmp_path, budget=15)
    assert again.remaining == 15
    assert again.summary()["spent"] == 0
    stored = _state_file(tmp_path, budget=15, spent=14, charges=[{"x": 1}])
    assert _harness_budget(tmp_path).remaining == 15
    assert stored.is_file()


def test_a_bad_state_file_is_reported_in_one_line_and_treated_as_fresh(
    tmp_path, capsys
):
    path = tmp_path / ".ract" / "novelty_budget.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    guard = NoveltyBudget(tmp_path, budget=15)
    out = capsys.readouterr().out
    assert guard.remaining == 15
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "novelty" in lines[0].lower()


def test_a_gravity_scorer_error_logs_one_line_and_charges_nothing(
    tmp_path, capsys, monkeypatch
):
    import ract.novelty_budget as module

    class Broken:
        def __init__(self, *args, **kwargs):
            raise RuntimeError("scorer broke")

    monkeypatch.setattr(module, "GravityScorer", Broken)
    (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
    guard = NoveltyBudget(tmp_path, budget=15)
    charges = guard._assess_gravity_deviation("m.py", "y = x + 1\n")
    out = capsys.readouterr().out
    assert charges == []
    lines = [line for line in out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "scorer broke" in lines[0]


# ------------------------------------------- a budget that is not a positive number


@pytest.mark.parametrize(
    "bad", ["abc", "", 0, -5, True, [1], {"a": 1}, 2.5, "²", "9" * 5000]
)
def test_a_budget_that_is_not_a_positive_whole_number_is_said_and_defaults(
    tmp_path, capsys, bad
) -> None:
    budget = NoveltyBudget.from_config(tmp_path, {"budget": bad}, default_budget=40)

    assert budget.budget == 40
    lines = [line for line in capsys.readouterr().out.splitlines() if line.strip()]
    assert len(lines) == 1
    assert "novelty_budget" in lines[0]


def test_a_huge_whole_number_budget_is_said_and_defaults(tmp_path, capsys) -> None:
    # YAML reads a long hexadecimal value as an int; saving it would fail.
    huge = 16**4000
    budget = NoveltyBudget.from_config(tmp_path, {"budget": huge}, default_budget=40)

    assert budget.budget == 40
    assert "novelty_budget" in capsys.readouterr().out
    budget.save()


def test_a_positive_budget_written_as_text_is_read(tmp_path, capsys) -> None:
    budget = NoveltyBudget.from_config(tmp_path, {"budget": "20"}, default_budget=40)

    assert budget.budget == 20
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("section", [None, [1, 2], "budget: 4"])
def test_a_novelty_section_that_is_not_a_mapping_is_said_and_defaults(
    tmp_path, capsys, section
) -> None:
    budget = NoveltyBudget.from_config(tmp_path, section, default_budget=40)

    assert budget.budget == 40
    if section is not None:
        assert "novelty_budget" in capsys.readouterr().out


def test_a_bad_gravity_top_k_is_said_and_defaults(tmp_path, capsys) -> None:
    budget = NoveltyBudget.from_config(tmp_path, {"gravity_top_k": "many"})

    assert budget.gravity_top_k == 10
    assert "gravity_top_k" in capsys.readouterr().out
