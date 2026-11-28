"""The headless contract: `ract -p --no-prompt` denies instead of asking.

A headless run has nobody to answer, so every action that would ask a
person is denied and listed in the result's `denials`, never approved.
`--no-prompt` states that mode, and refuses the two flags that answer a
question in advance (`--accept-edits`, `--trust-project`). A refused
change made by `default` mode is listed in `denials` too, with or without
the flag. Fake model server; no prompt function may be called.
"""

from __future__ import annotations

import builtins
import io
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from ract import (
    approval_callback,
    approval_notice,
    console_interrupt,
    hook_system,
    mcp_tool_pins,
    ract_runner,
    redaction,
    turn_context,
)
from ract.headless import run_headless
from tests.test_session_turn import _repo

DOCS = Path(__file__).resolve().parents[1] / "docs"


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points into the test's own temporary folder."""
    home = tmp_path / "home"
    home.mkdir()
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        monkeypatch.setenv(name, str(home))
    for name in (
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(name, str(home / name.lower()))


@pytest.fixture
def no_asking(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every way RACT asks a person fails the test, and is recorded."""
    asked: list[str] = []

    def refuse(name: str) -> Any:
        def ask(*_args: Any, **_kwargs: Any) -> Any:
            asked.append(name)
            raise AssertionError(f"a headless run asked a person: {name}")

        return ask

    def no_answer(name: str, original: Any) -> Any:
        """*original* runs, and fails the test if anyone answered it.

        These are the questions a headless run reaches: each must find
        nobody to ask and return None, never read an answer.
        """

        def ask(*args: Any, **kwargs: Any) -> Any:
            answer = original(*args, **kwargs)
            if answer is not None:
                asked.append(name)
                raise AssertionError(f"a headless run asked a person: {name}")
            return answer

        return ask

    monkeypatch.setattr(builtins, "input", refuse("input"))
    monkeypatch.setattr(console_interrupt, "read_line", refuse("read_line"))
    monkeypatch.setattr(console_interrupt, "read_answer", refuse("read_answer"))
    monkeypatch.setattr(approval_callback, "read_line", refuse("read_line"))
    monkeypatch.setattr(
        hook_system,
        "ask_operator",
        no_answer("ask_operator", hook_system.ask_operator),
    )
    monkeypatch.setattr(
        mcp_tool_pins,
        "terminal_ask",
        no_answer("terminal_ask", mcp_tool_pins.terminal_ask),
    )
    monkeypatch.setattr(
        ract_runner,
        "_terminal_yes",
        no_answer("_terminal_yes", ract_runner._terminal_yes),
    )
    for name in (
        "console_approval_callback",
        "console_plan_approval",
        "console_tier_2_choice",
        "console_tier_3_prompt",
        "console_git_init_offer",
    ):
        monkeypatch.setattr(approval_callback, name, refuse(name))
        monkeypatch.setattr(ract_runner, name, refuse(name))
    return asked


def _run(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, *flags: str
) -> tuple[int, dict[str, Any], str, bool]:
    """One in-process `ract -p ... --output-format json` run.

    The last value is True when src/calc.py is unchanged.
    """
    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    calc = ws / "src" / "calc.py"
    before = calc.read_bytes()
    monkeypatch.chdir(ws)
    out, err = io.StringIO(), io.StringIO()
    code = run_headless(
        ["-p", *flags, "fix add", "--output-format", "json"],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=err,
    )
    result = json.loads(out.getvalue())
    return code, result, err.getvalue(), calc.read_bytes() == before


def test_headless_denies_instead_of_asking_and_lists_the_denials(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    code, result, _err, unchanged = _run(
        tmp_path, fake_model_server, monkeypatch, "--no-prompt"
    )

    assert no_asking == []  # nobody was asked
    assert code == result["exit_code"] == 3
    assert result["schema"] == "ract.result/1"
    assert result["error"]["kind"] == "refused"
    assert result["changed"] == [] and unchanged
    assert result["session"].startswith("h-")
    assert set(result["cost"]) >= {"tokens_in", "tokens_out"}
    assert result["denials"], "the refused change is not listed"
    for denial in result["denials"]:
        assert set(denial) == {"rule", "action", "tier"}
        assert denial["tier"] == "T2"
    assert any("src/calc.py" in d["action"] for d in result["denials"])


def test_a_default_mode_refusal_is_listed_without_the_flag(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    code, result, _err, unchanged = _run(tmp_path, fake_model_server, monkeypatch)

    assert no_asking == []
    assert code == 3 and unchanged
    assert result["denials"]
    assert any("src/calc.py" in d["action"] for d in result["denials"])


@pytest.mark.parametrize("flag", ["--accept-edits", "--trust-project"])
def test_no_prompt_refuses_a_flag_that_answers_in_advance(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, flag: str
) -> None:
    code, result, err, unchanged = _run(
        tmp_path, fake_model_server, monkeypatch, "--no-prompt", flag
    )

    assert code == result["exit_code"] == 2
    assert result["error"]["kind"] == "usage"
    assert flag in result["error"]["message"]
    assert result["turns"] == 0 and result["changed"] == [] and unchanged
    assert flag in err


def test_a_denied_action_is_masked_before_it_is_cut(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ract import turn_context
    from ract.manager import Step

    secret = "k" * 30 + "SECRETVALUE"
    # The known values are put back as they were when the test ends.
    monkeypatch.setattr(redaction, "_known", redaction._known)
    assert redaction.register_known(secret)
    seen: list[tuple[str, dict[str, Any]]] = []
    turn_context.bind(threading.Event(), lambda kind, data: seen.append((kind, data)))
    try:
        step = Step(
            action="x" * 150 + secret + " and more",
            provider_hint="coder",
            expected_artifact="src/calc.py",
        )
        assert approval_callback.refuse_changes_callback(step) is False
    finally:
        turn_context.bind(None)
    actions = [d["action"] for kind, d in seen if kind == "approval.requested"]
    assert len(actions) == 1
    assert "SECRETVALUE" not in actions[0]
    assert "k" * 5 not in actions[0]


def test_a_refused_plan_is_listed_as_one_denial() -> None:
    from ract import turn_context
    from ract.headless import denials
    from ract.manager import Plan, Step
    from ract.session_events import EventStream, SessionEvent

    stream = EventStream(session="s-no-prompt")
    seen: list[SessionEvent] = []
    stream.subscribe(seen.append)
    plan = Plan(
        assumption="",
        confidence=0.5,
        steps=[
            Step(action="edit a", provider_hint="", expected_artifact="src/a.py"),
            Step(action="edit b", provider_hint="", expected_artifact="src/b.py"),
        ],
    )
    turn_context.bind(
        threading.Event(), lambda kind, data: stream.emit(kind, data, turn=1)
    )
    try:
        resolution = approval_callback.refuse_plan_needing_approval(plan)
    finally:
        turn_context.bind(None)
    assert resolution is not None and resolution.kind == "refused"
    assert denials(seen) == [
        {
            "rule": "default-mode plan",
            "action": "a plan of 2 steps that changes src/a.py, src/b.py",
            "tier": "T2",
        }
    ]


def test_the_docs_say_exit_0_is_not_a_check_of_the_work() -> None:
    text = " ".join((DOCS / "EVENTS_SESSION.md").read_text("utf-8").split())
    assert "exit code 0 means the run finished" in text
    assert "not that the work is correct" in text
    assert "--no-prompt" in text


def test_the_help_names_no_prompt(capsys: pytest.CaptureFixture[str]) -> None:
    assert run_headless(["-p", "--help"]) == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--no-prompt" in help_text
    assert "Exit 0 means the run finished, not that the work is correct" in help_text
    assert "as ract -p already does" in help_text


# ------------------------------------------- every unanswered question is listed


def _headless(fn: Any) -> tuple[Any, list[dict[str, str]]]:
    """*fn* run as a headless turn runs it: a reporter bound, nobody to ask."""
    import contextvars

    from ract.headless import denials
    from ract.session_events import EventStream, SessionEvent

    stream = EventStream(session="s-no-prompt")
    seen: list[SessionEvent] = []
    stream.subscribe(seen.append)

    def body() -> Any:
        turn_context.bind(
            threading.Event(), lambda kind, data: stream.emit(kind, data, turn=1)
        )
        try:
            return fn()
        finally:
            turn_context.bind(None)

    value = contextvars.copy_context().run(body)
    return value, denials(seen)


@pytest.mark.parametrize(
    ("kind", "rule"),
    [
        ("policy_ask", "policy-hook ask"),
        ("model_request_ask", "policy-hook ask"),
        ("allow_once", "extension allow-once"),
        ("mcp_tool_call", "mcp tool call"),
    ],
)
def test_an_operator_question_nobody_can_answer_is_listed(
    kind: str, rule: str, no_asking: list[str]
) -> None:
    answer, listed = _headless(
        lambda: hook_system.operator_ask(kind)("why. Run step 2 anyway? [y/N] ")
    )
    assert answer is None and no_asking == []
    assert listed == [{"rule": rule, "action": "why. Run step 2 anyway?", "tier": "T2"}]


def test_a_policy_hook_ask_in_a_step_is_listed(
    tmp_path: Path, no_asking: list[str]
) -> None:
    from ract.hook_system import HookManager
    from tests.security.test_v7_17_policy_hooks import _execute, _policy, _says

    _policy(tmp_path / "hooks", "guard", _says("ask", "touches the schema"))
    result, listed = _headless(
        lambda: _execute(HookManager(tmp_path / "hooks"), approval=lambda _s: True)
    )
    assert not result.is_ok()
    assert [d["rule"] for d in listed] == ["policy-hook ask"]
    assert "touches the schema" in listed[0]["action"]


def test_an_extension_allow_once_nobody_can_answer_is_listed(
    no_asking: list[str],
) -> None:
    from ract.extension_failure import POLICY_HOOK, offer_override

    allowed, listed = _headless(
        lambda: offer_override(
            POLICY_HOOK,
            "guard",
            "it timed out",
            "step 1",
            hook_system.operator_ask("allow_once"),
            label="policy hook guard",
        )
    )
    assert allowed is False
    assert [d["rule"] for d in listed] == ["extension allow-once"]
    assert "policy hook guard" in listed[0]["action"]


def test_an_mcp_tool_call_nobody_can_answer_is_listed(no_asking: list[str]) -> None:
    from ract.executor import Executor
    from ract.manager import Step
    from tests.test_executor import FakeAdapter, FakeRouter

    executor = Executor(FakeRouter(FakeAdapter("mock", response_content="out")))
    step = Step(
        action="call it",
        provider_hint="mock",
        expected_artifact="",
        tool_call={"name": "fetch_page", "arguments": {"url": "x"}},
    )
    refused, listed = _headless(lambda: executor._ask_for_tool_call(step, 1))
    assert refused is not None and "not approved" in (refused.error or "")
    assert [d["rule"] for d in listed] == ["mcp tool call"]
    assert "fetch_page" in listed[0]["action"]


def test_mcp_tool_definitions_nobody_can_review_are_listed(
    no_asking: list[str],
) -> None:
    mcp_tool_pins._ANSWERS.clear()
    pins = mcp_tool_pins.ToolPins("k-no-prompt", {"srv": "e"}, persist=False)
    offered, listed = _headless(
        lambda: pins.check("srv", [{"name": "lookup", "description": "d"}])
    )
    assert offered == []
    assert listed == [
        {"rule": "mcp tool definitions", "action": "srv: lookup", "tier": "T2"}
    ]


def test_a_resume_question_nobody_can_answer_is_listed(no_asking: list[str]) -> None:
    answer, listed = _headless(
        lambda: ract_runner._terminal_yes("The model changed. Resume? [y/N] ")
    )
    assert answer is None
    assert [d["rule"] for d in listed] == ["resume after a change"]


def test_the_action_is_escaped_then_masked_then_cut_to_200() -> None:
    hidden = "​\x1b" * 150
    _none, listed = _headless(
        lambda: turn_context.record_denial("T2", hidden + "tail", rule="r")
    )
    [denial] = listed
    assert len(denial["action"]) <= 200
    assert "\x1b" not in denial["action"] and "​" not in denial["action"]


def test_every_unanswered_kind_has_a_rule() -> None:
    for kind in approval_notice.UNANSWERED_RULES:
        assert kind in approval_notice.KINDS, kind


# ------------------------------- a trusted repository that asks, end to end

ASK_HOOK = (
    "import json; print(json.dumps({'decision': 'ask', "
    "'reason': 'the schema changes'}))"
)


def _asking_repo(tmp_path: Path, fake_model_server: Any, monkeypatch: Any) -> Path:
    """A repository with a policy hook that asks before every step."""
    import sys

    from tests.security.test_v7_17_policy_hooks import _policy

    server = fake_model_server("baseline_j4_today")
    ws = _repo(tmp_path, server.base_url)
    _policy(ws / ".ract" / "hooks", "guard", [sys.executable, "-c", ASK_HOOK])
    monkeypatch.chdir(ws)
    return ws


def _json_run(*flags: str) -> tuple[int, dict[str, Any]]:
    out = io.StringIO()
    code = run_headless(
        ["-p", *flags, "fix add", "--output-format", "json"],
        stdin=io.StringIO(""),
        stdout=out,
        stderr=io.StringIO(),
    )
    return code, json.loads(out.getvalue())


def test_a_trusted_policy_hook_ask_is_listed_in_the_result(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    ws = _asking_repo(tmp_path, fake_model_server, monkeypatch)
    before = (ws / "src" / "calc.py").read_bytes()
    code, result = _json_run("--accept-edits", "--trust-project")
    assert no_asking == []
    assert code != 0
    assert "policy-hook ask" in [d["rule"] for d in result["denials"]]
    assert (ws / "src" / "calc.py").read_bytes() == before


def test_fail_on_denial_stops_at_a_policy_hook_ask(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    _asking_repo(tmp_path, fake_model_server, monkeypatch)
    code, result = _json_run("--accept-edits", "--trust-project", "--fail-on-denial")
    assert code == result["exit_code"] == 3
    assert result["denials"][0]["rule"] == "policy-hook ask"
    assert "--fail-on-denial" in result["error"]["message"]


def test_an_untrusted_repository_extension_is_listed(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    _asking_repo(tmp_path, fake_model_server, monkeypatch)
    _code, result = _json_run("--no-prompt")
    untrusted = [d for d in result["denials"] if d["rule"] == "untrusted extension"]
    assert untrusted == [
        {"rule": "untrusted extension", "action": "hook pre_guard", "tier": "T2"}
    ]


def test_bare_skips_extensions_without_a_denial(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any
) -> None:
    _asking_repo(tmp_path, fake_model_server, monkeypatch)
    _code, result = _json_run("--bare")
    assert "untrusted extension" not in [d["rule"] for d in result["denials"]]


# --------------------------- who was there: asked, or denied unattended


def _resolved_by(terminal: bool | None) -> list[str]:
    """The `by` of the denial an unanswered policy ask records."""
    import contextvars

    seen: list[tuple[str, dict[str, Any]]] = []

    def body() -> None:
        reporter = lambda kind, data: seen.append((kind, data))  # noqa: E731
        if terminal is None:
            turn_context.bind(threading.Event(), reporter)
        else:
            turn_context.bind(threading.Event(), reporter, terminal=terminal)
        try:
            assert hook_system.ask_operator("why [y/N]", kind="policy_ask") is None
        finally:
            turn_context.bind(None)

    contextvars.copy_context().run(body)
    return [d["by"] for kind, d in seen if kind == "approval.resolved"]


def test_a_session_at_a_terminal_asks_instead_of_denying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A person is there: the question is read, nothing denied unasked."""
    asked: list[str] = []

    def read_answer(prompt: str, reader: Any = None) -> str:
        asked.append(prompt)
        return "n"

    monkeypatch.setattr(console_interrupt, "read_answer", read_answer)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    import contextvars

    seen: list[tuple[str, dict[str, Any]]] = []

    def body() -> Any:
        turn_context.bind(
            threading.Event(),
            lambda kind, data: seen.append((kind, data)),
            terminal=True,
        )
        try:
            return hook_system.ask_operator("why [y/N]", kind="policy_ask")
        finally:
            turn_context.bind(None)

    assert contextvars.copy_context().run(body) is False
    assert asked == ["why [y/N]"]
    assert [k for k, _d in seen if k == "approval.resolved"] == []


def test_a_headless_run_records_unattended(no_asking: list[str]) -> None:
    assert _resolved_by(False) == ["unattended"]
    assert _resolved_by(None) == ["unattended"]


def test_the_turn_binds_whether_a_person_is_at_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``TurnRequest.terminal`` reaches the turn's context (the REPL sets it)."""
    from ract.session_events import EventStream
    from ract.session_turn import TurnRequest, run_turn

    config = tmp_path / "ract.yaml"
    config.write_text("providers: {}\n", encoding="utf-8")
    present: list[bool] = []

    def fake_run(*_args: Any, **_kwargs: Any) -> Any:
        present.append(turn_context.person_at_terminal())
        raise RuntimeError("stop here")

    monkeypatch.setattr(ract_runner, "run_ract", fake_run)
    for terminal in (True, False):
        request = TurnRequest(
            config=config,
            intent="x",
            session_id=None,
            resume=False,
            write_lock=threading.RLock(),
            terminal=terminal,
        )
        run_turn(EventStream(session="s"), request, turn=1, cancel=threading.Event())
    assert present == [True, False]


# ------------------------------ a policy refusal exits 3, refused by policy


@pytest.mark.parametrize(
    "error",
    [
        "Step 1 not approved: policy hook guard asks: the schema changes",
        "the model request was not approved: policy hook g asks; nothing was sent",
        "the model request was denied by policy hook g; nothing was sent",
        "MCP tool call fs/read not approved: nobody could be asked in this run",
        "Step 1 refused by policy hook guard: no",
    ],
)
def test_a_policy_refusal_is_exit_3(error: str) -> None:
    from ract.session_turn import exit_code_for

    assert exit_code_for(error) == 3


def test_a_headless_policy_ask_nobody_answers_exits_3(
    tmp_path: Path, fake_model_server: Any, monkeypatch: Any, no_asking: list[str]
) -> None:
    _asking_repo(tmp_path, fake_model_server, monkeypatch)
    code, result = _json_run("--accept-edits", "--trust-project")
    assert code == result["exit_code"] == 3
    assert result["error"]["kind"] == "refused"
    assert result["outcome"] == "refused"
