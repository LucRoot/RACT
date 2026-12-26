"""An answer step writes no file, so no step depends on it.

An answer step's artifact is empty, and the empty string is part of every
action text. The dependency graph read that as every step depending on the
answer step, so a plan that writes a file and then explains it was a
"cycle": the run asked the model for a new plan for nothing. A step depends
only on a file another step writes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ract.dependency_graph import DependencyGraph
from ract.manager import Plan, Step
from tests.test_plan_cycle_retry import CYCLIC, _harness, _stop_at_approval


def _graph(*steps: Step) -> DependencyGraph:
    graph = DependencyGraph()
    graph.add_plan(Plan(assumption="x", confidence=1.0, steps=list(steps)))
    return graph


WRITE = Step(action="write a.py", provider_hint="code", expected_artifact="a.py")
EXPLAIN = Step(
    action="explain what a.py does", provider_hint="code", expected_artifact=""
)


def test_a_file_and_an_answer_about_it_are_not_a_cycle() -> None:
    graph = _graph(WRITE, EXPLAIN)
    assert not graph.has_cycle()
    assert graph.find_cycle() == []
    # The answer reads the file; nothing depends on the answer.
    assert graph.get_dependencies("") == {"a.py"}
    assert graph.get_dependencies("a.py") == set()


def test_two_answer_steps_and_a_file_are_not_a_cycle() -> None:
    first = Step(
        action="say what a.py is for", provider_hint="code", expected_artifact=""
    )
    graph = _graph(first, WRITE, EXPLAIN)
    assert not graph.has_cycle()


def test_a_real_cycle_between_files_is_still_found() -> None:
    a = Step(action="use b.py", provider_hint="code", expected_artifact="a.py")
    b = Step(action="use a.py", provider_hint="code", expected_artifact="b.py")
    graph = _graph(a, b, EXPLAIN)
    assert graph.has_cycle()
    assert set(graph.find_cycle()) >= {"a.py", "b.py"}


WRITE_THEN_EXPLAIN = {
    "assumption": "valid",
    "confidence": 0.95,
    "steps": [
        {"action": "write a.py", "provider_hint": "chat", "expected_artifact": "a.py"},
        {
            "action": "explain what a.py does",
            "provider_hint": "chat",
            "expected_artifact": "",
        },
    ],
}


def test_the_run_asks_for_no_second_plan(tmp_path: Path) -> None:
    harness, complete = _harness(tmp_path, [WRITE_THEN_EXPLAIN, CYCLIC])
    seen: list[Any] = []
    harness.run("write a.py and explain it", plan_approval=_stop_at_approval(seen))
    assert complete.call_count == 1
    assert len(seen) == 1
    assert [s.expected_artifact for s in seen[0].steps] == ["a.py", ""]
