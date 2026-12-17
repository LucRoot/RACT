"""FT-05: setup says how to let RACT run the project's tests, and only when it can.

A headless setup never asks the grant question (the interactive offer does, at a
terminal), so its closing lines must say how to run the guided grant later. The
line goes before the closing ``Next:`` line, which stays the last line. With no
test runner there is nothing to grant, so nothing is said; a grant file that
cannot be read points to the doctor, not to ``init``.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ract.setup import wizard
from tests.setup.test_wizard import SERVER, _io


def _git_init(directory: Path, *, runner: bool = True) -> None:
    subprocess.run(["git", "init", "-q"], cwd=directory, check=True)
    if runner:
        (directory / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")


def _headless(directory: Path) -> list[str]:
    io, said, _asked = _io([], [SERVER])
    assert wizard.run(directory, interactive=False, io=io) == 0
    return "\n".join(said).splitlines()


def test_a_headless_setup_names_the_guided_grant_before_the_next_line(
    tmp_path: Path,
) -> None:
    _git_init(tmp_path)
    lines = _headless(tmp_path)

    grant = [i for i, line in enumerate(lines) if "ract policy init --guided" in line]
    assert grant, "the grant line is missing from a headless setup"
    assert "asks you, at this terminal, once" in lines[grant[0]], lines[grant[0]]
    assert lines[-1].startswith("Next: run `ract`"), lines[-1]
    assert grant[0] < len(lines) - 1


def test_no_test_runner_means_no_grant_line(tmp_path: Path) -> None:
    _git_init(tmp_path, runner=False)
    lines = _headless(tmp_path)
    text = "\n".join(lines)
    assert "ract policy init" not in text, text
    assert "ract doctor --tier3" not in text, text


def test_an_unreadable_grant_file_points_to_the_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _git_init(tmp_path)

    def broken(_project: object) -> object:
        raise OSError("denied")

    monkeypatch.setattr("ract.policy.grant.load_grant", broken)
    text = "\n".join(_headless(tmp_path))
    assert "grant file cannot be read" in text, text
    assert "ract doctor --tier3" in text, text
    assert "ract policy init" not in text, text


def test_a_grant_that_exists_but_does_not_hold_points_to_the_doctor(
    tmp_path: Path,
) -> None:
    _git_init(tmp_path)
    (tmp_path / ".ract").mkdir()
    (tmp_path / ".ract" / "policy.yaml").write_text("x: 1\n", encoding="utf-8")
    text = "\n".join(_headless(tmp_path))
    assert "ract doctor --tier3" in text, text
    assert "ract policy init" not in text, text
