"""A Ctrl-C in plain ``ract run`` is handled wherever it lands.

``cli._interruptible`` runs the work in a thread and turns the first Ctrl-C
into a stop request and the second into the hard stop. A press could once
land in the few lines between starting the worker and entering the handled
region, or between catching the first press and handling it, and then left
as a raw KeyboardInterrupt. These tests put a press at exactly those places,
without timing: each one is raised by the code at that point. The two start
tests ended the test run with a raw KeyboardInterrupt before the fix; the
third pins that a press while the first is handled stays the hard stop.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from ract import cli, turn_context
from tests.ctrl_c import CtrlC, wait_for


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


def test_a_press_inside_start_before_the_thread_runs_stops_without_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = threading.Thread.start

    def start(self: threading.Thread) -> None:
        if self.name == "ract-run":
            raise KeyboardInterrupt  # the press lands before the thread runs
        original(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    ran: list[str] = []

    assert cli._interruptible(lambda: ran.append("ran")) is None
    assert ran == []
    assert "stopped before the run began" in capsys.readouterr().err


def test_a_press_inside_start_after_the_thread_runs_is_the_first_press(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = threading.Thread.start
    calls: list[str] = []

    def start(self: threading.Thread) -> None:
        if self.name == "ract-run":
            calls.append("start")
            original(self)
            raise KeyboardInterrupt  # the press lands once the thread runs
        original(self)

    monkeypatch.setattr(threading.Thread, "start", start)
    seen: list[str] = []

    assert cli._interruptible(_waits_for_stop, seen) == "stopped"
    assert calls == ["start"]  # never started twice
    assert seen == ["stop request"]
    assert "interrupted at the next checkpoint" in capsys.readouterr().err


def test_a_second_press_while_the_first_is_handled_is_the_hard_stop(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = turn_context.CancelSignal.request_stop
    stops: list[str] = []

    def request_stop(self: Any) -> None:
        original(self)
        stops.append("stop")
        if len(stops) == 1:
            raise KeyboardInterrupt  # the second press, mid-handling

    monkeypatch.setattr(turn_context.CancelSignal, "request_stop", request_stop)
    seen: list[str] = []
    first = threading.Event()

    def work() -> str:
        first.set()
        return _waits_for_stop(seen)

    ctrl_c = CtrlC()

    def press_once_running() -> None:
        wait_for(first.is_set, "the work to start")
        ctrl_c.press()  # the first press; the patched stop adds the second

    with ctrl_c:
        ctrl_c.start(press_once_running)
        result = cli._interruptible(work)

    assert result is None
    assert "stopped; nothing more is written" in capsys.readouterr().err
    assert seen and seen[0] in {"cancelled", "stop request"}
