"""The one call every approval question makes before it is shown.

When RACT is about to ask a person at the terminal for an approval, the
question calls :func:`requested` with its kind. In a run that loaded its
hooks, each notify hook whose ``on`` key is ``approval.requested`` then
runs, through :func:`ract.notify_hook.notify`, with three values: the
kind, the step number (0 before the first step) and the session id (empty
when the run has no session). The question's text is not passed. A hook
still runs in RACT's working directory (usually the repository root), as
the operator, so it can read what the operator can: the run's state on
disk and its parent's command line.

What holds:

- RACT never takes a hook's output or exit code as an answer;
- before each question, the hook's own process tree is stopped: each
  hook runs in a job (Windows) or a process group (POSIX) that is stopped
  when it exits or runs out of time, and on Windows it starts in a
  console of its own with no window, not RACT's;
- then the input waiting at the console is dropped, and a fixed line of
  RACT's own, :data:`FROM_RACT`, is printed just before the question;
- the hooks of one question share one time budget, :data:`BUDGET_SECONDS`,
  the wait for their output included; a hook not started by then is
  skipped, with one note.

What does not hold: a hook is a program the operator trusted, running as
the operator. While it runs it can write to the screen, escape sequences
included, so text above RACT's line may be the hook's. A process it
starts outside RACT's control, such as through the system's own
services, can still act on the console later, including typing an
answer; RACT cannot prevent that. Only trust notify hooks you would trust
to type at your terminal.

A hook's failure, timeout or output never raises here; a hook that did
not finish cleanly gets one line on stderr.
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

# The time all the notify hooks of one question share, in seconds.
BUDGET_SECONDS = 5.0

# RACT's own line between what the hooks may have drawn and the question.
FROM_RACT = "The question below is from RACT, not from a notify hook."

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
    "external_content",
)

# The run's hooks folder, session id and the kinds announced once in it,
# bound by the run for its length.
_bound: ContextVar[tuple[Path, str, set[str]] | None] = ContextVar(
    "ract_approval_notice_binding", default=None
)
# The step being run, as the run numbers it; 0 before the first step.
_step: ContextVar[int] = ContextVar("ract_approval_notice_step", default=0)


@contextmanager
def bound(folder: Path | str | None, session_id: str | None) -> Iterator[None]:
    """Bind the run's hooks folder and session id for this block.

    *folder* is None when the run loaded no hooks; then nothing runs.
    """
    binding: tuple[Path, str, set[str]] | None = None
    if folder is not None:
        binding = (Path(folder), str(session_id or ""), set())
    token = _bound.set(binding)
    step_token = _step.set(0)
    try:
        yield
    finally:
        _step.reset(step_token)
        _bound.reset(token)


# The rule each question is listed under in the result's `denials` when
# nobody could be asked. The tier questions record their own rule.
UNANSWERED_RULES = {
    "policy_ask": "policy-hook ask",
    "model_request_ask": "policy-hook ask",
    "allow_once": "extension allow-once",
    "mcp_tool_call": "mcp tool call",
    "mcp_tools": "mcp tool definitions",
    # V7-R09: an MCP call asked because the session holds external content.
    "external_content": "external content held",
    "resume": "resume after a change",
    "step": "default-mode change",
    "plan": "default-mode plan",
}

# The kinds with no rule above and no tier rule of their own ("tier2",
# "tier3" record theirs), and why nobody is ever left unasked by them.
UNANSWERED_EXEMPT = {
    "git_init": "offered only when a person approves the steps (--auto)",
    "review": "the reviewer is set only when a person approves the steps (--auto)",
}


def unanswered(kind: str, action: str) -> None:
    """A question of *kind* nobody could answer: record it as a denial.

    The other half of :func:`requested`: where a question cannot be shown
    (a headless run, or no terminal), it resolves as denied, and this is
    the one call that lists it in the result's `denials`, as tier ``T2``
    under the kind's rule. *action* is escaped, masked, then cut by
    :func:`ract.turn_context.record_denial`. ``--fail-on-denial`` stops the
    run on it.
    """
    from ract import turn_context  # noqa: PLC0415

    # A kind with no rule of its own is still listed, never dropped.
    rule = UNANSWERED_RULES.get(kind, "unanswered question")
    # Every question asks a person at a session's terminal
    # (``hook_system.person_can_answer``), so one nobody answered had
    # nobody there.
    turn_context.record_denial("T2", action, rule=rule, by="unattended")


def at_step(n: int) -> None:
    """Note the step now running, for the next question's notice."""
    _step.set(int(n))


def _lines(text: str) -> list[str]:
    """*text* wrapped to the terminal (40 to 80 columns)."""
    import shutil  # noqa: PLC0415

    from ract.cell_wrap import wrap_cells  # noqa: PLC0415

    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))
    return wrap_cells(text, width - 1) or [text]


def _say(text: str) -> None:
    """One note on stderr, wrapped to the terminal."""
    for line in _lines(text):
        print(line, file=sys.stderr, flush=True)


def requested(kind: str, *, once: bool = False) -> None:
    """Run the bound notify hooks for an approval question of *kind*.

    With *once*, a kind already announced in this run is not announced
    again (the review of a run's files is one approval). Never raises: the
    question is asked whatever the hooks do.
    """
    from ract import turn_context  # noqa: PLC0415

    binding = _bound.get()
    if binding is None or turn_context.extensions_off():
        return
    if kind not in KINDS:
        _say("note: no notify hook ran: the approval kind is not known")
        return
    folder, session_id, announced = binding
    if once:
        if kind in announced:
            return
        announced.add(kind)
    results: list[dict[str, Any]] | None = None
    try:
        from ract.notify_hook import notify  # noqa: PLC0415

        results = notify(
            folder,
            EVENT,
            kind=kind,
            step=_step.get(),
            session_id=session_id,
            budget=BUDGET_SECONDS,
        )
    except Exception as exc:  # noqa: BLE001 -- a notice never stops a question
        _say(
            f"note: the notify hooks could not run ({type(exc).__name__}); "
            "the question is asked anyway"
        )
    finally:
        # None: something failed part way, so a hook may have run.
        if results is None or results:
            _after_hooks()
    for result in results or []:
        _report(result)
    skipped = sum(1 for r in results or [] if _was_skipped(r))
    if skipped:
        _say(
            f"note: {skipped} notify hook{'s were' if skipped != 1 else ' was'} "
            f"skipped: the {BUDGET_SECONDS:g} seconds for this question's "
            "hooks were used up"
        )


def _after_hooks() -> None:
    """Drop what waits at the console, then print RACT's own line.

    Each hook's process tree is already stopped (``run_hooks``), so a key
    a hook typed is waiting now, and is dropped here.
    """
    from ract import hook_system  # noqa: PLC0415

    hook_system._drop_typed_ahead()
    for line in _lines(FROM_RACT):
        print(line, flush=True)


def _was_skipped(result: dict[str, Any]) -> bool:
    return str(result.get("failure", "")).startswith("skipped:")


def _report(result: dict[str, Any]) -> None:
    """One line on stderr for a hook that did not finish cleanly."""
    from ract.session_events import visible_text  # noqa: PLC0415

    if result.get("returncode") == 0 and not result.get("failure"):
        return
    if _was_skipped(result):
        return  # counted in one note
    name = visible_text(str(result.get("name", "?")))[:64]
    why = result.get("failure") or result.get("stderr") or "it did not exit 0"
    why = visible_text(str(why).strip().splitlines()[0] if str(why).strip() else "")
    _say(
        f"note: notify hook {name} did not finish cleanly ({why[:120]}); "
        "the question is asked anyway"
    )
