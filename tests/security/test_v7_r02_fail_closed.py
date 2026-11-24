"""V7-R02: every extension point fails closed, with a human unblock path.

A policy hook, a before-request model hook or an MCP server that crashes, times
out, gives a malformed or oversized answer or cannot be reached denies the
action, says why in plain words and records ``extension.denied``. An operator
at a real terminal may allow one action after a hook failed; that is recorded
(``extension.allowed_once``). The question is never put headless, ``--yolo``
never answers it, and the answer is never kept for the next action.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import hook_system, model_hooks
from ract.executor import Executor
from ract.hook_system import HookManager
from ract.manager import Step
from ract.mcp_adapter import McpToolRegistry, StdioMcpClient
from ract.rooted import Rooted
from tests.test_executor import FakeAdapter, FakeRouter, _make_plan


def _py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _hook(hooks_dir: Path, phase: str, name: str, command: list[str]) -> None:
    hooks_dir.mkdir(parents=True, exist_ok=True)
    (hooks_dir / f"{phase}_{name}.json").write_text(
        json.dumps(
            {
                "phase": phase,
                "name": name,
                "command": command,
                "can_block": True,
                "permissions": {"env": [], "executes": True},
            }
        ),
        encoding="utf-8",
    )


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "ract.trace.sink.emit",
        lambda kind, payload, **kw: seen.append((kind, payload)),
    )
    return seen


def _kinds(seen: list[tuple[str, dict[str, Any]]], kind: str) -> list[dict[str, Any]]:
    return [payload for k, payload in seen if k == kind]


def _execute(hooks: HookManager, approval: Any = None, question: Any = None) -> Any:
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")), hook_manager=hooks
    )
    executor.policy_question = question
    plan = _make_plan(
        [Step(action="step one", provider_hint="mock", expected_artifact="one.txt")]
    )
    return executor.execute(intent="i", plan=plan, approval_callback=approval)


# ------------------------------------------------------------- policy hooks


def test_a_crashing_policy_hook_denies_and_is_recorded(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    _hook(tmp_path / "hooks", "pre", "guard", _py("raise SystemExit(3)"))
    result = _execute(HookManager(tmp_path / "hooks"))
    assert not result.is_ok()
    assert "policy hook guard" in (result.error or "")
    assert "exited 3" in (result.error or "")
    [denied] = _kinds(events, "extension.denied")
    assert denied["extension_kind"] == "policy_hook"
    assert denied["extension"] == "guard"
    assert "exited 3" in denied["failure"]
    assert denied["action"] == "step 1"
    assert _kinds(events, "extension.allowed_once") == []


def test_a_clean_deny_is_a_verdict_not_a_failure(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    say = json.dumps(json.dumps({"decision": "deny", "reason": "no"}))
    _hook(tmp_path / "hooks", "pre", "guard", _py(f"print({say})"))
    asked: list[str] = []
    result = _execute(
        HookManager(tmp_path / "hooks"), question=lambda q: asked.append(q) or True
    )
    assert not result.is_ok()
    assert asked == []  # a clean deny is never offered for an override
    assert _kinds(events, "extension.denied") == []


# ------------------------------------------------------- model-request hooks


def test_a_failing_before_request_hook_denies_the_request(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    from ract.trace.model_record import RequestDenied

    _hook(tmp_path / "hooks", "before-request", "audit", _py("print('garbage')"))
    with (
        model_hooks.bound(HookManager(tmp_path / "hooks")),
        pytest.raises(RequestDenied, match="nothing was sent"),
    ):
        model_hooks.before_request(
            provider="local", model="m", attempt=1, request_digest="ab" * 32, body=b"{}"
        )
    [denied] = _kinds(events, "extension.denied")
    assert denied["extension_kind"] == "model_hook"
    assert "one JSON object" in denied["failure"]
    [verdict] = _kinds(events, "model.hook")
    assert verdict["verdict"] == "deny" and verdict["failure"]


# --------------------------------------------------------------- MCP servers


def _registry(code: str) -> McpToolRegistry:
    registry = McpToolRegistry()
    registry.register("srv", StdioMcpClient(sys.executable, ["-c", code]))
    return registry


@pytest.mark.parametrize(
    ("code", "said"),
    [
        ("raise SystemExit(4)", "exit code 4"),
        ("print('not json')", "Failed to parse"),
        ("print('[1, 2]')", "no response to the request"),
        ('print(\'{"id": 1, "result": 5}\')', "result is not an object"),
        ('print(\'{"id": 1, "error": 5}\')', "unknown MCP error"),
        ('print(\'{"id": 1, "result": {"content": 7}}\')', "content is not a list"),
        ("print('[' * 100000)", "Failed to parse"),
        ("print('x' * (9 * 1024 * 1024))", "is not read"),
    ],
)
def test_a_failing_mcp_server_denies_the_call_and_is_recorded(
    events: list[tuple[str, dict[str, Any]]], code: str, said: str
) -> None:
    result = _registry(code).call_tool("srv/echo", {"x": 1})
    assert not result.is_ok()
    assert "MCP server 'srv' failed, so the call to echo was denied" in (
        result.error or ""
    )
    assert said in (result.error or "")
    [denied] = _kinds(events, "extension.denied")
    assert denied["extension_kind"] == "mcp_server"
    assert denied["extension"] == "srv"
    assert denied["action"] == "tool call echo"


def test_an_unreachable_mcp_server_denies_the_call(
    events: list[tuple[str, dict[str, Any]]], tmp_path: Path
) -> None:
    registry = McpToolRegistry()
    registry.register("srv", StdioMcpClient(str(tmp_path / "no-such-program")))
    result = registry.call_tool("srv/echo", {})
    assert not result.is_ok() and "denied" in (result.error or "")
    assert len(_kinds(events, "extension.denied")) == 1


def test_an_mcp_client_that_raises_or_returns_garbage_denies(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    class Raises:
        def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            raise RuntimeError("boom")

    class Garbage:
        def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            return Rooted(value="text", assumption="", confidence=1.0, provenance=[])

    registry = McpToolRegistry()
    registry.register("a", Raises())  # type: ignore[arg-type]
    registry.register("b", Garbage())  # type: ignore[arg-type]
    assert "client failed" in (registry.call_tool("a/t", {}).error or "")
    assert "not a tool result" in (registry.call_tool("b/t", {}).error or "")
    assert len(_kinds(events, "extension.denied")) == 2


def test_a_tool_error_answer_is_not_a_server_failure(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    reply = json.dumps({"id": 1, "result": {"content": [], "isError": True}})
    result = _registry(f"print({json.dumps(reply)})").call_tool("srv/echo", {})
    assert result.is_ok() and result.unwrap().is_error
    assert _kinds(events, "extension.denied") == []


def test_a_failing_mcp_server_denies_a_tool_call_step(
    events: list[tuple[str, dict[str, Any]]],
) -> None:
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")),
        mcp_registry=_registry("raise SystemExit(4)"),
    )
    # The operator approves the call at the terminal; the server then fails.
    executor.policy_question = lambda question: True
    step = Step(
        action="call",
        provider_hint="mock",
        expected_artifact="",
        tool_call={"name": "srv/echo", "arguments": {}},
    )
    result = executor.execute(intent="i", plan=_make_plan([step]))
    assert not result.is_ok() and "denied" in (result.error or "")
    assert len(_kinds(events, "extension.denied")) == 1


# ------------------------------------------------------- the human override


def test_the_override_is_terminal_only_and_refused_headless(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    """At a terminal a yes allows one step and is recorded; headless, no one is asked."""
    _hook(tmp_path / "hooks", "pre", "guard", _py("raise SystemExit(3)"))
    hooks = HookManager(tmp_path / "hooks")
    always_yes = lambda step: True  # noqa: E731  (what --yolo does for tool calls)

    # No terminal (pytest has none): the default question asks no one, and
    # --yolo's approval does not answer it.
    assert (
        hook_system.ask_operator("Allow it this once? [y/N] ", kind="allow_once")
        is None
    )
    headless = _execute(hooks, approval=always_yes)
    assert not headless.is_ok() and "exited 3" in (headless.error or "")
    assert _kinds(events, "extension.allowed_once") == []

    # An operator at a terminal answers no: still denied.
    asked: list[str] = []
    refused = _execute(hooks, question=lambda q: asked.append(q) or False)
    assert not refused.is_ok()
    assert len(asked) == 1 and "Allow it this once? [y/N]" in asked[0]
    assert "policy hook guard failed" in asked[0]

    # An operator at a terminal answers yes: the step runs, and it is recorded.
    allowed = _execute(hooks, question=lambda q: True)
    assert allowed.is_ok()
    [once] = _kinds(events, "extension.allowed_once")
    assert once["by"] == "operator" and once["extension"] == "guard"
    assert "exited 3" in once["failure"] and once["action"] == "step 1"


def test_the_override_is_not_kept_for_the_next_action(tmp_path: Path) -> None:
    _hook(tmp_path / "hooks", "pre", "guard", _py("raise SystemExit(3)"))
    executor = Executor(
        FakeRouter(FakeAdapter("mock", response_content="out")),
        hook_manager=HookManager(tmp_path / "hooks"),
    )
    asked: list[str] = []
    answers = iter([True, False])
    executor.policy_question = lambda q: asked.append(q) or next(answers)
    plan = _make_plan(
        [
            Step(action="one", provider_hint="mock", expected_artifact="one.txt"),
            Step(action="two", provider_hint="mock", expected_artifact="two.txt"),
        ]
    )
    result = executor.execute(intent="i", plan=plan)
    assert len(asked) == 2  # asked again for step 2, not answered by step 1's yes
    assert not result.is_ok() and "step 2" in (result.error or "").lower()


def test_a_question_that_breaks_is_a_no(
    tmp_path: Path, events: list[tuple[str, dict[str, Any]]]
) -> None:
    _hook(tmp_path / "hooks", "pre", "guard", _py("raise SystemExit(3)"))

    def broken(question: str) -> bool:
        raise OSError("console gone")

    assert not _execute(HookManager(tmp_path / "hooks"), question=broken).is_ok()
    assert _kinds(events, "extension.allowed_once") == []
