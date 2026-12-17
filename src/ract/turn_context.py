"""Per-turn context: the cancel signal and the event reporter.

LR:: A turn runs on a worker thread so Ctrl-C reaches the session at once
(UX baseline UX-02: Ctrl-C was ignored until the turn ended). Python cannot
stop a thread that is waiting on an HTTP response, so cancellation is
cooperative: the session sets the turn's event, and the code that changes
the workspace checks it first. An interrupted turn may still be waiting on
the model, but nothing it returns is written.

The same context carries a reporter, so code deep in the run (the planner,
the executor, the provider's retry loop) can emit session events such as
``step.started`` and ``agent.retry`` without a parameter threaded through
every call. With nothing bound, ``cancelled()`` is False and ``report()``
does nothing, so one-shot CLI runs are unchanged.

Both live in ``ContextVar``s, not thread-locals (G-026): work submitted to a
``ThreadPoolExecutor`` through ``ract.runtime.run_with_ambient`` (or any
``contextvars.copy_context().run``) sees the turn's cancel signal and
reporter, the same way it sees the ambient run id.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

Reporter = Callable[[str, dict[str, Any]], None]

_cancel: ContextVar[threading.Event | None] = ContextVar(
    "ract_turn_cancel", default=None
)
_reporter: ContextVar[Reporter | None] = ContextVar("ract_turn_reporter", default=None)
_report_error: ContextVar[str | None] = ContextVar(
    "ract_turn_report_error", default=None
)
_written: ContextVar[list[str] | None] = ContextVar("ract_turn_written", default=None)
# B-023: the commands the harness ran in this turn, as (kind, CommandResult).
_runs: ContextVar[list[Any] | None] = ContextVar("ract_turn_runs", default=None)
# V7-R11: the claims the harness checked in the step summaries of this turn.
_claims: ContextVar[list[Any] | None] = ContextVar("ract_turn_claims", default=None)
# Steps whose acceptance check did not run, as {"step", "why"}.
_unaccepted: ContextVar[list[dict[str, str]] | None] = ContextVar(
    "ract_turn_unaccepted", default=None
)
# B-192: how many changes the turn has made so far, so a run knows which it saw.
# A write is a change when it gives a path content the turn has not recorded
# for it last: a second edit of one file counts again, and the same content
# arriving in another tree (a step's worktree, then the apply) does not.
_changes: ContextVar[list[int] | None] = ContextVar("ract_turn_changes", default=None)
# The tier-2 files (tests, CI, build, control) a change to which was denied
# because nobody could approve it; the turn's hint reads this, not the error.
_tier2_unattended: ContextVar[list[str] | None] = ContextVar(
    "ract_turn_tier2_unattended", default=None
)
# S2 floor leg: characters of reply formatting the write gate stripped this
# turn, one entry per stripped write, for the turn summary line.
_formatting_removed: ContextVar[list[int] | None] = ContextVar(
    "ract_turn_formatting_removed", default=None
)
_contents: ContextVar[dict[str, str | None] | None] = ContextVar(
    "ract_turn_contents", default=None
)
_extensions_off: ContextVar[bool] = ContextVar(
    "ract_repository_extensions_off", default=False
)
_write_lock: ContextVar[Any] = ContextVar("ract_turn_write_lock", default=None)
# A person is at the terminal of the session running this turn.
_terminal: ContextVar[bool] = ContextVar("ract_turn_terminal", default=False)
# B-149: external text (a fetched page, a search result) put in front of the
# model since the operator last approved a proposal, as "fetched page from x".
_external: ContextVar[list[str] | None] = ContextVar("ract_turn_external", default=None)
# Package 3 (B-033s): the lines typed during the turn and not yet sent; drained at each model request.
_queued: ContextVar[Callable[[], list[str]] | None] = ContextVar(
    "ract_turn_queued", default=None
)


class CancelSignal(threading.Event):
    """A turn's cancel event that also aborts the work in flight.

    LR:: After Ctrl-C the worker thread was left blocked in the model's HTTP
    read until the reply came or the 60 s read timeout passed, and the next
    turn waited for it (G-029). Code that starts a blocking request
    registers an abort with ``on_abort`` (the provider registers closing
    its HTTP client); ``set()`` runs every registered abort, from the
    thread that cancels. On Windows a closed client ends the blocked read
    in about a millisecond.
    """

    def __init__(self) -> None:
        super().__init__()
        self._aborts_lock = threading.Lock()
        self._aborts: list[Callable[[], object]] = []
        # V7-X1c: the first Ctrl-C asks the turn to stop at its next
        # checkpoint; nothing in flight is aborted. ``set()`` is the hard stop.
        self._stop = threading.Event()

    def request_stop(self) -> None:
        """Ask the turn to stop at its next checkpoint, aborting nothing in flight."""
        self._stop.set()

    def stop_requested(self) -> bool:
        return self._stop.is_set()

    def add_abort(self, abort: Callable[[], object]) -> None:
        with self._aborts_lock:
            self._aborts.append(abort)

    def remove_abort(self, abort: Callable[[], object]) -> None:
        with self._aborts_lock:
            if abort in self._aborts:
                self._aborts.remove(abort)

    def set(self) -> None:
        super().set()
        with self._aborts_lock:
            aborts, self._aborts = list(self._aborts), []
        for abort in aborts:
            try:
                abort()
            except Exception as exc:  # noqa: BLE001 -- one failed abort must not stop the others
                print(
                    f"[turn_context] abort failed: {exc}", file=sys.stderr, flush=True
                )


def bind(
    event: threading.Event | None,
    reporter: Reporter | None = None,
    *,
    written: list[str] | None = None,
    runs: list[Any] | None = None,
    write_lock: Any = None,
    queued: Callable[[], list[str]] | None = None,
    terminal: bool = False,
) -> None:
    """Make the turn's cancel event, reporter, written list and write lock current.

    ``terminal`` is True when a person is at the terminal of the session
    that runs the turn (the REPL passes ``sys.stdin.isatty()``); a headless
    run leaves it False.

    ``written`` collects the workspace-relative paths RACT wrote into the
    operator's files during the turn (``record_written``). ``write_lock`` is
    the session's, shared by every turn, so a write from an interrupted
    turn and a write from the next turn never interleave (``persisting``).
    None clears them all.
    """
    _cancel.set(event)
    _reporter.set(reporter)
    _written.set(written)
    _runs.set(runs)
    _claims.set([] if runs is not None else None)
    _unaccepted.set([] if runs is not None else None)
    _changes.set([0])
    _tier2_unattended.set([])
    _contents.set({})
    _formatting_removed.set([])
    _write_lock.set(write_lock)
    _queued.set(queued)
    _external.set([])
    _terminal.set(bool(terminal) and reporter is not None)


def person_at_terminal() -> bool:
    """True in a session turn with a person at its terminal (a reporter bound).

    Never with the run marker set: a process RACT started is not the person,
    even inside a session it opened (``terminal_gate``).
    """
    if "RACT_RUN_ID" in os.environ:
        return False
    return _terminal.get() and _reporter.get() is not None


def note_external(origin: str, where: str) -> None:
    """B-149: *origin* text from *where* is now in the model's context."""
    seen = _external.get()
    if seen is None:
        seen = []
        _external.set(seen)
    entry = f"{origin} from {where}"
    if entry not in seen:
        seen.append(entry)


