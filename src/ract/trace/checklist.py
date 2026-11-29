"""The replay checklist (V7-14): six checks on one run's trace.

``ract trace verify`` and ``ract trace replay`` print one line per check, in the
order below. Each check is ``pass``, ``fail`` or ``unavailable``:

- ``pass``: the thing was checked and held.
- ``fail``: the thing was checked and did not hold; the detail says what, in one
  sentence. Any ``fail`` makes the command exit 1.
- ``unavailable``: there was nothing to check, or the trace could not be read;
  the detail says why. It is never printed as ``pass`` and never exits 1.

The module reads the trace only through the verifier and the existing readers.
It changes nothing on disk.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ract.trace.events import Event
from ract.trace.writer import EventReader

CHECK_NAMES: tuple[str, ...] = (
    "hash chain",
    "Rootknot receipts",
    "request digests",
    "retrieval attestations",
    "gate decision before every tool execution",
    "termination cause",
)


@dataclass(frozen=True)
class CheckLine:
    """One line of the checklist: the check, its result word and its detail."""

    check: str
    result: str
    detail: str = ""

    def as_row(self) -> dict[str, str]:
        return {"check": self.check, "result": self.result, "detail": self.detail}


def _chain_line(status: str, reason: str, tamper: dict | None) -> CheckLine:
    name = CHECK_NAMES[0]
    if status == "VALID":
        return CheckLine(name, "pass")
    if status == "TORN_TAIL":
        # The chain of every complete event holds; the cut-off last write is not
        # counted. ``ract trace repair --apply`` trims it.
        return CheckLine(
            name, "pass", "the last write was cut short and is not counted"
        )
    if status == "TAMPERED":
        where = tamper.get("event_index") if tamper else None
        at = f" at event {where}" if where is not None else ""
        return CheckLine(name, "fail", f"an event does not match its hash{at}")
    return CheckLine(name, "fail", reason or "the chain does not verify")


def _read(path: Path) -> list[Event] | str:
    """The events of the run, or the reason they could not be read."""
    try:
        return EventReader.read_all_events(path)
    except Exception as exc:  # noqa: BLE001 -- an unreadable trace is a reason, not a crash
        return f"the trace could not be read ({type(exc).__name__})"


def _unavailable_all(reason: str) -> list[CheckLine]:
    return [CheckLine(name, "unavailable", reason) for name in CHECK_NAMES[1:]]


def run_checklist(
    path: Path,
    status: str,
    reason: str = "",
    tamper: dict | None = None,
) -> list[CheckLine]:
    """The six checklist lines for the trace at *path*, given its verify status."""
    chain = _chain_line(status, reason, tamper)
    if status in ("TAMPERED", "INVALID"):
        return [
            chain,
            *_unavailable_all("the trace does not verify, so its events are not read"),
        ]
    events = _read(path)
    if isinstance(events, str):
        return [chain, *_unavailable_all(events)]
    return [
        chain,
        _rootknot_line(events),
        _digest_line(path, events),
        _retrieval_line(events),
        _gate_line(events),
        _termination_line(events),
    ]


def cold_checklist(path: Path) -> list[CheckLine]:
    """The checklist after a cold verify of the trace at *path*.

    A verify that raises is an ``INVALID`` verdict in words, never a crash.
    ``ract trace replay`` and ``ract eval compare`` both read a run this way.
    """
    from ract.trace.verify import cold_verify  # noqa: PLC0415

    try:
        verdict = cold_verify(path)
    except Exception as exc:  # noqa: BLE001 -- a verify that raises is a verdict in words
        return run_checklist(
            path,
            "INVALID",
            f"the trace could not be verified ({type(exc).__name__})",
        )
    return run_checklist(path, verdict.status, verdict.reason, verdict.tamper_details)


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


def _rootknot_line(events: list[Event]) -> CheckLine:
    """Counts what the trace records; the receipts are not verified again here."""
    name = CHECK_NAMES[1]
    verified = sum(1 for ev in events if ev.kind == "rootknot.verified")
    created = sum(1 for ev in events if ev.kind == "rootknot.created")
    if verified == 0 and created == 0:
        return CheckLine(
            name, "unavailable", "no rootknot receipt is recorded in this run"
        )
    if verified == 0:
        return CheckLine(
            name,
            "unavailable",
            f"{_plural(created, 'receipt is', 'receipts are')} recorded as "
            "created and none as verified",
        )
    receipt = "the receipt is" if verified == 1 else "the receipts are"
    return CheckLine(
        name,
        "pass",
        f"{verified} recorded as verified ({receipt} not re-checked here)",
    )


def _digest_line(path: Path, events: list[Event]) -> CheckLine:
    from ract.trace.model_record import check_kept_bodies  # noqa: PLC0415

    name = CHECK_NAMES[2]
    requests = [ev for ev in events if ev.kind == "model.request"]
    if not requests:
        return CheckLine(
            name, "unavailable", "no model request is recorded in this run"
        )
    kept = [ev for ev in requests if ev.payload.get("body_kept")]
    if not kept:
        return CheckLine(
            name, "unavailable", "no request body was kept, so no digest can be checked"
        )
    report = check_kept_bodies(path)
    positions = request_positions(events)
    if report.mismatched:
        first = report.mismatched[0]
        ref, sep, _ = first.partition(": ")
        if sep and ref.endswith(".json"):
            return CheckLine(name, "fail", body_problem_words(first, positions))
        return CheckLine(name, "fail", f"the request digests do not hold: {first}")
    if report.not_checked:
        # A body that could not be checked (its key is missing or not the
        # run's, or no body file is here) is neither a pass nor a failure.
        reason = body_problem_words(report.not_checked[0], positions)
        return CheckLine(
            name,
            "unavailable",
            f"{report.matched} of {len(kept)} kept checked; {reason}",
        )
    return CheckLine(name, "pass", f"{len(kept)} kept")


def request_positions(events: list[Event]) -> dict[str, int]:
    """Each kept body's file name and the place of its first request (1 is first).

    The places are the numbering ``ract trace inspect`` shows.
    """
    positions: dict[str, int] = {}
    index = 0
    for ev in events:
        if ev.kind != "model.request":
            continue
        index += 1
        positions.setdefault(str(ev.payload.get("body_ref")), index)
    return positions


def body_problem_words(entry: str, positions: dict[str, int]) -> str:
    """One kept-body finding with the request named by its number.

    A kept body's file is named by the digest of what was sent, so its name is
    never shown: the request's number takes its place, or, when no request
    keeps it, a plain sentence with no name. A finding that names no file is
    returned as it is.
    """
    ref, sep, rest = entry.partition(": ")
    if not (sep and ref.endswith(".json")):
        return entry
    position = positions.get(ref)
    if rest.startswith("does not match"):
        if position is None:
            return "a kept request body does not match its digest"
        return f"request {position} does not match its record"
    if rest.startswith("refused"):
        # Not a mismatch: the body could not be read, so the record of what
        # was sent cannot be shown to hold.
        if position is None:
            return "a kept request body could not be read"
        return f"request {position}: its kept body could not be read"
    who = f"request {position}" if position is not None else "a kept request body"
    return f"{who}: {rest}"


def kept_body_findings(path: Path) -> tuple[list[str], list[str]]:
    """The kept-body failures and the bodies not checked, named by request."""
    from ract.trace.model_record import check_kept_bodies  # noqa: PLC0415

    report = check_kept_bodies(path)
    positions = request_positions(EventReader.read_all_events(path))
    return (
        [body_problem_words(entry, positions) for entry in report.mismatched],
        [body_problem_words(entry, positions) for entry in report.not_checked],
    )


def _call_id(ev: Event) -> str:
    value = ev.payload.get("call_id")
    return value if isinstance(value, str) else ""


_RETRIEVAL_KINDS = {
    "retrieval.requested": "requested",
    "retrieval.cascaded": "cascaded",
    "retrieval.satisfied": "satisfied",
    "retrieval.refused": "refused",
}


def _retrieval_line(events: list[Event]) -> CheckLine:
    """Each retrieval request has exactly one outcome after it, by ``call_id``.

    The events are walked in order with a state per call id. An outcome is
    ``retrieval.satisfied`` or ``retrieval.refused``: a refusal is a
    recorded outcome (RACT failing closed), not a failure. A cascade may
    come between a request and its outcome. The check fails on an event
    with no call id, a request made twice, a cascade or an outcome with no
    open request before it, a second outcome, or a request left with none.
    """
    name = CHECK_NAMES[3]
    walked = [ev for ev in events if ev.kind in _RETRIEVAL_KINDS]
    if not walked:
        return CheckLine(name, "unavailable", "no retrieval in this run")
    state: dict[str, str] = {}  # call id -> "open" or the outcome word
    outcomes = {"satisfied": 0, "refused": 0}
    for ev in walked:
        word = _RETRIEVAL_KINDS[ev.kind]
        call = _call_id(ev)
        if not call:
            return CheckLine(
                name,
                "fail",
                f"a retrieval event ({word}) has no call id, so it cannot be paired",
            )
        seen = state.get(call)
        if word == "requested":
            if seen is not None:
                return CheckLine(
                    name, "fail", f"the retrieval request {call!r} was made twice"
                )
            state[call] = "open"
            continue
        if seen is None:
            return CheckLine(
                name,
                "fail",
                f"the retrieval {call!r} was {word} with no request before it",
            )
        if seen != "open":
            what = (
                "a cascade after its outcome"
                if word == "cascaded"
                else ("a second outcome")
            )
            return CheckLine(name, "fail", f"the retrieval request {call!r} has {what}")
        if word in outcomes:
            state[call] = word
            outcomes[word] += 1
    for call, seen in state.items():
        if seen == "open":
            return CheckLine(
                name, "fail", f"the retrieval request {call!r} has no outcome"
            )
    return CheckLine(
        name,
        "pass",
        f"{len(state)} paired: {outcomes['satisfied']} satisfied, "
        f"{outcomes['refused']} refused",
    )


def _gate_line(events: list[Event]) -> CheckLine:
    name = CHECK_NAMES[4]
    gated = [ev for ev in events if ev.kind.startswith("tool.invocation.")]
    if not gated:
        return CheckLine(name, "unavailable", "no tool was run in this run")
    bypassed = sum(1 for ev in gated if ev.kind == "tool.invocation.bypassed")
    if bypassed:
        # A bypassed call ran with no gate decision at all.
        ran = "tool ran" if bypassed == 1 else "tools ran"
        gone = "it bypassed the gate" if bypassed == 1 else "they bypassed the gate"
        return CheckLine(
            name, "fail", f"{bypassed} {ran} without a gate decision: {gone}"
        )
    # Each tool execution (a post event) needs an earlier gate decision (the pre event)
    # for the same tool; a refused call never runs, so it needs none.
    # Both events must name the tool by a non-empty string, or they cannot
    # be paired and the check fails.
    open_pre: dict[str, int] = {}
    for ev in events:
        if ev.kind not in ("tool.invocation.pre", "tool.invocation.post"):
            continue
        raw = ev.payload.get("tool_id")
        if not isinstance(raw, str) or not raw:
            which = "gate decision" if ev.kind.endswith(".pre") else "tool execution"
            return CheckLine(
                name,
                "fail",
                f"a {which} has no plain tool id, so it cannot be paired",
            )
        tool = raw
        if ev.kind == "tool.invocation.pre":
            open_pre[tool] = open_pre.get(tool, 0) + 1
        elif ev.kind == "tool.invocation.post":
            if open_pre.get(tool, 0) <= 0:
                return CheckLine(
                    name,
                    "fail",
                    f"the tool {tool!r} ran with no gate decision before it",
                )
            open_pre[tool] -= 1
    return CheckLine(name, "pass")


V07_EVENTS = frozenset({"context.assembled", "model.request", "model.response"})

# The keys an end event may name its cause under, first match wins.
CAUSE_KEYS: tuple[str, ...] = ("termination_cause", "cause", "reason")


def _termination_line(events: list[Event]) -> CheckLine:
    """Each start of a v0.7 log ends at most once, with a cause.

    A log with no model record (no context, request or response events)
    verifies as before and is not judged on its end. A run with no end event
    is not finished, so there is no cause to check. Each end is paired with
    its ``run.started`` in order, as ``ract trace repair`` pairs them, so a
    log with two starts (a loop's passes, or a resumed run) has two ends,
    and the ends repair writes (``synthesized: true``) count for their own
    start. A log with a model record fails when one start has two ends, or
    when an end gives no cause.
    """
    name = CHECK_NAMES[5]
    ends = [ev for ev in events if ev.kind in ("run.completed", "run.aborted")]
    if not ends:
        return CheckLine(
            name, "unavailable", "older log or run not finished: no end event"
        )
    if not any(ev.kind in V07_EVENTS for ev in events):
        return CheckLine(
            name,
            "unavailable",
            "older log or run not finished: no model record in this log",
        )
    if _a_start_has_two_ends(events):
        return CheckLine(name, "fail", "a run.started has more than one end event")
    causes = [_cause_of(ev.payload) for ev in ends]
    if not all(causes):
        return CheckLine(name, "fail", "the end event of the run gives no cause")
    if len(causes) == 1:
        return CheckLine(name, "pass", causes[0])
    return CheckLine(name, "pass", f"{len(causes)} ends: {', '.join(causes)}")


def _a_start_has_two_ends(events: list[Event]) -> bool:
    """True when some ``run.started`` is closed by two end events.

    The pairing is the one ``ract trace repair`` uses: an end that names
    its start in ``source_event_id`` (a synthesized end) closes that start;
    any other end closes the earliest start still open. An end with no
    open start left is a second end for a start already closed, except the
    one end of a log that records no ``run.started`` at all.
    """
    open_ids: list[str] = []
    closed: set[str] = set()
    starts = 0
    unpaired = 0
    for ev in events:
        if ev.kind == "run.started":
            open_ids.append(ev.id.hex())
            starts += 1
            continue
        if ev.kind not in ("run.completed", "run.aborted"):
            continue
        source = ev.payload.get("source_event_id")
        if isinstance(source, str) and source:
            if source in open_ids:
                open_ids.remove(source)
                closed.add(source)
                continue
            if source in closed:
                return True
            unpaired += 1
            continue
        if open_ids:
            closed.add(open_ids.pop(0))
            continue
        unpaired += 1
    if starts:
        return unpaired > 0
    return unpaired > 1


def _cause_of(payload: dict) -> str:
    """The end event's cause, or empty when it gives none (blank counts as none).

    The same keys, in the same order, that ``ract trace inspect`` reads.
    """
    for key in CAUSE_KEYS:
        cause = payload.get(key)
        if isinstance(cause, str) and cause.strip():
            return cause
    return ""


def any_failed(lines: list[CheckLine]) -> bool:
    return any(line.result == "fail" for line in lines)


def rows(lines: list[CheckLine]) -> list[dict[str, str]]:
    return [line.as_row() for line in lines]
