"""The committed walk-through captures are what the driver makes today.

tests/docs/walkthrough_captures.py makes the captures the trace, walk-through
and ship documents quote. This test makes them again into a temporary folder,
with the test server and a temporary state folder, and compares them with the
committed ones. A capture that no longer matches the code fails with the
command that rewrites it. It is marked slow: it makes two real runs and runs
the ship commands (a minute or two).
"""

from __future__ import annotations

import difflib
from pathlib import Path

import pytest

from tests.docs.walkthrough_captures import OUT, write_captures


@pytest.mark.slow
def test_the_committed_captures_match_a_fresh_run(tmp_path: Path) -> None:
    fresh = write_captures(tmp_path / "captures")
    assert [p.name for p in fresh] == ["trace_walkthrough.txt", "ship_walkthrough.txt"]
    for path in fresh:
        committed = (OUT / path.name).read_text(encoding="utf-8").replace("\r\n", "\n")
        made = path.read_text(encoding="utf-8")
        diff = "\n".join(
            difflib.unified_diff(
                committed.splitlines(),
                made.splitlines(),
                "committed",
                "fresh",
                lineterm="",
            )
        )
        # The generator stores each <tmp> path on one line and one separator
        # (join_path_folds), so nothing else is normalised here.
        assert made == committed, (
            f"{path.name} is stale: run python tests/docs/walkthrough_captures.py "
            f"--write\n{diff[:4000]}"
        )
