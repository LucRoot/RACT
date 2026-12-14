"""A Ctrl-C pressed just before a console read starts is not held until Enter (S-027).

LR:: On Windows, ``input()`` writes its prompt and then calls ReadConsoleW.
A Ctrl-C that arrives in between is handled (Python's flag is set) but no
read is pending to abort, so the read that follows waits for Enter and the
interrupt shows only then. Measured with a 100 KB prompt to widen the window:
9 of 30 Ctrl-C presses were held; with ``read_line``, none of 30.

``read_line`` marks each read with a number. A console control handler
(Windows calls it on its own thread) notes a Ctrl-C; if the same read is
still blocked 30 ms later, it cancels the reading thread's synchronous I/O,
so ReadConsoleW returns and the interrupt arrives. A Ctrl-C with no read in
progress is left to Python, which raises it at its next check, before any
read starts. Elsewhere than Windows, ``read_line`` is ``input`` unless stdin
is a terminal and the read is off the main thread; then it polls the
terminal and ``cancel_open_read`` ends it.
"""

from __future__ import annotations

import builtins
import os
import threading
import time
from typing import Any

_STUCK_AFTER = 0.03
_lock = threading.Lock()
# The read in progress: its number and the reading thread's handle.
_reading: dict[str, Any] = {"n": 0, "thread": None}
_counter = 0
# Elsewhere than Windows: the cancel event of the terminal read now open.
_posix_cancel: dict[str, Any] = {"event": None}
_installed = False
_handler: Any = None


def _install() -> None:
    """Register the console control handler once, on Windows."""
    global _installed, _handler
    if _installed or os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    handler_type = ctypes.WINFUNCTYPE(  # type: ignore[attr-defined]
        wintypes.BOOL, wintypes.DWORD
    )
    kernel32.SetConsoleCtrlHandler.argtypes = [handler_type, wintypes.BOOL]

    def on_ctrl(kind: int) -> bool:
        if kind == 0:  # CTRL_C_EVENT
            _note_ctrl_c()
        return False  # Python's own handler still runs and sets its flag

    _handler = handler_type(on_ctrl)  # kept alive for the life of the process
    if not kernel32.SetConsoleCtrlHandler(_handler, True):
        err = ctypes.get_last_error()  # type: ignore[attr-defined]
        print(f"[console_interrupt] SetConsoleCtrlHandler failed: {err}", flush=True)
        return
    _installed = True


def _note_ctrl_c() -> None:
    """A Ctrl-C arrived: cancel the read in progress if it is still blocked a moment later."""
    with _lock:
        n = _reading["n"]
    if not n:
        return  # no read in progress: Python raises it at its next check
    threading.Thread(target=_cancel_if_stuck, args=(n,), daemon=True).start()


def _cancel_if_stuck(n: int) -> None:
    time.sleep(_STUCK_AFTER)
    with _lock:
        handle = _reading["thread"] if _reading["n"] == n else None
    if handle is not None:
        _cancel(handle)


def _cancel(handle: Any) -> None:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CancelSynchronousIo.argtypes = [ctypes.c_void_p]
    kernel32.CancelSynchronousIo(
        handle
    )  # ERROR_NOT_FOUND when the read already returned


def cancel_thread_read(native_id: int) -> bool:
    """End the console read thread *native_id* is blocked in, on Windows.

    The same cancel a Ctrl-C uses (``CancelSynchronousIo``): the read
    returns, ``input()`` raises ``EOFError`` and the question reads it as
    no. Returns False where it cannot (not Windows, or the thread could not
    be opened); a thread no longer reading is left as it is.
    """
    if os.name != "nt":
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenThread.restype = ctypes.c_void_p
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    # CancelSynchronousIo needs THREAD_TERMINATE on the handle.
    handle = kernel32.OpenThread(0x0001, False, int(native_id))
    if not handle:
        return False
    try:
        _cancel(handle)
    finally:
        _close(handle)
    return True


def _open_current_thread() -> Any:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.OpenThread.restype = ctypes.c_void_p
    kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    # CancelSynchronousIo needs THREAD_TERMINATE on the handle.
    return kernel32.OpenThread(0x0001, False, threading.get_native_id())


def _close(handle: Any) -> None:
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")  # type: ignore[attr-defined]
    kernel32.CloseHandle(ctypes.c_void_p(handle))


