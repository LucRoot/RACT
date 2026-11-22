"""A seeded fuzz test over hostile bytes against the whole seam (V7-11).

Hostile chunks (a torn cut, a NUL, a lone surrogate, a non-BMP key, two
keys equal after Unicode normalisation, a NaN, a huge integer, a deep
nest, an over-cap line, plain garbage) are spliced into copies of a
valid trace. Each mutant goes through the loader, the printer, the
request encoder, writer open, repair, and the verifier (cold_verify,
verify_run and the ``ract trace verify`` verb), and nothing may escape
as an untyped exception. Fixed seed; runs in seconds.
"""

from __future__ import annotations

import io
import json
import random
import shutil
from contextlib import redirect_stdout
from pathlib import Path

import pytest

from ract.trace.cli_trace import _trace_command
from ract.trace.events import ChainBrokenError
from ract.trace.model_record import RequestRefused, record_request
from ract.trace.shown import shown_line
from ract.trace.verify import cold_verify
from ract.trace.writer import (
    EventReader,
    JsonlEventWriter,
    TraceDocumentRefused,
    TraceOpenRefused,
    read_trace_document,
)
from ract.verify_cli import VerifyReport, verify_run

SEED = 20260421
ITERATIONS = 24

RUN_ID = "ab" * 16


def _event(payload: dict, n: int) -> str:
    return json.dumps(
        {
            "id": "11" * 16,
            "run_id": RUN_ID,
            "step_id": None,
            "parent_id": None,
            "timestamp_ns": 1_000_000 + n,
            "kind": "run.started",
            "payload": payload,
            "hash": "22" * 32,
            "prev_hash": "33" * 32,
        },
        sort_keys=True,
        separators=(",", ":"),
    )


# Hostile chunks: each is one line (or a byte fragment) spliced into a
# valid trace. Non-BMP keys and NFC-duplicate keys are required guests.
HOSTILE_LINES = [
    _event({"emoji key": "\U0001f600"}, 90),
    _event({"emoji": "ok"}, 91).replace('"emoji"', '"\\ud83d\\ude00"'),
    _event({"café": 1, "cafe\u0301": 2}, 92),
    _event({"score": "x"}, 93).replace('"score":"x"', '"score":NaN'),
    _event({"score": "x"}, 94).replace('"score":"x"', '"score":Infinity'),
    _event({"text": "x"}, 95).replace('"x"}', '"\\ud800"}'),
    '{"payload": {"big": ' + "9" * 5000 + "}}",
    '{"a":' + "[" * 5000 + "1" + "]" * 5000 + "}",
    "not json at all",
    "{",
    "]",
    '{"kind": "run.started"',
    "",
    "   ",
]
HOSTILE_FRAGMENTS = [b"\x00", b"\xc3", b"\xff\xfe", b'"', b"{"]

OVER_CAP_LINE = (
    '{"id": "11" * 16, "payload": {"pad": "' + "x" * 1_100_000 + '"}}'
)


def _base_trace(tmp_path: Path) -> bytes:
    path = tmp_path / "base" / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=bytes.fromhex(RUN_ID))
    for i in range(4):
        writer.emit("run.started", {"i": i})
    writer.close()
    return path.read_bytes()


def _mutant(tmp_path: Path, rng: random.Random, base: bytes, index: int) -> Path:
    folder = tmp_path / f"mut-{index}"
    folder.mkdir()
    path = folder / "events.jsonl"
    lines = base.decode("utf-8").splitlines()
    for _ in range(rng.randint(1, 3)):
        roll = rng.random()
        if roll < 0.45:
            lines.insert(rng.randint(0, len(lines)), rng.choice(HOSTILE_LINES))
        elif roll < 0.6:
            raw = "\n".join(lines).encode("utf-8")
            cut = rng.randrange(1, max(2, len(raw)))
            path.write_bytes(raw[:cut])
            return path
        elif roll < 0.70:
            lines.insert(rng.randint(0, len(lines)), OVER_CAP_LINE)
        else:
            lines.insert(rng.randint(0, len(lines)), rng.choice(HOSTILE_LINES))
            lines.insert(
                rng.randint(0, len(lines)),
                rng.choice(HOSTILE_LINES),
            )
    raw = ("\n".join(lines) + "\n").encode("utf-8")
    for _ in range(rng.randint(0, 2)):
        pos = rng.randrange(0, max(1, len(raw)))
        raw = raw[:pos] + rng.choice(HOSTILE_FRAGMENTS) + raw[pos:]
    path.write_bytes(raw)
    return path


