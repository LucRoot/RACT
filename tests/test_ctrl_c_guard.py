"""The Ctrl-C guard used by the interrupt tests keeps a stray interrupt local."""

from __future__ import annotations

import threading
import time

import pytest

from tests.ctrl_c import CtrlC


def test_a_press_after_the_guard_closed_does_nothing() -> None:
    with CtrlC() as guard:
        pass
    guard.press()  # would raise KeyboardInterrupt here if it were still live
    time.sleep(0.05)
    assert guard.presses == 0


def test_an_interrupt_after_the_call_returned_fails_only_this_test() -> None:
    go = threading.Event()
    with pytest.raises(AssertionError, match="Ctrl-C"):
        with CtrlC() as guard:
            guard.start(lambda: (go.wait(10), guard.press()))
            go.set()
    time.sleep(0.05)  # nothing is left pending for pytest itself


def test_a_failed_presser_runs_its_hook_and_is_reported() -> None:
    released = threading.Event()

    def failing() -> None:
        raise ValueError("a wait timed out")

    with pytest.raises(AssertionError, match="pressing thread failed"):
        with CtrlC() as guard:
            guard.start(failing, on_failure=released.set)
    assert released.is_set()
