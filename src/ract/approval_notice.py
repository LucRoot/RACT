"""The one call every approval question makes before it is shown.

When RACT is about to ask a person at the terminal for an approval, the
question calls :func:`requested` with its kind. In a run that loaded its
hooks, each notify hook whose ``on`` key is ``approval.requested`` then
runs once, through :func:`ract.notify_hook.notify`, with three values:
the kind, the step number (0 before the first step) and the session id
(empty when the run has no session). No question text, path, command or
other content is passed.

A notify hook is an observer. It runs before the question is shown and is
stopped after the observer timeout; its failure, its timeout or its output
never raises here, never answers the question and never changes it. A hook
that did not finish cleanly gets one line on stderr, and the question is
asked as it would be without it.

Nothing runs outside a run (no hooks folder bound), in a run that loads no
repository extensions, or for a kind not listed in :data:`KINDS`. Where no
one can be asked (a headless run), no question is shown, so nothing calls
this.
"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

EVENT = "approval.requested"

# The kinds of approval question, one per place that asks.
KINDS = (
    "plan",
    "step",
    "tier2",
    "tier3",
    "git_init",
    "review",
    "mcp_tools",
    "mcp_tool_call",
    "policy_ask",
    "model_request_ask",
    "allow_once",
    "resume",
)

# The run's hooks folder and session id, bound by the run for its length.
_bound: ContextVar[tuple[Path, str] | None] = ContextVar(
    "ract_approval_notice_binding", default=None
)
# The step being run, as the run numbers it; 0 before the first step.
_step: ContextVar[int] = ContextVar("ract_approval_notice_step", default=0)


@contextmanager
def bound(folder: Path | str | None, session_id: str | None) -> Iterator[None]:
    """Bind the run's hooks folder and session id for this block.

    *folder* is None when the run loaded no hooks; then nothing runs.
    """
    binding = None if folder is None else (Path(folder), str(session_id or ""))
    token = _bound.set(binding)
    step_token = _step.set(0)
    try:
        yield
    finally:
        _step.reset(step_token)
        _bound.reset(token)


def at_step(n: int) -> None:
    """Note the step now running, for the next question's notice."""
    _step.set(int(n))


def _say(text: str) -> None:
    """One note on stderr, wrapped to the terminal (40 to 80 columns)."""
    import shutil  # noqa: PLC0415

    from ract.cell_wrap import wrap_cells  # noqa: PLC0415

    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))
    for line in wrap_cells(text, width - 1) or [text]:
        print(line, file=sys.stderr, flush=True)


def requested(kind: str) -> None:
    """Run the bound notify hooks for an approval question of *kind*.

    Never raises: the question is asked whatever the hooks do.
    """
    from ract import turn_context  # noqa: PLC0415

    binding = _bound.get()
    if binding is None or turn_context.extensions_off():
        return
    if kind not in KINDS:
        _say("note: no notify hook ran: the approval kind is not known")
        return
    folder, session_id = binding
    try:
        from ract.notify_hook import notify  # noqa: PLC0415

        results = notify(
            folder, EVENT, kind=kind, step=_step.get(), session_id=session_id
        )
    except Exception as exc:  # noqa: BLE001 -- a notice never stops a question
        _say(
            f"note: the notify hooks could not run ({type(exc).__name__}); "
            "the question is asked anyway"
        )
        return
    for result in results:
        _report(result)


def _report(result: dict[str, Any]) -> None:
    """One line on stderr for a hook that did not finish cleanly."""
    from ract.session_events import visible_text  # noqa: PLC0415

    if result.get("returncode") == 0 and not result.get("failure"):
        return
    name = visible_text(str(result.get("name", "?")))[:64]
    why = result.get("failure") or result.get("stderr") or "it did not exit 0"
    why = visible_text(str(why).strip().splitlines()[0] if str(why).strip() else "")
    _say(
        f"note: notify hook {name} did not finish cleanly ({why[:120]}); "
        "the question is asked anyway"
    )
