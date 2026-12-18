"""A plan with a dependency cycle is asked for once more, then runs as listed."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import yaml

from ract.core.loop import TerminationCause, outcome_for
from ract.harness import Harness
from ract.loop_controller import LoopController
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


def test_the_retry_names_the_steps_and_how_a_dependency_is_read(
    tmp_path: Path,
) -> None:
    harness, complete = _harness(tmp_path, [CYCLIC, ACYCLIC])
    harness.run("write code", plan_approval=_stop_at_approval([]))
    second = json.dumps(complete.call_args_list[1].args[0])
    assert "step 1 (A)" in second and "step 2 (B)" in second, second
    assert "only the files of steps listed before it" in second


def test_a_second_cycle_runs_in_the_listed_order(tmp_path: Path, capsys: Any) -> None:
    # In a field test a plan whose test steps named the source file and back
    # ended every run as planning failed. Steps always run as listed, so it does.
    from ract.harness import collect_run_notes

    harness, complete = _harness(tmp_path, [CYCLIC, CYCLIC, CYCLIC])
    seen: list[Any] = []
    notes: list[str] = []
    with collect_run_notes(notes):
        result = harness.run("write code", plan_approval=_stop_at_approval(seen))
    assert complete.call_count == 2
    assert "stopped for the test" in (result.error or ""), result.error
    # The plan reaches the gate as the model listed it, nothing reordered.
    assert [s.expected_artifact for s in seen[0].steps] == ["A", "B"]
    out = capsys.readouterr().out
    line = "they run in the order listed"
    assert out.count(line) == 1, out
    assert len(notes) == 1 and line in notes[0]
    assert "(A, B)" in notes[0] or "(B, A)" in notes[0]


def test_a_resumed_plan_with_a_cycle_runs_without_a_retry(tmp_path: Path) -> None:
    from ract.manager import Plan, Step

    harness, complete = _harness(tmp_path, [ACYCLIC] * 6)
    saved = Plan(
        assumption="a",
        confidence=0.9,
        steps=[
            Step(action="use B", provider_hint="chat", expected_artifact="A"),
            Step(action="use A", provider_hint="chat", expected_artifact="B"),
        ],
    )
    result = harness.run("write code", plan_override=saved)
    assert "dependency cycle" not in (result.error or ""), result.error
    sent = json.dumps([c.args for c in complete.call_args_list], default=str)
    assert "in a circle" not in sent


def test_outside_a_loop_no_note_is_kept(tmp_path: Path) -> None:
    from ract import harness as harness_module

    harness, _complete = _harness(tmp_path, [CYCLIC, CYCLIC])
    harness.run("write code", plan_approval=_stop_at_approval([]))
    assert harness_module._run_notes.get() is None


def test_a_model_named_file_in_the_note_is_escaped(tmp_path: Path, capsys: Any) -> None:
    hostile = {
        "assumption": "valid",
        "confidence": 0.95,
        "steps": [
            {
                "action": "use B\x1b[2J",
                "provider_hint": "chat",
                "expected_artifact": "A\x1b[31m",
            },
            {
                "action": "use A\x1b[31m",
                "provider_hint": "chat",
                "expected_artifact": "B\x1b[2J",
            },
        ],
    }
    harness, _complete = _harness(tmp_path, [hostile, hostile])
    harness.run("write code", plan_approval=_stop_at_approval([]))
    out = capsys.readouterr().out
    note = [line for line in out.splitlines() if "order listed" in line]
    assert note and "\x1b" not in note[0], out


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


def test_the_loop_runs_a_second_cycle_and_reports_it(
    tmp_path: Path, fake_model_server: Any
) -> None:
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _repo

    turn = {"reply": {"kind": "text", "content": json.dumps(CYCLIC)}}
    server = fake_model_server(Scenario.from_dict({"turns": [turn] * 12}))
    ws = _repo(tmp_path, server.base_url)
    controller = LoopController(ws / "ract.yaml", max_iterations=1)
    with patch.object(controller, "_run_tests", return_value=(0, "ok", "")):
        result = controller.run("add a feature")
    print(result.summary)
    assert result.cause is not TerminationCause.PLANNING_FAILED, result.summary
    assert "dependency cycle" not in result.summary
    # Two plan requests, then the steps themselves asked the model.
    assert len(server.chat_requests) > 2
    report = json.loads(controller.write_report(result).read_text(encoding="utf-8"))
    assert any("order listed" in note for note in report.get("notes", [])), report


def test_a_failed_plan_after_applied_files_does_not_say_nothing_changed() -> None:
    from ract.loop_controller import _without_nothing_applied

    text = "planning failed: Plan contains a dependency cycle; nothing was changed"
    assert _without_nothing_applied(text, []) == text
    assert _without_nothing_applied(text, ["src/calculator.py"]) == (
        "planning failed: Plan contains a dependency cycle; "
        "this iteration changed nothing"
    )
    # Only RACT's own closing words change, never a quoted reason.
    quoted = (
        "planning failed: model said '; nothing was changed' here; nothing was changed"
    )
    assert _without_nothing_applied(quoted, ["a.py"]) == (
        "planning failed: model said '; nothing was changed' here; "
        "this iteration changed nothing"
    )
    assert outcome_for(TerminationCause.PLANNING_FAILED) == ("planning failed", 7)
