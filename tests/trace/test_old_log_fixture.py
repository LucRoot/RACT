"""A committed log written by the writer at this tip verifies and loads.

The fixture is the compatibility pin: the hashed envelope, the canonical
form and the tail-tolerance rules of this build are exactly what wrote
this file, and any later change to one of them must either keep this file
verifying or ship an ADR that says why a log written here stops
verifying.
"""

from __future__ import annotations

import json
from pathlib import Path


FIXTURE = Path(__file__).parent / "fixtures" / "old_log_events.jsonl"


def test_the_committed_log_verifies_cold() -> None:
    from ract.trace.verify import cold_verify

    result = cold_verify(FIXTURE)
    assert (
        str(result.status) == "VALID" or getattr(result.status, "name", "") == "VALID"
    ), result.status


def test_the_committed_log_loads_through_the_loader() -> None:
    from ract.trace.writer import read_trace_document

    doc = read_trace_document(FIXTURE)
    assert not doc.refusals
    assert not doc.torn_tail
    assert len(doc.events) == 3


def test_the_committed_log_reopens_for_a_resumed_run(tmp_path: Path) -> None:

    from ract.trace.writer import JsonlEventWriter

    line = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[0])
    run_id = line.get("run_id") or (line.get("payload") or {}).get("run_id")
    assert isinstance(run_id, str) and len(run_id) == 32
    copy = tmp_path / "events.jsonl"
    copy.write_bytes(FIXTURE.read_bytes())
    writer = JsonlEventWriter(copy, run_id=bytes.fromhex(run_id))
    writer.emit("step.started", {"index": 2})
    writer.close()
