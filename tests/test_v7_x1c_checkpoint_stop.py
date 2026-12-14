"""V7-X1c (stage one): the first Ctrl-C stops the turn at its next checkpoint.

The model call or tool in hand finishes and its result is kept; the turn stops
before the next step, model request or tool call; a step cut there is
``interrupted``, never done. A second Ctrl-C is the hard stop it always was.
"""

from __future__ import annotations

import time

import pytest

from ract import turn_context
from ract.executor.steps import unfinished_step_outcome


def _main_waits_in_interruptible() -> bool:
    """True while the main thread sits inside ``cli._interruptible``'s wait.

    ``_interruptible`` starts its worker and only then enters the ``try``
    that turns Ctrl-C into a stop request; a press landing in those few
    bytecodes (or between catching the first press and entering the second
    ``try``) escapes as a raw ``KeyboardInterrupt``. Real presses are far too
    slow to hit that, but a test press sent the moment the worker starts can,
    on a loaded machine. The test therefore presses only once the main thread
    is seen waiting inside the handled region.
    """
    import sys
    import threading

    frame = sys._current_frames().get(threading.main_thread().ident)
    names: list[str] = []
    while frame is not None and len(names) < 6:
        names.append(frame.f_code.co_name)
        frame = frame.f_back
    return bool(names) and names[0] == "wait" and "_interruptible" in names[:4]


def test_a_stop_request_aborts_nothing_in_flight() -> None:
    signal = turn_context.CancelSignal()
    aborted: list[str] = []
    signal.add_abort(lambda: aborted.append("socket closed"))
    turn_context.bind(signal)
    try:
        signal.request_stop()
        assert aborted == []
        assert not turn_context.cancelled()
        assert turn_context.stop_requested() and turn_context.at_checkpoint()
        signal.set()  # the second Ctrl-C
        assert aborted == ["socket closed"] and turn_context.cancelled()
    finally:
        turn_context.bind(None)


def test_nothing_bound_is_no_stop() -> None:
    turn_context.bind(None)
    assert not turn_context.stop_requested() and not turn_context.at_checkpoint()


def test_a_step_cut_at_a_checkpoint_is_interrupted_never_done() -> None:
    assert (
        unfinished_step_outcome(
            "Interrupted at the next checkpoint, before step 2.",
            cancelled=False,
            stop_requested=True,
        )
        == "interrupted"
    )
    assert (
        unfinished_step_outcome("x", cancelled=True, stop_requested=True) == "skipped"
    )
    assert unfinished_step_outcome("x", cancelled=False) == "failed"


def test_the_checklist_knows_the_word() -> None:
    from ract.plan_state import STATES, VERDICTS

    assert "interrupted" in STATES and VERDICTS["interrupted"] == "interrupted"


def test_one_press_keeps_the_reply_in_hand_and_starts_no_further_step() -> None:
    """Through the executor: Ctrl-C arrives while step 1's model call is in hand."""
    from tests.test_executor import FakeAdapter, FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.manager import Step

    signal = turn_context.CancelSignal()
    events: list[tuple[str, dict]] = []

    class PressedDuringCall(FakeAdapter):
        calls = 0

        def complete(self, messages, **kwargs):  # noqa: ANN001, ANN003, ANN201
            PressedDuringCall.calls += 1
            signal.request_stop()  # the first Ctrl-C, mid-call
            return super().complete(messages, **kwargs)

    adapter = PressedDuringCall("mock", response_content="first answer")
    steps = [
        Step(action=f"step {n}", provider_hint="mock", expected_artifact="")
        for n in (1, 2, 3)
    ]
    turn_context.bind(signal, lambda kind, data: events.append((kind, data)))
    try:
        result = Executor(FakeRouter(adapter)).execute(
            intent="three steps", plan=_make_plan(steps)
        )
    finally:
        turn_context.bind(None)

    assert PressedDuringCall.calls == 1  # no request after the press
    assert not result.is_ok()
    assert "Interrupted at the next checkpoint" in (result.error or "")
    finished = [d for k, d in events if k == "step.finished"]
    outcomes = [d.get("outcome") for d in finished]
    assert "done" in outcomes[:1], outcomes  # the call in hand finished and was kept
    assert "interrupted" in outcomes, outcomes
    started = [d for k, d in events if k == "step.started"]
    assert len(started) <= 2, started  # step 3 never started
    assert not signal.is_set()  # nothing was hard-stopped


