"""A Ctrl-C in plain ``ract run`` is counted wherever it lands.

``cli._interruptible`` runs the work in a thread and turns the first Ctrl-C
into a stop request and the second into the hard stop. A press could once
land where no handler caught it (while the worker started, while the first
press was handled, as the result came back) and end the command with a raw
KeyboardInterrupt. While the run works, Ctrl-C now only counts a press.

The tests press at exactly those places, without timing: the code at that
point sends the press itself (``_thread.interrupt_main`` runs the installed
Ctrl-C handler in the main thread, as a real Ctrl-C does). The start, the
mid-handling and the result tests each ended the test run with a raw
KeyboardInterrupt before this change.
"""

from __future__ import annotations

import _thread
import signal
import threading
import time
from typing import Any

import pytest

from ract import cli, turn_context


def _waits_for_stop(seen: list[str], limit: float = 30.0) -> str:
    deadline = time.monotonic() + limit
    while time.monotonic() < deadline:
        if turn_context.cancelled():
            seen.append("cancelled")
            return "cancelled"
        if turn_context.stop_requested():
            seen.append("stop request")
            return "stopped"
        time.sleep(0.01)
    seen.append("no stop")
    return "no stop"


def _patch_start(monkeypatch: pytest.MonkeyPatch, *, press_first: bool) -> list[str]:
    original = threading.Thread.start
    calls: list[str] = []

    def start(self: threading.Thread) -> None:
        if self.name != "ract-run":
            original(self)
            return
        calls.append("start")
        if press_first:
            _thread.interrupt_main()  # the press lands before the thread runs
            original(self)
        else:
            original(self)
            _thread.interrupt_main()  # the press lands once the thread runs

    monkeypatch.setattr(threading.Thread, "start", start)
    return calls


@pytest.mark.parametrize("press_first", [True, False])
def test_a_press_while_the_run_starts_is_the_first_press(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    press_first: bool,
) -> None:
    calls = _patch_start(monkeypatch, press_first=press_first)
    seen: list[str] = []

    assert cli._interruptible(_waits_for_stop, seen) == "stopped"
    assert calls == ["start"]  # started once
    assert seen == ["stop request"]
    assert "interrupted at the next checkpoint" in capsys.readouterr().err


def test_a_second_press_while_the_first_is_handled_is_the_hard_stop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = turn_context.CancelSignal.request_stop

    def request_stop(self: Any) -> None:
        original(self)
        _thread.interrupt_main()  # the second press, mid-handling

    monkeypatch.setattr(turn_context.CancelSignal, "request_stop", request_stop)
    first = threading.Event()
    seen: list[str] = []

    def work() -> str:
        first.set()
        _thread.interrupt_main()  # the first press, once the run works
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:  # keeps working past a stop request
            if turn_context.cancelled():
                seen.append("cancelled")
                return "cancelled"
            time.sleep(0.01)
        seen.append("no hard stop")
        return "no hard stop"

    assert cli._interruptible(work) is None
    assert "stopped; nothing more is written" in capsys.readouterr().err
    deadline = time.monotonic() + 5
    while not seen and time.monotonic() < deadline:
        time.sleep(0.01)
    assert seen == ["cancelled"]  # the hard stop reached the work


def test_a_press_as_the_result_arrives_keeps_the_result() -> None:
    def work() -> str:
        _thread.interrupt_main()  # one press, then the work is done
        return "done"

    # A first press asks for a stop at the next checkpoint; the work is
    # already finished, so its result comes back whenever the press is read.
    assert cli._interruptible(work) == "done"


def test_the_previous_ctrl_c_handler_is_restored_on_every_way_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = signal.getsignal(signal.SIGINT)

    assert cli._interruptible(lambda: "done") == "done"
    assert signal.getsignal(signal.SIGINT) is before

    def broken() -> None:
        raise ValueError("bad")

    with pytest.raises(ValueError, match="bad"):
        cli._interruptible(broken)
    assert signal.getsignal(signal.SIGINT) is before

    def stuck() -> None:
        # Two presses sent back to back can merge into one signal, as two
        # fast real presses can; the second waits until the first was read.
        _thread.interrupt_main()
        deadline = time.monotonic() + 30
        while not turn_context.stop_requested() and time.monotonic() < deadline:
            time.sleep(0.01)
        _thread.interrupt_main()
        while not turn_context.cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)

    assert cli._interruptible(stuck) is None  # the hard stop
    assert signal.getsignal(signal.SIGINT) is before


def test_a_handler_not_set_from_python_is_restored_as_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = signal.signal
    swaps: list[Any] = []

    def report_none_first(signum: int, handler: Any) -> Any:
        previous = real(signum, handler)
        swaps.append(handler)
        return None if len(swaps) == 1 else previous

    monkeypatch.setattr(signal, "signal", report_none_first)
    before = signal.getsignal(signal.SIGINT)
    try:
        assert cli._interruptible(lambda: "done") == "done"
        assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    finally:
        real(signal.SIGINT, before)


def test_no_press_returns_the_result_and_an_error_is_raised_again() -> None:
    assert cli._interruptible(lambda: 7) == 7

    def broken() -> None:
        raise ValueError("bad")

    with pytest.raises(ValueError, match="bad"):
        cli._interruptible(broken)


def test_from_another_thread_it_runs_without_taking_ctrl_c() -> None:
    out: list[Any] = []
    before = signal.getsignal(signal.SIGINT)

    thread = threading.Thread(target=lambda: out.append(cli._interruptible(lambda: 3)))
    thread.start()
    thread.join(30)

    assert out == [3]
    assert signal.getsignal(signal.SIGINT) is before
