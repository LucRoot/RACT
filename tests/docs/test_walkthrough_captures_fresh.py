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
import re
from pathlib import Path

import pytest

from tests.docs.walkthrough_captures import OUT, write_captures


def _same_on_every_platform(text: str) -> str:
    """The capture with each <tmp> path on one separator and on one line.

    Where the screen folds a long path depends on the real temporary folder's
    length, so a fold inside or after a <tmp> path is joined, whitespace is
    collapsed and every backslash in such a path is a slash.
    """
    text = " ".join(text.split())
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"(<tmp>\S*[\\/]) (?=\S)", r"\1", text)
    return re.sub(r"<tmp>\S*", lambda m: m.group(0).replace("\\", "/"), text)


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
        assert _same_on_every_platform(made) == _same_on_every_platform(committed), (
            f"{path.name} is stale: run python tests/docs/walkthrough_captures.py "
            f"--write\n{diff[:4000]}"
        )
