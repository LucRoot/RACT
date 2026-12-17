"""A plan with a dependency cycle is asked for once more, then ends as planning failed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import yaml

from ract.core.loop import TerminationCause, outcome_for
from ract.harness import Harness
from ract.loop_controller import LoopController
from ract.manager import PLAN_UNUSABLE_HINTS
from ract.plan_gate import Resolution
from ract.rooted import Rooted

CYCLIC = {
    "assumption": "valid",
    "confidence": 0.95,
    "steps": [
        {"action": "use B", "provider_hint": "chat", "expected_artifact": "A"},
        {"action": "use A", "provider_hint": "chat", "expected_artifact": "B"},
    ],
}
ACYCLIC = {
    "assumption": "valid",
    "confidence": 0.95,
    "steps": [
        {"action": "write one", "provider_hint": "chat", "expected_artifact": "A"},
        {"action": "write two", "provider_hint": "chat", "expected_artifact": "B"},
    ],
}


def _reply(plan: dict[str, Any]) -> Rooted[Any]:
    body = {"choices": [{"message": {"content": json.dumps(plan)}}]}
    return Rooted(value=body, assumption="ok", confidence=1.0)


def _harness(
    tmp_path: Path, replies: list[dict[str, Any]]
) -> tuple[Harness, MagicMock]:
    prompts = tmp_path / "prompts"
    prompts.mkdir()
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
    path = tmp_path / "ract.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    rooted = Harness.from_config_path(path)
    assert rooted.is_ok(), rooted.error
    harness = rooted.unwrap()
    complete = MagicMock(side_effect=[_reply(p) for p in replies])
    harness.manager.provider.complete = complete
    return harness, complete


def test_find_cycle_names_the_artifacts_in_the_circle() -> None:
    from ract.dependency_graph import DependencyGraph
    from ract.manager import Plan, Step

    graph = DependencyGraph()
    graph.add_plan(
        Plan(
            assumption="a",
            confidence=0.9,
            steps=[
                Step(action="use B", provider_hint="", expected_artifact="A"),
                Step(action="use A", provider_hint="", expected_artifact="B"),
                Step(action="plain", provider_hint="", expected_artifact="C"),
            ],
        )
    )
    assert sorted(graph.find_cycle()) == ["A", "B"]
    assert DependencyGraph().find_cycle() == []


def _stop_at_approval(seen: list[Any]) -> Any:
    def approval(plan: Any) -> Resolution:
        seen.append(plan)
        return Resolution(kind="refused", error="stopped for the test")

    return approval


def test_a_cycle_then_a_good_plan_runs_the_second_plan_once(
    tmp_path: Path, capsys: Any
) -> None:
    harness, complete = _harness(tmp_path, [CYCLIC, ACYCLIC])
    seen: list[Any] = []
    result = harness.run("write code", plan_approval=_stop_at_approval(seen))
    assert complete.call_count == 2
    assert [s.action for s in seen[0].steps] == ["write one", "write two"]
    assert "stopped for the test" in (result.error or "")
    out = capsys.readouterr().out
    line = "the plan had a dependency cycle; asking the model once for a plan"
    assert out.count(line) == 1
    print(out.strip())
    second = json.dumps(complete.call_args_list[1].args[0])
    assert "depended on each other in a circle" in second
    assert "depended on each other in a circle" not in json.dumps(
        complete.call_args_list[0].args[0]
    )


def test_two_cycles_stop_with_the_hinted_error(tmp_path: Path) -> None:
    harness, complete = _harness(tmp_path, [CYCLIC, CYCLIC, CYCLIC])
    result = harness.run("write code")
    assert complete.call_count == 2
    assert not result.is_ok()
    assert (
        result.error
        == "Planning failed: Plan contains a dependency cycle; cannot execute"
    )
    assert result.hint in PLAN_UNUSABLE_HINTS


def test_a_failed_second_request_stops_with_its_own_error(tmp_path: Path) -> None:
    harness, complete = _harness(tmp_path, [CYCLIC])
    complete.side_effect = [
        _reply(CYCLIC),
        Rooted(value=None, assumption="x", confidence=0.0, error="Request failed"),
    ]
    result = harness.run("write code")
    assert complete.call_count == 2
    assert not result.is_ok()
    assert (result.error or "").startswith("Planning failed:")


def test_an_acyclic_first_plan_sends_no_extra_request(tmp_path: Path) -> None:
    harness, complete = _harness(tmp_path, [ACYCLIC, ACYCLIC])
    seen: list[Any] = []
    harness.run("write code", plan_approval=_stop_at_approval(seen))
    assert complete.call_count == 1
    assert len(seen) == 1


def test_the_loop_ends_planning_failed_with_the_cycle_words(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _repo

    turn = {"reply": {"kind": "text", "content": json.dumps(CYCLIC)}}
    server = fake_model_server(Scenario.from_dict({"turns": [turn] * 6}))
    ws = _repo(tmp_path, server.base_url)
    controller = LoopController(ws / "ract.yaml", max_iterations=2)
    with patch.object(controller, "_run_tests", return_value=(0, "ok", "")):
        result = controller.run("add a feature")
    assert result.cause is TerminationCause.PLANNING_FAILED, result.summary
    assert outcome_for(result.cause) == ("planning failed", 7)
    assert "dependency cycle" in result.summary
    assert "tests failed" not in result.summary
    assert len(server.chat_requests) == 2
    print(result.summary)