def test_ract_p_one_press_says_so_and_ends_on_its_own(
    tmp_path, fake_model_server
) -> None:  # noqa: ANN001
    """`ract -p`: the first Ctrl-C is acknowledged, the call in hand finishes, the run ends."""
    import os

    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _plan, _repo
    from tests.ux import run_baseline as rb
    from tests.ux.terminal_driver import spawn

    slow = Scenario.from_dict(
        {
            "turns": [
                {
                    "reply": {
                        "kind": "text",
                        "content": _plan(""),
                        "first_byte_delay": 3,
                    },
                    "repeat": True,
                }
            ]
        }
    )
    server = fake_model_server(slow)
    ws = _repo(tmp_path, server.base_url)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    session = spawn(
        [str(rb.RACT), "-p", "explain this project"],
        cwd=str(ws),
        env=env,
        cols=100,
        rows=30,
    )
    try:
        deadline = time.monotonic() + 30
        while not server.chat_requests and time.monotonic() < deadline:
            time.sleep(0.05)
        assert server.chat_requests, "the model never got the question"
        session.ctrl_c()
        assert session.expect("interrupted at the next checkpoint", 5)
        deadline = time.monotonic() + 30
        while session.alive() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not session.alive(), "one press must not need a second to end the run"
    finally:
        recording = session.close()
    assert "Traceback" not in recording.plain
    assert len(server.chat_requests) == 1, "a request was made after the press"


def test_the_step_loop_stops_at_its_checkpoints_and_the_turn_exits_5(tmp_path) -> None:
    """the step loop's stop said "Interrupted; ..." and the turn exited 1."""
    import json

    from ract.rooted import Rooted
    from ract.session_turn import exit_code_for
    from ract.tools.loop import LoopBudgets, answer_with_tools

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "calc.py").write_bytes(b"def add(a, b):\n    return a - b\n")
    signal = turn_context.CancelSignal()
    requests: list[int] = []
    events: list[tuple[str, dict]] = []

    def model(messages):  # noqa: ANN001, ANN202
        requests.append(1)
        signal.request_stop()  # the first Ctrl-C while this request is in hand
        calls = [{"tool": "read_file", "arguments": {"path": "src/calc.py"}}] * 2
        return Rooted(
            value={"choices": [{"message": {"content": json.dumps(calls[0])}}]},
            assumption="scripted",
            confidence=1.0,
        )

    turn_context.bind(signal, lambda kind, data: events.append((kind, data)))
    try:
        result = answer_with_tools(model, "q", tmp_path, budgets=LoopBudgets())
    finally:
        turn_context.bind(None)
    assert len(requests) == 1  # no request after the press
    assert [k for k, _ in events if k == "tool.call.started"] == []  # no tool after it
    assert "Interrupted at the next checkpoint" in (result.error or "")
    wrapped = f"Step 2: {result.error} Nothing was applied to your files."
    assert exit_code_for(wrapped) == 5


def test_a_real_failure_after_the_press_stays_a_failure() -> None:
    """a stop request no longer relabels an HTTP 500 as interrupted."""
    assert (
        unfinished_step_outcome(
            "Provider call failed: HTTP 500", cancelled=False, stop_requested=True
        )
        == "failed"
    )
    assert (
        unfinished_step_outcome(
            "Interrupted at the next checkpoint, before step 2.",
            cancelled=False,
            stop_requested=True,
        )
        == "interrupted"
    )