def follows_external() -> str:
    """The approval card's origin line, or "" when no external text came first."""
    seen = _external.get() or []
    return "follows " + "; ".join(seen) if seen else ""


def approved_after_external() -> None:
    """The operator approved with the origin line shown: start counting again."""
    seen = _external.get()
    if seen is not None:
        seen.clear()


def queued_notes() -> list[str]:
    """The operator lines queued during this turn that are not yet sent (package 3).

    Each call takes them: a line goes to one model request only, and a line still
    queued when the turn ends is sent by the next turn.
    """
    source = _queued.get()
    return source() if source is not None else []


@contextmanager
def repository_extensions_off() -> Iterator[None]:
    """Load no repository-supplied extension in this block.

    LR:: A cloned repository can ship hooks (`.ract/hooks/*.json`), MCP
    servers and a skill in its `ract.yaml`. A headless run shows no trust
    prompt, and RACT has no trust store yet, so a headless run loads none of
    them (B-035, R-136); the harness reads this switch when it is built.
    """
    token = _extensions_off.set(True)
    try:
        yield
    finally:
        _extensions_off.reset(token)


def extensions_off() -> bool:
    """True when repository-supplied extensions must not be loaded."""
    return _extensions_off.get()


@contextmanager
def on_abort(abort: Callable[[], object]) -> Iterator[None]:
    """Run ``abort`` if the turn is cancelled while this block runs.

    If the turn is already cancelled, ``abort`` runs at once, so a request
    started after the cancel ends immediately too.
    """
    event = _cancel.get()
    if not isinstance(event, CancelSignal):
        yield
        return
    event.add_abort(abort)
    if event.is_set():
        event.remove_abort(abort)
        abort()
    try:
        yield
    finally:
        event.remove_abort(abort)


