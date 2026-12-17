"""FT-05: setup says how to let RACT run the project's tests, and it says it once.

A headless setup never asks the grant question (the interactive offer does, at a
terminal), so its closing lines must say how to run the guided grant later. The
line goes before the closing ``Next:`` line, which stays the last line.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from ract.setup import wizard
from tests.setup.test_wizard import SERVER, _io


def _git_init(directory: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=directory, check=True)


def test_a_headless_setup_names_the_guided_grant_before_the_next_line(
    tmp_path: Path,
) -> None:
    _git_init(tmp_path)
    io, said, _asked = _io([], [SERVER])

    code = wizard.run(tmp_path, interactive=False, io=io)

    assert code == 0
    lines = "\n".join(said).splitlines()
    grant = [i for i, line in enumerate(lines) if "ract policy init --guided" in line]
    assert grant, "the grant line is missing from a headless setup"
    assert "asks you, at this terminal, once" in lines[grant[0]], lines[grant[0]]
    assert lines[-1].startswith("Next: run `ract`"), lines[-1]
    assert grant[0] < len(lines) - 1
