"""The session questions leave a record, wait their turn and cache only a choice.

A person's answer to a policy hook's ask, a before-request ask, the
allow-once question, an MCP tool call or a resume is written to the
run's trace as ``policy.decided`` (layer ``operator``, the question kind
as the rule, the tool and the length of its arguments for an MCP call),
yes or no. A trace that cannot take it denies the action. The question
mark counts the questions open, so one closing does not unmark another.
A cancelled turn asks nothing. The MCP definitions question caches only
an explicit choice. A thread with no run binding while a run is open is
never asked. A key the type-ahead reader takes as a question opens is
dropped, not queued.
"""

from __future__ import annotations

import contextvars
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from ract import (
    approval_callback,
    console_interrupt,
    hook_system,
    mcp_tool_pins,
    model_hooks,
    question_gate,
    ract_runner,
    trust,
    turn_context,
)
from ract.canonical import dumps_jcs
from ract.input_broker import ConsoleLineSource
from ract.manager import Step
from ract.trace import sink
from ract.trace.run_trace import TraceWriteError
from tests.fixtures.fake_model_server import FakeModelServer
from tests.test_session_asks import (
    ASK_HOOK,
    EOF,
    _calc,
    _calc_scenario,
    _hook,
    _mcp,
    _tool_scenario,
    _turn,
    _workspace,
)
from tests.test_session_asks import _console as console
from tests.test_session_asks import _private_home  # noqa: F401  (autouse)

ARGS = {"q": "add"}


