"""The terminal test every verb that records consent shares.

A model's command runs with its stdin closed and its output captured, so a
verb that records consent (trust, an approval, an install, an applied change)
or changes what RACT will run or allow without asking again must ask a person
at a terminal, and must do nothing when there is none. This is the safety net
under the command matcher: whatever way a command names RACT, the verb itself
refuses when no person is at the keyboard.

``person_at_terminal`` is the one test (``ract ship approve`` reads it too).
``refuse_without_terminal`` is the one refusal: one plain line, exit 2.
``stream_is_console`` is the per-stream part, also used before a passphrase is
read: on Windows the null device answers ``isatty()`` with True, so a console
handle is the test there.
"""

from __future__ import annotations

import os
import sys
from typing import Any

from ract import turn_context

EXIT_NEEDS_TERMINAL = 2


def stream_is_console(stream: Any) -> bool:
    """True when *stream* is a terminal a person can use.

    On Windows ``isatty()`` is also True for the null device, so a console
    handle is asked for (``GetConsoleMode``). A stand-in stream with no file
    number (a test's, a session's) is taken at its word.
    """
    try:
        if stream is None or not stream.isatty():
            return False
    except (AttributeError, ValueError):
        return False
    if os.name != "nt":
        return True
    import ctypes
    import io
    import msvcrt
    from ctypes import wintypes

    try:
        descriptor = stream.fileno()
    except (AttributeError, io.UnsupportedOperation):
        return True  # a stand-in stream with no file number: taken at its word
    except (OSError, ValueError):
        return False
    try:
        handle = msvcrt.get_osfhandle(descriptor)  # type: ignore[attr-defined]
    except (OSError, ValueError):
        return False
    mode = wintypes.DWORD()
    get_mode = ctypes.windll.kernel32.GetConsoleMode  # type: ignore[attr-defined]
    return bool(get_mode(wintypes.HANDLE(handle), ctypes.byref(mode)))


def person_at_terminal() -> bool:
    """True when stdin and stdout are both a terminal and no session drives this turn.

    False whenever ``RACT_RUN_ID`` is in the environment: every command a model
    proposes, and everything that command starts, carries it (see
    ``ract.tools.command.command_env``), and such a process may share the
    person's console without being the person. The harness's own process and a
    person's shell never carry it, so the person's ``!`` escape is unchanged.
    """
    if "RACT_RUN_ID" in os.environ:
        return False
    return (
        stream_is_console(sys.stdin)
        and stream_is_console(sys.stdout)
        and not turn_context.has_reporter()
    )


def mark_not_a_person(env: dict[str, str]) -> dict[str, str]:
    """Put the run marker in *env* for a process RACT starts that is not a person.

    The repository's code (ship gates, hooks, tool servers) and a model's
    commands get it, so none of them can pass :func:`person_at_terminal`.
    """
    env["RACT_RUN_ID"] = os.environ.get("RACT_RUN_ID") or "RUN-COMMAND"
    return env


def refuse_without_terminal(what: str) -> int | None:
    """None when a person is at a terminal; else print one plain line and return 2.

    *what* is the act in plain words ("trusting a repository"). Nothing is
    changed by the caller after a refusal.
    """
    if person_at_terminal():
        return None
    if "RACT_RUN_ID" in os.environ:
        print(
            f"[ract] {what} needs a person at a terminal. RACT_RUN_ID is set, "
            "which marks a command RACT started; if you set it yourself, "
            "unset it and run this again. Nothing was changed.",
            file=sys.stderr,
        )
        return EXIT_NEEDS_TERMINAL
    print(
        f"[ract] {what} needs a person at a terminal, and this is not one. "
        "Type it yourself in a terminal; nothing was changed.",
        file=sys.stderr,
    )
    return EXIT_NEEDS_TERMINAL