@contextmanager
def persisting() -> Iterator[bool]:
    """Hold the session's write lock and say whether this turn may write.

    LR:: Checking ``cancelled()`` and then writing is a race: the cancel can
    land between the two, and the next turn's write can start while this
    one is half done. Every path that persists (history, memory arena,
    project document, a step's apply, the in-place write) runs inside this
    block and writes only when it yields True. The check happens with the
    lock held, so a worker that is already writing finishes before the next
    turn's write starts, and a worker that arrives after the cancel writes
    nothing.

    >>> with turn_context.persisting() as allowed:
    ...     if allowed:
    ...         store.save(...)
    """
    lock = _write_lock.get()
    if lock is None:
        yield not cancelled()
        return
    with lock:
        yield not cancelled()


def record_written(root: Path | str, paths: Iterable[Path | str]) -> None:
    """Record files RACT wrote into the operator's working tree.

    LR:: The turn's ``changed`` list comes from the code that did the writing
    (G-026), not from comparing the tree before and after: a comparison
    misses an edit that keeps size and mtime and counts files someone else
    touched during the turn. Paths are stored relative to ``root`` with
    forward slashes. Each path is also offered to the verifier as a change
    (``note_changed``), with the content it holds now.
    """
    written = _written.get()
    base = os.path.realpath(os.fspath(root))
    for path in paths:
        full = os.path.realpath(os.path.join(base, os.fspath(path)))
        rel = os.path.relpath(full, base).replace(os.sep, "/")
        try:
            data = Path(full).read_bytes() if os.path.isfile(full) else None
        except OSError as exc:
            print(f"[turn_context] {rel} could not be read back: {exc}", flush=True)
            data = b""  # unreadable is counted as a change
        note_changed(rel, data)
        if written is not None and rel not in written:
            written.append(rel)


def note_changed(rel: str, data: bytes | None) -> None:
    """Count a write for the verifier when it changes what *rel* holds (B-192).

    *rel* is the path inside the tree that was written (the operator's, or a
    step's worktree), and *data* its content now (None: the file is gone).
    Line endings are not a change.
    """
    counter = _changes.get()
    if counter is None:
        return
    key = rel.replace(os.sep, "/")
    name = key.rsplit("/", 1)[-1]
    if name.startswith(".") and name.endswith(".rootknot.json"):
        return  # S-015b: RACT's signed record of a file, not a change to it
    digest = (
        None
        if data is None
        else hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
    )
    contents = _contents.get()
    if contents is not None:
        if key in contents and contents[key] == digest:
            return
        contents[key] = digest
    counter[0] += 1


