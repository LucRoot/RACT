"""Notify hooks: the observer that hears one event.

A notify hook is a file ``.ract/hooks/notify_<name>.json`` with
``"phase": "notify"`` and an ``on`` key that names one event (for example
``approval.requested``). It is loaded and run by
:meth:`ract.hook_system.HookManager.run_hooks`, with every guard of the
other hooks: a hooks folder that is a link or junction is not read, a file
is read as untrusted input, a hook that declares no ``permissions`` is not
run, and a hook gets only the minimal environment, its context and the
names it declares.

When the event happens, each hook that names it runs once, as an observer:
RACT never takes its output or exit code as a decision (a notify hook that
asks to block is refused), it starts in a console of its own with no
window, not RACT's (Windows), and its process tree is stopped after the
observer timeout or the caller's budget. It is a program the operator
trusted, running as the operator: a process it starts outside RACT's
control can still act on the console, including typing an answer
(:mod:`ract.approval_notice` says what RACT does about that). Its context is
three values, the kind, the step and the session id, as ``RACT_KIND``,
``RACT_STEP`` and ``RACT_SESSION_ID``, and it gets empty input; the
question's text is not passed. It runs in RACT's working directory, as
the operator. There is no network client here: a hook that wants to tell a
chat service runs its own command.

Each hook's result is returned to the caller, as ``run_hooks`` returns a
post-step observer's: its exit code and its output, redacted and capped. A
timeout, a command that cannot start or an interrupted turn is kept in that
result as its ``failure`` and never raised. Its caller is
:func:`ract.approval_notice.requested`, which each approval question calls
before it is shown.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

from ract.hook_system import NOTIFY, HookManager


def _is_link(path: Path) -> bool:
    """True for a symbolic link or a junction, dangling or not.

    ``Path.is_junction`` exists from Python 3.12; on 3.11 a Windows
    junction is found by its reparse-point attribute instead.
    """
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if is_junction is not None:
        return bool(is_junction())
    try:
        attributes = getattr(os.lstat(path), "st_file_attributes", 0)
    except OSError as exc:
        # Nothing there to stat: not a link.
        print(f"[notify] could not stat the hooks folder: {exc}", flush=True)
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def notify(
    base_dir: Path,
    event: str,
    *,
    kind: str,
    step: int,
    session_id: str,
    budget: float | None = None,
    **_dropped: object,
) -> list[dict[str, Any]]:
    """Run the notify hooks in *base_dir* that name *event*.

    *budget* is the time all these hooks share (seconds), as
    ``run_hooks`` takes it. Every other keyword (content included) is
    dropped. A hooks folder that
    does not exist runs nothing and is not created; one that is a link or
    a junction, even a dangling one, is reported as not run.
    """
    folder = Path(base_dir)
    if not folder.is_dir():
        if _is_link(folder):
            # A link or junction to nothing: never followed, never created,
            # reported.
            return [
                {
                    "phase": NOTIFY,
                    "name": "hooks-folder",
                    "returncode": -2,
                    "stdout": "",
                    "stderr": "not run: the hooks folder is a link",
                }
            ]
        return []
    context = {"kind": str(kind), "step": str(step), "session_id": str(session_id)}
    return HookManager(folder).run_hooks(NOTIFY, context, on=event, budget=budget)
