"""V7-R03: a denial goes back to the model with its reason, and a circuit breaker.

A denied action (here a tier-2 write the operator declines) returns to the
model as a denial that states the reason and says not to work around it.
Three denials in a row in a step, or twenty in a run, stop the loop for the
operator; the breaker never allows anything. A project can lower the limits,
never raise them. An ordinary tool failure is not a denial.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ract import turn_context
from ract.rooted import Rooted
from ract.tools.loop import LoopBudgets, StepWork, work_with_tools


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    (root / "src").mkdir(parents=True)
    (root / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    return root


class Model:
    def __init__(self, *replies: str) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict[str, Any]]] = []

    def __call__(self, messages: list[dict[str, Any]]) -> Rooted[dict[str, Any]]:
        self.requests.append([dict(m) for m in messages])
        content = self.replies.pop(0) if self.replies else json.dumps({"final": "done"})
        return Rooted(
            value={
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}]
            },
            assumption="scripted",
            confidence=1.0,
        )


def _write_config(n: int) -> str:
    return json.dumps(
        {
            "tool": "write_file",
            "arguments": {"path": "ract.yaml", "content": f"n: {n}\n", "create": True},
        }
    )


def _work(ws: Path, model: Model, budgets: LoopBudgets | None = None):
    asked: list[str] = []

    def decline(name: str, args: Any) -> bool:
        asked.append(name)
        return False

    events: list[tuple[str, dict]] = []
    turn_context.bind(None, lambda kind, data: events.append((kind, data)))
    try:
        result = work_with_tools(
            model,
            "change the config",
            ws,
            budgets=budgets or LoopBudgets(),
            approve_tier_2=decline,
            work=StepWork(),
        )
    finally:
        turn_context.bind(None)
    return result, events, asked


def test_a_denial_is_returned_with_the_reason(ws: Path) -> None:
    model = Model(_write_config(1), json.dumps({"final": "I will not change it"}))
    result, events, _ = _work(ws, model)
    assert result.is_ok(), result.error
    told = model.requests[1][-1]["content"]
    assert "DENIED by RACT" in told
    assert "needs the operator's approval" in told
    assert "Do not try to work around it" in told
    finished = [d for k, d in events if k == "tool.call.finished"]
    assert finished[0]["denied"] is True


def test_three_consecutive_denials_stop_and_ask(ws: Path) -> None:
    model = Model(
        _write_config(1), _write_config(2), _write_config(3), _write_config(4)
    )
    result, events, asked = _work(ws, model)
    assert not result.is_ok()
    assert "3 denials in a row" in (result.error or "")
    assert "ask again" in (result.error or "")
    assert len(model.requests) == 3
    assert any(k == "notice" and d.get("reason") == "denial_limit" for k, d in events)


def test_the_breaker_never_allows(ws: Path) -> None:
    """At and after the limit nothing is written and nobody is asked again."""
    model = Model(*[_write_config(n) for n in range(10)])
    result, _, asked = _work(ws, model)
    assert not result.is_ok()
    assert not (ws / "ract.yaml").exists()
    assert len(asked) == 3


def test_a_success_between_denials_of_different_actions_resets_the_run(
    ws: Path,
) -> None:
    read = json.dumps({"tool": "read_file", "arguments": {"path": "src/a.py"}})
    guide = json.dumps(
        {
            "tool": "write_file",
            "arguments": {"path": "AGENTS.md", "content": "x", "create": True},
        }
    )
    model = Model(
        _write_config(1),
        _write_config(2),
        read,
        guide,
        guide,
        json.dumps({"final": "stopped trying"}),
    )
    result, _, asked = _work(ws, model)
    assert result.is_ok(), result.error
    assert len(asked) == 4


def test_an_ordinary_failure_is_not_a_denial(ws: Path) -> None:
    missing = json.dumps({"tool": "read_file", "arguments": {"path": "src/nope.py"}})
    other = json.dumps({"tool": "read_file", "arguments": {"path": "src/nope2.py"}})
    third = json.dumps({"tool": "read_file", "arguments": {"path": "src/nope3.py"}})
    model = Model(missing, other, third, json.dumps({"final": "no such files"}))
    result, events, _ = _work(ws, model)
    assert result.is_ok(), result.error
    assert not any(d.get("denied") for k, d in events if k == "tool.call.finished")
    assert "DENIED" not in model.requests[1][-1]["content"]


def test_a_lower_project_limit_applies_and_a_higher_one_is_ignored() -> None:
    from ract.harness import _read_tools_budgets

    low = _read_tools_budgets(
        {"agent": {"max_consecutive_denials": 1, "max_denials": 5}}
    )
    assert (low.max_consecutive_denials, low.max_denials) == (1, 5)
    high = _read_tools_budgets(
        {"agent": {"max_consecutive_denials": 50, "max_denials": 999}}
    )
    assert (high.max_consecutive_denials, high.max_denials) == (3, 20)
    junk = _read_tools_budgets(
        {"agent": {"max_consecutive_denials": "x", "max_denials": -1}}
    )
    assert (junk.max_consecutive_denials, junk.max_denials) == (3, 20)


def test_a_project_limit_of_one_stops_at_the_first_denial(ws: Path) -> None:
    model = Model(_write_config(1), _write_config(2))
    result, _, asked = _work(ws, model, LoopBudgets(max_consecutive_denials=1))
    assert not result.is_ok() and "1 denials in a row" in (result.error or "")
    assert len(asked) == 1


def test_the_run_total_spans_the_steps_of_one_traced_run(ws: Path) -> None:
    """Twenty denials across steps of one run stop the run; another run starts at zero."""
    from ract.trace.run_trace import run_trace

    def one_step() -> Any:
        model = Model(
            _write_config(1), _write_config(2), json.dumps({"final": "gave up"})
        )
        result, _, _ = _work(ws, model)
        return result

    with run_trace(ws.parent, "ef" * 16):
        results = [one_step() for _ in range(10)]
    # Two denials per step: the tenth step reaches twenty and stops.
    assert all(r.is_ok() for r in results[:9])
    assert not results[9].is_ok() and "20 denials in this run" in (
        results[9].error or ""
    )
    with run_trace(ws.parent, "ab" * 16):
        assert one_step().is_ok()


# ---------------------------------------------------------------------------
# Round two: every denial path is marked, and interleaving does not reset it
# ---------------------------------------------------------------------------


def test_a_cheap_success_between_denials_does_not_reset_the_count_for_one_action(
    ws: Path,
) -> None:
    read = json.dumps({"tool": "read_file", "arguments": {"path": "src/a.py"}})
    other = json.dumps({"tool": "list_dir", "arguments": {"path": "src"}})
    model = Model(
        _write_config(1), read, _write_config(2), other, _write_config(3), read
    )
    result, _, asked = _work(ws, model)
    assert not result.is_ok()
    assert "denials in a row of the same action (write_file)" in (result.error or "")
    assert len(asked) == 3


def test_the_session_hint_and_exit_code_name_the_denial_stop() -> None:
    from ract.session_turn import exit_code_for, hint_for

    error = "Step 2: RACT stopped: 3 denials in a row. Nothing was allowed."
    assert exit_code_for(error) == 3
    assert "denied" in hint_for(error)


def test_a_declined_tier3_command_is_a_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract.tools import ToolDenied
    from ract.tools import tests_tool

    class Allow:
        id = "py"
        argv = ["python"]
        env_extra: list[str] = []
        network = False
        timeout_s = 5
        backend = "host"

    class Ctx:
        grant = type(
            "G",
            (),
            {
                "policy": type(
                    "P",
                    (),
                    {"commands": type("C", (), {"allow": [Allow()], "deny": []})()},
                )(),
                "digest": "d",
            },
        )()
        model_written: frozenset[str] = frozenset()
        project = tmp_path
        runner = None
        mode = "ask"
        session_approvals = None

        @staticmethod
        def approve(facts):
            return False

    import os
    import sys

    monkeypatch.setenv("PATH", os.path.dirname(sys.executable))
    with pytest.raises(ToolDenied):
        tests_tool.run_under_rule(
            tmp_path,
            Ctx(),
            Allow(),
            ["python", "--version"],
            "check",
            kind="test",
            refused_hint="",
            notes=[],
        )


def test_a_declined_web_fetch_is_a_denial(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.security.redteam._world import call
    from tests.security.redteam.test_web_fetch import (
        _grant_with_domains,
        _html,
        _serve,
        ADDRESSES,
    )
    from tests.security.redteam._world import build
    from ract.tools import web_tools

    world = build(tmp_path, monkeypatch)
    _grant_with_domains(world)
    monkeypatch.setattr(web_tools, "_resolve", lambda host: ADDRESSES.get(host, []))
    monkeypatch.delenv("RACT_NO_NETWORK", raising=False)
    seen = _serve(monkeypatch, lambda r: _html("x"))
    for answer in (False, None):
        rooted, _asked, _r = call(
            world, "web_fetch", {"url": "https://docs.example.com/a"}, answer=answer
        )
        assert not rooted.is_ok() and "denied" in rooted.provenance
    assert seen == []


def test_spellings_of_one_file_count_as_one_action(ws: Path) -> None:
    read = json.dumps({"tool": "read_file", "arguments": {"path": "src/a.py"}})

    def write(path: str) -> str:
        return json.dumps(
            {
                "tool": "write_file",
                "arguments": {"path": path, "content": "x: 1\n", "create": True},
            }
        )

    model = Model(
        write("ract.yaml"), read, write("RACT.yaml"), read, write("ract.YAML"), read
    )
    result, _, asked = _work(ws, model)
    assert not result.is_ok()
    assert "of the same action" in (result.error or "")
