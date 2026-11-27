"""Whether an approval question is open on the terminal (adjudication row 5).

An interim mark, until the input design (B-033s) owns this. The approval prompt
sets it while it waits for the operator's answer; the plain renderer holds its
heartbeat lines while it is set, so a tick never prints onto the question's line,
and the session's type-ahead reader takes no key.

It counts the questions open, under a lock: two questions can wait at once (a
late worker of an interrupted turn and the next turn), and the first to close
must not clear the mark while the other still waits. Every open is paired with
one close; a close with none open does nothing.
Pure state: no import from the input handling or the event layer.
"""

from __future__ import annotations

import threading

_lock = threading.Lock()
_count = 0


def open_question() -> None:
    """Mark that one more approval question is waiting for an answer."""
    global _count
    with _lock:
        _count += 1


def close_question() -> None:
    """One question's answer was read (or the read failed): unmark it."""
    global _count
    with _lock:
        _count = max(0, _count - 1)


def question_open() -> bool:
    """True while at least one approval question is waiting for an answer."""
    with _lock:
        return _count > 0
