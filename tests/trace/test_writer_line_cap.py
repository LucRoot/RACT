"""The writer refuses an event that would exceed the 1 MiB line cap (V7-11).

A line the run itself writes must be a line the loader reads: the loader
refuses any line over ``TRACE_LINE_MAX_BYTES`` (1 MiB), so the writer
refuses such an event in words, naming the cap, before it is written,
and the run's writer fails the trace the way the whole-file cap does.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ract import redaction
from ract.trace import run_trace, sink
from ract.trace.verify import cold_verify
from ract.trace.writer import (
    TRACE_LINE_MAX_BYTES,
    EventReader,
    JsonlEventWriter,
    TraceLineTooLong,
)

RUN = "cd" * 16


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()
    redaction.clear_known()


def test_a_bare_writer_refuses_an_over_cap_line_before_writing(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    with pytest.raises(TraceLineTooLong, match="1 MiB line cap"):
        writer.emit("prompt.sent", {"pad": "x" * (TRACE_LINE_MAX_BYTES + 64)})
    assert not path.exists()  # nothing was written


def test_an_over_cap_event_fails_the_run_trace_like_the_file_cap(
    tmp_path: Path,
) -> None:
    # A failed trace also ends the run when it closes (D6), so the
    # whole with-block raises TraceUnavailable.
    with (
        pytest.raises(run_trace.TraceUnavailable, match="1 MiB line cap"),
        run_trace.run_trace(tmp_path / "repo", RUN) as writer,
    ):
        sink.emit("prompt.sent", {"n": 1})
        with pytest.raises(run_trace.TraceWriteError, match="1 MiB line cap"):
            sink.emit("prompt.sent", {"pad": "x" * (TRACE_LINE_MAX_BYTES + 64)})
        assert writer.failure is not None
        assert "1 MiB line cap" in writer.failure
        with pytest.raises(run_trace.TraceUnavailable, match="1 MiB line cap"):
            run_trace.require_trace()
    # The trace still verifies as it was before that event.
    result = cold_verify(writer.path)
    assert result.status == "VALID"
    assert result.events_verified == 1
    events = EventReader.read_all_events(writer.path)
    assert [event.kind for event in events] == ["prompt.sent"]


def test_an_event_just_under_the_cap_is_written(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    writer.emit("prompt.sent", {"pad": "x" * (TRACE_LINE_MAX_BYTES - 4096)})
    writer.close()
    assert EventReader.read_all_events(path)


# The cap is in bytes. A character outside ASCII takes more than one byte,
# so a line under the cap in characters can be over it in bytes; the writer
# measures what it writes, the way the loader measures what it reads.
WIDE = "中"  # three bytes in UTF-8


def test_a_non_ascii_event_over_the_cap_in_bytes_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    pad = WIDE * 400_000  # 400,000 characters, 1,200,000 bytes
    assert len(pad) < TRACE_LINE_MAX_BYTES < len(pad.encode("utf-8"))
    with pytest.raises(TraceLineTooLong, match="1 MiB line cap"):
        writer.emit("prompt.sent", {"pad": pad})
    assert not path.exists()  # nothing was written


def test_a_non_ascii_event_just_under_the_cap_in_bytes_reads_back_and_verifies(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    pad = WIDE * ((TRACE_LINE_MAX_BYTES - 4096) // 3)
    writer.emit("prompt.sent", {"pad": pad})
    writer.close()
    assert max(len(line) for line in path.read_bytes().splitlines()) < (
        TRACE_LINE_MAX_BYTES
    )
    events = EventReader.read_all_events(path)
    assert [event.kind for event in events] == ["prompt.sent"]
    assert cold_verify(path).status == "VALID"
