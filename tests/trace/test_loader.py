"""The one loader for trace-event lines (V7-11).

``read_trace_document`` turns trace bytes into a typed result: events,
refusals in words, a torn-tail flag. It bounds the read with ``stat``
before reading (at most the 64 MiB cap plus one byte), keeps the first
100 refusals and counts the rest, and treats a ``MemoryError`` as a
refusal at that one place. Every reader of trace lines goes through it.
"""

from __future__ import annotations

import builtins
import json
import logging
import time
from pathlib import Path

import pytest

from ract.trace.events import ChainBrokenError
from ract.trace.writer import (
    TRACE_LINE_MAX_BYTES,
    TRACE_READ_CAP_BYTES,
    EventReader,
    TraceDocumentRefused,
    read_trace_document,
)

RUN_ID = "ab" * 16


def _event_line(n: int, payload: dict | None = None) -> str:
    body = {"i": n} if payload is None else payload
    event = {
        "id": "11" * 16,
        "run_id": RUN_ID,
        "step_id": None,
        "parent_id": None,
        "timestamp_ns": 1_000_000 + n,
        "kind": "run.started",
        "payload": body,
        "hash": "22" * 32,
        "prev_hash": "33" * 32,
    }
    return json.dumps(event, sort_keys=True, separators=(",", ":"))


def _write_lines(path: Path, lines: list[str]) -> None:
    path.write_text("".join(line + "\n" for line in lines), encoding="utf-8")


# ---- The read is bounded --------------------------------------------------


def test_over_cap_file_is_refused_before_anything_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "events.jsonl"
    with path.open("wb") as fh:
        fh.truncate(TRACE_READ_CAP_BYTES + 1024)

    def _no_read_bytes(self: Path) -> bytes:
        raise AssertionError("Path.read_bytes was used; the read is not bounded")

    real_open = builtins.open

    def _guarded_open(file: object, mode: str = "r", *args: object, **kwargs: object):
        handle = real_open(file, mode, *args, **kwargs)
        if "b" in mode and Path(file) == path:
            return _BoundedHandle(handle)
        return handle

    class _BoundedHandle:
        def __init__(self, handle: object) -> None:
            self._handle = handle

        def read(self, size: int = -1) -> bytes:
            if size < 0 or size > TRACE_READ_CAP_BYTES + 1:
                raise AssertionError(f"read of {size} bytes passed the cap plus one")
            return self._handle.read(size)  # type: ignore[attr-defined]

        def __getattr__(self, name: str) -> object:
            return getattr(self._handle, name)

        def __enter__(self) -> "_BoundedHandle":
            return self

        def __exit__(self, *args: object) -> None:
            self._handle.close()  # type: ignore[attr-defined]

    monkeypatch.setattr(Path, "read_bytes", _no_read_bytes)
    monkeypatch.setattr(builtins, "open", _guarded_open)
    with pytest.raises(TraceDocumentRefused, match="64 MiB"):
        read_trace_document(path)


def test_one_byte_lines_process_fast(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b"x\n" * (1024 * 1024))
    start = time.monotonic()
    doc = read_trace_document(path)
    elapsed = time.monotonic() - start
    # Every line here ends its newline, so every one is a complete refused
    # line (a torn tail is a line WITHOUT its newline); only the first 100
    # refusals are kept, the rest counted.
    assert doc.refusal_count == 1024 * 1024
    assert not doc.torn_tail
    assert doc.events == []
    assert elapsed < 10.0, f"a 1 MiB file of one-byte lines took {elapsed:.1f}s"


