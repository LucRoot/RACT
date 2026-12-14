"""S-027: a Ctrl-C pressed just before a console read starts is raised, not held until Enter.

The window is the time ``input()`` spends writing its prompt before
ReadConsoleW starts; a 100 KB prompt widens it enough to hit it on purpose
(plain ``input()`` held 9 of 30 presses that way; ``read_line`` none).
"""

from __future__ import annotations

import builtins
import os
import sys
import time

import pytest

from ract import console_interrupt
from tests.ux.terminal_driver import spawn

windows = pytest.mark.skipif(
    os.name != "nt", reason="the hold is a Windows console behavior"
)

_CHILD = (
    "import sys\n"
    "from ract.console_interrupt import read_line\n"
    "try:\n"
    "    print('ready', flush=True)\n"
    "    read_line('x' * int(sys.argv[1]) + '> ')\n"
    "    print('read-returned', flush=True)\n"
    "except KeyboardInterrupt:\n"
    "    print('interrupted', flush=True)\n"
)


@windows
def test_a_ctrl_c_before_the_read_starts_is_not_held() -> None:
    held = []
    for delay_ms in [0, 1, 2, 5, 10, 20] * 2:
        with spawn(
            [sys.executable, "-c", _CHILD, "100000"], cols=80, rows=24
        ) as session:
            assert session.expect("ready", 30)
            time.sleep(delay_ms / 1000)
            session.ctrl_c()
            if not session.expect("interrupted", 2.0):
                held.append(delay_ms)
                session.send_line("")
            session.close(timeout=5)
    assert not held, f"Ctrl-C held until Enter after {held} ms"


@windows
def test_a_line_typed_at_the_prompt_is_read() -> None:
    with spawn([sys.executable, "-c", _CHILD, "0"], cols=80, rows=24) as session:
        assert session.expect("ready", 30)
        session.send_line("hello")
        assert session.expect("read-returned", 10)


@windows
def test_a_ctrl_c_during_one_read_leaves_the_next_read_alone() -> None:
    child = (
        "from ract.console_interrupt import read_line\n"
        "try:\n"
        "    read_line('first> ')\n"
        "except KeyboardInterrupt:\n"
        "    print('first-interrupted', flush=True)\n"
        "print('second: ' + read_line('second> '), flush=True)\n"
    )
    with spawn([sys.executable, "-c", child], cols=80, rows=24) as session:
        assert session.expect("first>", 30)
        time.sleep(0.2)
        session.ctrl_c()
        assert session.expect("first-interrupted", 5)
        assert session.expect("second>", 5)
        time.sleep(0.2)  # longer than the 30 ms the guard waits before cancelling
        session.send_line("kept")
        assert session.expect("second: kept", 10)


def test_read_line_reads_through_builtins_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Tests patch builtins.input; the default `ask` of trust and setup is read_line now.
    monkeypatch.setattr(builtins, "input", lambda prompt="": f"typed after {prompt}")
    assert console_interrupt.read_line("q? ") == "typed after q? "


def test_a_ctrl_c_with_no_read_in_progress_is_left_to_python() -> None:
    console_interrupt._note_ctrl_c()  # nothing to cancel, nothing kept
    assert console_interrupt._reading["n"] == 0