def test_ract_p_one_press_before_a_step_exits_5_with_outcome_interrupted(
    tmp_path, fake_model_server, monkeypatch
) -> None:  # noqa: ANN001
    """the turn finished "failed", and headless ignored the turn's own result."""
    import io
    import json

    from ract.headless import run_headless
    from tests.ctrl_c import CtrlC, wait_for
    from tests.fixtures.fake_model_server import Scenario
    from tests.test_session_turn import _plan, _repo

    # The reply is held at a gate until the press has been acknowledged, so
    # the press always arrives while the model call is in hand, however slow
    # the machine is (a fixed reply delay raced with the pressing thread).
    server = fake_model_server(
        Scenario.from_dict(
            {
                "turns": [
                    {
                        "reply": {
                            "kind": "text",
                            "content": _plan("src/calc.py"),
                            "wait_for": "press",
                        },
                        "repeat": True,
                    }
                ]
            }
        )
    )
    ws = _repo(tmp_path, server.base_url)
    monkeypatch.chdir(ws)
    out, err = io.StringIO(), io.StringIO()
    ctrl_c = CtrlC()

    def press() -> None:
        wait_for(lambda: bool(server.chat_requests), "the model request")
        ctrl_c.press()
        wait_for(
            lambda: "interrupted at the next checkpoint" in err.getvalue(),
            "the press to be acknowledged",
        )
        server.release("press")

    with ctrl_c:
        # If the press steps fail, free the held reply so the run ends at
        # once and the failure is reported, instead of waiting out a timeout.
        ctrl_c.start(press, on_failure=lambda: server.release("press"))
        code = run_headless(
            ["-p", "--accept-edits", "fix add", "--output-format", "json"],
            stdin=io.StringIO(""),
            stdout=out,
            stderr=err,
        )
    obj = json.loads(out.getvalue())
    assert (code, obj["exit_code"], obj["outcome"]) == (5, 5, "interrupted"), obj
    assert len(server.chat_requests) == 1
    assert "interrupted at the next checkpoint" in err.getvalue()


def _pressing_adapter(
    signal, content: str, finish: str | None = None, *, fails: bool = False
):
    from tests.test_executor import FakeAdapter

    from ract.rooted import Rooted

    class Pressing(FakeAdapter):
        calls = 0

        def complete(self, messages, **kwargs):  # noqa: ANN001, ANN003, ANN201
            Pressing.calls += 1
            signal.request_stop()  # the first Ctrl-C while this request is in hand
            if fails:
                return Rooted(
                    value=None,
                    assumption="the provider answers",
                    confidence=0.0,
                    provenance=["test"],
                    error="Provider call failed: HTTP 500",
                    hint="provider",
                )
            choice = {"message": {"content": content}}
            if finish:
                choice["finish_reason"] = finish
            return Rooted(
                value={"choices": [choice]},
                assumption="scripted",
                confidence=1.0,
                provenance=["test"],
            )

    return Pressing("mock")


def test_a_cut_off_reply_after_the_press_is_not_written(tmp_path) -> None:
    """the B-095 retry was skipped and the cut reply was written."""
    from tests.test_executor import FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.manager import Step

    signal = turn_context.CancelSignal()
    adapter = _pressing_adapter(signal, "line one\nline tw", finish="length")
    step = Step(
        action="write notes", provider_hint="mock", expected_artifact="notes.txt"
    )
    events: list[tuple[str, dict]] = []
    turn_context.bind(signal, lambda kind, data: events.append((kind, data)))
    try:
        result = Executor(FakeRouter(adapter), project_dir=tmp_path).execute(
            intent="notes", plan=_make_plan([step])
        )
    finally:
        turn_context.bind(None)
    assert not (tmp_path / "notes.txt").exists()
    assert "Interrupted at the next checkpoint" in (result.error or "")
    outcomes = [d.get("outcome") for k, d in events if k == "step.finished"]
    assert outcomes == ["interrupted"], outcomes


def test_a_provider_failure_after_the_press_tries_no_other_and_is_interrupted(
    tmp_path,
) -> None:
    """the provider loop's checkpoint said "All providers failed"."""
    from tests.test_executor import FakeRouter, _make_plan

    from ract.executor import Executor
    from ract.manager import Step
    from ract.session_turn import exit_code_for

    signal = turn_context.CancelSignal()
    adapter = _pressing_adapter(signal, "", fails=True)
    step = Step(
        action="write notes", provider_hint="mock", expected_artifact="notes.txt"
    )
    turn_context.bind(signal)
    try:
        result = Executor(FakeRouter(adapter), project_dir=tmp_path).execute(
            intent="notes", plan=_make_plan([step])
        )
    finally:
        turn_context.bind(None)
    assert "Interrupted at the next checkpoint" in (result.error or "")
    assert exit_code_for(result.error or "") == 5


