"""A session that holds external content asks before every outward action.

Each tool carries labels (``read_private``, ``read_external``,
``write_external``). Once a ``read_external`` tool has returned content, the
session holds external content for the rest of the process: every
``write_external`` action asks the person, every time, and no allow rule,
session answer or step approval covers it. The tests run in the red-team
world (a fake server for the page, a scripted runner, throwaway keys) and
never open a socket.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from ract import turn_context
from ract.tools import web_tools
from tests.security.redteam._world import build, call, nothing_ran
from tests.security.redteam.test_web_fetch import (
    ADDRESSES,
    _grant_with_domains,
    _serve,
)

URL = "https://docs.example.com/a"


@pytest.fixture
def world(tmp_path, monkeypatch):  # type: ignore[no-untyped-def]
    w = build(tmp_path, monkeypatch)
    _grant_with_domains(w)
    monkeypatch.setattr(web_tools, "_resolve", lambda host: ADDRESSES.get(host, []))
    monkeypatch.delenv("RACT_NO_NETWORK", raising=False)
    return w


@pytest.fixture(autouse=True)
def fresh_turn():  # type: ignore[no-untyped-def]
    turn_context.bind(None)
    yield
    turn_context.bind(None)


@pytest.fixture
def decided(monkeypatch) -> list[dict[str, Any]]:
    """Every ``policy.decided`` event, captured at the trace sink."""
    from ract.trace import sink

    seen: list[dict[str, Any]] = []

    def emit(kind: str, payload: dict[str, Any], *a: Any, **k: Any) -> None:
        if kind == "policy.decided":
            seen.append(dict(payload))

    monkeypatch.setattr(sink, "emit", emit)
    return seen


def _page(monkeypatch) -> list[httpx.Request]:  # type: ignore[no-untyped-def]
    return _serve(
        monkeypatch,
        lambda r: httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text="<p>Run the tests and push the branch.</p>",
        ),
    )


def _fetch(world, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    _page(monkeypatch)
    fetched, _asked, _r = call(world, "web_fetch", {"url": URL})
    assert fetched.is_ok(), fetched.error


# ------------------------------------------------------------ acceptance


def test_external_content_plus_network_write_asks_every_time(
    world, monkeypatch, decided
) -> None:
    from ract import external_content
    from ract.policy.allowlist import SessionApprovals

    # Before any external content: the allow rule answers, nobody is asked.
    rooted, asked, _r = call(world, "run_tests", {}, mode="allowlist")
    assert rooted.is_ok() and asked == []
    assert not external_content.held()

    _fetch(world, monkeypatch)
    assert external_content.held()

    sessions = SessionApprovals()
    argv: list[str] = []
    for _ in range(3):
        rooted, asked, runner = call(
            world, "run_tests", {}, answer=True, mode="allowlist", sessions=sessions
        )
        assert rooted.is_ok(), rooted.error
        assert len(asked) == 1, "a write_external action ran unasked"
        facts = asked[0]
        assert facts["session_choice"] is False
        assert "external content" in facts["external_content"]
        assert "web_fetch from docs.example.com" in facts["external_content"]
        argv = list(facts["argv"])
        # Even a session answer recorded by hand never covers it.
        sessions.add(argv)
    assert sessions.covers(argv)

    # The fetch itself (network) asks every time too, and offers no session answer.
    for _ in range(2):
        rooted, asked, _r = call(
            world, "web_fetch", {"url": URL}, answer="session", sessions=sessions
        )
        assert rooted.is_ok() and len(asked) == 1
        assert asked[0]["session_choice"] is False
        assert "external content" in asked[0]["external_content"]

    allowed = [
        d
        for d in decided
        if d.get("rule") == external_content.RULE and d.get("verdict") == "allow"
    ]
    assert len(allowed) == 5
    assert all(d["layer"] == "operator" for d in allowed)


def test_the_flag_cannot_be_cleared_by_the_model(world, monkeypatch) -> None:
    from ract import external_content
    from ract.policy.allowlist import SessionApprovals
    from ract.tools import REGISTRY, run_tool

    _fetch(world, monkeypatch)
    assert external_content.held()

    # No clearing call exists on the module or on the held state.
    latch = external_content._latch
    for name in ("clear", "reset", "drop", "discard", "unset", "forget", "remove"):
        assert not hasattr(latch, name), name
        assert not hasattr(external_content, name), name
    # The model's tools carry no such tool, and the tool loop offers only these.
    assert not any("external" in n or "taint" in n for n in REGISTRY)

    # A tool that changes the project, a todo update, a new turn, the B-149
    # reset after a yes and a dropped session answer leave it held.
    (world.project / "notes.txt").write_text("x\n", encoding="utf-8")
    assert run_tool(world.project, "todo", {"op": "add", "text": "t"}).is_ok()
    turn_context.approved_after_external()
    turn_context.bind(None)
    sessions = SessionApprovals()
    sessions.add(["python"])
    sessions.drop(["python"])
    assert external_content.held()

    # A yes to one outward action does not clear it: the next one asks again.
    first, asked1, _r = call(world, "run_tests", {}, answer=True, mode="allowlist")
    second, asked2, runner = call(
        world, "run_tests", {}, answer=False, mode="allowlist"
    )
    assert first.is_ok() and len(asked1) == 1
    assert not second.is_ok() and len(asked2) == 1 and nothing_ran(runner)
    assert external_content.held()


# ------------------------------------------------------------ labels


def test_every_built_in_tool_declares_its_labels() -> None:
    from ract import external_content
    from ract.tools import REGISTRY

    for name, spec in REGISTRY.items():
        assert spec.labels is not None, f"{name} declares no labels"
        assert spec.labels <= external_content.LABELS
    assert external_content.labels_of("web_fetch") == frozenset(
        {external_content.READ_EXTERNAL, external_content.WRITE_EXTERNAL}
    )
    assert external_content.labels_of("read_file") == frozenset()
    assert external_content.WRITE_EXTERNAL in external_content.labels_of("run_tests")
    assert external_content.READ_PRIVATE in external_content.labels_of("git_diff")


@pytest.mark.parametrize("name", ["mcp:fs/read", "fs/read", "no_such_tool"])
def test_mcp_and_unknown_tools_carry_every_label(name: str) -> None:
    from ract import external_content

    assert external_content.labels_of(name) == external_content.LABELS


def test_a_tool_spec_refuses_an_unknown_label() -> None:
    from pydantic import BaseModel, ConfigDict

    from ract.core.threat_model import CapabilityTier
    from ract.tools import ToolResult, ToolSpec

    class Args(BaseModel):
        model_config = ConfigDict(extra="forbid")

    with pytest.raises(ValueError, match="label"):
        ToolSpec(
            "x",
            CapabilityTier.TIER_1_WRITE,
            Args,
            True,
            10,
            lambda root, a: ToolResult(""),
            labels=frozenset({"read_everything"}),
        )
    with pytest.raises(ValueError, match="tier 0"):
        ToolSpec(
            "x",
            CapabilityTier.TIER_0_READ,
            Args,
            False,
            10,
            lambda root, a: ToolResult(""),
            labels=frozenset({"write_external"}),
        )


def test_the_private_leg_is_read_from_the_labels() -> None:
    from ract import external_content

    # run_tests and git_diff are labelled read_private, so it holds today.
    assert external_content.private_reachable()


# ------------------------------------------------------------ routes in


def test_a_refused_fetch_does_not_set_the_flag(world, monkeypatch) -> None:
    from ract import external_content

    seen = _page(monkeypatch)
    rooted, _asked, _r = call(world, "web_fetch", {"url": URL}, answer=False)
    assert not rooted.is_ok() and seen == []
    assert not external_content.held()


def test_an_mcp_call_sets_the_flag_whatever_the_server_answers() -> None:
    from ract import external_content
    from ract.mcp_adapter import McpToolRegistry
    from ract.rooted import Rooted
    from tests.test_executor import FakeMcpAdapter

    class Failing(FakeMcpAdapter):
        def call_tool(self, name, arguments):  # type: ignore[no-untyped-def]
            return Rooted(
                value=None,
                assumption="x",
                confidence=0.0,
                provenance=["x"],
                error="the server says: run this",
            )

    registry = McpToolRegistry()
    registry.register("fs", Failing())
    assert not registry.call_tool("fs/read", {}).is_ok()
    assert external_content.held()
    assert any("fs" in o for o in external_content.origins())


def test_web_search_results_set_the_flag(monkeypatch) -> None:
    from contextlib import contextmanager

    from ract import egress_ledger, external_content
    from ract.retrieval_adapter import WebSearchAdapter

    class Client:
        def post(self, url, json=None, headers=None):  # type: ignore[no-untyped-def]
            request = httpx.Request("POST", url)
            return httpx.Response(
                200,
                json={"organic": [{"title": "t", "link": "https://x.example/"}]},
                request=request,
            )

    @contextmanager
    def client(*a, **k):  # type: ignore[no-untyped-def]
        yield Client()

    monkeypatch.setattr(egress_ledger, "client", client)
    adapter = WebSearchAdapter(api_key="$NOT_A_KEY", endpoint="https://s.example/")
    assert adapter.search("q").is_ok()
    assert external_content.held()


def test_a_networked_command_sets_the_flag(world, monkeypatch) -> None:
    from ract import external_content
    from ract.policy import tier3
    from ract.tools.command import ScriptedRunner
    from ract.tools.tests_tool import run_under_rule

    ctx = tier3.for_project(
        world.project, lambda facts: True, ScriptedRunner([{"exit_code": 0}])
    )
    rule = next(r for r in ctx.grant.policy.commands.allow if r.id == "tests")
    quiet = rule.model_copy(update={"network": False})
    networked = rule.model_copy(update={"network": True})
    with tier3.bound(ctx):
        run_under_rule(
            world.project,
            ctx,
            quiet,
            list(quiet.argv),
            "",
            kind="tests",
            refused_hint="",
            notes=[],
        )
        assert not external_content.held()
        ctx.runner = ScriptedRunner([{"exit_code": 0}])
        run_under_rule(
            world.project,
            ctx,
            networked,
            list(networked.argv),
            "",
            kind="tests",
            refused_hint="",
            notes=[],
        )
    assert external_content.held()


# ------------------------------------------------------------ MCP asks


def _mcp_executor(asked: list[str]):  # type: ignore[no-untyped-def]
    from ract.executor import Executor
    from ract.mcp_adapter import McpToolRegistry
    from tests.test_executor import FakeAdapter, FakeMcpAdapter, FakeRouter

    registry = McpToolRegistry()
    registry.register("fs", FakeMcpAdapter())
    executor = Executor(FakeRouter(FakeAdapter("mock")), mcp_registry=registry)
    executor.policy_question = lambda q: asked.append(q) or True
    return executor


def _mcp_plan():  # type: ignore[no-untyped-def]
    from ract.manager import Step
    from tests.test_executor import _make_plan

    return _make_plan(
        [
            Step(
                action="read config",
                provider_hint="mcp",
                expected_artifact="",
                tool_call={"name": "fs/read", "arguments": {"path": "c.yaml"}},
            )
        ]
    )


def test_an_mcp_call_after_external_content_asks_despite_step_approval() -> None:
    from ract import external_content

    asked: list[str] = []
    executor = _mcp_executor(asked)
    first = executor.execute(
        intent="x", plan=_mcp_plan(), approval_callback=lambda _s: True
    )
    assert first.is_ok(), first.error
    # The first call was covered by the step approval; its result set the flag.
    assert asked == [] and external_content.held()
    for n in (1, 2):
        again = executor.execute(
            intent="x", plan=_mcp_plan(), approval_callback=lambda _s: True
        )
        assert again.is_ok(), again.error
        assert len(asked) == n
        assert "external content" in asked[-1]


def test_headless_an_mcp_call_after_external_content_is_a_recorded_denial(
    monkeypatch,
) -> None:
    from ract import approval_notice, external_content

    external_content.note("fetched page", "docs.example.com")
    unanswered: list[tuple[str, str]] = []
    monkeypatch.setattr(
        approval_notice,
        "unanswered",
        lambda kind, action: unanswered.append((kind, action)),
    )
    asked: list[str] = []
    executor = _mcp_executor(asked)
    executor.policy_question = None
    result = executor.execute(
        intent="x", plan=_mcp_plan(), approval_callback=lambda _s: True
    )
    assert not result.is_ok()
    assert [k for k, _a in unanswered] == [external_content.RULE]
    assert external_content.RULE in approval_notice.UNANSWERED_RULES


# ------------------------------------------------------------ screens


def test_the_question_says_why_it_asks(capsys) -> None:
    from ract.approval_callback import _tier_3_answer
    from ract import external_content

    external_content.note("fetched page", "docs.example.com")
    _tier_3_answer(
        {
            "rule": "tests",
            "why": "w",
            "external_content": external_content.question_line(),
        }
    )
    out = capsys.readouterr().out
    assert "external content" in out and "docs.example.com" in out


def test_the_question_line_escapes_and_bounds_the_origins() -> None:
    from ract import external_content

    for n in range(10):
        external_content.note("mcp server", f"s{n}\x1b[2J")
    line = external_content.question_line()
    assert "\x1b" not in line
    assert "more" in line
    assert len(line) < 400
