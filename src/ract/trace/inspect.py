"""``ract trace inspect``: the timeline of one run and its model view (V7-12).

The screen follows docs/ux/v07/SCREEN_SPEC_TRACE_INSPECT.md and its golden
captures in docs/ux/v07/golden/: a timeline of the run's steps, the requests
by purpose with token counts, the gate decisions and the halt cause, at 80,
60 or 40 columns (any other width is clamped into that range).

``--model-view <step>`` prints one request of one step: the recorded request
digest, whether a body was kept, and the check of the kept body against the
digest the trace recorded for it. The three results are fixed words:

- ``MODEL_VIEW_OK``: the body was kept and its digest matches the record.
- ``MODEL_VIEW_MISMATCH``: the body was kept and does not match (or cannot
  be read); the command exits 1 and ``ract trace verify`` reports the run
  as not verified.
- ``MODEL_VIEW_UNAVAILABLE``: no body was kept; shown plainly, never a
  failure.

The trace is hostile input. It is read only through the one loader
(:func:`ract.trace.writer.read_trace_document`); every value taken from it is
shown through the one printer (:func:`ract.trace.shown.shown_line`); every
number is converted without trusting its type; ``--json`` is exactly one
document written by :func:`ract.trace.shown.machine_json`.

The ``prompt prefix`` section (V7-R18) shows, for each request, the first 12
characters of the ``prefix_digest`` recorded by the ``context.assembled``
just before it (a digest left waiting is dropped at a step or run event), and
whether it is the same as the last request's to the same provider and model:
``first_for_this_model``, ``system_and_tools_unchanged``,
``system_and_tools_changed``, or ``not_recorded`` for a request with no
digest (a log written before the field), or ``summary_request`` for a
request recorded with the purpose ``compaction`` (V7-R17), which is left out
of the comparison. The digest covers only the system
text and the tool schemas, so the words name that, never the whole prompt;
and never "cached": the trace holds no provider cache counts, so it cannot
see a cache hit.

Requests are matched to steps by their place in the log: a request belongs to
the step that was open when it was recorded (the recording path does not put
a step id on a request). A request recorded while no step was open belongs to
step 1 when the run has no steps at all, so a run of bare requests can still
be viewed.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rich.cells import cell_len

RESULT_OK = "MODEL_VIEW_OK"
RESULT_MISMATCH = "MODEL_VIEW_MISMATCH"
RESULT_UNAVAILABLE = "MODEL_VIEW_UNAVAILABLE"

INSPECT_SCHEMA = "ract.trace.inspect/1"

_MIN_WIDTH, _MAX_WIDTH = 40, 80
# A value shown on the screen is capped; the cut is counted by the printer.
_SHOWN_CAP = 200
# The narrowest a padded column is (so short words still line up).
_MIN_COLUMN = 5
# A hostile trace can hold hundreds of thousands of steps: the screen shows at
# most this many rows per section, and --json at most MAX_JSON_ROWS per list;
# what is left out is counted and said.
MAX_SCREEN_ROWS = 200
MAX_JSON_ROWS = 2000
# --against-workspace reads at most this many distinct files.
MAX_WORKSPACE_ITEMS = 200


class InspectRefused(ValueError):
    """The trace or the request for a view is refused, in words."""


# ---------------------------------------------------------------------------
# Hostile values in, plain values out
# ---------------------------------------------------------------------------


def _shown(text: Any) -> str:
    """Any trace-derived text as the screen shows it: escaped, one line, capped."""
    from ract.trace.shown import shown_line  # noqa: PLC0415

    return shown_line(str(text), limit=_SHOWN_CAP)


def _count(value: Any) -> int:
    """A non-negative count from a hostile value; anything else counts as 0."""
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value if 0 <= value < 10**15 else 0


def _text(value: Any) -> str:
    """A hostile scalar as text; a list of words is joined with spaces."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(str(part) for part in value[:64])
    if isinstance(value, dict):
        return ""
    return str(value)