def test_only_the_checkpoint_words_make_a_step_interrupted() -> None:
    """ "connection interrupted" is a failure, not the stop."""
    assert (
        unfinished_step_outcome(
            "Provider call failed: connection interrupted",
            cancelled=False,
            stop_requested=True,
        )
        != "interrupted"
    )


@pytest.mark.parametrize("width", [80, 60, 40])
def test_an_interrupted_step_renders_with_its_mark_and_word(width: int) -> None:
    """The checklist shows an interrupted step with its own mark and word, at every width."""
    from tests.test_session_render_checklist import _finished, _plan, _render, _started

    text = _render(
        _plan("edit a", "edit b"),
        _started(1, "edit a", "a.py"),
        _finished(1, "done", artifact="a.py"),
        _started(2, "edit b", "b.py"),
        _finished(2, "interrupted"),
        width=width,
    )
    assert "[?]" not in text
    assert "[~] 2." in text and "interrupted" in text


def test_a_question_open_at_the_first_press_is_asked_again(monkeypatch) -> None:
    """The first Ctrl-C never answers a question for the operator; the answer stays theirs."""
    from ract import approval_callback
    from ract.manager import Step

    signal = turn_context.CancelSignal()
    answers = iter(["press", "y"])
    asked: list[str] = []

    def read_line(prompt: str) -> str:
        asked.append(prompt)
        answer = next(answers)
        if answer == "press":
            signal.request_stop()  # the first Ctrl-C ends the console read with EOF
            raise EOFError
        return answer

    monkeypatch.setattr(approval_callback, "read_line", read_line)
    step = Step(action="write it", provider_hint="mock", expected_artifact="a.py")
    turn_context.bind(signal)
    try:
        assert approval_callback.console_approval_callback(step) is True
    finally:
        turn_context.bind(None)
    assert len(asked) >= 2


def test_the_second_press_at_a_question_still_stops(monkeypatch) -> None:
    from ract import approval_callback
    from ract.manager import Step

    signal = turn_context.CancelSignal()

    def read_line(prompt: str) -> str:
        signal.request_stop()
        signal.set()  # the second press: the hard stop
        raise EOFError

    monkeypatch.setattr(approval_callback, "read_line", read_line)
    step = Step(action="write it", provider_hint="mock", expected_artifact="a.py")
    turn_context.bind(signal)
    try:
        assert approval_callback.console_approval_callback(step) is False
    finally:
        turn_context.bind(None)