def test_fuzz_hostile_bytes_through_the_whole_seam(tmp_path: Path) -> None:
    rng = random.Random(SEED)
    base = _base_trace(tmp_path)
    repo = tmp_path / "repo"
    repo.mkdir()
    runs_root = tmp_path / "runs"
    runs_root.mkdir()
    for index in range(ITERATIONS):
        mutant = _mutant(tmp_path, rng, base, index)
        # 1. The one loader: a typed result, or the typed refusal.
        try:
            doc = read_trace_document(mutant)
        except TraceDocumentRefused:
            doc = None
        # 2. The reader surface: only the chain error is allowed.
        try:
            EventReader.load(mutant)
        except (ChainBrokenError, TraceDocumentRefused):
            pass
        # 3. cold_verify: a dataclass result, never a raise.
        result = cold_verify(mutant)
        assert result.status in {"VALID", "INVALID", "TORN_TAIL", "TAMPERED"}
        # 4. The verb, with --json: whatever it prints parses.
        out = io.StringIO()
        try:
            with redirect_stdout(out):
                code = _trace_command(["verify", str(mutant), "--json"])
        except SystemExit as exit_code:
            code = exit_code.code
        assert code in {0, 1, 2, 3}
        text = out.getvalue()
        if text.strip():
            json.loads(text)
        # 5. verify_run through a run id under the runs root.
        dest = runs_root / f"mut{index}" / "events.jsonl"
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(mutant, dest)
        _ = runs_root / f"mut{index}" / "events.jsonl"
        report = VerifyReport()
        verify_run(repo, f"mut{index}", runs_root, report)
        assert report.trace_line
        # 6. The printer, over the mutant's own bytes: never raises,
        # never emits a raw control character.
        shown = shown_line(mutant.read_bytes()[:4000].decode("utf-8", "replace"))
        assert "\n" not in shown
        for ch in shown:
            assert ord(ch) >= 0x20 or ch in " "
        # 7. The request encoder over the mutant's first payload.
        if doc is not None and doc.events:
            payload = doc.events[0].payload
            try:
                record_request(
                    provider="p",
                    model="m",
                    adapter="A",
                    body=b"{}",
                    messages=[{"role": "user", "content": payload}],
                )
            except RequestRefused:
                pass
        # 8. Writer open and repair on a copy.
        copy_a = tmp_path / f"open-{index}.jsonl"
        shutil.copyfile(mutant, copy_a)
        try:
            JsonlEventWriter(copy_a, run_id=bytes.fromhex(RUN_ID))
        except (TraceOpenRefused, TraceDocumentRefused):
            pass
        copy_b = tmp_path / f"repair-{index}.jsonl"
        shutil.copyfile(mutant, copy_b)
        try:
            JsonlEventWriter(copy_b, run_id=bytes.fromhex(RUN_ID), repair_on_open=True)
        except (TraceOpenRefused, TraceDocumentRefused):
            # Repair cannot fix a refused middle line; the refusal is typed.
            pass
        # repair --apply itself, on another copy.
        copy_c = tmp_path / f"apply-{index}.jsonl"
        shutil.copyfile(mutant, copy_c)
        try:
            with redirect_stdout(io.StringIO()):
                _trace_command(["repair", str(copy_c), "--apply"])
        except SystemExit:
            pass


def test_fuzz_covers_the_required_hostile_shapes(tmp_path: Path) -> None:
    """The chunk list really carries a non-BMP key, NFC-duplicate keys,
    a NaN, a lone surrogate and an over-cap line."""
    payloads = "\n".join(HOSTILE_LINES)
    assert "\U0001f600" in payloads or "\\ud83d\\ude00" in payloads
    assert "caf\\u00e9" in payloads and "cafe\\u0301" in payloads
    assert "NaN" in payloads and "Infinity" in payloads
    assert "\\ud800" in payloads
    assert len(OVER_CAP_LINE) > 1_000_000
    _ = tmp_path
