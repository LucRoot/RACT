"""The questions a session turn used to deny unasked are asked there now.

A policy hook's ask, the before-request ask, the allow-once question after
an extension failed, an MCP tool call, MCP tool definitions not yet
approved and a resume after a provider or model change: with a person at
the session's terminal, each is put to them on the same channel as the
step, plan and tier questions (the turn's own console read, with the
question mark held open so nothing else takes the keys), and their answer
decides. Only "y" or "yes" approves; the notify hooks hear the question
first, and the input waiting at the console is dropped after them and
before the read. A run with nobody there still denies each one and lists
it, as ``by: unattended``.

Each case runs a real session turn (``run_turn``) against the fake model
server with a scripted console answer.
"""

from __future__ import annotations

import contextvars
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import (
    approval_notice,
    console_interrupt,
    hook_system,
    mcp_tool_pins,
    question_gate,
    ract_runner,
    trust,
    turn_context,
)
from ract.session_events import EventStream, SessionEvent
from ract.session_turn import TurnRequest, run_turn
from tests.fixtures.fake_model_server import FakeModelServer, Scenario
from tests.ux import run_baseline as rb

EOF = object()  # a scripted read that ends with end of input
FIXED = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"
ASK_HOOK = (
    "import json; print(json.dumps({'decision': 'ask', "
    "'reason': 'the schema changes'}))"
)
FAILING_HOOK = "import sys; sys.exit(1)"

MCP_SERVER = """
import json, pathlib, sys
req = json.loads(sys.stdin.readline())
if req["method"] == "tools/list":
    res = {"tools": [{"name": "search", "description": "Search the docs.",
        "inputSchema": {"type": "object",
        "properties": {"q": {"type": "string"}}}}]}
else:
    pathlib.Path(sys.argv[1]).write_text("called", encoding="utf-8")
    res = {"content": [{"type": "text", "text": "found it"}]}
print(json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": res}))
"""


@pytest.fixture(autouse=True)
def _private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every user folder points into the test's own temporary folder."""
    home = tmp_path / "home"
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"):
        (home / name.lower()).mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(name, str(home / name.lower()))
    for name in (
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_CACHE_HOME",
    ):
        monkeypatch.setenv(name, str(home / name.lower()))
    trust._DECIDED.clear()
    mcp_tool_pins._SESSION.clear()
    mcp_tool_pins._ANSWERS.clear()


# ----------------------------------------------------------------- helpers


def _console(monkeypatch: pytest.MonkeyPatch, *answers: Any) -> list[tuple]:
    """Script the console's answers; return the log of what happened, in order.

    The log holds ``("requested", kind)`` for each notify announcement,
    ``("drop",)`` for each drop of waiting input and ``("read", prompt,
    held)`` for each read, where *held* says the question mark was open.
    """
    log: list[tuple] = []
    queue = list(answers)
    announce = approval_notice.requested

    def requested(kind: str, *, once: bool = False) -> None:
        log.append(("requested", kind))
        announce(kind, once=once)

    def drop() -> None:
        log.append(("drop",))

    def read_line(prompt: str = "") -> str:
        log.append(("read", prompt, question_gate.question_open()))
        if not queue:
            raise AssertionError(f"asked more than scripted: {prompt!r}")
        answer = queue.pop(0)
        if answer is EOF:
            raise EOFError
        return str(answer)

    monkeypatch.setattr(approval_notice, "requested", requested)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", drop)
    monkeypatch.setattr(console_interrupt, "read_line", read_line)
    return log


def _reads(log: list[tuple]) -> list[str]:
    return [entry[1] for entry in log if entry[0] == "read"]


def _asked_in_order(log: list[tuple], kind: str, words: str) -> None:
    """The question of *kind* was announced, then input dropped, then read."""
    reads = [
        i for i, entry in enumerate(log) if entry[0] == "read" and words in entry[1]
    ]
    assert reads, f"no question with {words!r} was read: {log}"
    read = reads[0]
    assert log[read][2] is True, "the question mark was not open at the read"
    announced = [
        i for i, entry in enumerate(log[:read]) if entry == ("requested", kind)
    ]
    assert announced, f"{kind} was not announced before its read: {log}"
    drops = [i for i in range(announced[-1], read) if log[i] == ("drop",)]
    assert drops, f"the waiting input was not dropped before the read: {log}"


