"""V7-15 and V7-14: the screen spec for ``ract eval compare`` and the replay checklist (v0.7 WP2), as expected failures.

Nothing is built yet: ``ract eval`` has a runner and no ``compare``, and no replay checklist is printed. The
checklist clause is the one V7-15S gives for V7-14 (there is no separate V7-14S card). Each test is an
``xfail(strict=True)`` that names V7-11, the trace writer; the mark is removed when the screen lands.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GOLDEN = REPO / "docs" / "evidence" / "v07" / "V7-15"
WIDTHS = (80, 60, 40)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env["PYTHONPATH"] = str(REPO / "src")
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=REPO,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-15 gap: ract eval compare is not built; needs the trace writer (V7-11)",
)
def test_eval_compare_is_a_listed_verb() -> None:
    # ``eval compare --help`` exits 0 today because ``eval`` is not a dispatch word and falls through to
    # the main help, so the check reads the verbs the screen would list, not the exit code.
    result = _run("eval", "--help")
    assert "compare" in result.stdout, result.stdout[-300:]


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-15 gap: no golden captures for the compare table exist yet (needs V7-11)",
)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("colour", ("plain", "no_color"))
def test_compare_golden_capture_exists(width: int, colour: str) -> None:
    capture = GOLDEN / f"compare_{width}_{colour}.txt"
    assert capture.is_file(), f"missing golden capture {capture.name}"


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="V7-14 gap: the replay checklist is not printed; needs the trace writer (V7-11)",
)
def test_replay_checklist_is_printed_with_named_lines() -> None:
    result = _run("trace", "replay", "--help")
    assert result.returncode == 0, result.stderr[-300:]
    checklist = GOLDEN / "replay_checklist.txt"
    assert checklist.is_file(), "missing replay checklist capture"
    lines = [
        line
        for line in checklist.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert lines and all(":" in line for line in lines), (
        "a checklist line names no check"
    )
