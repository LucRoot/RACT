"""The writer's open refuses a trace it cannot chain from, in words (V7-11).

A torn tail, a first-line-torn trace or a NUL-only file is a typed
refusal at writer open; a resumed run converts it to the same plain
message as any other trace failure; ``ract trace repair --apply`` trims
a torn tail (only when one is there) so the run can resume.
"""

from __future__ import annotations

import io
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from ract.trace import run_trace, sink
from ract.trace.writer import EventReader, JsonlEventWriter, TraceOpenRefused

RUN = "ab" * 16


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in ("LOCALAPPDATA", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path / "state"))
    sink.clear_writer()
    yield
    sink.clear_writer()


def _write_three(path: Path) -> bytes:
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    for i in range(3):
        writer.emit("run.started", {"i": i})
    writer.close()
    return path.read_bytes()


def _torn(path: Path) -> bytes:
    """Cut the last line mid-write; return the torn fragment.

    A cut write stops mid-line: the fragment carries no trailing newline,
    which is what makes it a torn tail rather than a complete bad line.
    """
    raw = path.read_bytes()
    lines = raw.split(b"\n")
    fragment = lines[-2][:20]
    lines[-2] = fragment
    joined = b"\n".join(lines)
    path.write_bytes(joined.rstrip(b"\n"))
    return fragment


def test_a_torn_tail_refuses_writer_open_in_words(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    _write_three(path)
    _torn(path)
    with pytest.raises(TraceOpenRefused, match="torn tail"):
        JsonlEventWriter(path, run_id=bytes.fromhex(RUN))


def test_a_first_line_torn_trace_refuses_writer_open(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b'{"kind": "run.st')
    with pytest.raises(TraceOpenRefused, match="torn tail"):
        JsonlEventWriter(path, run_id=bytes.fromhex(RUN))


def test_a_nul_only_file_refuses_writer_open_in_words(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b"\x00")
    with pytest.raises(TraceOpenRefused, match="NUL"):
        JsonlEventWriter(path, run_id=bytes.fromhex(RUN))


def test_a_refused_middle_line_refuses_writer_open_in_words(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    _write_three(path)
    lines = path.read_bytes().split(b"\n")
    lines[1] = b"garbage line"
    path.write_bytes(b"\n".join(lines))
    with pytest.raises(TraceOpenRefused, match="refused"):
        JsonlEventWriter(path, run_id=bytes.fromhex(RUN))


def test_repair_on_open_trims_a_torn_tail_and_appends_cleanly(
    tmp_path: Path,
) -> None:
    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    writer.emit("run.started", {"i": 0})
    writer.emit("run.completed", {"i": 0})
    writer.emit("run.started", {"i": 1})
    writer.emit("run.completed", {"i": 1})
    writer.close()
    fragment = _torn(path)
    JsonlEventWriter(path, run_id=bytes.fromhex(RUN), repair_on_open=True)
    # The torn bytes are gone (repair trims the tail; the closed run
    # needs no synthesized close, so the size only shrinks).
    assert fragment not in path.read_bytes()
    fresh = JsonlEventWriter(path, run_id=bytes.fromhex(RUN)).emit(
        "run.started", {"i": 2}
    )
    chain = EventReader.load(path)
    assert chain.events[-1].hash == fresh.hash
    # Two closed runs, a synth close for the run whose completed line
    # was torn away, and the fresh one.
    assert len(chain.events) == 5


def test_repair_on_open_leaves_a_clean_tail_alone(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    writer.emit("run.started", {"i": 0})
    writer.emit("run.completed", {"i": 0})
    writer.close()
    size = path.stat().st_size
    JsonlEventWriter(path, run_id=bytes.fromhex(RUN), repair_on_open=True)
    assert path.stat().st_size == size


def test_a_resumed_run_reports_the_refusal_as_a_plain_failure(
    tmp_path: Path,
) -> None:
    path = run_trace.trace_path(tmp_path / "repo", RUN)
    path.parent.mkdir(parents=True)
    _write_three(path)
    _torn(path)
    with pytest.raises(run_trace.TraceUnavailable, match="torn tail") as excinfo:
        with run_trace.run_trace(tmp_path / "repo", RUN):
            pass
    assert not isinstance(excinfo.value, OSError) or isinstance(
        excinfo.value, run_trace.TraceWriteError
    )


def test_repair_apply_trims_a_torn_tail_and_closes_the_opens(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from ract.trace.cli_trace import _trace_command

    path = tmp_path / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN))
    writer.emit("run.started", {"intent_id": "abc"})
    writer.emit("step.started", {"n": 1})
    writer.close()
    fragment = _torn(path)
    out = io.StringIO()
    with redirect_stdout(out):
        code = _trace_command(["repair", str(path), "--apply"])
    assert code == 0
    text = out.getvalue()
    assert "APPLIED" in text or "synthesized close events: 1" in text
    # The torn bytes are gone and the log verifies whole: the step's
    # torn line is trimmed away and the open run gets a synth close.
    assert fragment not in path.read_bytes()
    chain = EventReader.load(path)
    kinds = [event.kind for event in chain.events]
    assert kinds == ["run.started", "run.aborted"]


def test_repair_apply_says_it_trims_a_torn_tail(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The documents say repair trims a torn tail only when one is
    there; the verb's own help carries the words."""
    from ract.trace.cli_trace import _trace_command

    with pytest.raises(SystemExit):
        _trace_command(["repair", "--help"])
    assert "torn tail" in capsys.readouterr().out


def test_a_terminated_bad_last_line_refuses_open(tmp_path: Path) -> None:
    """A complete last line that fails is a refusal, not a torn tail: the
    verifier calls the same bytes tampered, so the writer must not offer a
    resumable path that does not exist."""
    path = tmp_path / "events.jsonl"
    _write_three(path)
    raw = path.read_bytes()
    path.write_bytes(raw + b'{"kind": "run.st"\n')
    with pytest.raises(TraceOpenRefused):
        JsonlEventWriter(path, run_id=bytes.fromhex(RUN))


def test_a_non_hexadecimal_step_id_is_refused_in_words(tmp_path: Path) -> None:
    """The trace CLI's step-id argument is refused in words, never a traceback."""
    import pytest as _pytest

    from ract.trace.cli_trace import _trace_command

    path = tmp_path / "events.jsonl"
    _write_three(path)
    with _pytest.raises(SystemExit) as excinfo:
        _trace_command(["replay", str(path), "--until", "step:zzz"])
    assert excinfo.value.code == 2