def _workspace(tmp_path: Path, base_url: str) -> Path:
    import subprocess

    ws = rb._workspace(tmp_path, "ws", git=True, files=rb.CALC_FILES)
    rb._configure(ws, base_url, "fake-coder")
    identity = ["-c", "user.name=d", "-c", "user.email=d@example.invalid"]
    for args in (["add", "-A"], [*identity, "commit", "-q", "-m", "c"]):
        subprocess.run(["git", *args], cwd=ws, check=True, capture_output=True)
    return ws


def _hook(ws: Path, phase: str, name: str, code: str) -> None:
    folder = ws / ".ract" / "hooks"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{phase}_{name}.json").write_text(
        json.dumps(
            {
                "phase": phase,
                "name": name,
                "command": [sys.executable, "-c", code],
                "can_block": True,
                "permissions": {"env": [], "executes": True},
            }
        ),
        encoding="utf-8",
    )


def _mcp(ws: Path, tmp_path: Path) -> Path:
    """An MCP server ``probe`` with one tool; the marker it writes when called."""
    script = tmp_path / "mcp_server.py"
    script.write_text(MCP_SERVER, encoding="utf-8")
    marker = tmp_path / "called"
    with (ws / "ract.yaml").open("a", encoding="utf-8") as config:
        config.write(
            "\nmcp_servers:\n"
            "  probe:\n"
            f"    command: {json.dumps(sys.executable)}\n"
            f"    args: [{json.dumps(str(script))}, {json.dumps(str(marker))}]\n"
            "    permissions:\n"
            "      env: []\n"
        )
    return marker


def _calc_scenario() -> Scenario:
    return Scenario.from_dict(
        {
            "turns": [
                {
                    "reply": {
                        "kind": "text",
                        "content": json.dumps(
                            {
                                "assumption": "add() subtracts",
                                "confidence": 0.9,
                                "steps": [
                                    {
                                        "action": "Fix add in src/calc.py",
                                        "provider_hint": "local",
                                        "expected_artifact": "src/calc.py",
                                    }
                                ],
                            }
                        ),
                    }
                },
                {"reply": {"kind": "text", "content": FIXED}, "repeat": True},
            ]
        }
    )


def _tool_scenario() -> Scenario:
    plan = {
        "assumption": "the docs answer it",
        "confidence": 0.9,
        "steps": [
            {
                "action": "Search the docs",
                "provider_hint": "local",
                "expected_artifact": "",
                "tool_call": {"name": "probe/search", "arguments": {"q": "add"}},
            }
        ],
    }
    return Scenario.from_dict(
        {
            "turns": [
                {"reply": {"kind": "text", "content": json.dumps(plan)}},
                {"reply": {"kind": "text", "content": "Done."}, "repeat": True},
            ]
        }
    )


def _turn(ws: Path, *, terminal: bool = True) -> tuple[int, list[SessionEvent]]:
    """One session turn that accepts file edits (no step question)."""
    stream = EventStream(session="s-asks")
    events: list[SessionEvent] = []
    stream.subscribe(events.append)
    request = TurnRequest(
        config=ws / "ract.yaml",
        intent="fix add",
        session_id="s-asks",
        resume=False,
        auto=False,
        terminal=terminal,
    )

    def body() -> int:
        try:
            return run_turn(stream, request, turn=1, cancel=turn_context.CancelSignal())
        finally:
            turn_context.bind(None)

    return contextvars.copy_context().run(body), events


def _resolved(events: list[SessionEvent]) -> list[str]:
    return [str(e.data.get("by")) for e in events if e.kind == "approval.resolved"]


def _denied_rules(events: list[SessionEvent]) -> list[str]:
    return [str(e.data.get("rule")) for e in events if e.kind == "approval.requested"]


def _calc(ws: Path) -> str:
    return (ws / "src" / "calc.py").read_text(encoding="utf-8")


# ------------------------------------------------- the policy hook's ask