def input_waiting() -> bool:
    """True when more input is already waiting at the console.

    A paste hands all its lines to the console at once, so after one line is
    read the rest are still there; typed lines come one at a time.
    """
    import sys

    try:
        if not sys.stdin.isatty():
            return False
        if sys.platform == "win32":
            import msvcrt

            return bool(msvcrt.kbhit())
        import select

        return bool(select.select([sys.stdin], [], [], 0)[0])
    except (OSError, ValueError, AttributeError) as exc:
        print(f"[console] could not check for waiting input: {exc}", flush=True)
        return False


# Set when something flushed the console's waiting input away (a hook's ask
# drops the type-ahead). A session reads and clears it before its next line,
# because whatever a burst's tail was is gone.
_input_flushed = False


def note_input_flushed() -> None:
    """The console's waiting input was flushed away; say so once."""
    global _input_flushed
    _input_flushed = True


def take_input_flushed() -> bool:
    """True once since the last call: waiting console input was flushed away."""
    global _input_flushed
    was, _input_flushed = _input_flushed, False
    return was


def cancel_open_read() -> None:
    """End the open console question's read with EOF (a Ctrl-C was pressed).

    Elsewhere than Windows, where the console handler already does this on
    every press. ``read_answer`` then asks again after a first press and
    treats the second as no. Nothing happens when no read is open.
    """
    if os.name == "nt":
        return
    with _lock:
        event = _posix_cancel["event"]
    if event is not None:
        event.set()


def _stdin_is_terminal() -> bool:
    import sys

    from ract.terminal_gate import stream_is_console

    return stream_is_console(sys.stdin)


def _turn_hard_stopped() -> bool:
    """True when the turn was hard-stopped, so a question it asked is over."""
    from ract import turn_context

    return bool(turn_context.cancelled())


def _read_line_posix(prompt: str) -> str:
    """A line from the terminal that ``cancel_open_read`` can end with EOF."""
    import select
    import sys

    event = threading.Event()
    with _lock:
        _posix_cancel["event"] = event
    try:
        sys.stdout.write(prompt)
        sys.stdout.flush()
        while True:
            if event.is_set() or _turn_hard_stopped():
                raise EOFError
            try:
                ready, _, _ = select.select([sys.stdin], [], [], 0.05)
                if ready:
                    # A Ctrl-C in the wait above: the line typed in it is
                    # not read, so it cannot answer a stopped question.
                    if event.is_set() or _turn_hard_stopped():
                        raise EOFError
                    line = sys.stdin.readline()
                    if line == "":
                        raise EOFError
                    return line.rstrip("\r\n")
            except (OSError, ValueError) as exc:
                raise EOFError(f"the terminal could not be read: {exc}") from exc
    finally:
        with _lock:
            if _posix_cancel["event"] is event:
                _posix_cancel["event"] = None


def read_answer(prompt: str, reader: Any = None) -> str:
    """The operator's answer to a question; the first Ctrl-C never answers it.

    A Ctrl-C ends the console read with EOF. When it was the first press of a
    turn (a stop request, nothing aborted), the question is asked once more:
    the answer stays the operator's, and the turn stops at its next checkpoint
    after it. A second EOF (a closed console), a hard stop or no stop request
    ends the read with EOF, so the caller treats it as no.
    """
    from ract import turn_context

    asked_again = False
    while True:
        read = reader or read_line
        try:
            return read(prompt)
        except EOFError:
            deadline = time.monotonic() + 0.5
            while time.monotonic() < deadline and not (
                turn_context.cancelled() or turn_context.stop_requested()
            ):
                time.sleep(0.01)
            if (
                asked_again
                or turn_context.cancelled()
                or not turn_context.stop_requested()
            ):
                raise
            asked_again = True
            print(
                "interrupted at the next checkpoint; this question still needs your "
                "answer (Ctrl-C again stops at once)"
            )


def read_line(prompt: str = "") -> str:
    """``input(prompt)``, with a Ctrl-C just before the read raised, not held (S-027)."""
    if os.name != "nt":
        # Off the main thread (where a turn's questions are read and a
        # Ctrl-C cannot reach) the read is polled so it can be cancelled; on
        # the main thread input() keeps readline and SIGINT interrupts it.
        if (
            threading.current_thread() is not threading.main_thread()
            and _stdin_is_terminal()
        ):
            return _read_line_posix(prompt)
        return builtins.input(prompt)
    global _counter
    _install()
    handle = _open_current_thread()
    with _lock:
        _counter += 1
        _reading["n"] = _counter
        _reading["thread"] = handle
    try:
        return builtins.input(prompt)
    finally:
        with _lock:
            _reading["n"] = 0
            _reading["thread"] = None
        if handle:
            _close(handle)
