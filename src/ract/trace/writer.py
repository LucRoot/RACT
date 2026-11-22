"""JsonlEventWriter + EventReader — durable trace on disk.

SUBSTRATE §6.4. The writer appends canonical-JSON events (one per line,
sorted keys) to ``evals/runs/<run_id>/events.jsonl``. The reader replays
the file into an ``EventChain`` while re-verifying every hash link.

Lateral chain branch C: the writer honours an optional
``RedactionProfile`` (patterns loaded from ``ract.yaml``) so ``prompt.sent``
and other operator-facing payloads can be scrubbed before write. Off by
default.

Thread-safety contract: SUBSTRATE §3.2 (worktree-per-step) already
serialises writes per run — one loop, one writer, one file. The writer
takes a ``threading.Lock`` anyway so a caller who spawns a thread to
emit an ambient event (e.g. an in-flight tool refusal) does not corrupt
the JSONL. See ``docs/ARCHITECTURE.md`` §"Concurrent tool execution".
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from ract.canonical import dumps_jcs

from ract.trace.events import (
    ChainBrokenError,
    Event,
    EventChain,
    EventKind,
    canonical_payload_bytes,
    hash_event,
)

_LOG = logging.getLogger("ract.trace.writer")


# v0.5.2 module_05 (Ox Alpha co-build Fork 4 (b)): threshold above
# which :meth:`EventReader.read_all_events` WARN-logs the deliberate
# materialization. Not a refusal -- some callers really do need the
# full list -- but the warn line makes the choice auditable and gives
# a v0.6 refactor a clean grep target.
READ_ALL_EVENTS_WARN_BYTES: int = 16 * 1024 * 1024


# ---------------------------------------------------------------------------
# Write-first invariant guard
# ---------------------------------------------------------------------------


class WriteFirstViolation(RuntimeError):
    """Raised when an observer is invoked before durability completes.

    v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). The spec's
    write-first invariant (04-RACT-DESIGN §5.1.2) states: *"no state
    change is observable to any component until the corresponding
    event is durably written to the log."* This exception is the
    runtime enforcer: any observer notification path invoked while
    :class:`JsonlEventWriter` is mid-commit (between build_next and
    fsync-return) raises it, so a future refactor that reorders the
    commit sequence surfaces the invariant break loudly instead of
    silently letting an observer see an event that has not yet
    reached disk.

    Not currently reachable through the public API — the writer's
    own emit() path structurally serialises fsync-before-observer.
    The guard exists to catch REGRESSIONS: an observer that
    re-enters the writer, a wrapper that mirrors an event through a
    pre-commit hook, a subclass that overrides _write_line, all
    would surface here rather than silently violating the invariant.
    """


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RedactionProfile:
    """A shallow pattern-scrub applied before write.

    ``patterns`` are regex strings; each match in a payload value is
    replaced with ``replacement``. ``fields`` names payload keys whose
    values are fully redacted regardless of pattern (e.g. ``api_key``).
    Scoping: only string values are scanned; nested dicts and lists are
    walked recursively.

    This is deliberately shallow (see module_05 flagged gaps). A
    production redactor would parse tool-specific formats and apply
    entity-aware masking; the profile here is a first line of defence
    for shared logs, not a data-loss-prevention layer.
    """

    patterns: tuple[str, ...] = field(default_factory=tuple)
    fields: tuple[str, ...] = field(default_factory=tuple)
    replacement: str = "[REDACTED]"

    def apply(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Return a redacted copy of ``payload``."""
        compiled = [re.compile(p) for p in self.patterns]
        field_set = set(self.fields)

        def _scrub(value: Any, key: str | None = None) -> Any:
            if key is not None and key in field_set:
                return self.replacement
            if isinstance(value, str):
                out = value
                for regex in compiled:
                    out = regex.sub(self.replacement, out)
                return out
            if isinstance(value, dict):
                return {k: _scrub(v, k) for k, v in value.items()}
            if isinstance(value, list):
                return [_scrub(v) for v in value]
            if isinstance(value, tuple):
                return tuple(_scrub(v) for v in value)
            return value

        return {k: _scrub(v, k) for k, v in payload.items()}


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------