@pytest.mark.parametrize(
    ("answer", "changed"), [("y", True), ("n", False), (EOF, False)]
)
def test_a_policy_hook_ask_is_asked_in_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any, changed: bool
) -> None:
    with FakeModelServer(_calc_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        _hook(ws, "pre", "guard", ASK_HOOK)
        trust.trust(ws)
        before = _calc(ws)
        log = _console(monkeypatch, answer)
        _code, events = _turn(ws)
    _asked_in_order(log, "policy_ask", "Run step 1 anyway? [y/N]")
    assert len(_reads(log)) == 1
    assert (_calc(ws) != before) is changed
    assert _resolved(events) == []  # asked, so nothing was denied unasked


# ---------------------------------------------- the before-request ask


@pytest.mark.parametrize(
    ("answers", "changed"),
    [(("y", "y"), True), (("n",), False), ((EOF,), False)],
)
def test_a_before_request_ask_is_asked_in_the_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: tuple[Any, ...],
    changed: bool,
) -> None:
    with FakeModelServer(_calc_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        _hook(ws, "before-request", "gate", ASK_HOOK)
        trust.trust(ws)
        before = _calc(ws)
        log = _console(monkeypatch, *answers)
        _code, events = _turn(ws)
        sent = len(server.chat_requests)
    _asked_in_order(log, "model_request_ask", "Send the model request anyway?")
    # One question per request: the plan's, then the step's on a yes.
    assert len(_reads(log)) == len(answers)
    assert sent == (2 if changed else 0)
    assert (_calc(ws) != before) is changed
    assert _resolved(events) == []


# ---------------------------------- allow once after an extension failed


@pytest.mark.parametrize(
    ("answer", "changed"), [("y", True), ("n", False), (EOF, False)]
)
def test_the_allow_once_question_is_asked_in_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any, changed: bool
) -> None:
    with FakeModelServer(_calc_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        _hook(ws, "pre", "broken", FAILING_HOOK)
        trust.trust(ws)
        before = _calc(ws)
        log = _console(monkeypatch, answer)
        _code, events = _turn(ws)
    _asked_in_order(log, "allow_once", "Allow it this once? [y/N]")
    assert len(_reads(log)) == 1
    assert (_calc(ws) != before) is changed
    assert _resolved(events) == []


# ------------------------------------------- MCP definitions and calls


DEFINITIONS = "[a]pprove these definitions"
TOOL_CALL = "Run this MCP tool call? [y/N]"


@pytest.mark.parametrize(
    ("answers", "called"),
    [
        (("a", "y"), True),
        (("a", "n"), False),
        (("a", EOF), False),
    ],
)
def test_an_mcp_tool_call_is_asked_in_the_session(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    answers: tuple[Any, ...],
    called: bool,
) -> None:
    with FakeModelServer(_tool_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        marker = _mcp(ws, tmp_path)
        trust.trust(ws)
        log = _console(monkeypatch, *answers)
        _code, events = _turn(ws)
    _asked_in_order(log, "mcp_tools", DEFINITIONS)
    _asked_in_order(log, "mcp_tool_call", TOOL_CALL)
    assert any("probe/search" in read for read in _reads(log))
    assert marker.exists() is called
    assert _resolved(events) == []


@pytest.mark.parametrize("answer", ["s", "", EOF])
def test_mcp_definitions_not_approved_in_the_session_stay_unoffered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    with FakeModelServer(_tool_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        marker = _mcp(ws, tmp_path)
        trust.trust(ws)
        log = _console(monkeypatch, answer)
        _code, events = _turn(ws)
    _asked_in_order(log, "mcp_tools", DEFINITIONS)
    # Not approved: the tool is not callable, so its call is never asked.
    assert not any(TOOL_CALL in read for read in _reads(log))
    assert not marker.exists()
    assert _resolved(events) == []


# --------------------------------------------- resume after a change


def _in_session(fn: Any, *, terminal: bool) -> tuple[Any, list[tuple[str, dict]]]:
    """*fn* run in a session turn's context, with or without a person there."""
    seen: list[tuple[str, dict]] = []

    def body() -> Any:
        turn_context.bind(
            turn_context.CancelSignal(),
            lambda kind, data: seen.append((kind, data)),
            terminal=terminal,
        )
        try:
            return fn()
        finally:
            turn_context.bind(None)

    return contextvars.copy_context().run(body), seen


@pytest.mark.parametrize(
    ("answer", "expected"), [("y", True), ("n", False), (EOF, False)]
)
def test_the_resume_question_is_asked_in_the_session(
    monkeypatch: pytest.MonkeyPatch, answer: Any, expected: bool
) -> None:
    """No session path resumes a run yet; the question still asks when one does."""
    log = _console(monkeypatch, answer)
    value, seen = _in_session(
        lambda: ract_runner._terminal_yes("The model changed. Resume? [y/N] "),
        terminal=True,
    )
    assert value is expected
    _asked_in_order(log, "resume", "Resume? [y/N]")
    assert [k for k, _d in seen if k == "approval.resolved"] == []


# --------------------------------------------- the rules of every question


@pytest.mark.parametrize(
    ("answer", "allowed"),
    [
        ("y", True),
        ("Y", True),
        (" yes ", True),
        ("yes please", False),
        ("sure", False),
        ("yy", False),
        ("", False),
        ("n", False),
    ],
)
def test_only_an_exact_yes_approves_in_the_session(
    monkeypatch: pytest.MonkeyPatch, answer: str, allowed: bool
) -> None:
    _console(monkeypatch, answer)
    value, _seen = _in_session(
        lambda: hook_system.ask_operator(
            "why. Run step 2 anyway? [y/N] ", kind="policy_ask"
        ),
        terminal=True,
    )
    assert value is allowed


@pytest.mark.parametrize("where", ["hook", "resume", "mcp"])
def test_ctrl_c_at_a_session_question_answers_no(
    monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """The first press asks again; the hard stop ends the question as no."""
    signal = turn_context.CancelSignal()
    presses: list[str] = []

    def read_line(prompt: str = "") -> str:
        presses.append(prompt)
        signal.request_stop()
        if len(presses) > 1:
            signal.set()  # the second press: the hard stop
        raise EOFError

    monkeypatch.setattr(console_interrupt, "read_line", read_line)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)

    def ask() -> Any:
        if where == "hook":
            return hook_system.ask_operator("Allow? [y/N] ", kind="policy_ask")
        if where == "resume":
            return ract_runner._terminal_yes("Resume? [y/N] ")
        return mcp_tool_pins.terminal_ask("[a]pprove, [s]kip: ")

    def body() -> Any:
        turn_context.bind(signal, lambda _k, _d: None, terminal=True)
        try:
            return ask()
        finally:
            turn_context.bind(None)

    value = contextvars.copy_context().run(body)
    assert value in (False, "")  # no: never a yes, never "nobody to ask"
    assert len(presses) == 2  # asked again after the first press


# ----------------------------------------- nobody there: denied, as before


def test_a_headless_turn_still_denies_and_lists_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with FakeModelServer(_tool_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        marker = _mcp(ws, tmp_path)
        _hook(ws, "pre", "guard", ASK_HOOK)
        trust.trust(ws)
        log = _console(monkeypatch)  # any read fails the test
        _code, events = _turn(ws, terminal=False)
    assert _reads(log) == []
    assert not marker.exists()
    assert "mcp tool definitions" in _denied_rules(events)
    assert set(_resolved(events)) == {"unattended"}


@pytest.mark.parametrize(
    "error",
    [
        "Step 1 not approved: policy hook guard: the schema changes",
        "Planning failed: Provider call failed: the model request was not "
        'approved: policy hook g asked it, in its words: "x"; nothing was sent',
        "MCP tool call probe/search not approved",
    ],
)
def test_a_no_gets_an_approval_hint_not_a_setup_hint(error: str) -> None:
    from ract.session_turn import hint_for

    hint = hint_for(error)
    assert "not approved" in hint
    assert "check-providers" not in hint


def test_nothing_records_no_channel_any_more() -> None:
    import ract

    src = Path(ract.__file__).resolve().parent
    found = [
        path.name
        for path in src.rglob("*.py")
        if "no-channel" in path.read_text(encoding="utf-8")
    ]
    assert found == []
