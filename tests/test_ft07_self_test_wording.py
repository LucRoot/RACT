"""FT-07: `--self-test` says what it runs: pytest in the folder you are in.

The flag runs ``python -m pytest -q`` in the current folder with a 300 second limit
(src/ract/self_test_benchmark_mode.py, run_tests). It does not test RACT itself, so
the help text and the quickstart must not say that it does.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _help_text() -> str:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO / "src")
    result = subprocess.run(
        [sys.executable, "-m", "ract.cli", "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        cwd=str(REPO),
    )
    return _flat(result.stdout + result.stderr)


def test_help_names_the_folder_and_pytest_not_the_internal_suite() -> None:
    text = _help_text()
    start = text.index("--self-test", text.index("options:"))
    entry = text[start : start + 420]
    assert "pytest" in entry, entry
    assert "current folder" in entry, entry
    assert "internal test suite" not in entry, entry
    assert "sandbox.strict" in entry, entry
    assert "pytest exit 5" in entry, entry


def test_quickstart_says_what_the_flag_runs() -> None:
    quickstart = _flat((REPO / "docs" / "QUICKSTART.md").read_text(encoding="utf-8"))
    line_start = quickstart.index("`--self-test`")
    line = quickstart[line_start : line_start + 480]
    assert "pytest" in line, line
    assert "current folder" in line, line
    assert "not a check of RACT" in line, line
    assert "internal test suite" not in line, line
    assert "`sandbox.strict` is on" in line, line
    assert "pytest exit 5" in line, line


def test_flags_table_cell_ends_with_a_period() -> None:
    flags = (REPO / "docs" / "FLAGS.md").read_text(encoding="utf-8")
    row = next(r for r in flags.splitlines() if r.startswith("| `--self-test`"))
    assert "sandbox.strict" in row and "pytest exit 5" in row, row
    assert row.rstrip().endswith(". |"), row