@pytest.fixture
def decided(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every ``policy.decided`` payload written, the trace still written as before."""
    seen: list[dict[str, Any]] = []
    original = sink.emit

    def emit(kind: str, payload: dict[str, Any], **kw: Any) -> Any:
        if kind == "policy.decided":
            seen.append(dict(payload))
        return original(kind, payload, **kw)

    monkeypatch.setattr(sink, "emit", emit)
    return seen


@pytest.fixture
def broken_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    """A trace that cannot take a ``policy.decided`` event."""
    original = sink.emit

    def emit(kind: str, payload: dict[str, Any], **kw: Any) -> Any:
        if kind == "policy.decided":
            raise TraceWriteError("the trace is full")
        return original(kind, payload, **kw)

    monkeypatch.setattr(sink, "emit", emit)


def _session(fn: Any, *, cancel: Any = None, terminal: bool = True) -> Any:
    """*fn* in a session turn's context with a person at its terminal."""

    def body() -> Any:
        turn_context.bind(
            cancel if cancel is not None else turn_context.CancelSignal(),
            lambda _k, _d: None,
            terminal=terminal,
        )
        try:
            return fn()
        finally:
            turn_context.bind(None)

    return contextvars.copy_context().run(body)


def _operator(record: dict[str, Any], verdict: str, rule: str) -> None:
    assert record["verdict"] == verdict
    assert record["layer"] == "operator"
    assert record["rule"] == rule


# ------------------------------------------------------- P1: the record


@pytest.mark.parametrize(("answer", "verdict"), [("y", "allow"), ("n", "deny")])
@pytest.mark.parametrize(
    "kind", ["policy_ask", "model_request_ask", "allow_once", "resume"]
)
def test_each_answer_is_recorded_as_the_operator_decision(
    monkeypatch: pytest.MonkeyPatch,
    decided: list[dict[str, Any]],
    kind: str,
    answer: str,
    verdict: str,
) -> None:
    console(monkeypatch, answer)
    if kind == "resume":
        value = _session(lambda: ract_runner._terminal_yes("Resume? [y/N] "))
    else:
        value = _session(lambda: hook_system.operator_ask(kind)("Go? [y/N] "))
    assert value is (answer == "y")
    [record] = decided
    _operator(record, verdict, kind)
    assert record["tool"] == ""
    assert record["args_bytes"] == 0


@pytest.mark.parametrize(("answer", "verdict"), [("y", "allow"), ("n", "deny")])
def test_an_mcp_tool_call_answer_names_the_tool_and_only_its_length(
    monkeypatch: pytest.MonkeyPatch,
    decided: list[dict[str, Any]],
    answer: str,
    verdict: str,
) -> None:
    console(monkeypatch, answer)
    secret_args = {"q": "the secret query text"}
    ask = hook_system.operator_ask(
        "mcp_tool_call", tool="probe/search", arguments=secret_args
    )
    assert _session(lambda: ask("Run this MCP tool call? [y/N] ")) is (answer == "y")
    [record] = decided
    _operator(record, verdict, "mcp_tool_call")
    assert record["tool"] == "probe/search"
    assert record["args_bytes"] == len(dumps_jcs(secret_args))
    assert "secret" not in repr(record)


@pytest.mark.parametrize(("answer", "verdict"), [("y", "allow"), ("n", "deny")])
def test_an_mcp_tool_call_in_a_session_turn_leaves_the_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decided: list[dict[str, Any]],
    answer: str,
    verdict: str,
) -> None:
    with FakeModelServer(_tool_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        marker = _mcp(ws, tmp_path)
        trust.trust(ws)
        console(monkeypatch, "a", answer)
        _turn(ws)
    calls = [r for r in decided if r["rule"] == "mcp_tool_call"]
    assert len(calls) == 1, decided
    _operator(calls[0], verdict, "mcp_tool_call")
    assert calls[0]["tool"] == "probe/search"
    assert calls[0]["args_bytes"] == len(dumps_jcs(ARGS))
    assert marker.exists() is (answer == "y")


@pytest.mark.parametrize(("answer", "verdict"), [("y", "allow"), ("n", "deny")])
def test_a_policy_ask_in_a_session_turn_leaves_the_record(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decided: list[dict[str, Any]],
    answer: str,
    verdict: str,
) -> None:
    with FakeModelServer(_calc_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        _hook(ws, "pre", "guard", ASK_HOOK)
        trust.trust(ws)
        console(monkeypatch, answer)
        _turn(ws)
    asks = [r for r in decided if r["rule"] == "policy_ask"]
    assert len(asks) == 1, decided
    _operator(asks[0], verdict, "policy_ask")


@pytest.mark.parametrize(
    "kind", ["policy_ask", "model_request_ask", "allow_once", "mcp_tool_call"]
)
def test_a_yes_the_trace_cannot_take_is_a_no(
    monkeypatch: pytest.MonkeyPatch, broken_trace: None, kind: str
) -> None:
    console(monkeypatch, "y")
    assert _session(lambda: hook_system.operator_ask(kind)("Go? [y/N] ")) is False


def test_a_resume_yes_the_trace_cannot_take_is_a_no(
    monkeypatch: pytest.MonkeyPatch, broken_trace: None
) -> None:
    console(monkeypatch, "y")
    assert _session(lambda: ract_runner._terminal_yes("Resume? [y/N] ")) is False


def test_an_mcp_tool_call_the_trace_cannot_record_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken_trace: None
) -> None:
    with FakeModelServer(_tool_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        marker = _mcp(ws, tmp_path)
        trust.trust(ws)
        console(monkeypatch, "a", "y")
        _turn(ws)
    assert not marker.exists()


def test_a_policy_ask_the_trace_cannot_record_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, broken_trace: None
) -> None:
    with FakeModelServer(_calc_scenario()) as server:
        ws = _workspace(tmp_path, server.base_url)
        _hook(ws, "pre", "guard", ASK_HOOK)
        trust.trust(ws)
        before = _calc(ws)
        console(monkeypatch, "y")
        _turn(ws)
    assert _calc(ws) == before


# ------------------------------------------- P2: the question mark counts


def test_one_question_closing_leaves_another_marked_open() -> None:
    question_gate.open_question()
    question_gate.open_question()
    try:
        question_gate.close_question()
        assert question_gate.question_open()
    finally:
        question_gate.close_question()
    assert not question_gate.question_open()
    # A close with none open never goes below zero.
    question_gate.close_question()
    question_gate.open_question()
    assert question_gate.question_open()
    question_gate.close_question()
    assert not question_gate.question_open()


def test_two_questions_read_at_once_keep_the_mark_until_both_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    first_waiting = threading.Event()
    release = threading.Event()
    seen: dict[str, bool] = {}

    def read_answer(prompt: str, reader: Any = None) -> str:
        if prompt == "first":
            first_waiting.set()
            release.wait(10)
        return "n"

    monkeypatch.setattr(console_interrupt, "read_answer", read_answer)
    worker = threading.Thread(
        target=lambda: _session(lambda: hook_system.read_person_answer("first"))
    )
    worker.start()
    try:
        assert first_waiting.wait(10)
        _session(lambda: hook_system.read_person_answer("second"))
        seen["open"] = question_gate.question_open()
    finally:
        release.set()
        worker.join(10)
    assert seen["open"] is True
    assert not question_gate.question_open()


def _never_read(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("an answer was read where nobody may be asked")

    monkeypatch.setattr(console_interrupt, "read_line", refuse)
    monkeypatch.setattr(console_interrupt, "read_answer", refuse)
    monkeypatch.setattr(approval_callback, "read_line", refuse)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)


def _cancelled() -> turn_context.CancelSignal:
    signal = turn_context.CancelSignal()
    signal.set()
    return signal


@pytest.mark.parametrize(
    "kind", ["policy_ask", "model_request_ask", "allow_once", "mcp_tool_call"]
)
def test_a_cancelled_turn_is_not_asked_and_denies(
    monkeypatch: pytest.MonkeyPatch, decided: list[dict[str, Any]], kind: str
) -> None:
    _never_read(monkeypatch)
    ask = hook_system.operator_ask(kind)
    assert _session(lambda: ask("Go? [y/N] "), cancel=_cancelled()) is False
    # Nobody answered: no operator decision (the harness deny is checked below).
    assert [r for r in decided if r["layer"] == "operator"] == []


def test_a_cancelled_turn_is_not_asked_to_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _never_read(monkeypatch)
    value = _session(
        lambda: ract_runner._terminal_yes("Resume? [y/N] "), cancel=_cancelled()
    )
    assert value is False


def test_a_cancelled_turn_is_not_asked_about_mcp_definitions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _never_read(monkeypatch)
    pins = mcp_tool_pins.ToolPins("k-cancel", {"srv": "e"}, persist=False)
    tools = [{"name": "lookup", "description": "d"}]
    offered = _session(lambda: pins.check("srv", tools), cancel=_cancelled())
    assert offered == []
    # Nothing was chosen, so nothing is kept for the next turn.
    assert mcp_tool_pins._ANSWERS == {}


def test_a_cancelled_turn_is_not_asked_about_a_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _never_read(monkeypatch)
    step = Step(action="write it", provider_hint="mock", expected_artifact="a.py")
    value = _session(
        lambda: approval_callback.console_approval_callback(step),
        cancel=_cancelled(),
    )
    assert value is False


# -------------------------- P2: the MCP definitions question caches a choice


def _pins_check(pins: Any) -> list[Any]:
    tools = [{"name": "lookup", "description": "d"}]
    return _session(lambda: pins.check("srv", tools))


@pytest.mark.parametrize("answer", ["", EOF, "y", "yes"])
def test_a_definitions_answer_that_is_not_a_choice_is_asked_again(
    monkeypatch: pytest.MonkeyPatch, answer: Any
) -> None:
    second = "" if answer is EOF else answer
    log = console(monkeypatch, answer, EOF if answer is EOF else second)
    pins = mcp_tool_pins.ToolPins("k-again", {"srv": "e"}, persist=False)
    assert _pins_check(pins) == []
    assert _pins_check(pins) == []
    reads = [e for e in log if e[0] == "read"]
    # An EOF is asked again once inside the same question (the Ctrl-C rule),
    # so count the questions by their announcements.
    asked = [e for e in log if e == ("requested", "mcp_tools")]
    assert len(asked) == 2, log
    assert reads


def test_a_double_ctrl_c_at_the_definitions_question_is_not_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    signal = turn_context.CancelSignal()
    presses: list[str] = []

    def read_line(prompt: str = "") -> str:
        presses.append(prompt)
        signal.request_stop()
        if len(presses) % 2 == 0:
            signal.set()
        raise EOFError

    monkeypatch.setattr(console_interrupt, "read_line", read_line)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    pins = mcp_tool_pins.ToolPins("k-ctrl-c", {"srv": "e"}, persist=False)
    tools = [{"name": "lookup", "description": "d"}]
    assert _session(lambda: pins.check("srv", tools), cancel=signal) == []
    assert mcp_tool_pins._ANSWERS == {}


@pytest.mark.parametrize(("answer", "offered"), [("s", 0), ("skip", 0), ("a", 1)])
def test_an_explicit_definitions_choice_is_kept_for_the_session(
    monkeypatch: pytest.MonkeyPatch, answer: str, offered: int
) -> None:
    log = console(monkeypatch, answer)
    pins = mcp_tool_pins.ToolPins("k-kept", {"srv": "e"}, persist=False)
    assert len(_pins_check(pins)) == offered
    assert len(_pins_check(pins)) == offered
    assert [e for e in log if e[0] == "read"].__len__() == 1


# ------------------------------------- P3: no binding while a run is open


def test_a_thread_with_no_binding_while_a_run_is_open_is_not_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True, raising=False)
    # Under capture the streams are files, not a console; a person's are.
    monkeypatch.setattr("ract.terminal_gate.stream_is_console", lambda s: True)
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    opened = threading.Event()
    done = threading.Event()

    def run() -> None:
        with model_hooks.bound(None):
            opened.set()
            done.wait(10)

    runner = threading.Thread(target=run)
    runner.start()
    try:
        assert opened.wait(10)
        seen = contextvars.Context().run(hook_system.person_can_answer)
        stderr_seen = contextvars.Context().run(
            hook_system.person_can_answer, sys.stderr
        )
    finally:
        done.set()
        runner.join(10)
    assert seen is False and stderr_seen is False
    # With no run open, a real terminal is still asked.
    assert contextvars.Context().run(hook_system.person_can_answer) is True