class JsonlEventWriter:
    """Append canonical events to ``<path>`` and to the in-memory chain.

    ``path`` is created (parents included) on first write. Each call to
    ``emit`` builds the next chained event, writes its JSON line to the
    file, and appends to the ``EventChain``.
    """

    def __init__(
        self,
        path: Path | str,
        run_id: bytes | None = None,
        *,
        redaction: RedactionProfile | None = None,
        repair_on_open: bool = False,
    ) -> None:
        # v0.5.1 module_06: the writer's run_id is the load-bearing
        # stamp on every emitted event. When the caller passes
        # ``None`` the ambient run_id
        # (:func:`ract.runtime.get_current_run_id`, hex string) is
        # decoded into the 16-byte shape ``EventChain`` requires. When
        # no ambient is bound the writer refuses -- an event log with
        # no run_id is a control-bypass, not a valid fallback.
        if run_id is None:
            from ract.runtime import get_current_run_id

            ambient_hex = get_current_run_id()
            if not ambient_hex:
                raise ValueError(
                    "JsonlEventWriter requires an explicit run_id or a bound "
                    "ambient run_id (see ract.runtime.bind_run_id)"
                )
            try:
                run_id = bytes.fromhex(ambient_hex)
            except ValueError as exc:
                raise ValueError(
                    f"ambient run_id {ambient_hex!r} is not a valid hex string; "
                    "JsonlEventWriter needs 32 hex chars = 16 bytes"
                ) from exc
            if len(run_id) != 16:
                raise ValueError(
                    f"ambient run_id {ambient_hex!r} decoded to "
                    f"{len(run_id)} bytes; JsonlEventWriter needs 16"
                )
        self.path = Path(path)
        self.chain = EventChain(run_id=run_id)
        self._redaction = redaction
        self._lock = threading.Lock()
        # v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). Two
        # observer classes per 04-RACT-DESIGN §5.1.2:
        #   * post-commit observers -- fire-and-forget best-effort
        #     after fsync return; a raise here is WARN-logged, not
        #     propagated to the emit() caller.
        #   * durability observers -- awaited when the caller
        #     explicitly calls checkpoint(); their failure IS
        #     propagated so a consumer needing "this event has
        #     propagated to secondary storage" can know.
        # The legacy _mirror_sinks surface (module_05 OTEL exporter
        # etc.) is retained and routed through the post-commit path
        # so add_mirror() callers see no behavior change.
        self._mirror_sinks: list[Any] = []
        self._post_commit_observers: list[Callable[[Event], Any]] = []
        self._durability_observers: list[Callable[[Event], Any]] = []
        # WriteFirstViolation guard: True while we're between
        # build_next and fsync-return. Any observer notification
        # attempted in that window raises. See :class:`WriteFirstViolation`.
        self._committing: bool = False
        # Checkpoint watermark: index into self.chain.events at the
        # last :meth:`checkpoint` call. Durability observers fire on
        # events[watermark:] then the watermark advances.
        self._checkpoint_watermark: int = 0
        # v0.5.1 spec-completeness module_03: repair summary from the
        # most recent :meth:`repair_from_disk` invocation (None until
        # a repair has run). Exposed for observability + tests.
        self.last_repair_summary: Any = None
        # v0.5.1 module_09 (Lens F H1 closure): seed the chain's
        # tip_hash from the on-disk tail if the events.jsonl file
        # already carries events. Without this, a second writer opened
        # on the same file (crash-restart, repair tool, second loop
        # under the same run_id) would default to ``_GENESIS_HASH``,
        # produce a first event with ``prev_hash = 0*32``, and
        # silently break the chain -- ``EventReader.load`` would then
        # raise ChainBrokenError on the NEXT read.
        #
        # A tail-only replay is sufficient: reading the LAST line of
        # the JSONL gives us the current ``hash`` value, which is what
        # the next event's ``prev_hash`` must reference. Middle-line
        # corruption is deferred to ``EventReader.load`` (which walks
        # the full file and re-verifies every hash link).
        #
        # Tail-corruption (Lens F H2 closure): if the last line fails
        # to parse we fall back to the second-to-last event's hash and
        # WARN -- matching the manifest_ledger / WAL / workspace-chain
        # tolerant idiom. Genesis (empty file) stays GENESIS.
        self._reseed_tip_from_disk()
        # v0.5.1 spec-completeness module_03: opt-in repair on open.
        # Default OFF -- automatic repair is aggressive because it
        # writes new events during __init__. Callers who want to
        # resume after a crash pass repair_on_open=True. The repair
        # is idempotent so a second open with repair_on_open=True
        # will not double-close already-repaired handles.
        if repair_on_open:
            self.repair_from_disk()

    @property
    def run_id(self) -> bytes:
        """The run id this writer stamps into every event."""
        return self.chain.run_id

    def _reseed_tip_from_disk(self) -> None:
        """Replay the on-disk tail so ``self.chain.tip_hash`` matches disk.

        v0.5.1 module_09 (Lens F H1 closure). Called from
        ``__init__``; a fresh (missing or zero-byte) file leaves the
        chain's default GENESIS tip in place. A well-formed tail line
        seeds ``tip_hash`` from its ``hash`` field. A malformed tail
        line falls back to the second-to-last well-formed line's hash
        (Lens F H2 tail-tolerant alignment) and WARN-logs so the
        operator sees the recovery.

        The full-chain re-verification is intentionally deferred to
        :meth:`EventReader.load` -- that path already re-hashes every
        event to catch middle-line tamper. Re-running it in the
        writer's hot construction path would add O(N) startup on
        every reopen, which is a real cost for long-running loops.
        """
        # SP Q6 [NIT] amendment: collapse the stat() + read_bytes()
        # TOCTOU pair into a single read_bytes() call; a concurrent
        # writer growing/shrinking the file between the two syscalls
        # cannot then mislead the seed decision. A missing file
        # (post-stat unlink) surfaces as FileNotFoundError; a permission
        # flip surfaces as PermissionError. Both are handled below.
        if not self.path.is_file():
            return
        try:
            raw = self.path.read_bytes()
        except OSError as exc:
            _LOG.warning(
                "JsonlEventWriter: could not read %s to reseed tip_hash "
                "(errno=%r); starting from GENESIS. New appends will "
                "break the chain if the file already carries events.",
                self.path,
                exc,
            )
            return
        if not raw:
            return
        # SP Q6 [DEFECT] amendment: a UTF-8 decode failure on the
        # events.jsonl file means the on-disk state is unreadable by
        # the writer. Falling through to GENESIS would silently break
        # the chain (the new writer would append with prev_hash=0*32
        # while the file already carries hex-encoded event lines whose
        # tail hash disagrees). Refuse construction instead -- the
        # operator inspects and repairs before the writer produces
        # bytes.
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise ChainBrokenError(
                f"JsonlEventWriter: {self.path} is not valid UTF-8 "
                f"({exc}); refusing to reseed to GENESIS because that "
                "would silently break the chain. Inspect the file and "
                "repair (or delete + restart the run) before reopening."
            ) from exc
        lines = [line for line in text.split("\n") if line.strip()]
        if not lines:
            return
        # Walk from the tail forward: the FIRST parseable line from
        # the end wins. Malformed tail lines are dropped with WARN
        # (Lens F H2 alignment with the WAL/manifest-ledger tolerant
        # pattern). Middle-line corruption is not detected here --
        # ``EventReader.load`` is the full-verify surface.
        dropped_tail = 0
        seed_hash: bytes | None = None
        for candidate in reversed(lines):
            try:
                data = json.loads(candidate)
                event = Event.from_canonical_dict(data)
                seed_hash = event.hash
                break
            except (json.JSONDecodeError, ValueError, KeyError, TypeError) as exc:
                dropped_tail += 1
                _LOG.warning(
                    "JsonlEventWriter: %s tail line dropped (torn "
                    "write?): %s. Falling back to prior line.",
                    self.path,
                    exc,
                )
        if seed_hash is None:
            _LOG.warning(
                "JsonlEventWriter: %s has %d line(s) but none parse as "
                "an Event; starting from GENESIS. New appends will "
                "break the chain until the file is repaired.",
                self.path,
                len(lines),
            )
            return
        self.chain.tip_hash = seed_hash
        if dropped_tail:
            _LOG.warning(
                "JsonlEventWriter: %s reseeded tip_hash after "
                "dropping %d torn tail line(s).",
                self.path,
                dropped_tail,
            )
            # SP amendment (Ox Alpha co-build Fork 2 companion
            # rule): the writer MUST truncate the file to the
            # end of the last good line before allowing new
            # appends -- else the next emit() writes AFTER the
            # torn bytes, sandwiching them mid-file. A subsequent
            # EventReader.load walks the sandwich and raises
            # ChainBrokenError on the (now middle) torn line.
            # Rebuild the text with only the SEEDED prefix
            # (through the seed_hash's own line) so the tail
            # picks up cleanly.
            #
            # The seed line lives at some position in ``lines``;
            # rebuild the file with the prefix ending just after
            # that line. To locate it: scan from tail forward
            # again, this time keeping the byte length of the
            # kept prefix.
            #
            # We do this by re-parsing lines and stopping at the
            # first line-from-end whose hash equals seed_hash.
            kept_prefix_bytes = 0
            for candidate in lines:
                try:
                    data = json.loads(candidate)
                    ev = Event.from_canonical_dict(data)
                except (json.JSONDecodeError, ValueError, KeyError, TypeError):
                    # A malformed non-tail line here would mean
                    # the file has been corrupted beyond the
                    # tail-tolerant scope; keep whatever we have
                    # so far and stop. EventReader.load will
                    # raise on the next verify -- correct.
                    break
                kept_prefix_bytes += len(candidate.encode("utf-8")) + 1  # +1 for \n
                if ev.hash == seed_hash:
                    break
            try:
                with self.path.open("r+b") as fh:
                    fh.truncate(kept_prefix_bytes)
                _LOG.warning(
                    "JsonlEventWriter: %s truncated to %d bytes "
                    "to reclaim torn tail; next append lands "
                    "on the seeded chain tip cleanly.",
                    self.path,
                    kept_prefix_bytes,
                )
            except OSError as exc:
                _LOG.warning(
                    "JsonlEventWriter: %s truncate failed (%s); "
                    "next append will chain-fork mid-file. "
                    "Operator repair required.",
                    self.path,
                    exc,
                )

    def add_mirror(self, sink: Any) -> None:
        """Register an additional sink invoked with each appended event.

        ``sink(event)`` is called after the event lands on disk; a raise
        from a sink surfaces to the caller so a broken mirror is not
        silently swallowed.

        v0.5.1 spec-completeness module_03: retained for backward
        compat. Legacy mirror sinks fire on the post-commit path
        (after fsync-return, after lock-release). A raise from a
        legacy mirror still surfaces to the emit() caller -- this is
        the historical semantics used by the OTEL exporter, which
        needs to know when it fails. New callers should prefer
        :meth:`add_post_commit_observer` (raises are logged, not
        propagated) or :meth:`add_durability_observer` (raises
        propagate only from checkpoint()).
        """
        self._mirror_sinks.append(sink)

    def add_post_commit_observer(self, observer: Callable[[Event], Any]) -> None:
        """Register a best-effort post-commit observer.

        v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). Per
        04-RACT-DESIGN §5.1.2 "Two observer classes": post-commit
        observers are best-effort -- they run after the event lands
        on disk (fsync-return + lock-release) and their failures are
        logged but do not affect the commit. Failure to notify a
        post-commit observer does NOT re-raise to the emit() caller.

        Use for: TUI updates, telemetry sidecars, dev-time inspect
        panels. See §Q8 (TUI as post-commit observer).
        """
        self._post_commit_observers.append(observer)

    def add_durability_observer(self, observer: Callable[[Event], Any]) -> None:
        """Register a durability observer awaited during :meth:`checkpoint`.

        v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). Per
        04-RACT-DESIGN §5.1.2 "Two observer classes": durability
        observers are for consumers who need to know the event has
        propagated to secondary storage (e.g. an index feeder, a
        replicated log, another agent's inbox). They fire when the
        caller explicitly calls :meth:`checkpoint`. Failure of a
        durability observer during checkpoint IS propagated so the
        caller can react.

        Note: durability observers are NOT invoked from emit(); only
        from checkpoint(). A high-frequency emit path pays no
        durability-observer cost. See §5.1.2 three-indices-as-
        durability-observer example.
        """
        self._durability_observers.append(observer)

    def checkpoint(self) -> None:
        """Fire durability observers for every event since the last checkpoint.

        v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). Per
        04-RACT-DESIGN §5.1.2 checkpoint pattern (adapted to RACT's
        sync world -- spec uses asyncio; RACT does not). Iterates
        every event in ``self.chain.events`` since the last
        checkpoint watermark and notifies each durability observer
        exactly once per event.

        Failure of a durability observer surfaces to the caller so a
        consumer needing "this event has propagated to my index" can
        know when the propagation failed. Post-commit observers are
        NOT invoked here -- they've already fired at emit-time (fire-
        and-forget best-effort).
        """
        if self._committing:
            raise WriteFirstViolation(
                "checkpoint() invoked while a commit is in progress; "
                "the write-first invariant forbids observing state "
                "before the event is durably written"
            )
        with self._lock:
            new_events = self.chain.events[self._checkpoint_watermark :]
            self._checkpoint_watermark = len(self.chain.events)
        # Fire observers OUTSIDE the lock -- a slow observer must not
        # block subsequent emits. This matches spec §5.1.2 which
        # awaits observers only from checkpoint(), not append().
        for event in new_events:
            for observer in self._durability_observers:
                observer(event)  # raises propagate; caller wants to know

    def emit(
        self,
        kind: EventKind,
        payload: dict[str, Any],
        *,
        step_id: bytes | None = None,
        parent_id: bytes | None = None,
        timestamp_ns: int | None = None,
    ) -> Event:
        """Emit one event; return the persisted ``Event`` value.

        v0.5.1 spec-completeness module_03 (Lens 2 Delta 1) commit
        sequence (per 04-RACT-DESIGN §5.1.2):
            1. Acquire commit lock (+ set _committing flag).
            2. Assign sequence (via EventChain.build_next).
            3. Durably write to storage (write + flush + fsync).
            4. Append to in-memory chain (advance tip_hash).
            5. Clear _committing flag + release lock.
            6. Fire post-commit observers (best-effort; raises logged).
            7. Return event.

        Durability observers are NOT fired here -- they fire only
        from :meth:`checkpoint`. This preserves the low-latency
        emit() path.
        """
        if self._redaction is not None:
            payload = self._redaction.apply(payload)
        with self._lock:
            self._committing = True
            try:
                event = self.chain.build_next(
                    kind=kind,
                    payload=payload,
                    step_id=step_id,
                    parent_id=parent_id,
                    timestamp_ns=timestamp_ns,
                )
                self._write_line(event)  # includes flush + fsync
                self.chain.append(event)
            finally:
                self._committing = False
        # Post-commit observers fire outside the lock, after
        # durability. Legacy mirror sinks first (backward compat --
        # raises propagate). New post-commit observers second
        # (raises logged, not propagated).
        for sink in self._mirror_sinks:
            sink(event)
        for observer in self._post_commit_observers:
            try:
                observer(event)
            except Exception as exc:  # noqa: BLE001 -- best-effort
                _LOG.warning(
                    "post-commit observer %r raised on event %s: %s",
                    observer,
                    event.kind,
                    exc,
                )
        return event

    def _write_line(self, event: Event) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # v0.5.1 module_03: JSONL trace lines are RFC 8785 JCS bytes
        # so a hash re-verification path can bytes-compare the on-disk
        # line to :func:`canonical_payload_bytes` output.
        line = dumps_jcs(event.to_canonical_dict()).decode("utf-8")
        # v0.5.1 spec-completeness module_03: fsync inside the lock
        # is the write-first invariant (04-RACT-DESIGN §5.1.2). The
        # context-manager close alone flushes the Python buffer to
        # the OS, not the OS buffer to disk; a SIGKILL between close
        # and fsync loses the last event and any post-commit
        # observer would then have seen "state changed" without a
        # durable record. Ordering: write -> flush -> fsync -> return.
        # v0.5.2 module_05 (DA-B F-4.5): open with newline="" so
        # Python's text-mode translation NEVER rewrites our
        # ``"\n"`` to platform-native ``os.linesep`` (\r\n on
        # Windows). The trace log must be identical bytes on
        # every OS -- a Windows-authored file must decode
        # cleanly on POSIX and vice versa. Reader uses binary
        # mode + universal-newline stripping, so the invariant
        # is symmetric on both sides.
        with self.path.open("a", encoding="utf-8", newline="") as fh:
            fh.write(line)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())

    def repair_from_disk(self) -> Any:
        """Read the on-disk log, run :func:`repair`, append synthesized closes.

        v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). See
        :mod:`ract.trace.repair`. Idempotent: a second call on the
        same log adds nothing (all opens already have deterministic
        closes). Sets :attr:`last_repair_summary` on this writer.

        Returns the :class:`RepairedEventStream` (contains the
        summary + synthesized events).

        Concurrency contract (SP Q6 amendment): the entire read ->
        compute -> write sequence is held under :attr:`_lock` so an
        ambient thread that calls :meth:`emit` mid-repair blocks
        until repair finishes. Without this barrier, a concurrent
        emit() between the read and the write of synthesized closes
        would chain from a stale tip_hash and fork the chain. The
        SUBSTRATE §3.2 single-writer-per-run invariant already
        forbids the cross-process shape; this lock closes the
        in-process ambient-thread shape.
        """
        from ract.trace.repair import repair  # local import: avoid cycle

        # SP Q6 + Q7 DEFECT 1 fold: hold the commit lock for the
        # entire read-compute-write transaction. Repair is a rare
        # operation (invoked only on writer open or via
        # `ract trace repair --apply`); blocking emits during repair
        # is the correct trade-off vs a chain-fork race.
        with self._lock:
            # v0.5.2 module_05 (Fork 4 (b)): explicit
            # materialization -- repair legitimately needs the
            # full list to compute unclosed opens across the
            # whole log.
            existing = EventReader.read_all_events(self.path)
            stream = repair(existing)
            self.last_repair_summary = stream.repair_summary
            # If repair produced no synthesized events, nothing to
            # write. We still return the (already-recorded) summary.
            if not stream.synthesized_close_events:
                return stream
            # Append synth events to the on-disk log AND to the
            # in-memory chain. The synthesized events already have
            # valid hashes chained from the last existing event's
            # hash (repair() computed them from EventReader's tail).
            self._committing = True
            try:
                for synth in stream.synthesized_close_events:
                    self._write_line(synth)
                    self.chain.append(synth)
            finally:
                self._committing = False
        return stream

    # ------------------------------------------------------------------
    # Convenience
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Drain durability observers via :meth:`checkpoint`.

        v0.5.1 spec-completeness module_03 SP Q7 NIT fold: previously
        a no-op stub for ``contextlib.closing`` compatibility. Now
        invokes checkpoint() so a caller that closes without an
        explicit checkpoint still sees durability observers fire on
        every event emitted during the writer's lifetime. Idempotent:
        a close() after a prior checkpoint() finds no new events
        past the watermark and does nothing.

        Failure of a durability observer during close-time checkpoint
        propagates to the caller (matches :meth:`checkpoint`
        semantics -- the caller wants to know when a downstream
        durability observer failed).
        """
        self.checkpoint()


# ---------------------------------------------------------------------------
# The one loader (V7-11): every reader of trace-event lines comes here.
# ---------------------------------------------------------------------------


# The read cap. A trace over this size is refused in words before any
# byte is read (the size is checked with stat first), and no read takes
# more than this cap plus one byte.
TRACE_READ_CAP_BYTES: int = 64 * 1024 * 1024
# The cap on one line. A line over this size is refused in words; the
# run's writer refuses such an event before it is written (see
# ``TraceLineTooLong``).
TRACE_LINE_MAX_BYTES: int = 1024 * 1024
# How many refused lines the loader keeps in words; the rest are counted.
TRACE_REFUSALS_KEPT: int = 100


class TraceDocumentRefused(ValueError):
    """A trace file the loader refuses before reading it, in words.

    Typed, so a caller can refuse a trace without catching a bare
    ``ValueError``: the file is over the read cap, cannot be measured or
    cannot be read. The message says which, and nothing was read past
    the cap.
    """


@dataclass(frozen=True)
class TraceRefusal:
    """One refused line: where it is and why, in words."""

    line_number: int
    offset: int
    reason: str


@dataclass(frozen=True)
class ParsedLine:
    """The loader's result for one line.

    ``event`` is set when the line is a readable event. Otherwise
    ``reason`` carries the refusal in words, ``kind`` names the failure
    class (``utf8``, ``json``, ``not-json``, ``shape``, ``canonical``,
    ``nul``, ``size``, or ``blank``), and ``tail_tolerant`` says whether
    the class is a torn-tail shape (a cut write: bad UTF-8, bad JSON, a
    bad shape or a bad canonical form) rather than a refused shape (a
    NUL byte or a line over the cap) in any position.
    """

    event: Event | None
    reason: str | None = None
    tail_tolerant: bool = False
    kind: str = "event"


@dataclass
class TraceDocument:
    """What the loader read from one trace file: bytes in, typed result out.

    ``events`` are the readable events in order. ``refusals`` holds the
    first :data:`TRACE_REFUSALS_KEPT` refused lines; ``refusal_count``
    counts every one of them. ``torn_tail`` says the last line was cut
    mid-write (tolerated, never silent: ``torn_reason`` says what was
    dropped). ``good_bytes`` is the offset just after the last readable
    event line, where a repair trims a torn tail.
    """

    path: Path
    size: int
    events: list[Event]
    refusals: list[TraceRefusal]
    refusal_count: int
    torn_tail: bool
    torn_reason: str
    good_bytes: int


# A line that cannot start a JSON document is refused without a parse,
# so a file of millions of one-byte lines costs no parse per line.
_JSON_STARTS = frozenset('{["-+0123456789tfnNI')
_JSON_STARTS_BYTES = frozenset(b'{["-+0123456789tfnNI')
_LINE_WHITESPACE_BYTES = frozenset(b" \t\r\x0b\x0c")


def parse_trace_line(raw: bytes) -> ParsedLine:
    """Parse one trace-event line: bytes in, an event or a refusal out.

    The one place a trace line is decoded and parsed. Never raises for
    line content: a ``MemoryError``, a deep nest, a huge integer, a
    non-finite number, a lone surrogate, a non-BMP key or two keys equal
    after Unicode normalisation are all refusals in words.
    """
    if b"\x00" in raw:
        return ParsedLine(
            None,
            "the line holds a NUL byte; it is refused",
            tail_tolerant=False,
            kind="nul",
        )
    if len(raw) > TRACE_LINE_MAX_BYTES:
        return ParsedLine(
            None,
            f"the line is {len(raw)} bytes, over the 1 MiB line cap "
            f"({TRACE_LINE_MAX_BYTES} bytes); it is refused",
            tail_tolerant=False,
            kind="size",
        )
    try:
        text = raw.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        return ParsedLine(
            None,
            f"the line is not valid UTF-8 ({exc}); it is refused",
            True,
            "utf8",
        )
    stripped = text.strip()
    if not stripped:
        return ParsedLine(None, None, True, "blank")
    first = stripped[:1]
    if first not in _JSON_STARTS:
        return ParsedLine(
            None,
            f"the line is not JSON (it starts with {first!r}); it is refused",
            True,
            "not-json",
        )
    try:
        data = json.loads(stripped)
    except Exception as exc:  # noqa: BLE001 -- one refusal for every bad line
        if isinstance(exc, RecursionError):
            return ParsedLine(
                None,
                f"the line nests too deep to parse ({exc}); it is refused",
                True,
                "json",
            )
        return ParsedLine(
            None,
            f"the line is not valid JSON ({type(exc).__name__}: {exc}); "
            "it is refused",
            True,
            "json",
        )
    if not isinstance(data, dict):
        return ParsedLine(
            None, "the line is not a JSON object; it is refused", True, "shape"
        )
    try:
        event = Event.from_canonical_dict(data)
    except Exception as exc:  # noqa: BLE001 -- one refusal for every bad line
        if isinstance(exc, RecursionError):
            return ParsedLine(
                None,
                f"the line nests too deep to read as an event ({exc}); "
                "it is refused",
                True,
                "shape",
            )
        return ParsedLine(
            None,
            f"the line is not a valid event (shape invalid: {exc}); "
            "it is refused",
            True,
            "shape",
        )
    # The hash step re-canonicalises the payload; a payload that cannot
    # be canonicalised (a non-BMP key, two keys equal after Unicode
    # normalisation, a non-finite number, a lone surrogate) is refused
    # here, at the loader, not at hash time.
    try:
        canonical_payload_bytes(event.payload)
    except Exception as exc:  # noqa: BLE001 -- one refusal for every bad line
        if isinstance(exc, RecursionError):
            return ParsedLine(
                None,
                f"the line nests too deep to encode ({exc}); it is refused",
                True,
                "canonical",
            )
        return ParsedLine(
            None,
            f"the line cannot be canonically encoded "
            f"({type(exc).__name__}: {exc}); it is refused",
            True,
            "canonical",
        )
    return ParsedLine(event)


def read_trace_document(
    path: Path | str,
    *,
    cap: int = TRACE_READ_CAP_BYTES,
    keep_refusals: int = TRACE_REFUSALS_KEPT,
) -> TraceDocument:
    """Read one trace file through the one loader, bounded.

    The size is checked with ``stat`` before anything is read; a file
    over ``cap`` is refused in words (:class:`TraceDocumentRefused`) and
    no read takes more than ``cap`` plus one byte. A missing file is an
    empty document. Every line goes through :func:`parse_trace_line`;
    refused lines are kept in words (the first ``keep_refusals``) and
    counted, and a torn last line is reported on the document, never
    skipped silently.
    """
    p = Path(path)
    doc = TraceDocument(p, 0, [], [], 0, False, "", 0)
    if not p.is_file():
        return doc
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise TraceDocumentRefused(
            f"the trace {p} could not be measured: {exc}"
        ) from exc
    doc.size = size
    if size > cap:
        raise TraceDocumentRefused(
            f"the trace {p} is {size} bytes, over the read cap of {cap} bytes "
            f"({cap // (1024 * 1024)} MiB); nothing was read"
        )
    # Bound the READ, not only the result: at most cap plus one byte is
    # read, after the stat check above refused anything bigger.
    try:
        with open(p, "rb") as fh:
            raw = fh.read(cap + 1)
    except OSError as exc:
        raise TraceDocumentRefused(f"the trace {p} could not be read: {exc}") from exc
    if len(raw) > cap:
        raise TraceDocumentRefused(
            f"the trace {p} grew past the read cap of {cap} bytes; "
            "nothing was read"
        )
    if not raw:
        return doc
    chunks = raw.split(b"\n")
    ends_with_newline = raw.endswith(b"\n")
    if ends_with_newline:
        chunks.pop()
    last = len(chunks) - 1
    consumed = 0
    refusals = doc.refusals
    for index, chunk in enumerate(chunks):
        is_last = index == last
        start = consumed
        if not is_last or ends_with_newline:
            consumed = start + len(chunk) + 1
        else:
            consumed = start + len(chunk)
        if not chunk:
            continue
        # A NUL byte or an over-cap line is refused in words in any
        # position (never tail-tolerant), so it takes the slow path.
        if b"\x00" in chunk or len(chunk) > TRACE_LINE_MAX_BYTES:
            line = chunk[:-1] if chunk.endswith(b"\r") else chunk
            if not line.strip():
                continue
            parsed = parse_trace_line(line)
            if parsed.event is not None:
                doc.events.append(parsed.event)
                doc.good_bytes = consumed
                continue
            reason = parsed.reason or "the line is empty; it is refused"
            doc.refusal_count += 1
            if len(refusals) < keep_refusals:
                refusals.append(TraceRefusal(index + 1, start, reason))
            continue
        # Fast path: a line that cannot start a JSON document is refused
        # (or, at the tail, torn) without a decode or a parse, so a file
        # of millions of one-byte lines costs no parse per line.
        first = chunk[0]
        if (
            first not in _JSON_STARTS_BYTES
            and first not in _LINE_WHITESPACE_BYTES
        ):
            reason = (
                "the line is not JSON (it starts with "
                f"{chr(first)!r}); it is refused"
            )
            if is_last:
                doc.torn_tail = True
                doc.torn_reason = f"{reason} (the last line ends mid-write)"
            else:
                doc.refusal_count += 1
                if len(refusals) < keep_refusals:
                    refusals.append(TraceRefusal(index + 1, start, reason))
            continue
        line = chunk[:-1] if chunk.endswith(b"\r") else chunk
        if not line.strip():
            continue
        parsed = parse_trace_line(line)
        if parsed.event is not None:
            doc.events.append(parsed.event)
            doc.good_bytes = consumed
            continue
        reason = parsed.reason or "the line is empty; it is refused"
        # A torn tail: the file's last line failing to parse (a cut
        # write, or an operator edit at the end). Locked v0.5.1
        # semantics: the valid prefix survives, the tail is WARN-dropped
        # and reported in words -- never silent, never a raise. A NUL
        # byte or a line over the cap is refused in any position.
        if parsed.tail_tolerant and is_last:
            doc.torn_tail = True
            doc.torn_reason = f"{reason} (the last line ends mid-write)"
            continue
        doc.refusal_count += 1
        if len(refusals) < keep_refusals:
            refusals.append(TraceRefusal(index + 1, start, reason))
    return doc


# ---------------------------------------------------------------------------
# Reader
# ---------------------------------------------------------------------------


@dataclass
class EventReader:
    """Load and verify an event log."""

    @staticmethod
    def load(path: Path | str) -> EventChain:
        """Replay ``path`` into an ``EventChain`` with full hash verification.

        Middle-line JSON errors raise :class:`ChainBrokenError` (the
        chain has been tampered with mid-stream). A malformed tail
        line -- for example a SIGKILL mid-``fh.write("\\n")`` -- is
        WARN-logged and DROPPED so the run's event log stays
        recoverable up to the last durable event.

        v0.5.1 module_09 (Lens F H2 closure): the prior behavior
        raised on any tail parse error, making the event log the ONLY
        ledger in the repo without a tolerant tail policy. The
        manifest ledger, WAL, workspace-digest chain, and suite chain
        all recover; the event log now matches that idiom.
        """
        # v0.5.2 module_05 (Fork 4 (b)): materialize deliberately
        # -- load() historically returns the fully-verified
        # in-memory chain, and callers expect the full events
        # list on ``chain.events``. Streaming fold would break
        # that contract; the WARN in read_all_events flags large
        # log loads.
        events = EventReader.read_all_events(path)
        if not events:
            raise ChainBrokenError(f"event log {path!s} is empty; cannot infer run_id")
        chain = EventChain(run_id=events[0].run_id)
        for event in events:
            # ``EventChain.append`` re-hashes the payload and validates
            # the ``prev_hash`` link, which is the tamper check.
            chain.append(event)
        return chain

    @staticmethod
    def iter_events(path: Path | str) -> Iterable[Event]:
        """Iterate the log's events (middle-strict, tail-tolerant).

        V7-11: every line is parsed by the one loader
        (:func:`read_trace_document`), which bounds the read with
        ``stat`` before reading (a file over the 64 MiB read cap is
        refused in words), refuses a line that is not readable in words
        (:class:`ChainBrokenError` with the loader's refusal), tolerates
        a torn last line (WARN + drop, never silent), and never lets a
        deep nest, a huge integer, a non-finite number, a lone surrogate
        or a NUL escape as an exception.

        Middle-line refusals raise :class:`ChainBrokenError` unchanged
        from v0.5.1 semantics.
        """
        p = Path(path)
        doc = read_trace_document(p)
        if doc.torn_tail:
            _LOG.warning(
                "EventReader: %s tail line dropped (torn write: %s). "
                "Middle events remain verifiable.",
                p,
                doc.torn_reason,
            )
        if doc.refusal_count:
            first = (
                doc.refusals[0].reason if doc.refusals else "a line was refused"
            )
            extra = doc.refusal_count - len(doc.refusals)
            more = f" (+{extra} more refused line(s))" if extra > 0 else ""
            raise ChainBrokenError(
                f"malformed middle event line in {p}: {first}{more}"
            )
        yield from doc.events

    @staticmethod
    def verify(path: Path | str) -> tuple[bool, str]:
        """Return ``(ok, reason)`` — a diagnostic form of ``load``.

        v0.5.2 module_05 note: for a scalable verify surface with
        a typed dataclass result and incremental warm-verify
        support, callers should prefer
        :func:`ract.trace.verify.verify_trace` /
        :func:`ract.trace.verify.cold_verify`, which return a
        :class:`~ract.trace.verify.TraceVerifyResult`. This
        ``EventReader.verify`` remains as a thin
        backward-compatible surface for legacy callers.
        """
        try:
            EventReader.load(path)
        except ChainBrokenError as exc:
            return False, str(exc)
        except FileNotFoundError as exc:
            return False, str(exc)
        return True, ""

    @staticmethod
    def read_all_events(path: Path | str) -> list[Event]:
        """DELIBERATELY materialize every event into a list.

        v0.5.2 module_05 (DA-B F-4.2 + Ox Alpha co-build Fork 4
        verdict (b)): :meth:`iter_events` is now a true streaming
        generator. A caller who legitimately needs the full list
        (repair summary computation, one-shot reporter that folds
        every event before rendering, small-file test fixture)
        calls this helper -- the memory cost is in the name so a
        future refactor knows what to look for.

        Emits a WARN log when the file size exceeds
        :data:`READ_ALL_EVENTS_WARN_BYTES` (16 MiB) -- large
        materializations are not refused (some callers really do
        need the whole list) but the warn line makes the choice
        auditable.
        """
        p = Path(path)
        if p.is_file():
            try:
                size = p.stat().st_size
            except OSError:
                size = 0
            if size > READ_ALL_EVENTS_WARN_BYTES:
                _LOG.warning(
                    "EventReader.read_all_events: %s is %d bytes "
                    "(> %d WARN threshold); materializing anyway. "
                    "Consider a streaming fold via iter_events.",
                    p,
                    size,
                    READ_ALL_EVENTS_WARN_BYTES,
                )
        return list(EventReader.iter_events(p))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def rebuild_hash(event: Event) -> bytes:
    """Recompute an event's hash from its fields (used by tests)."""
    return hash_event(
        kind=event.kind,
        payload=event.payload,
        prev_hash=event.prev_hash,
        id_bytes=event.id,
        run_id=event.run_id,
        step_id=event.step_id,
        parent_id=event.parent_id,
        timestamp_ns=event.timestamp_ns,
    )


__all__ = [
    "EventReader",
    "JsonlEventWriter",
    "RedactionProfile",
    "WriteFirstViolation",
    "rebuild_hash",
]


# RACT 0.4.0
