"""`ract trace verify` and `ract trace replay` at 40 columns, end to end.

A long run header and a long reason line fold to the screen; every line fits
in terminal cells and nothing is cut.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from rich.cells import cell_len

REPO = Path(__file__).resolve().parents[2]
NAME = "run-with-a-very-long-name-" * 3
STEP = bytes.fromhex("11" * 16)


def _write_run(folder: Path) -> Path:
    from ract.trace.writer import JsonlEventWriter

    events = folder / "evals" / "runs" / NAME / "events.jsonl"
    events.parent.mkdir(parents=True)
    writer = JsonlEventWriter(events, run_id=bytes.fromhex("ab" * 16))
    writer.emit("run.started", {"intent": "add a test"})
    writer.emit("step.started", {}, step_id=STEP)
    writer.emit("step.committed", {}, step_id=STEP)
    writer.emit("run.completed", {})
    writer.close()
    return events


def _ract(cwd: Path, verb: str, width: int) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env.pop("NO_COLOR", None)
    env["PYTHONPATH"] = str(REPO / "src")
    env["COLUMNS"] = str(width)
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", "trace", verb, NAME],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


def _squeezed(lines: list[str]) -> str:
    return "".join("".join(lines).split())


@pytest.mark.parametrize("verb", ["verify", "replay"])
def test_a_long_header_and_reason_fit_40_columns_and_nothing_is_cut(
    tmp_path: Path, verb: str
) -> None:
    events = _write_run(tmp_path)
    # Change one byte of a payload: the chain breaks and the reason names the
    # two digests, a line longer than 40 columns.
    events.write_bytes(events.read_bytes().replace(b"add a test", b"add a tesT"))
    result = _ract(tmp_path, verb, 40)
    assert result.returncode in (1, 2), result.stdout + result.stderr
    lines = result.stdout.splitlines()
    assert lines
    assert all(cell_len(line) <= 40 for line in lines), lines
    # The long run name is folded over several lines and comes back whole.
    assert NAME in _squeezed(lines)
    if verb == "verify":
        reason = [i for i, line in enumerate(lines) if line.startswith("  reason:")]
        assert reason and lines[reason[0] + 1].startswith("    ")
        text = _squeezed(lines)
        assert "payloadtamperatoffset0:computed" in text
        assert "vsclaimed" in text and text.count("...") >= 2