# --------------------------- P3: a key taken as the question opens is dropped


def test_a_key_taken_as_a_question_opens_is_dropped_not_queued() -> None:
    keys = list("y\r")
    paused = {"now": False}

    def getwch() -> str:
        key = keys.pop(0)
        # The question opens just as this key is taken.
        paused["now"] = True
        return key

    source = ConsoleLineSource(
        kbhit=lambda: bool(keys), getwch=getwch, paused=lambda: paused["now"]
    )
    assert source.poll() is None
    paused["now"] = False
    # The Enter that follows ends an empty line: the "y" was not kept.
    line = source.poll()
    assert line in (None, "")


# ------------------------------ round 3: a cancelled ask leaves a record


@pytest.mark.parametrize(
    "kind", ["policy_ask", "model_request_ask", "allow_once", "mcp_tool_call"]
)
def test_a_cancelled_ask_is_recorded_as_a_harness_deny(
    monkeypatch: pytest.MonkeyPatch, decided: list[dict[str, Any]], kind: str
) -> None:
    _never_read(monkeypatch)
    ask = hook_system.operator_ask(kind, tool="probe/search", arguments=ARGS)
    assert _session(lambda: ask("Go? [y/N] "), cancel=_cancelled()) is False
    [record] = decided
    assert record["verdict"] == "deny"
    assert record["layer"] == "harness"
    assert record["rule"] == kind
    assert record["reason"] == "cancelled"


