"""Tests for the ract skills install --dry-run CLI flag."""

from __future__ import annotations


import os
import subprocess
import sys

from tests.person_terminal import run_as_person


def test_cli_skills_install_dry_run_does_not_write(tmp_path):
    # Run from tmp_path so the default SkillRegistry uses it as base_dir.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "skills",
            "install",
            "library-refactor",
            "--dry-run",
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(tmp_path),
    )
    assert result.returncode == 0, result.stderr
    assert "library-refactor" in result.stdout
    assert not (tmp_path / "skills" / "library-refactor.json").exists()


def test_cli_skills_install_without_dry_run_writes_file(tmp_path):
    result = run_as_person(
        tmp_path, dict(os.environ), "skills", "install", "library-refactor"
    )
    assert result.returncode == 0, result.stderr
    # B-10skills: the install must land where the harness reads,
    # <project>/.ract/skills/, not <project>/skills/.
    assert (tmp_path / ".ract" / "skills" / "library-refactor.json").is_file()
    assert not (tmp_path / "skills" / "library-refactor.json").exists()


# RACT v0.7.1 - Evidence and Replay