# A file a command changed that is larger than this is counted by size and
# time, not read.
_COMMAND_READ_CAP = 16 * 1_048_576


def note_command_changes(root: Path | str, paths: Iterable[str]) -> None:
    """Count the files a harness command changed in *root* (V7-R11).

    A file that is gone counts with no content; a large one by its size and
    time.
    """
    base = Path(root)
    for rel in paths:
        full = base / rel
        try:
            if not full.is_file():
                data: bytes | None = None
            elif full.stat().st_size > _COMMAND_READ_CAP:
                st = full.stat()
                data = f"{st.st_size}|{st.st_mtime_ns}".encode()
            else:
                data = full.read_bytes()
        except OSError as exc:
            print(f"[turn_context] {rel} could not be read back: {exc}", flush=True)
            data = os.urandom(16)  # unreadable is counted as a change
        note_changed(rel, data)


def written_paths() -> list[str]:
    """The paths the turn has written so far, in any tree (V7-R11)."""
    return list(_contents.get() or {})


def unattended_tier2() -> list[str]:
    """The tier-2 files whose change was denied this turn for want of a person."""
    return list(_tier2_unattended.get() or [])


def changes_made() -> int:
    """How many writes the turn has made so far (B-192)."""
    counter = _changes.get()
    return counter[0] if counter is not None else 0


def note_formatting_removed(chars: int) -> None:
    """The write gate stripped *chars* characters of formatting from a reply."""
    counts = _formatting_removed.get()
    if counts is not None:
        counts.append(chars)


def formatting_removed_total() -> int:
    """Characters of reply formatting the write gate stripped this turn."""
    counts = _formatting_removed.get()
    return sum(counts) if counts else 0


def record_run(kind: str, result: Any) -> None:
    """Keep a command the harness ran, for the turn's verifier (B-023).

    B-192: with the number of writes made before it, so a later write makes the
    run stale instead of leaving the turn ``verified``.
    """
    runs = _runs.get()
    if runs is not None:
        runs.append((kind, result, changes_made()))


def recording_runs() -> bool:
    """True when a turn keeps the commands the harness runs (V7-R11)."""
    return _runs.get() is not None


def runs_so_far() -> list[tuple[str, Any, int]]:
    """The turn's harness runs so far, as (kind, result, changes seen) (V7-R11)."""
    return list(_runs.get() or [])


def note_claims(checks: Iterable[Any]) -> None:
    """Keep claims the harness checked in a step summary, for the turn's end."""
    kept = _claims.get()
    if kept is not None:
        kept.extend(checks)


def claims_noted() -> list[Any]:
    """The claims checked in this turn's step summaries so far (V7-R11)."""
    return list(_claims.get() or [])


def note_unaccepted(step: str, why: str) -> None:
    """A step's acceptance check did not run: the turn cannot be verified."""
    kept = _unaccepted.get()
    if kept is not None:
        kept.append({"step": step, "why": why})


def unaccepted() -> list[dict[str, str]]:
    """The steps whose acceptance check did not run, with why."""
    return list(_unaccepted.get() or [])


@contextmanager
def recording_suspended() -> Iterator[None]:
    """Do not record writes inside this block (a step's own worktree)."""
    token = _written.set(None)
    try:
        yield
    finally:
        _written.reset(token)


def has_reporter() -> bool:
    """True when a session is listening for this context's events."""
    return _reporter.get() is not None


def cancelled() -> bool:
    """True when the current context's turn has been interrupted."""
    event = _cancel.get()
    return bool(event is not None and event.is_set())


def stop_requested() -> bool:
    """True when the turn was asked to stop at its next checkpoint (V7-X1c)."""
    event = _cancel.get()
    asked = getattr(event, "stop_requested", None)
    return bool(callable(asked) and asked())


def at_checkpoint() -> bool:
    """True when the turn must stop here: cancelled, or a stop was requested.

    Called only at a checkpoint (before a step starts, before a model request,
    before a tool call), so a stop request never cuts work in flight.
    """
    return cancelled() or stop_requested()