def test_a_cancelled_resume_is_recorded_as_a_harness_deny(
    monkeypatch: pytest.MonkeyPatch, decided: list[dict[str, Any]]
) -> None:
    _never_read(monkeypatch)
    value = _session(
        lambda: ract_runner._terminal_yes("Resume? [y/N] "), cancel=_cancelled()
    )
    assert value is False
    [record] = decided
    assert (record["verdict"], record["layer"], record["rule"]) == (
        "deny",
        "harness",
        "resume",
    )
    assert record["reason"] == "cancelled"


def test_a_cancelled_ask_the_trace_cannot_take_is_still_denied(
    monkeypatch: pytest.MonkeyPatch, broken_trace: None
) -> None:
    _never_read(monkeypatch)
    ask = hook_system.operator_ask("policy_ask")
    assert _session(lambda: ask("Go? [y/N] "), cancel=_cancelled()) is False
    value = _session(
        lambda: ract_runner._terminal_yes("Resume? [y/N] "), cancel=_cancelled()
    )
    assert value is False


# ------------------------- round 3: any failure to record is a no, never a raise


@pytest.mark.parametrize("error", [OSError, RuntimeError, ValueError])
def test_a_record_that_raises_anything_is_a_no_and_never_raises(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: type[Exception],
) -> None:
    from ract import redaction, tools

    secret = "sk-" + "Q" * 40
    monkeypatch.setattr(redaction, "_known", redaction._known)
    assert redaction.register_known(secret)

    def broken(*_a: Any, **_k: Any) -> None:
        raise error(f"the store said {secret}")

    monkeypatch.setattr(tools, "_record_decision", broken)
    console(monkeypatch, "y", "y")
    ask = hook_system.operator_ask("mcp_tool_call", tool="t", arguments=ARGS)
    assert _session(lambda: ask("Go? [y/N] ")) is False
    assert _session(lambda: ract_runner._terminal_yes("Resume? [y/N] ")) is False
    printed = capsys.readouterr()
    assert secret not in printed.out + printed.err
    assert "could not be recorded" in printed.out + printed.err