def test_plain_ract_run_stops_at_the_checkpoint_on_one_press(
    monkeypatch, tmp_path
) -> None:
    """Plain `ract run` has the same two-stage Ctrl-C: one press, exit 5, no traceback."""
    import threading

    from ract import cli
    from ract.rooted import Rooted
    from tests.ctrl_c import CtrlC, wait_for

    started = threading.Event()
    seen: list[str] = []

    def fake_run(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        started.set()
        deadline = time.monotonic() + 60
        while not turn_context.stop_requested() and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append("stop request" if turn_context.stop_requested() else "none")
        return Rooted(
            value=None,
            assumption="a",
            confidence=0.0,
            provenance=["t"],
            error="Interrupted at the next checkpoint, before step 2.",
            hint="interrupted",
        )

    monkeypatch.setattr(cli, "run_ract", fake_run)
    ctrl_c = CtrlC()

    def press() -> None:
        wait_for(started.is_set, "the run to start")
        wait_for(_main_waits_in_interruptible, "the main thread to be waiting")
        ctrl_c.press()

    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    with ctrl_c:
        ctrl_c.start(press)
        code = cli.main(["--config", str(tmp_path / "ract.yaml"), "--yolo", "do it"])
    assert code == 5
    assert seen == ["stop request"]  # the run saw a stop request, not an exception


def test_plain_ract_run_second_press_stops_at_once(monkeypatch, tmp_path) -> None:
    import threading

    from ract import cli
    from tests.ctrl_c import CtrlC, wait_for

    started = threading.Event()
    seen: list[str] = []

    bound: list[
        turn_context.CancelSignal
    ] = []  # the run's own cancel signal, readable from any thread

    def stuck(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
        # turn_context state lives in ContextVars, so the pressing thread
        # cannot ask turn_context; it polls the run's signal object instead.
        signal = turn_context._cancel.get()
        assert signal is not None, "the run was started with no cancel signal bound"
        bound.append(signal)
        started.set()
        deadline = time.monotonic() + 60
        while not turn_context.cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        seen.append("cancelled" if turn_context.cancelled() else "none")
        raise SystemExit("never reached by the caller")

    monkeypatch.setattr(cli, "run_ract", stuck)

    ctrl_c = CtrlC()

    def press_twice() -> None:
        wait_for(started.is_set, "the run to start")
        wait_for(_main_waits_in_interruptible, "the main thread to be waiting")
        ctrl_c.press()
        # The second press follows the run's own sign that the first was
        # taken (a stop request) and the main thread being back in its
        # handled wait, not a fixed pause.
        wait_for(lambda: bound[0].stop_requested(), "the first press to be taken")
        wait_for(_main_waits_in_interruptible, "the main thread to be waiting again")
        ctrl_c.press()

    (tmp_path / "ract.yaml").write_text("project:\n  name: t\n", encoding="utf-8")
    t0 = time.monotonic()
    with ctrl_c:
        ctrl_c.start(press_twice)
        code = cli.main(["--config", str(tmp_path / "ract.yaml"), "--yolo", "do it"])
    # The stuck run would wait out its 60 s limit if the hard stop did not
    # reach it; 30 s is far from both that and any scheduling delay.
    assert code == 5 and time.monotonic() - t0 < 30
    deadline = time.monotonic() + 30
    while not seen and time.monotonic() < deadline:
        time.sleep(0.05)
    assert seen == ["cancelled"]  # the second press reached the run as the hard stop


def test_a_closed_console_after_the_press_ends_the_question_as_no(monkeypatch) -> None:
    """EOF every time (a closed console) after one press: asked again once, then no; never a loop."""
    from ract import approval_callback
    from ract.manager import Step

    signal = turn_context.CancelSignal()
    calls: list[str] = []

    def read_line(prompt: str) -> str:
        calls.append(prompt)
        signal.request_stop()
        raise EOFError

    monkeypatch.setattr(approval_callback, "read_line", read_line)
    step = Step(action="write it", provider_hint="mock", expected_artifact="a.py")
    turn_context.bind(signal)
    try:
        assert approval_callback.console_approval_callback(step) is False
    finally:
        turn_context.bind(None)
    # Exactly two reads: the closed console, then the ask-again that the first
    # press earns; the second closed read ends the question as no.
    assert len(calls) == 2


@pytest.mark.parametrize("where", ["runner", "hook"])
def test_the_resume_and_hook_questions_are_never_answered_by_the_first_press(
    monkeypatch, where: str
) -> None:
    """The run's own yes/no question and a policy hook's ask use the same reader."""
    import sys as _sys

    from ract import console_interrupt, hook_system, ract_runner

    signal = turn_context.CancelSignal()
    answers = iter(["press", "y"])

    def read_line(prompt: str = "") -> str:
        answer = next(answers)
        if answer == "press":
            signal.request_stop()
            raise EOFError
        return answer

    monkeypatch.setattr(console_interrupt, "read_line", read_line)
    monkeypatch.setattr(_sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(_sys.stdout, "isatty", lambda: True, raising=False)
    # Under capture the streams are files, not a console; a person's are.
    monkeypatch.setattr("ract.terminal_gate.stream_is_console", lambda s: True)
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr(hook_system, "_drop_typed_ahead", lambda: None)
    turn_context.bind(signal)
    try:
        if where == "runner":
            assert ract_runner._terminal_yes("Resume? [y/N]: ") is True
        else:
            assert hook_system.ask_operator("Allow? [y/N]: ", kind="policy_ask") is True
    finally:
        turn_context.bind(None)
