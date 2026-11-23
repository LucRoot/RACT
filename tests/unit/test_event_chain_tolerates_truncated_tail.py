"""Regression: :class:`ract.trace.writer.EventReader.load` tolerates a
truncated tail line with a WARN, matching the WAL / manifest_ledger /
workspace-digest / suite-chain tolerant idiom.

v0.5.1 module_09 (Lens F H2 closure). Prior behavior raised
:class:`ChainBrokenError` on any tail parse error, making the event
log the ONLY ledger in the repo whose crash-recovery posture rejected
the on-disk state instead of degrading gracefully. That inversion --
the event log has the strongest cryptographic chain yet the weakest
crash-recovery posture -- was likely accidental.

The alignment WARN-logs the dropped tail line and returns the events
up to the last well-formed line; middle-line JSON errors still raise
:class:`ChainBrokenError` (non-append corruption is a hard failure).

Reference:
- ``_BUILD/audit_2026-08-21/lens_F_trace_events_ledgers.md`` H2.
- ``_BUILD/ract_v0.5.1_wiring_completion/module_09.md``.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from ract.trace.events import ChainBrokenError
from ract.trace.writer import EventReader, JsonlEventWriter, TraceOpenRefused


_RUN_ID = bytes.fromhex("22" * 16)


def _write_five(path: Path) -> list[bytes]:
    writer = JsonlEventWriter(path, run_id=_RUN_ID)
    hashes: list[bytes] = []
    for i in range(5):
        event = writer.emit("run.started", {"iteration": i})
        hashes.append(event.hash)
    writer.close()
    return hashes


def test_truncated_tail_is_warned_and_dropped(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """A SIGKILL mid-write leaves the last line truncated. Loading the
    file must WARN, drop the tail, and return the first four events.
    """
    events_path = tmp_path / "events.jsonl"
    hashes = _write_five(events_path)
    assert len(hashes) == 5

    # Truncate the last line mid-way so json.loads raises.
    raw = events_path.read_bytes()
    lines = raw.split(b"\n")
    # lines: [line0, line1, ..., line4, b""] due to trailing "\n"
    # Truncate line4 to the first 30 bytes -- an incomplete JSON
    # object that json.loads will refuse.
    lines[-2] = lines[-2][:30]
    # A crash mid-write leaves the last line cut with no newline after it.
    events_path.write_bytes(b"\n".join(lines[:-1]))

    caplog.set_level(logging.WARNING, logger="ract.trace.writer")
    chain = EventReader.load(events_path)
    # Four events (the un-truncated head) survive; the fifth is dropped.
    assert len(chain.events) == 4
    assert chain.events[-1].hash == hashes[3]
    # WARN must have fired.
    assert any(
        "tail line" in record.message.lower() and "dropped" in record.message.lower()
        for record in caplog.records
    ), "tail-tolerance WARN not emitted"


def test_middle_corruption_still_raises(tmp_path: Path) -> None:
    """A malformed MIDDLE line is not the crash-recovery surface --
    it indicates real corruption/tamper and must raise.
    """
    events_path = tmp_path / "events.jsonl"
    _write_five(events_path)
    raw = events_path.read_bytes()
    lines = raw.split(b"\n")
    # Corrupt line 2 (a middle line, not the last).
    lines[2] = b"{not valid json"
    events_path.write_bytes(b"\n".join(lines))

    with pytest.raises(ChainBrokenError):
        EventReader.load(events_path)


def test_writer_open_refuses_a_torn_tail_and_repair_trims_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The full recovery loop (V7-11): write 5, torn-write truncates the
    tail. A plain reopen REFUSES in words (a typed refusal, so the chain
    cannot fork mid-file); a resumed run converts the refusal to the
    same plain message as any other trace failure; repair
    (``repair_on_open=True``) trims the torn tail, seeds the tip from
    event 4's hash, and appends -- the resulting log is a clean 4 + N
    chain that ``EventReader.load`` accepts.
    """
    events_path = tmp_path / "events.jsonl"
    hashes = _write_five(events_path)
    raw = events_path.read_bytes()
    lines = raw.split(b"\n")
    # Truncate line 4 to make it unparseable.
    fragment = lines[-2][:20]
    lines[-2] = fragment
    # A crash mid-write leaves the last line cut with no newline after it.
    events_path.write_bytes(b"\n".join(lines[:-1]))

    caplog.set_level(logging.WARNING, logger="ract.trace.writer")
    with pytest.raises(TraceOpenRefused, match="torn tail"):
        JsonlEventWriter(events_path, run_id=_RUN_ID)

    # Repair trims the torn tail and seeds the tip from the disk chain
    # (the fifth event is gone; repair closes the five open runs).
    reopened = JsonlEventWriter(events_path, run_id=_RUN_ID, repair_on_open=True)
    assert fragment not in events_path.read_bytes()
    disk_tip = EventReader.load(events_path).tip_hash
    assert reopened.chain.tip_hash == disk_tip

    # Append a fresh event -- prev_hash must link cleanly to the tip.
    fresh = reopened.emit("step.started", {"note": "post-truncation"})
    assert fresh.prev_hash == disk_tip
    chain = EventReader.load(events_path)
    assert chain.events[-1].hash == fresh.hash
    _ = hashes


def test_a_malformed_last_line_that_ends_in_a_newline_is_refused_not_dropped(
    tmp_path: Path,
) -> None:
    """A newline after the bad line means the write finished: that is not a torn
    tail but a refused line, which the loader refuses."""
    events_path = tmp_path / "events.jsonl"
    _write_five(events_path)
    lines = events_path.read_bytes().split(b"\n")
    lines[-2] = lines[-2][:30]
    events_path.write_bytes(b"\n".join(lines))
    with pytest.raises((ChainBrokenError, TraceOpenRefused)):
        EventReader.load(events_path)
