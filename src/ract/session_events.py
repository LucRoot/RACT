"""Session events: the one ordered stream a running session emits.

LR:: Before this module the session printed from wherever the code happened
to be, so nothing could be tested as a whole, headless output and a future
editor bridge had nothing to read, and a slow model meant silence. Every
consumer (the terminal renderer, ``--output-format stream-json``, the SDK)
now reads the same events in the same order. The schema is
``docs/EVENTS_SESSION.md``; ``KINDS`` below must match it, and a test
checks that it does.

Events are plain data: JSON-serialisable, print-safe text, no secrets, no
tracebacks. Every string goes through ``ract.redaction`` before the event
exists; streamed text goes through a ``StreamingRedactor`` (``TextWriter``),
which holds back the tail of each piece so a key split across two deltas is
still caught. Producers call ``EventStream.emit``; nothing here prints.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ract.hidden_text import escape as escape_hidden
from ract.hidden_text import sequence_cut
from ract.redaction import StreamingRedactor, redact

SCHEMA_VERSION = 2

KINDS: frozenset[str] = frozenset(
    {
        "session.started",
        "session.resumed",
        "session.ended",
        "session.rewound",
        "mode.changed",
        "input.queued",
        "input.withdrawn",
        "turn.started",
        "turn.interrupting",
        "turn.finished",
        "plan.proposed",
        "step.started",
        "step.finished",
        "agent.text.delta",
        "agent.reasoning.delta",
        "agent.heartbeat",
        "agent.retry",
        "tool.call.started",
        "tool.call.finished",
        "diff.proposed",
        "diff.reviewed",
        "change.applied",
        "approval.requested",
        "approval.resolved",
        "plan.approval_requested",
        "plan.approval_answered",
        "review.started",
        "review.finished",
        "cost.updated",
        "error.surfaced",
        "notice",
        "claim.unverified",
        "check.not_run",
    }
)

# Named in docs/EVENTS_SESSION.md under "Reserved names": planned, not yet
# emitted. ``emit`` refuses them so nobody ships one early under a guess.
RESERVED_KINDS: frozenset[str] = frozenset(
    {
        "context.compacted",
        "verification.started",
        "verification.finished",
        "checkpoint.created",
        "mcp.server.started",
        "mcp.server.failed",
    }
)

MAX_DELTA_BYTES = 4096
HEARTBEAT_SECONDS = 2.0

# Control characters other than tab and newline would let event text move
# the cursor or rewrite earlier lines when printed.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f\x80-\x9f]")


class UnknownEventKind(ValueError):
    """Raised when a producer emits a kind that is not in ``KINDS``."""


# Unicode direction marks and overrides (U+061C, U+200E, U+200F, U+202A to
# U+202E, U+2066 to U+2069): they reorder how a line is displayed, so text
# after one can read differently from what it is.
_DIRECTION_MARKS = frozenset(
    chr(code)
    for code in (0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A))
)
_REPLACE_DIRECTION = {ord(ch): "\ufffd" for ch in _DIRECTION_MARKS}


def safe_text(text: str) -> str:
    """Return ``text`` with control characters replaced, safe to print.

    A carriage return is dropped, not replaced: a model reply with CRLF line
    endings showed a replacement character before every line break (B-045).
    Direction marks are replaced like control characters, for every screen
    and for streamed replies (L-141).
    """
    # V7-R05: every other hidden character (zero-width outside a sequence, the tag
    # block, private use, a selector with nothing to select) is escaped by the
    # shared rules of ract.hidden_text, before the replacements, so a joiner after
    # a replaced character is still seen as stray.
    escaped = escape_hidden(text.replace("\r", ""), controls=False, bidi=False)
    return _UNSAFE.sub("\ufffd", escaped).translate(_REPLACE_DIRECTION)


def visible_text(text: str, *, backslashes: bool = False) -> str:
    """``text`` with control characters and direction marks shown as escapes.

    LR:: For repository and server text the operator reads to decide or to
    diagnose (the trust prompt, doctor, the probe, ``/model``): it must show
    that such characters were there, not hide them (S-034). Newlines and tabs
    are escaped too, so one item stays one line. Nothing is removed or cut.
    Backslashes stay as they are, so Windows paths read normally. Streamed
    model replies use ``safe_text``. V7-R05: the characters escaped are those
    of ``ract.hidden_text`` (format, tag, zero-width, private-use and stray
    selector characters too); emoji and script sequences stay as they are.
    With *backslashes*, a literal backslash that reads like an escape is
    doubled, so typed text cannot pass for a real escape; only for a line
    that is escaped once (the trust prompt, a tier 2 card), since a second
    pass would double the escapes the first one wrote.
    """
    return escape_hidden(str(text), backslashes=backslashes)


# B-204: invisible format characters that can make a command read differently.
_HIDDEN_FORMAT = frozenset(chr(code) for code in (0x200B, 0x200C, 0x200D, 0xFEFF))


def screen_text(text: str, *, backslashes: bool = False) -> str:
    """Text for an approval screen: ``visible_text`` with zero-width characters escaped too.

    B-204: four screens each had a copy of an escape that passed U+061C and
    the zero-width characters through raw. A command, a grant rule or a path
    the operator approves shows every control, format and direction
    character as an escape, so it cannot look different from what runs.
    """
    return "".join(
        f"\\u{ord(ch):04x}" if ch in _HIDDEN_FORMAT else ch
        for ch in visible_text(text, backslashes=backslashes)
    )


def split_text(text: str, limit: int = MAX_DELTA_BYTES) -> list[str]:
    """Split ``text`` into pieces of at most ``limit`` UTF-8 bytes.

    Splits only at character boundaries, so every piece decodes on its own,
    and (V7-R05) never inside an emoji or script sequence when a place
    outside one is near, so each piece is cleaned with its sequence whole.
    """
    pieces: list[str] = []
    start = 0
    while start < len(text):
        size = 0
        end = start
        while end < len(text):
            width = len(text[end].encode("utf-8", "surrogatepass"))
            if size + width > limit and end > start:
                break
            size += width
            end += 1
        if end < len(text):
            cut = sequence_cut(text, end)
            if cut > start:
                end = cut
        pieces.append(text[start:end])
        start = end
    return pieces


def _clean(value: Any) -> Any:
    """One JSON value, redacted and print-safe.

    B-8s: a non-finite float (NaN, Infinity, -Infinity) becomes None. Those
    literals are not valid JSON, so ``to_json`` would emit a line strict
    consumers of the stream cannot parse and the session file would hold
    non-standard JSON; the key stays, with null, and every renderer
    tolerates a null where a number was expected.
    """
    if isinstance(value, str):
        return safe_text(redact(value))
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if value is None or isinstance(value, (bool, int)):
        return value
    raise TypeError(
        f"session event data must be JSON values, got {type(value).__name__}"
    )


@dataclass(frozen=True)
class SessionEvent:
    """One event in the session stream. See docs/EVENTS_SESSION.md."""

    seq: int
    t: str
    session: str
    turn: int | None
    kind: str
    data: dict[str, Any]
    v: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": self.v,
            "seq": self.seq,
            "t": self.t,
            "session": self.session,
            "turn": self.turn,
            "kind": self.kind,
            "data": self.data,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))


Subscriber = Callable[[SessionEvent], None]


@dataclass
class EventStream:
    """Ordered, thread-safe emitter for one session.

    Subscribers are called in order, on the emitting thread, while the
    stream's lock is held, so every subscriber sees events in ``seq`` order.
    A subscriber that raises is dropped from the stream (it must not take
    the session down) and the failure is reported as a ``notice``.
    """

    session: str
    clock: Callable[[], datetime] = field(default=lambda: datetime.now(timezone.utc))
    _subscribers: list[Subscriber] = field(default_factory=list)
    _seq: int = 0
    _lock: threading.RLock = field(default_factory=threading.RLock)
    # Monotonic time of the last event that was not a heartbeat; the
    # heartbeat only speaks during silence.
    last_activity: float = field(default_factory=time.monotonic)

    def subscribe(self, subscriber: Subscriber) -> None:
        with self._lock:
            self._subscribers.append(subscriber)

    def emit(
        self, kind: str, data: dict[str, Any] | None = None, *, turn: int | None = None
    ) -> SessionEvent:
        if kind not in KINDS:
            reserved = " (reserved, not yet defined)" if kind in RESERVED_KINDS else ""
            raise UnknownEventKind(f"{kind!r} is not a session event kind{reserved}")
        payload = _clean(data or {})
        with self._lock:
            self._seq += 1
            if kind != "agent.heartbeat":
                self.last_activity = time.monotonic()
            stamp = self.clock().astimezone(timezone.utc)
            event = SessionEvent(
                seq=self._seq,
                t=stamp.strftime("%Y-%m-%dT%H:%M:%S.")
                + f"{stamp.microsecond // 1000:03d}Z",
                session=self.session,
                turn=turn,
                kind=kind,
                data=payload,
            )
            failed: list[Subscriber] = []
            for subscriber in list(self._subscribers):
                try:
                    subscriber(event)
                except Exception:  # noqa: BLE001 -- a broken consumer must not stop the session
                    failed.append(subscriber)
            for subscriber in failed:
                self._subscribers.remove(subscriber)
        for subscriber in failed:
            name = getattr(subscriber, "__qualname__", type(subscriber).__name__)
            self.emit(
                "notice",
                {
                    "level": "warning",
                    "text": f"an event consumer ({name}) failed and was detached",
                },
                turn=turn,
            )
        return event

    def text(
        self,
        text: str,
        *,
        turn: int | None,
        reasoning: bool = False,
        channel: str = "answer",
        path: str | None = None,
    ) -> None:
        """Emit a complete text as one or more deltas within the size bound."""
        writer = self.writer(turn=turn, reasoning=reasoning, channel=channel, path=path)
        writer.feed(text)
        writer.close()

    def writer(
        self,
        *,
        turn: int | None,
        reasoning: bool = False,
        channel: str = "answer",
        path: str | None = None,
    ) -> TextWriter:
        """A writer for text that arrives in pieces (model streaming)."""
        return TextWriter(
            self, turn=turn, reasoning=reasoning, channel=channel, path=path
        )

    def error(
        self,
        message: str,
        *,
        hint: str,
        workspace: str,
        log: str | None = None,
        turn: int | None = None,
    ) -> None:
        """Emit ``error.surfaced``. ``hint`` must say what to do next."""
        if not hint.strip():
            raise ValueError(
                "error.surfaced needs a hint: the next action or the exact command"
            )
        self.emit(
            "error.surfaced",
            {"message": message, "hint": hint, "workspace": workspace, "log": log},
            turn=turn,
        )


class TextWriter:
    """Streams text deltas through a ``StreamingRedactor``.

    ``feed`` may emit nothing (the tail is held back); ``close`` emits the
    rest. Call ``close`` when the message ends, also on failure, or the
    held-back tail is lost.
    """

    def __init__(
        self,
        stream: EventStream,
        *,
        turn: int | None,
        reasoning: bool,
        channel: str,
        path: str | None,
    ) -> None:
        if channel not in {"answer", "artifact"}:
            raise ValueError(f"channel must be 'answer' or 'artifact', got {channel!r}")
        if channel == "artifact" and not path:
            raise ValueError("an artifact delta needs the path of the file")
        self._stream = stream
        self._turn = turn
        self._kind = "agent.reasoning.delta" if reasoning else "agent.text.delta"
        self._extra: dict[str, Any] = {} if reasoning else {"channel": channel}
        if path and not reasoning:
            self._extra["path"] = path
        self._redactor = StreamingRedactor()
        self._held = ""
        self.emitted = ""

    def _emit(self, text: str) -> None:
        for piece in split_text(text):
            self._stream.emit(
                self._kind, {"text": piece, **self._extra}, turn=self._turn
            )
            self.emitted += piece

    def feed(self, piece: str) -> None:
        ready = self._held + self._redactor.feed(piece)
        # V7-R05: each delta is cleaned on its own, so the last cluster is held
        # back until the next piece: a joiner or selector that arrives next is
        # judged with the emoji or letter before it, never as stray.
        # A piece that ends in plain ASCII other than a keycap base (a digit, # or *)
        # cannot be continued by a sequence, so it goes out whole.
        last = ready[-1:]
        if last.isascii() and last not in "0123456789#*":
            cut = len(ready)
        else:
            cut = sequence_cut(ready, len(ready) - 1)
        self._held = ready[cut:]
        if cut:
            self._emit(ready[:cut])

    def close(self) -> None:
        rest = self._held + self._redactor.close()
        self._held = ""
        if rest:
            self._emit(rest)


def plan_event_data(plan: Any) -> dict[str, Any]:
    """``plan.proposed`` data from a Rooted plan (assumption, confidence, steps)."""
    return {
        "assumption": safe_text(str(getattr(plan, "assumption", ""))),
        "confidence": float(getattr(plan, "confidence", 0.0)),
        # B-137: false when the model went straight to tools.
        "planned": bool(getattr(plan, "planned", True)),
        "steps": [
            {
                "n": n,
                "action": safe_text(str(step.action)),
                "target": safe_text(step.expected_artifact)
                if step.expected_artifact
                else None,
            }
            for n, step in enumerate(getattr(plan, "steps", []), 1)
        ],
    }


class JsonlSink:
    """Writes each event as one JSON line (``--output-format stream-json``)."""

    def __init__(self, write: Callable[[str], Any]) -> None:
        self._write = write

    def __call__(self, event: SessionEvent) -> None:
        self._write(event.to_json() + "\n")


class Heartbeat:
    """Emits ``agent.heartbeat`` every ``interval`` seconds while active.

    Driven by a timer, not by the model, so a renderer has a sign of life
    while a slow local model has not produced its first token. It stays
    quiet while other events are arriving.

    >>> with Heartbeat(stream, turn=1, waiting_on="model"):
    ...     reply = provider.complete(...)
    """

    def __init__(
        self,
        stream: EventStream,
        *,
        turn: int | None,
        waiting_on: str,
        detail: str = "",
        interval: float = HEARTBEAT_SECONDS,
        cancel: threading.Event | None = None,
        connecting: Callable[[], str | None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        pace: Callable[[float], bool] | None = None,
    ) -> None:
        self._stream = stream
        # The time source and the wait between beats. Production uses the real clock
        # and an Event wait; a test injects both so ticks are counted, not timed (B-071).
        self._clock = clock
        self._stop = threading.Event()
        self._pace = (
            pace if pace is not None else (lambda seconds: self._stop.wait(seconds))
        )
        # The address being connected to, while a connect is in progress
        # (egress_ledger.watching_connections): "connecting to <address>"
        # says more than "waiting on model" while nothing answers (G-055).
        self._connecting = connecting
        # An interrupted turn's worker may wait on the model long after the
        # prompt is back; its heartbeat must not keep printing.
        self._cancel = cancel
        self._turn = turn
        self._waiting_on = waiting_on
        self._detail = detail
        self._interval = interval
        self._thread: threading.Thread | None = None
        self._started = 0.0

    def __enter__(self) -> Heartbeat:
        self._started = self._clock()
        self._thread = threading.Thread(
            target=self._run, name="ract-heartbeat", daemon=True
        )
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self._interval + 1)

    def _run(self) -> None:
        while not self._pace(self._interval):
            if self._cancel is not None and self._cancel.is_set():
                return
            if self._clock() - self._stream.last_activity < self._interval:
                continue  # something else spoke recently; no need for a sign of life
            elapsed = int((self._clock() - self._started) * 1000)
            address = self._connecting() if self._connecting is not None else None
            self._stream.emit(
                "agent.heartbeat",
                {
                    "waiting_on": "connection" if address else self._waiting_on,
                    "elapsed_ms": elapsed,
                    "detail": address or self._detail,
                },
                turn=self._turn,
            )