# ------------------- round 3: a question from outside an open run is denied


def test_a_question_from_outside_an_open_run_is_denied_unasked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins ``model_hooks.outside_open_run``: no read, the answer is None."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    _never_read(monkeypatch)
    opened = threading.Event()
    done = threading.Event()

    def run() -> None:
        with model_hooks.bound(None):
            opened.set()
            done.wait(10)

    runner = threading.Thread(target=run)
    runner.start()
    try:
        assert opened.wait(10)
        answer = contextvars.Context().run(
            hook_system.ask_operator, "Go? [y/N] ", kind="policy_ask"
        )
        resumed = contextvars.Context().run(ract_runner._terminal_yes, "Resume? ")
    finally:
        done.set()
        runner.join(10)
    assert answer is None and resumed is None


# ---------------- round 3: a hard stop ends a question that is already waiting


def test_a_hard_stop_ends_a_question_already_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    reading = threading.Event()
    release = threading.Event()
    cancelled_threads: list[int] = []

    def read_answer(prompt: str, reader: Any = None) -> str:
        reading.set()
        if not release.wait(5):
            return "y"  # never ended: the test fails on the answer below
        raise EOFError

    def cancel_thread_read(native_id: int) -> bool:
        cancelled_threads.append(native_id)
        release.set()
        return True

    monkeypatch.setattr(console_interrupt, "read_answer", read_answer)
    monkeypatch.setattr(
        console_interrupt, "cancel_thread_read", cancel_thread_read, raising=False
    )
    signal = turn_context.CancelSignal()
    box: dict[str, Any] = {}

    def worker() -> None:
        box["tid"] = threading.get_native_id()
        box["answer"] = _session(
            lambda: hook_system.operator_ask("policy_ask")("Go? [y/N] "),
            cancel=signal,
        )

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert reading.wait(10)
        assert question_gate.question_open()
        signal.set()  # the hard stop
        thread.join(3)
        ended = not thread.is_alive()
    finally:
        release.set()
        thread.join(10)
    assert ended, "the waiting question kept the console after the hard stop"
    assert box["answer"] is False
    assert cancelled_threads == [box["tid"]]
    assert not question_gate.question_open()