def test_refusals_beyond_the_first_100_are_counted_not_stored(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    lines = ["not json"] * 250 + [_event_line(1)]
    _write_lines(path, lines)
    doc = read_trace_document(path)
    assert doc.refusal_count == 250
    assert len(doc.refusals) == 100
    assert len(doc.events) == 1
    assert "not valid JSON" in doc.refusals[0].reason


def test_memory_error_is_a_refusal_at_the_one_place(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "events.jsonl"
    # A good first line keeps the MemoryError line out of the torn tail.
    _write_lines(
        path,
        [
            json.dumps(
                {
                    "id": "11" * 16,
                    "run_id": RUN_ID,
                    "step_id": None,
                    "parent_id": None,
                    "timestamp_ns": 1,
                    "kind": "run.completed",
                    "payload": {},
                    "hash": "22" * 32,
                    "prev_hash": "33" * 32,
                }
            ),
            _event_line(1, {"boom": True}),
            json.dumps(
                {
                    "id": "11" * 16,
                    "run_id": RUN_ID,
                    "step_id": None,
                    "parent_id": None,
                    "timestamp_ns": 2,
                    "kind": "run.completed",
                    "payload": {},
                    "hash": "22" * 32,
                    "prev_hash": "33" * 32,
                }
            ),
        ],
    )
    real_loads = json.loads

    def _boom(text: object, *args: object, **kwargs: object) -> object:
        result = real_loads(text, *args, **kwargs)  # type: ignore[arg-type]
        if isinstance(result, dict) and result.get("payload", {}).get("boom"):
            raise MemoryError("not enough memory")
        return result

    monkeypatch.setattr(json, "loads", _boom)
    doc = read_trace_document(path)
    assert len(doc.events) == 2
    assert doc.refusal_count == 1
    assert "MemoryError" in doc.refusals[0].reason


# ---- Canonicalisation failures are refusals in words ----------------------


@pytest.mark.parametrize(
    ("line", "needle"),
    [
        (_event_line(1, {"\U0001f600": "emoji key"}), "canonical"),
        (
            _event_line(1, {"cafe\u0301": 1, "caf\u00e9": 2}),
            "canonical",
        ),
        ('{"a":' + "[" * 20000 + "1" + "]" * 20000 + "}", "deep"),
        ('{"payload": {"big": ' + "9" * 5000 + "}}", "refused"),
        (_event_line(1, {"score": float("nan")}), "canonical"),
        (
            json.dumps(
                {
                    "id": "11" * 16,
                    "run_id": RUN_ID,
                    "step_id": None,
                    "parent_id": None,
                    "timestamp_ns": 1_000_001,
                    "kind": "run.started",
                    "payload": {"text": "\ud800"},
                    "hash": "22" * 32,
                    "prev_hash": "33" * 32,
                }
            ),
            "canonical",
        ),
    ],
)
def test_canonicalisation_failures_are_refused_in_words(
    tmp_path: Path, line: str, needle: str
) -> None:
    path = tmp_path / "events.jsonl"
    # A good line before and after: the hostile line is a middle line,
    # so it is a refusal (a failing last line is the torn-tail case).
    _write_lines(path, [_event_line(0), line, _event_line(2)])
    doc = read_trace_document(path)
    assert len(doc.events) == 2
    assert doc.refusal_count == 1
    assert needle in doc.refusals[0].reason
    assert doc.refusals[0].reason == doc.refusals[0].reason.strip()
    # The same refusal at the reader surface, in words, never a traceback.
    with pytest.raises(ChainBrokenError, match="refused"):
        EventReader.load(path)


def test_a_failing_last_line_is_reported_as_a_torn_tail_in_words(
    tmp_path: Path,
) -> None:
    """The locked v0.5.1 semantics: a valid prefix survives a failing
    last line that carries no newline (a cut write), and the tail is
    reported in words, never silent."""
    path = tmp_path / "events.jsonl"
    path.write_bytes(_event_line(1).encode("utf-8") + b"\n" + b'{"kind": "run.st')
    doc = read_trace_document(path)
    assert len(doc.events) == 1
    assert doc.torn_tail
    assert "not valid JSON" in doc.torn_reason


# ---- Torn tails, NUL, line cap -------------------------------------------


def test_torn_multibyte_tail_is_tolerated_and_reported(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    _write_lines(path, [_event_line(1), _event_line(2)])
    path.write_bytes(path.read_bytes() + "é".encode("utf-8")[:1])
    doc = read_trace_document(path)
    assert len(doc.events) == 2
    assert doc.torn_tail
    assert doc.torn_reason
    caplog = pytest.LogCaptureFixture  # noqa: F841  (kept for readability)
    records: list[logging.LogRecord] = []

    class _Grab(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    logging.getLogger("ract.trace.writer").addHandler(_Grab())
    list(EventReader.iter_events(path))
    assert any("tail line" in r.getMessage().lower() for r in records)


def test_a_nul_only_file_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    path.write_bytes(b"\x00")
    doc = read_trace_document(path)
    assert doc.events == []
    assert doc.refusal_count == 1
    assert "NUL" in doc.refusals[0].reason


def test_a_line_over_the_1mib_cap_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    big = _event_line(1, {"pad": "x" * (TRACE_LINE_MAX_BYTES + 64)})
    _write_lines(path, [big])
    doc = read_trace_document(path)
    assert doc.events == []
    assert doc.refusal_count == 1
    assert "1 MiB line cap" in doc.refusals[0].reason


def test_missing_file_is_an_empty_document(tmp_path: Path) -> None:
    doc = read_trace_document(tmp_path / "absent.jsonl")
    assert doc.events == [] and doc.size == 0 and not doc.torn_tail


def test_load_reports_the_refusal_not_a_traceback(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    _write_lines(path, [_event_line(1), "garbage line", _event_line(2)])
    with pytest.raises(ChainBrokenError, match="not JSON"):
        EventReader.load(path)