def _os_name(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(console_interrupt, "os", SimpleNamespace(name=name))


class _FakeTerminal:
    """A stand-in for a terminal's stdin that a fake select() can wait on.

    select() on a pipe does not work on Windows, so the test's select polls
    this object; on POSIX the code under test calls the same select API.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import select

        self.lines: list[str] = []
        self.writer = self
        _os_name(monkeypatch, "posix")
        monkeypatch.setattr(console_interrupt, "_stdin_is_terminal", lambda: True)
        monkeypatch.setattr(sys, "stdin", self)

        def fake_select(r: list, w: list, x: list, timeout: float):  # noqa: ANN202
            if self.lines:
                return [self], [], []
            time.sleep(timeout)
            return [], [], []

        monkeypatch.setattr(select, "select", fake_select)

    def write(self, text: str) -> None:
        self.lines.append(text)

    def flush(self) -> None:
        pass

    def readline(self) -> str:
        return self.lines.pop(0)

    def close(self) -> None:
        pass


def _read_in_thread(prompt: str):
    import threading

    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["line"] = console_interrupt.read_line(prompt)
        except EOFError:
            box["eof"] = True

    thread = threading.Thread(target=run)
    thread.start()
    return box, thread


def _wait_open() -> None:
    deadline = time.monotonic() + 5
    while console_interrupt._posix_cancel["event"] is None:
        assert time.monotonic() < deadline, "the read never opened"
        time.sleep(0.01)


def test_posix_cancel_ends_a_blocked_read_with_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    term = _FakeTerminal(monkeypatch)
    try:
        box, thread = _read_in_thread("q? ")
        _wait_open()
        console_interrupt.cancel_open_read()
        thread.join(1)
        assert not thread.is_alive()
        assert box == {"eof": True}
        assert console_interrupt._posix_cancel["event"] is None
    finally:
        term.close()


def test_posix_read_returns_a_line_written_to_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    term = _FakeTerminal(monkeypatch)
    try:
        box, thread = _read_in_thread("q? ")
        _wait_open()
        term.writer.write("yes\n")
        term.writer.flush()
        thread.join(2)
        assert box == {"line": "yes"}
    finally:
        term.close()


def test_a_cancel_between_the_wait_and_the_read_leaves_the_line_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import select

    term = _FakeTerminal(monkeypatch)
    reads: list[str] = []
    monkeypatch.setattr(term, "readline", lambda: reads.append("read") or "y\n")

    def select_then_cancel(r: list, w: list, x: list, timeout: float):  # noqa: ANN202
        console_interrupt.cancel_open_read()
        return [term], [], []

    monkeypatch.setattr(select, "select", select_then_cancel)
    box, thread = _read_in_thread("q? ")
    thread.join(5)
    assert box == {"eof": True}
    assert reads == []


def test_a_broken_terminal_ends_the_question_as_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import select

    _FakeTerminal(monkeypatch)

    def broken(r: list, w: list, x: list, timeout: float):  # noqa: ANN202
        raise OSError("gone")

    monkeypatch.setattr(select, "select", broken)
    box, thread = _read_in_thread("q? ")
    thread.join(5)
    assert box == {"eof": True}


def test_on_the_main_thread_a_terminal_read_keeps_input(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import select

    _FakeTerminal(monkeypatch)

    def no_select(r: list, w: list, x: list, timeout: float):  # noqa: ANN202
        raise AssertionError("the main thread must not poll")

    monkeypatch.setattr(select, "select", no_select)
    monkeypatch.setattr(builtins, "input", lambda prompt="": f"input {prompt}")
    assert console_interrupt.read_line("q? ") == "input q? "


def test_off_the_main_thread_a_terminal_read_polls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        builtins, "input", lambda prompt="": pytest.fail("input must not be used")
    )
    term = _FakeTerminal(monkeypatch)
    box, thread = _read_in_thread("q? ")
    _wait_open()
    term.write("n\n")
    thread.join(5)
    assert box == {"line": "n"}


def test_an_eof_from_readline_never_comes_back_as_an_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    term = _FakeTerminal(monkeypatch)
    term.lines.append("")  # readline() at end of input returns ''
    box, thread = _read_in_thread("q? ")
    thread.join(5)
    assert box == {"eof": True}


def test_a_closed_stdin_ends_the_question_as_eof(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import select

    _FakeTerminal(monkeypatch)

    def closed(r: list, w: list, x: list, timeout: float):  # noqa: ANN202
        raise ValueError("I/O operation on closed file")

    monkeypatch.setattr(select, "select", closed)
    box, thread = _read_in_thread("q? ")
    thread.join(5)
    assert box == {"eof": True}


def test_a_hard_stop_ends_an_open_read_and_read_answer_does_not_ask_again(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import threading

    from ract import turn_context

    term = _FakeTerminal(monkeypatch)
    signal = turn_context.CancelSignal()
    signal.request_stop()
    box: dict[str, object] = {}

    def run() -> None:
        turn_context.bind(signal)
        try:
            box["answer"] = console_interrupt.read_answer("q? ")
        except EOFError:
            box["eof"] = True

    thread = threading.Thread(target=run)
    try:
        thread.start()
        _wait_open()
        signal.set()  # the turn's hard stop; no cancel_open_read needed
        thread.join(5)
        assert not thread.is_alive()
        assert box == {"eof": True}
        assert "still needs your answer" not in capsys.readouterr().out
    finally:
        term.close()


def test_cancel_with_no_open_read_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _os_name(monkeypatch, "posix")
    console_interrupt.cancel_open_read()
    assert console_interrupt._posix_cancel["event"] is None


def test_read_answer_asks_again_after_a_first_cancel_and_ends_on_a_second(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import threading

    from ract import turn_context

    term = _FakeTerminal(monkeypatch)
    signal = turn_context.CancelSignal()
    turn_context.bind(signal)
    signal.request_stop()
    box: dict[str, object] = {}

    def run() -> None:
        try:
            box["answer"] = console_interrupt.read_answer("q? ")
        except EOFError:
            box["eof"] = True

    thread = threading.Thread(target=lambda: turn_context.bind(signal) or run())
    try:
        thread.start()
        _wait_open()
        first = console_interrupt._posix_cancel["event"]
        console_interrupt.cancel_open_read()
        deadline = time.monotonic() + 5
        while console_interrupt._posix_cancel["event"] in (None, first):
            assert time.monotonic() < deadline, "the question was not asked again"
            time.sleep(0.01)
        console_interrupt.cancel_open_read()
        thread.join(5)
        assert not thread.is_alive()
        assert box == {"eof": True}
        out = capsys.readouterr().out
        assert out.count("this question still needs your answer") == 1
    finally:
        term.close()
        turn_context.bind(None)