def cancelled_within(seconds: float) -> bool:
    """True when the turn is cancelled now or within *seconds*.

    LR:: A Ctrl-C at a prompt read in the turn's worker ends that read with
    EOF a moment before the session marks the turn cancelled (the interrupt
    reaches the main thread). A prompt that reports its result at once
    reported a failure the operator never chose (adjudication row 6); waiting
    this long first lets the cancel win. A closed stdin has no cancel coming
    and only pays the wait.
    """
    event = _cancel.get()
    return bool(event is not None and event.wait(seconds))


def record_denial(
    tier: str,
    action: str,
    *,
    rule: str = "",
    reason: str = "",
    by: str = "unattended",
    target: str = "",
) -> None:
    """An approval nobody could answer, resolved at once as denied (B-193).

    In a headless run and under ``--yolo`` nobody is asked. The request and
    its resolution (``by: unattended``) are still emitted, so the result lists
    the denial and ``--fail-on-denial`` can end the run on it. No model
    output reaches the resolution: it is decided here, by the harness.

    A tier-2 denial with a *target* file is also kept for the turn's hint
    (:func:`unattended_tier2`).
    """
    kept = _tier2_unattended.get()
    if kept is not None and tier == "T2" and by == "unattended" and target:
        shown = denied_action(target)
        if shown not in kept:
            kept.append(shown)
    for kind, data in denial_events(tier, action, rule=rule, reason=reason, by=by):
        report(kind, data)


# The longest action text a denial keeps.
DENIED_ACTION_LIMIT = 200


def denied_action(action: str) -> str:
    """*action* as a denial records it: escaped, then masked, then cut.

    Escaping comes first, so the stored text is at most
    ``DENIED_ACTION_LIMIT`` characters even when hidden characters grow into
    escapes. Masking comes before the cut, so a secret at the cut is never
    left half shown.
    """
    from ract import redaction
    from ract.session_events import safe_text

    shown = " ".join(safe_text(action).split())
    return redaction.body(shown, DENIED_ACTION_LIMIT)


def denial_events(
    tier: str,
    action: str,
    *,
    rule: str = "",
    reason: str = "",
    by: str = "unattended",
) -> list[tuple[str, dict[str, Any]]]:
    """The ``approval.requested`` and ``approval.resolved`` pair of one denial."""
    import uuid

    from ract import redaction
    from ract.session_events import safe_text

    approval_id = f"a-{uuid.uuid4().hex[:12]}"
    return [
        (
            "approval.requested",
            {
                "id": approval_id,
                "tier": tier,
                "rule": rule,
                "action": denied_action(action),
                "reason": redaction.redact(safe_text(reason)),
                "facts": {},
                "choices": ["once", "deny"],
            },
        ),
        (
            "approval.resolved",
            {"id": approval_id, "choice": "denied", "by": by},
        ),
    ]


def report(kind: str, data: dict[str, Any]) -> None:
    """Emit a session event for the current turn, if a session is listening.

    Nothing is reported once the turn is cancelled: an abandoned worker's
    late events must not appear in the next turn. A reporter that fails is
    the session's problem; the run must not stop because a progress event
    could not be shown, so the error is kept on the context and the run
    continues.
    """
    reporter = _reporter.get()
    if reporter is None or cancelled():
        return
    try:
        reporter(kind, data)
    except Exception as exc:  # noqa: BLE001 -- progress must never stop the run
        _report_error.set(f"{type(exc).__name__}: {exc}")


def last_report_error() -> str | None:
    """The last reporter failure in this context, if any."""
    return _report_error.get()


def on_retry(attempt: int, max_attempts: int, reason: str, wait_s: float) -> None:
    """``RetryPolicy`` callback: report ``agent.retry``."""
    report(
        "agent.retry",
        {
            "attempt": attempt,
            "max": max_attempts,
            "reason": reason,
            "wait_ms": int(wait_s * 1000),
        },
    )