def _first(payload: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = _text(payload.get(key))
        if value:
            return value
    return ""


# ---------------------------------------------------------------------------
# The view of a run
# ---------------------------------------------------------------------------


@dataclass
class RequestRow:
    position: int
    step_index: int | None
    purpose: str
    request_digest: str
    attempt: int
    body_kept: bool
    body_ref: str
    body_digest: str
    body_reason: str = ""
    tokens_in: int = 0
    tokens_out: int = 0
    answered: bool = False
    provider: str = ""
    model: str = ""
    # V7-R18: the prefix digest of the ``context.assembled`` recorded just
    # before this request ("" when none was), and how it compares with the
    # last request to the same provider and model (one of PREFIX_STATES).
    prefix_digest: str = ""
    prefix: str = "not_recorded"
    # The items of that same ``context.assembled`` (hostile values, read
    # only by check_manifest); empty when none was recorded.
    items: list[Any] = field(default_factory=list)
    # The digest forms: "" for a plain SHA-256 (a log written before keyed
    # digests), else the recorded mark, such as "hmac-sha256/v1".
    request_digest_alg: str = ""
    body_digest_alg: str = ""
    prefix_digest_alg: str = ""
    adapter: str = ""
    # The id of the key the request's digests were made under ("" when none).
    key_id: str = ""


# V7-R18: how a request's system text and tool schemas (all the prefix digest
# covers) compare with the last request to the same provider and model. None
# of them says a cache was used: the trace holds no provider cache counts.
PREFIX_STATES = (
    "first_for_this_model",
    "system_and_tools_unchanged",
    "system_and_tools_changed",
    "not_recorded",
    "summary_request",
)
_PREFIX_WORDS = {
    "first_for_this_model": "first for this model",
    "system_and_tools_unchanged": "system and tools unchanged",
    "system_and_tools_changed": "system and tools changed",
    "not_recorded": "not recorded",
    "summary_request": "summary request, not compared",
}
_PREFIX_NOTE = (
    "The digest covers only the system text and the tool schemas, not the "
    "context, the files or the task; each request is compared with the last "
    "one to the same provider and model. The trace holds no provider cache "
    "counts, so a cache hit is not shown."
)
# V7-R18: a prefix digest belongs to the request recorded right after it; one
# left waiting is dropped at any of these, so it never crosses a boundary.
_PREFIX_BOUNDARIES = frozenset(
    {
        "step.started",
        "step.committed",
        "step.rolled_back",
        "run.started",
        "run.completed",
        "run.aborted",
    }
)


@dataclass
class StepRow:
    index: int
    kind: str
    word: str = "started"
    verdict: str = ""


@dataclass
class GateRow:
    step_index: int | None
    tool: str
    target: str
    tier: str
    decision: str
    # The event kind the row was read from (``ract eval compare`` counts
    # tool calls and gate denials by it).
    kind: str = ""


@dataclass
class RunView:
    run_id: str
    label: str = ""
    steps: list[StepRow] = field(default_factory=list)
    requests: list[RequestRow] = field(default_factory=list)
    gates: list[GateRow] = field(default_factory=list)
    halt_cause: str = ""
    halt_detail: str = ""
    halt_exit: int | None = None
    notes: list[str] = field(default_factory=list)
    # The events file the view was read from: the key of a keyed digest is
    # found from the project folder it is filed under, never the current one.
    events_path: Path | None = None
    # The first event's time and the last end event's time (nanoseconds, as
    # recorded; None when not recorded or not a plain count), and whether the
    # run has an end event at all.
    first_ns: int | None = None
    end_ns: int | None = None
    ended: bool = False
    _by_step: dict[int, list[RequestRow]] = field(default_factory=dict, repr=False)

    def index_requests(self) -> None:
        """Group the requests by step once (every lookup after is O(1))."""
        self._by_step = {}
        for request in self.requests:
            if request.step_index is not None:
                self._by_step.setdefault(request.step_index, []).append(request)

    def step_requests(self, index: int) -> list[RequestRow]:
        return self._by_step.get(index, [])


_GATE_KINDS = {
    "tool.invocation.pre": "ran",
    "tool.invocation.refused": "refused",
    "tool.invocation.bypassed": "ran without the gate",
    "tool.called": "",
    "tool.refused": "refused",
    "sandbox.denied": "denied by the sandbox",
    "handshake.resolved": "",
}


def _context_note(kind: str, payload: dict[str, Any], step: StepRow | None) -> str:
    """V7-R17: one note for a masking or a compaction, and what it did to the prefix.

    The prefix words come from the event's ``prefix_changed``, which only
    ``True`` turns to "changed"; a summary is always called model output.
    """
    where = f"step {step.index}: " if step is not None else ""
    prefix = (
        "system and tools changed"
        if payload.get("prefix_changed") is True
        else "system and tools unchanged"
    )
    if kind == "context.masked":
        return f"{where}tool output masked, kept by handle; {prefix}"
    if kind == "loop.stopped":
        return f"{where}stopped, the model's window is full after a compaction"
    outcome = _text(payload.get("outcome"))
    if outcome == "compacted":
        return f"{where}context compacted, summary is model output; {prefix}"
    if outcome == "vetoed":
        return f"{where}compaction vetoed, context unchanged"
    return f"{where}compaction refused, context unchanged"


def view_from_events(events: list[Any], run_id: str = "") -> RunView:
    """Assemble a run's timeline from loaded events (never raises on a payload)."""
    view = RunView(run_id=run_id)
    open_step: StepRow | None = None
    by_step_id: dict[bytes, StepRow] = {}
    unanswered: list[RequestRow] = []
    # V7-R18: the recorder writes context.assembled just before its
    # model.request; the digest waits here for that request.
    pending_prefix = ""
    pending_prefix_alg = ""
    pending_items: list[Any] = []
    last_prefix: dict[tuple[str, str], str] = {}
    # V7-R17: each context note, with how many events gave it.
    context_notes: dict[str, int] = {}
    context_shown = 0
    for index, event in enumerate(events):
        payload = event.payload if isinstance(event.payload, dict) else {}
        kind = str(event.kind)
        stamp = getattr(event, "timestamp_ns", None)
        stamp = (
            stamp
            if isinstance(stamp, int) and not isinstance(stamp, bool) and stamp >= 0
            else None
        )
        if index == 0:
            view.first_ns = stamp
        if not view.run_id and getattr(event, "run_id", None):
            view.run_id = bytes(event.run_id).hex()
        if kind in _PREFIX_BOUNDARIES or kind.startswith("run."):
            pending_prefix = ""
            pending_prefix_alg = ""
            pending_items = []
        if kind == "step.started":
            step = StepRow(
                index=len(view.steps) + 1, kind=_first(payload, "kind", "action")
            )
            view.steps.append(step)
            open_step = step
            if getattr(event, "step_id", None):
                by_step_id[bytes(event.step_id)] = step
        elif kind in ("step.committed", "step.rolled_back"):
            step_id = getattr(event, "step_id", None)
            ended = by_step_id.get(bytes(step_id)) if step_id else None
            ended = ended or open_step
            if ended is not None:
                ended.word = "done" if kind == "step.committed" else "failed"
                ended.verdict = _first(payload, "verdict", "reason")
                if ended is open_step:
                    open_step = None
        elif kind == "context.assembled":
            value = payload.get("prefix_digest")
            pending_prefix = value if isinstance(value, str) else ""
            pending_prefix_alg = _text(payload.get("prefix_digest_alg"))
            listed = payload.get("items")
            pending_items = listed if isinstance(listed, list) else []
        elif kind == "model.request":
            step_index = open_step.index if open_step is not None else None
            row = RequestRow(
                position=len(view.requests) + 1,
                step_index=step_index,
                purpose=_text(payload.get("purpose")) or "request",
                request_digest=_text(payload.get("request_digest")),
                attempt=_count(payload.get("attempt")) or 1,
                body_kept=payload.get("body_kept") is True,
                body_ref=_text(payload.get("body_ref")),
                body_digest=_first(payload, "body_digest", "request_digest"),
                body_reason=_text(payload.get("body_reason")),
                provider=_text(payload.get("provider")),
                model=_text(payload.get("model")),
                prefix_digest=pending_prefix,
                items=pending_items,
                request_digest_alg=_text(payload.get("request_digest_alg")),
                # The body digest's form; a log with no body digest checks
                # the body against the request digest, so its form.
                body_digest_alg=_text(
                    payload.get("body_digest_alg")
                    if _text(payload.get("body_digest"))
                    else payload.get("request_digest_alg")
                ),
                prefix_digest_alg=pending_prefix_alg,
                key_id=_text(payload.get("key_id")),
                adapter=_text(
                    adapter.get("name")
                    if isinstance(adapter := payload.get("adapter"), dict)
                    else adapter
                ),
            )
            pending_prefix = ""
            pending_prefix_alg = ""
            pending_items = []
            if row.purpose == "compaction":
                # V7-R17: the summary request has its own system text; it is
                # left out of the comparison, so the loop's next request is
                # compared with the loop's last one.
                row.prefix = "summary_request"
            elif row.prefix_digest:
                key = (row.provider, row.model)
                before = last_prefix.get(key)
                if before is None:
                    row.prefix = "first_for_this_model"
                elif before == row.prefix_digest:
                    row.prefix = "system_and_tools_unchanged"
                else:
                    row.prefix = "system_and_tools_changed"
                last_prefix[key] = row.prefix_digest
            view.requests.append(row)
            unanswered.append(row)
        elif kind == "model.response":
            usage = payload.get("usage")
            usage = usage if isinstance(usage, dict) else {}
            # A reply answers the latest request still waiting (one pop, never
            # a scan: a hostile trace of replies costs linear time).
            if unanswered:
                request = unanswered.pop()
                request.answered = True
                request.tokens_in = _count(usage.get("input_tokens"))
                request.tokens_out = _count(usage.get("output_tokens"))
        elif kind in _GATE_KINDS:
            tier = payload.get("tier")
            view.gates.append(
                GateRow(
                    step_index=open_step.index if open_step is not None else None,
                    tool=_first(payload, "tool", "tool_id", "name")
                    or ("approval" if kind == "handshake.resolved" else "tool"),
                    target=_first(
                        payload, "target", "path", "argv", "description", "args_repr"
                    ),
                    tier=f"tier {tier}" if _count(tier) or tier == 0 else "",
                    # A bypassed call had no gate decision, whatever its
                    # payload says.
                    decision=_GATE_KINDS[kind]
                    if kind == "tool.invocation.bypassed"
                    else _first(payload, "decision", "resolution", "status", "reason")
                    or _GATE_KINDS[kind]
                    or kind,
                    kind=kind,
                )
            )
        elif kind in ("context.masked", "context.compacted") or (
            kind == "loop.stopped" and payload.get("reason") == "context_filled"
        ):
            note = _context_note(kind, payload, open_step)
            # One masking pass writes one event per output: a note is said
            # once, with its count, so a long run does not flood the screen.
            # A hostile trace cannot add more than 32 such notes.
            seen = note in context_notes
            context_notes[note] = context_notes.get(note, 0) + 1
            if not (kind == "context.masked" and seen) and context_shown < 32:
                context_shown += 1
                view.notes.append(note)
        elif kind in ("run.completed", "run.aborted"):
            view.ended = True
            view.end_ns = stamp
            view.halt_cause = _first(
                payload, "termination_cause", "cause", "reason"
            ) or ("done" if kind == "run.completed" else "stopped")
            view.halt_detail = _first(payload, "detail", "message")
            exit_value = payload.get("exit")
            view.halt_exit = (
                exit_value
                if isinstance(exit_value, int)
                and not isinstance(exit_value, bool)
                and 0 <= exit_value <= 255
                else None
            )
    for position, note in enumerate(view.notes):
        count = context_notes.get(note, 0)
        if count > 1 and "tool output masked" in note:
            view.notes[position] = note.replace(
                "tool output masked", f"{count} tool outputs masked"
            )
    if not view.steps and view.requests:
        view.steps.append(StepRow(index=1, kind="run", word="recorded"))
        for request in view.requests:
            request.step_index = 1
    view.index_requests()
    for step in view.steps:
        if not step.kind:
            rows = view.step_requests(step.index)
            step.kind = rows[0].purpose if rows else "step"
    if not view.halt_cause:
        view.halt_cause = "not recorded (the run has no end event)"
    return view


def load_run(events_path: Path, label: str = "") -> RunView:
    """Read a trace through the one loader and assemble its view.

    A trace the loader refuses is :class:`InspectRefused`, in words.
    """
    from ract.trace.writer import TraceDocumentRefused, read_trace_document  # noqa: PLC0415

    try:
        doc = read_trace_document(events_path)
    except (TraceDocumentRefused, OSError, MemoryError) as exc:
        raise InspectRefused(f"the trace could not be read: {exc}") from exc
    view = view_from_events(list(doc.events))
    view.events_path = Path(events_path)
    view.label = label or view.run_id[:12] or "unknown"
    if doc.refusal_count:
        view.notes.append(f"{doc.refusal_count} line(s) of the trace were refused")
    if doc.torn_tail:
        view.notes.append("the trace ends in a torn line")
    return view


# ---------------------------------------------------------------------------
# Layout
# ---------------------------------------------------------------------------


def screen_width(columns: int | None = None) -> int:
    """The width to draw at: the terminal's, clamped to 40..80."""
    if columns is None:
        columns = shutil.get_terminal_size((80, 24)).columns
    return max(_MIN_WIDTH, min(_MAX_WIDTH, columns))


def _head(word: str, room: int) -> int:
    """How many characters of *word* fit in *room* terminal columns (at least one)."""
    used = 0
    for i, ch in enumerate(word):
        used += cell_len(ch)
        if used > room:
            return max(1, i)
    return len(word)


def _wrap(text: str, width: int, first: str = "", rest: str | None = None) -> list[str]:
    """Words to lines of at most *width* terminal columns; nothing is cut.

    Widths are measured in columns, as the screen shows them: a wide (East
    Asian) character takes two. The first line starts with *first*, the
    others with *rest* (default the same). A single word longer than the
    room is split, never dropped.
    """
    rest = first if rest is None else rest
    if cell_len(first) + cell_len(text) <= width:
        # It fits: keep the text as given (column padding included).
        return [(first + text).rstrip()]
    lines: list[str] = []
    current = first
    lead = first
    for word in text.split(" "):
        if not word:
            continue
        joined = f"{current} {word}" if current.strip() else f"{lead}{word}"
        if cell_len(joined) <= width:
            current = joined
            continue
        if current.strip():
            lines.append(current)
        lead = rest
        while cell_len(rest) + cell_len(word) > width:
            take = _head(word, max(1, width - cell_len(rest)))
            lines.append(rest + word[:take])
            word = word[take:]
        current = f"{rest}{word}"
    if current.strip() or not lines:
        lines.append(current)
    return [line.rstrip() for line in lines]


def _columns(rows: list[list[str]]) -> list[int]:
    """Each column's padded width in columns: the widest cell (at least 5) plus two."""
    widths: list[int] = []
    for row in rows:
        for i, cell in enumerate(row):
            if i == len(widths):
                widths.append(0)
            widths[i] = max(widths[i], cell_len(cell))
    return [max(w, _MIN_COLUMN) + 2 for w in widths]


def _pad(cell: str, width: int) -> str:
    """*cell* padded with spaces to *width* terminal columns."""
    return cell + " " * max(0, width - cell_len(cell))


def _row(cells: list[str], widths: list[int]) -> str:
    return "".join(_pad(cell, w) for cell, w in zip(cells, widths)).rstrip()


def _noun(count: int, one: str, many: str) -> str:
    return f"{count:,} {one if count == 1 else many}"


def _halt_short(view: RunView) -> str:
    text = f"halt: {_shown(view.halt_cause)}"
    if view.halt_exit is not None:
        text += f" (exit {view.halt_exit})"
    return text


def _left_out(count: int, noun: str, width: int) -> list[str]:
    """The plain note for rows a capped section did not show."""
    if count <= 0:
        return []
    return _wrap(
        f"... and {count:,} more {noun}, not shown (--json lists up to "
        f"{MAX_JSON_ROWS:,})",
        width,
        "  ",
        "    ",
    )


def _halt_long(view: RunView) -> str:
    text = _shown(view.halt_cause)
    if view.halt_detail:
        text += f": {_shown(view.halt_detail)}"
    if view.halt_exit is not None:
        text += f" (exit {view.halt_exit})"
    return text


def _prefix_lines(view: RunView, width: int) -> list[str]:
    """V7-R18: each request's prefix digest (first 12) and its prefix state."""
    if not view.requests:
        return ["  (no requests recorded)"]
    rows = []
    for request in view.requests[:MAX_SCREEN_ROWS]:
        where = (
            f"step {request.step_index}" if request.step_index is not None else "run"
        )
        digest = (
            f"digest {_shown(request.prefix_digest[:12])}"
            if request.prefix_digest
            else "no digest"
        )
        rows.append(
            [
                str(request.position),
                where,
                _shown(request.purpose),
                digest,
                _PREFIX_WORDS[request.prefix],
            ]
        )
    widths = _columns([cells[1:4] for cells in rows])
    out: list[str] = []
    for position, where, purpose, digest, state in rows:
        lead = f"  {position}  "
        under = " " * len(lead)
        if width >= 80:
            cells = [where, purpose, digest]
            line = "".join(_pad(c, w) for c, w in zip(cells, widths)) + state
            out += _wrap(line, width, lead, under)
        elif width >= 60:
            cells = [where, purpose]
            line = "".join(_pad(c, w) for c, w in zip(cells, widths)) + digest
            out += _wrap(line, width, lead, under)
            out += _wrap(state, width, under)
        else:
            out += _wrap(f"{where}, {purpose}", width, f"  {position} ", "    ")
            out += _wrap(digest, width, "    ", "      ")
            out += _wrap(state, width, "    ", "      ")
    out += _left_out(len(view.requests) - MAX_SCREEN_ROWS, "requests", width)
    out += _wrap(_PREFIX_NOTE, width, "  ", "  ")
    return out


def render_timeline(view: RunView, width: int) -> list[str]:
    """The timeline at *width* (80, 60 or 40 layout), as plain lines."""
    wide, mid = width >= 80, 60 <= width < 80
    label = _shown(view.label)
    counts = (
        f"{_noun(len(view.steps), 'step', 'steps')}, "
        f"{_noun(len(view.requests), 'request', 'requests')}"
    )
    out: list[str] = []
    if wide:
        out += _wrap(f"run {label}: {counts}, {_halt_short(view)}", width, "", "  ")
    elif mid:
        out += _wrap(f"run {label}: {counts}", width, "", "  ")
        out += _wrap(_halt_short(view), width, "", "  ")
    else:
        out += _wrap(f"run {label}", width, "", "  ")
        out.append(counts)
        out += _wrap(_halt_short(view), width, "", "  ")
    for note in view.notes:
        out += _wrap(f"note: {_shown(note)}", width, "", "  ")

    out += ["", "steps"]
    step_rows = []
    for step in view.steps[:MAX_SCREEN_ROWS]:
        rows = view.step_requests(step.index)
        tin = sum(r.tokens_in for r in rows)
        tout = sum(r.tokens_out for r in rows)
        step_rows.append(
            (
                step,
                len(rows),
                [
                    _shown(step.kind),
                    _shown(step.word),
                    _noun(len(rows), "request", "requests"),
                ],
                f"{tin:,} in / {tout:,} out tokens",
                f"{tin:,} in, {tout:,} out",
            )
        )
    if not step_rows:
        out.append("  (no steps recorded)")
    widths = _columns([cells for _, _, cells, _, _ in step_rows])
    for step, n_requests, cells, tokens, tokens_short in step_rows:
        lead = f"  {step.index}  "
        under = " " * len(lead)
        if wide:
            if n_requests:
                line = "".join(_pad(c, w) for c, w in zip(cells, widths)) + tokens
            else:
                line = _row(cells[:2], widths[:2])
            out += _wrap(line, width, lead, under)
        elif mid:
            out += _wrap(_row(cells[:2], widths[:2]), width, lead, under)
            if n_requests:
                out += _wrap(f"{cells[2]}, {tokens}", width, under)
        else:
            out += _wrap(f"{cells[0]}: {cells[1]}", width, f"  {step.index} ", "    ")
            out.append(f"    requests: {n_requests:,}")
            out += _wrap(f"tokens: {tokens_short}", width, "    ", "      ")
        if step.verdict:
            indent = under if width >= 60 else "    "
            out += _wrap(
                f"verdict: {_shown(step.verdict)}", width, indent, indent + "  "
            )
    out += _left_out(len(view.steps) - MAX_SCREEN_ROWS, "steps", width)

    out += ["", "requests by purpose"]
    groups: dict[str, list[RequestRow]] = {}
    for request in view.requests:
        groups.setdefault(_shown(request.purpose), []).append(request)
    if not groups:
        out.append("  (no requests recorded)")
    purpose_rows = []
    for purpose, rows in list(groups.items())[:MAX_SCREEN_ROWS]:
        tin = sum(r.tokens_in for r in rows)
        tout = sum(r.tokens_out for r in rows)
        purpose_rows.append(
            (
                [purpose, _noun(len(rows), "request", "requests")],
                f"{tin:,} in / {tout:,} out tokens",
                f"{tin:,} in, {tout:,} out",
            )
        )
    widths = _columns([cells for cells, _, _ in purpose_rows])
    for cells, tokens, tokens_short in purpose_rows:
        if width >= 60:
            out += _wrap(
                "".join(_pad(c, w) for c, w in zip(cells, widths)) + tokens,
                width,
                "  ",
                "    ",
            )
        else:
            out += _wrap(f"{cells[0]}: {cells[1]}, {tokens_short}", width, "  ", "    ")
    out += _left_out(len(groups) - MAX_SCREEN_ROWS, "purposes", width)

    out += ["", "prompt prefix"]
    out += _prefix_lines(view, width)

    out += ["", "gate decisions"]
    if not view.gates:
        out.append("  (none recorded)")
    gate_rows = []
    for gate in view.gates[:MAX_SCREEN_ROWS]:
        where = f"step {gate.step_index}" if gate.step_index is not None else "run"
        gate_rows.append(
            [
                where,
                _shown(gate.tool),
                _shown(gate.target),
                gate.tier,
                _shown(gate.decision),
            ]
        )
    widths = _columns(gate_rows)
    for where, tool, target, tier, decision in gate_rows:
        verdict = ", ".join(part for part in (tier, decision) if part)
        if wide:
            cells = [where, tool, target, tier] if tier else [where, tool, target]
            line = "".join(_pad(c, w) for c, w in zip(cells, widths)) + decision
            out += _wrap(line, width, "  ", "    ")
        elif mid:
            head = "".join(_pad(c, w) for c, w in zip([where, tool], widths)) + target
            out += _wrap(head, width, "  ", "    ")
            under = " " * (2 + widths[0])
            out += _wrap(verdict, width, under)
        else:
            out += _wrap(f"{where}, {tool} {target}".rstrip(), width, "  ", "    ")
            out += _wrap(verdict, width, "    ")

    out += _left_out(len(view.gates) - MAX_SCREEN_ROWS, "gate decisions", width)
    out += ["", "halt cause"]
    out += _wrap(_halt_long(view), width, "  ")
    return out


# ---------------------------------------------------------------------------
# The model view
# ---------------------------------------------------------------------------


@dataclass
class BodyCheck:
    """What the body check found: the result word, the body size, a reason."""

    result: str
    size: int | None = None
    reason: str = ""
    # Set when the trace's own hash chain does not verify: then no body,
    # however well it matches, is vouched for by the record.
    chain: str = ""


def check_body(view: RunView, request: RequestRow) -> BodyCheck:
    """Compare a kept body with the digest the trace recorded for it.

    The body file is read as untrusted data by the body store's own reader
    (checked name, no link, size cap, closed schema). Nothing in the file
    decides whether it is checked: only the trace's ``body_kept`` does.
    """
    if not request.body_kept:
        return BodyCheck(RESULT_UNAVAILABLE)
    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.model_record import load_body  # noqa: PLC0415

    key: bytes | None = None
    form = request.body_digest_alg
    if form and form != item_key.ALG:
        return BodyCheck(
            RESULT_UNAVAILABLE,
            None,
            f"the body digest names a form this version does not know: {_shown(form)}",
        )
    if form:
        try:
            key = _trace_key(view)
        except item_key.ItemKeyUnavailable as exc:
            return BodyCheck(RESULT_UNAVAILABLE, None, _shown(str(exc)))
        if request.key_id and request.key_id != item_key.key_id(key):
            return BodyCheck(
                RESULT_UNAVAILABLE,
                None,
                "the item key of this project is not the one the run used",
            )
    try:
        record = load_body(view.run_id, request.body_ref)
        body = str(record["body"]).encode("utf-8", "surrogatepass")
    except Exception as exc:  # noqa: BLE001 -- an unread body is a mismatch in words
        return BodyCheck(RESULT_MISMATCH, None, _shown(f"{type(exc).__name__}: {exc}"))
    if key is not None:
        same = item_key.matches(key, body, request.body_digest)
    else:
        same = hashlib.sha256(body).hexdigest() == request.body_digest
    return BodyCheck(RESULT_OK if same else RESULT_MISMATCH, len(body))


def _trace_key(view: RunView) -> bytes:
    """The item key of the project the view's trace is filed under; never made."""
    from ract.trace import item_key  # noqa: PLC0415

    if view.events_path is None:
        raise item_key.ItemKeyUnavailable(
            "the trace's file is not known, so the key of its project cannot be found"
        )
    return item_key.load_for_trace(view.events_path)


MANIFEST_PASS = "pass"
MANIFEST_FAIL = "fail"
MANIFEST_UNAVAILABLE = "unavailable"


@dataclass
class ManifestCheck:
    """The check of a request's message items against its kept body.

    ``result`` is ``pass``, ``fail`` or ``unavailable``; ``unavailable``
    always has a reason and is never counted as a pass. ``keyed`` counts
    the items digested under the project's item key; ``compared`` the
    items that were compared.
    """

    result: str
    reason: str = ""
    items: int = 0
    keyed: int = 0
    compared: int = 0


def _message_index(pointer: str) -> int | None:
    tail = pointer[len("messages/") :]
    if not tail.isdigit() or not tail.isascii() or len(tail) > 9:
        return None
    return int(tail)


def check_manifest(view: RunView, request: RequestRow) -> ManifestCheck | None:
    """Compare a request's message items with its kept body; None when it has none.

    An item with no ``alg`` is a plain SHA-256 of the message (a log
    written before keyed items); an item with ``alg`` ``hmac-sha256/v1``
    is an HMAC-SHA256 under the item key of the project the trace is filed
    under, read from the user state folder and never made here. The items
    must name each message of the body exactly once (``messages/0`` to the
    last); a missing, extra or repeated one is a ``fail``. When the body
    was not kept, was redacted, cannot be read, holds no message list or is
    the internal provider's raw text, or when a keyed item's key is
    missing, unreadable or not the one the run used, the result is
    ``unavailable`` with the reason.
    """
    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.model_record import (  # noqa: PLC0415
        RequestRefused,
        load_body,
        message_bytes,
    )

    items = [
        item
        for item in request.items
        if isinstance(item, dict) and _text(item.get("pointer")).startswith("messages/")
    ]
    if not items:
        return None
    keyed = sum(1 for item in items if "alg" in item)

    def unavailable(reason: str) -> ManifestCheck:
        return ManifestCheck(MANIFEST_UNAVAILABLE, reason, len(items), keyed)

    forms = sorted({_text(item.get("alg")) for item in items if "alg" in item})
    unknown = [form for form in forms if form != item_key.ALG]
    if unknown:
        return unavailable(
            "an item names a digest form this version does not know: "
            f"{_shown(unknown[0])}"
        )
    if request.adapter == "InternalProvider":
        return unavailable(
            "the internal provider's body is the raw text of the last user "
            "message, not a message list, so the messages cannot be compared"
        )
    if not request.body_kept:
        return unavailable("no body was kept, so the messages cannot be compared")
    try:
        record = load_body(view.run_id, request.body_ref)
    except Exception as exc:  # noqa: BLE001 -- an unread body is unavailable in words
        return unavailable(f"the kept body could not be read ({type(exc).__name__})")
    if record.get("redacted"):
        return unavailable(
            "the kept body was redacted when it was kept, so it is not the "
            "text that was digested"
        )
    import json  # noqa: PLC0415

    try:
        body = json.loads(str(record["body"]))
    except (ValueError, RecursionError):
        return unavailable("the kept body is not a JSON request")
    messages = body.get("messages") if isinstance(body, dict) else None
    if not isinstance(messages, list):
        return unavailable("the kept body holds no message list")
    key = b""
    if keyed:
        try:
            key = _trace_key(view)
        except item_key.ItemKeyUnavailable as exc:
            return unavailable(_shown(str(exc)))
        ident = item_key.key_id(key)
        if any(_text(item.get("key_id")) != ident for item in items if "alg" in item):
            return unavailable(
                "the item key in the user state folder for this project is "
                "not the one the run used"
            )
    # Each message exactly once: a trimmed or repeated list must not pass.
    indexes = [_message_index(_text(item.get("pointer"))) for item in items]
    if sorted(i for i in indexes if i is not None) != list(range(len(messages))) or (
        None in indexes
    ):
        return ManifestCheck(
            MANIFEST_FAIL,
            f"the {_noun(len(items), 'message item does', 'message items do')} "
            f"not name each of the body's {len(messages):,} messages exactly once",
            len(items),
            keyed,
            0,
        )
    mismatched = 0
    for item in items:
        index = _message_index(_text(item.get("pointer")))
        message = (
            messages[index] if index is not None and index < len(messages) else None
        )
        if not isinstance(message, dict):
            mismatched += 1
            continue
        try:
            data = message_bytes(message.get("content", ""), "a kept message")
        except RequestRefused:
            mismatched += 1
            continue
        recorded = _text(item.get("sha256"))
        if "alg" in item:
            same = item_key.matches(key, data, recorded)
        else:
            same = hashlib.sha256(data).hexdigest() == recorded
        mismatched += not same
    if mismatched:
        return ManifestCheck(
            MANIFEST_FAIL,
            f"{mismatched:,} of {len(items):,} message items do not match the "
            "kept body",
            len(items),
            keyed,
            len(items),
        )
    return ManifestCheck(MANIFEST_PASS, "", len(items), keyed, len(items))


def _manifest_lines(manifest: ManifestCheck, width: int) -> list[str]:
    noun = _noun(manifest.items, "message item", "message items")
    out = _wrap(
        f"manifest: {noun}; check against the kept body: {manifest.result}",
        width,
        "",
        "  ",
    )
    if manifest.reason:
        out += _wrap(manifest.reason, width, "  ", "  ")
    if manifest.result == MANIFEST_UNAVAILABLE:
        out += _wrap("this is not a pass: nothing was compared.", width, "  ", "  ")
    elif manifest.result == MANIFEST_FAIL:
        out += _wrap(
            "the recorded manifest does not match the kept body; exit 1.",
            width,
            "  ",
            "  ",
        )
    return out


def render_model_view(
    view: RunView,
    step: int,
    position: int,
    check: BodyCheck,
    width: int,
    *,
    changed: list[str] | None = None,
    not_compared: int = 0,
    manifest: ManifestCheck | None = None,
    workspace_recorded: int | None = None,
    workspace_compared: int | None = None,
) -> list[str]:
    """The model view of request *position* of *step*, as lines."""
    rows = view.step_requests(step)
    narrow = width < 60
    label = _shown(view.label)
    out: list[str] = []
    if not rows:
        out += _wrap(f"model view: run {label}, step {step}", width, "", "  ")
        out += _wrap("no request was recorded for this step", width)
        out.append(f"result: {RESULT_UNAVAILABLE}")
        out += _wrap("this is not a failure: there is nothing to show.", width)
        return out
    request = rows[position - 1]
    where = (
        f"step {step}, request {position} of {len(rows)} ({_shown(request.purpose)})"
    )
    digest = _shown(request.request_digest[:12]) or "none recorded"
    if narrow:
        out += _wrap(f"model view: run {label}", width, "", "  ")
        out += _wrap(where, width, "", "  ")
        out += _wrap(f"digest: {digest} (first 12)", width, "", "  ")
    else:
        out += _wrap(f"model view: run {label}, {where}", width, "", "  ")
        out += _wrap(f"request digest: {digest} (first 12 characters)", width, "", "  ")
    if check.result == RESULT_UNAVAILABLE and request.body_kept:
        # Kept, but the digest cannot be checked here (its key is missing,
        # unreadable or not found): never a pass.
        out += _wrap(
            f"body: kept, not checked ({_shown(check.reason)})", width, "", "  "
        )
        out.append(f"result: {RESULT_UNAVAILABLE}")
        out += _wrap("this is not a pass: nothing was compared.", width)
    elif check.result == RESULT_UNAVAILABLE:
        why = _NOT_KEPT.get(request.body_reason)
        if why is None and request.body_reason:
            why = f"not kept: {_shown(request.body_reason)}"
        if why is None:
            why = "no prompts kept" if narrow else "the run did not keep prompts"
        out += _wrap(f"body: not kept ({why})", width, "", "  ")
        out.append(f"result: {RESULT_UNAVAILABLE}")
        out += _wrap(
            "not a failure: only the manifest is shown."
            if narrow
            else "this is not a failure: only the manifest is shown.",
            width,
        )
    else:
        if check.size is None:
            out += _wrap(f"body: kept, unreadable ({check.reason})", width, "", "  ")
        else:
            out.append(f"body: kept, {_noun(check.size, 'byte', 'bytes')}")
        if check.chain:
            out += _wrap(
                f"chain: not verified ({_shown(check.chain)}); the trace cannot "
                "vouch for the body",
                width,
                "",
                "  ",
            )
        out.append(f"result: {check.result}")
        if check.result == RESULT_OK:
            out += _wrap(
                "the body's digest matches the record."
                if narrow
                else "the body's digest matches the recorded digest.",
                width,
            )
        elif check.chain:
            out += _wrap(
                "the record itself is not verified, so it cannot vouch for the "
                "body. trace verify exits 2."
                if narrow
                else "the trace's hash chain does not verify, so the record cannot "
                "vouch for the body. ract trace verify reports the run as tampered "
                "and exits 2.",
                width,
            )
        else:
            out += _wrap(
                "the stored body does not match the record. It was changed or "
                "damaged. trace verify exits 1."
                if narrow
                else "the stored body does not match the recorded digest. The body "
                "was changed or damaged. ract trace verify reports the run as not "
                "verified and exits 1.",
                width,
            )
    if manifest is not None:
        out += _manifest_lines(manifest, width)
    if changed is not None:
        out.append("")
        if workspace_recorded == 0 and not changed:
            out += _wrap(
                "against the workspace: no workspace items were recorded in "
                "this run; nothing was compared.",
                width,
            )
        elif workspace_recorded and workspace_compared == 0 and not changed:
            many = _noun(
                workspace_recorded, "workspace item was", "workspace items were"
            )
            out += _wrap(
                f"against the workspace: {many} recorded, but none names a file "
                "inside the workspace with a digest; nothing was compared.",
                width,
            )
        elif not changed:
            out += _wrap(
                "against the workspace: the manifest names no workspace file "
                "that changed since the run.",
                width,
            )
        else:
            out += _wrap("changed in the workspace since the run (information):", width)
            for name in changed[:MAX_SCREEN_ROWS]:
                out += _wrap(_shown(name), width, "  ", "    ")
            out += _left_out(len(changed) - MAX_SCREEN_ROWS, "changed items", width)
        if not_compared:
            out += _wrap(
                f"{not_compared:,} more workspace items were not compared (at most "
                f"{MAX_WORKSPACE_ITEMS} files are read).",
                width,
            )
    return out


_NOT_KEPT = {
    "over_cap": "it was over the size cap",
    "link": "the body store is reached through a link",
}


def _chain_problem(events_path: Path) -> str:
    """Empty when the trace's hash chain verifies (a torn tail allowed); else why not."""
    from ract.trace.verify import verify_trace  # noqa: PLC0415

    try:
        result = verify_trace(events_path, force_cold=True, persist=False)
    except Exception as exc:  # noqa: BLE001 -- a chain that cannot be checked is not verified
        return f"the chain could not be checked: {type(exc).__name__}"
    if result.status in {"VALID", "TORN_TAIL"} and result.events_verified:
        return ""
    return str(result.status)


def changed_sources(events_path: Path, workspace: Path) -> list[str]:
    """The changed manifest items (see :func:`workspace_changes`), names only."""
    return workspace_changes(events_path, workspace)[0]


def workspace_changes(events_path: Path, workspace: Path) -> tuple[list[str], int]:
    """The changed manifest items and the count left out (see :func:`compare_workspace`)."""
    compared = compare_workspace(events_path, workspace)
    return compared.changed, compared.not_compared


@dataclass
class WorkspaceComparison:
    """What ``--against-workspace`` found.

    ``recorded`` counts the distinct workspace items (items that are not
    messages) the run's manifests name; when it is 0 nothing was compared,
    and the screen and ``--json`` say so.
    """

    changed: list[str] = field(default_factory=list)
    not_compared: int = 0
    recorded: int = 0
    # The files actually read and compared (a missing file counts).
    compared: int = 0


def compare_workspace(events_path: Path, workspace: Path) -> WorkspaceComparison:
    """Manifest items that name a workspace file which changed since the run.

    Only items whose pointer is a relative path inside *workspace* are
    compared (message items are not files). Each file is read as untrusted
    input: no link, nothing outside the workspace, under the size cap. An
    item with no ``alg`` is compared as a plain SHA-256 of the file; an
    item with ``alg`` ``hmac-sha256/v1`` under the item key of the project
    the trace is filed under (never the current folder's), and when that
    key is missing or not the run's, the item is listed as not
    compared, with the reason. No producer records a workspace item yet:
    every item RACT writes is a message.
    """
    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.writer import read_trace_document  # noqa: PLC0415
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    doc = read_trace_document(events_path)
    changed: list[str] = []
    seen: set[str] = set()
    resolved: set[str] = set()
    examined = 0
    skipped = 0
    recorded: set[str] = set()
    checked = 0
    key: bytes | None = None
    key_problem = ""
    for event in doc.events:
        if event.kind != "context.assembled" or not isinstance(event.payload, dict):
            continue
        items = event.payload.get("items")
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            pointer, digest = _text(item.get("pointer")), _text(item.get("sha256"))
            if pointer and not pointer.startswith("messages/"):
                recorded.add(pointer)
            if (
                not pointer
                or not digest
                or pointer in seen
                or pointer.startswith("messages/")
                or os.path.isabs(pointer)
                or ".." in Path(pointer).parts
            ):
                continue
            seen.add(pointer)
            # One file is read once however it is spelled, and at most
            # MAX_WORKSPACE_ITEMS files are read; the rest are counted.
            if examined >= MAX_WORKSPACE_ITEMS:
                # Past the cap nothing touches the disk; the rest are counted.
                skipped += 1
                continue
            real = os.path.normcase(os.path.realpath(workspace / pointer))
            if real in resolved:
                continue
            resolved.add(real)
            examined += 1
            form = _text(item.get("alg")) if "alg" in item else ""
            if form and form != item_key.ALG:
                changed.append(
                    f"{pointer}: not compared (its digest form {_shown(form)} "
                    "is not known)"
                )
                continue
            if form and key is None and not key_problem:
                try:
                    key = item_key.load_for_trace(events_path)
                except item_key.ItemKeyUnavailable as exc:
                    key_problem = str(exc)
            if (
                form
                and key is not None
                and _text(item.get("key_id")) != (item_key.key_id(key))
            ):
                changed.append(
                    f"{pointer}: not compared (the item key here is not the "
                    "one the run used)"
                )
                continue
            if form and key is None:
                changed.append(f"{pointer}: not compared ({key_problem})")
                continue
            try:
                raw = read_untrusted(workspace / pointer, root=workspace)
            except UntrustedFileRefused as exc:
                changed.append(f"{pointer}: not read ({exc})")
                continue
            checked += 1
            if raw is None:
                changed.append(f"{pointer}: missing")
            elif key is not None and form:
                if not item_key.matches(key, raw, digest):
                    changed.append(pointer)
            elif hashlib.sha256(raw).hexdigest() != digest:
                changed.append(pointer)
    return WorkspaceComparison(changed, skipped, len(recorded), checked)


def _parse_view(spec: str) -> tuple[int, int]:
    """``STEP`` or ``STEP.N`` as (step, request position); refused in words."""
    head, _, tail = spec.partition(".")
    try:
        step = int(head)
        position = int(tail) if tail else 1
    except ValueError:
        raise InspectRefused(
            f"--model-view takes a step number, or STEP.N for request N of the "
            f"step; {_shown(spec)!s} is neither"
        ) from None
    if step < 1 or position < 1 or step > 10**6 or position > 10**6:
        raise InspectRefused("--model-view numbers start at 1")
    return step, position


def _request_document(row: RequestRow) -> dict[str, Any]:
    return {
        "position": row.position,
        "step": row.step_index,
        "purpose": row.purpose,
        "request_digest": row.request_digest,
        "attempt": row.attempt,
        "body_kept": row.body_kept,
        "body_digest": row.body_digest,
        "tokens_in": row.tokens_in,
        "tokens_out": row.tokens_out,
        "prefix_digest": row.prefix_digest or None,
        "prefix": row.prefix,
        # The digests' forms: null for a plain SHA-256 (an older log).
        "request_digest_alg": row.request_digest_alg or None,
        "body_digest_alg": row.body_digest_alg or None,
        "prefix_digest_alg": row.prefix_digest_alg or None,
    }


def run_inspect(
    events_path: Path,
    *,
    label: str = "",
    model_view: str | None = None,
    against_workspace: bool = False,
    workspace: Path | None = None,
    json_output: bool = False,
    columns: int | None = None,
    out: Any = None,
    err: Any = None,
) -> int:
    """``ract trace inspect``: exit 0, 1 for a body mismatch, 2 for a refusal."""
    from ract.trace.shown import MachineJSONRefused, machine_json  # noqa: PLC0415

    stream = out if out is not None else sys.stdout
    errors = err if err is not None else sys.stderr
    try:
        view = load_run(events_path, label)
        selected = _parse_view(model_view) if model_view is not None else None
        if against_workspace and selected is None:
            raise InspectRefused(
                "--against-workspace compares one request's manifest; "
                "give it with --model-view STEP"
            )
        if selected is not None:
            step, position = selected
            if step > len(view.steps):
                raise InspectRefused(
                    f"run {_shown(view.label)} has no step {step} "
                    f"({_noun(len(view.steps), 'step', 'steps')})"
                )
            rows = view.step_requests(step)
            if rows and position > len(rows):
                raise InspectRefused(
                    f"step {step} has {_noun(len(rows), 'request', 'requests')}; "
                    f"there is no request {position}"
                )
    except InspectRefused as exc:
        print(f"[ract] {exc}", file=errors)
        return 2
    check: BodyCheck | None = None
    manifest: ManifestCheck | None = None
    changed: list[str] | None = None
    not_compared = 0
    recorded: int | None = None
    files_compared = 0
    root = workspace or Path.cwd()
    if selected is not None:
        step, position = selected
        rows = view.step_requests(step)
        check = (
            check_body(view, rows[position - 1])
            if rows
            else BodyCheck(RESULT_UNAVAILABLE)
        )
        chain = ""
        if check.result == RESULT_OK:
            chain = _chain_problem(events_path)
            if chain:
                check = BodyCheck(RESULT_MISMATCH, check.size, "", chain)
        if rows:
            manifest = check_manifest(view, rows[position - 1])
        if manifest is not None and manifest.result != MANIFEST_UNAVAILABLE:
            # The manifest is read from the trace: a chain that does not
            # verify cannot vouch for it, so it is never a pass or a fail.
            chain = chain or _chain_problem(events_path)
            if chain:
                manifest = ManifestCheck(
                    MANIFEST_UNAVAILABLE,
                    f"the trace's hash chain does not verify ({_shown(chain)}), "
                    "so its manifest cannot be trusted",
                    manifest.items,
                    manifest.keyed,
                    0,
                )
        if against_workspace:
            try:
                comparison = compare_workspace(events_path, root)
                changed, not_compared = comparison.changed, comparison.not_compared
                recorded, files_compared = comparison.recorded, comparison.compared
            except Exception as exc:  # noqa: BLE001 -- information only; say why
                changed = [
                    f"the workspace could not be compared ({type(exc).__name__})"
                ]
    exit_code = (
        1
        if (check is not None and check.result == RESULT_MISMATCH)
        or (manifest is not None and manifest.result == MANIFEST_FAIL)
        else 0
    )
    if json_output:
        document: dict[str, Any] = {
            "schema": INSPECT_SCHEMA,
            "run_id": view.run_id,
            "label": view.label,
            "steps": [
                {
                    "index": s.index,
                    "kind": s.kind,
                    "result": s.word,
                    "verdict": s.verdict,
                    "requests": len(view.step_requests(s.index)),
                    "tokens_in": sum(r.tokens_in for r in view.step_requests(s.index)),
                    "tokens_out": sum(
                        r.tokens_out for r in view.step_requests(s.index)
                    ),
                }
                for s in view.steps[:MAX_JSON_ROWS]
            ],
            "requests": [_request_document(r) for r in view.requests[:MAX_JSON_ROWS]],
            "gate_decisions": [
                {
                    "step": g.step_index,
                    "tool": g.tool,
                    "target": g.target,
                    "tier": g.tier,
                    "decision": g.decision,
                }
                for g in view.gates[:MAX_JSON_ROWS]
            ],
            "halt": {
                "cause": view.halt_cause,
                "detail": view.halt_detail,
                "exit": view.halt_exit,
            },
            "notes": view.notes,
            "omitted": {
                "steps": max(0, len(view.steps) - MAX_JSON_ROWS),
                "requests": max(0, len(view.requests) - MAX_JSON_ROWS),
                "gate_decisions": max(0, len(view.gates) - MAX_JSON_ROWS),
            },
        }
        if selected is not None and check is not None:
            document["model_view"] = {
                "step": selected[0],
                "request": selected[1],
                "result": check.result,
                "body_bytes": check.size,
                "reason": check.reason,
                # The chain is checked only before a body is called OK; say so
                # plainly instead of claiming it verified.
                "chain": check.chain
                or ("verified" if check.result == RESULT_OK else "not_checked"),
                "changed_in_workspace": changed,
                "not_compared_in_workspace": not_compared,
                # How many workspace items the run recorded (null when
                # --against-workspace was not given or could not run), and
                # whether any file was compared: 0 recorded is never a check.
                "workspace_items_recorded": recorded,
                "workspace_compared": files_compared > 0,
                "manifest": (
                    {
                        "result": manifest.result,
                        "reason": manifest.reason,
                        "items": manifest.items,
                        "keyed": manifest.keyed,
                        "compared": manifest.compared,
                    }
                    if manifest is not None
                    else None
                ),
            }
        try:
            print(machine_json(document), file=stream)
        except MachineJSONRefused as exc:
            print(f"[ract] {exc}", file=errors)
            return 2
        return exit_code
    width = screen_width(columns)
    lines = render_timeline(view, width)
    if selected is not None and check is not None:
        lines.append("")
        lines += render_model_view(
            view,
            selected[0],
            selected[1],
            check,
            width,
            changed=changed,
            not_compared=not_compared,
            manifest=manifest,
            workspace_recorded=recorded,
            workspace_compared=files_compared,
        )
    for line in lines:
        print(line, file=stream)
    return exit_code


__all__ = [
    "INSPECT_SCHEMA",
    "RESULT_MISMATCH",
    "RESULT_OK",
    "RESULT_UNAVAILABLE",
    "BodyCheck",
    "InspectRefused",
    "ManifestCheck",
    "RunView",
    "WorkspaceComparison",
    "check_body",
    "check_manifest",
    "compare_workspace",
    "load_run",
    "render_model_view",
    "render_timeline",
    "run_inspect",
    "screen_width",
    "view_from_events",
]
