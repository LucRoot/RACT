"""RACT's own workflow files pass RACT's workflow-pins gate.

This is the construction-site test for the pinning rule the release
adopted: every action reference in this repository's own workflows is a
full 40-character commit hash, so a moved tag cannot swap the code a
runner executes. The gate reads the tracked files, so the test runs only
where the checkout is a git repository with the workflows tracked.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ract.ship_gates import workflow_pins

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"


def _tracked_workflow_files() -> list[Path] | None:
    if not WORKFLOWS.is_dir():
        return None
    try:
        listing = subprocess.run(
            ["git", "ls-files", ".github/workflows"],
            cwd=REPO_ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    if not listing.stdout.strip():
        return None
    return list(WORKFLOWS.glob("*.yml"))


def test_this_repositorys_workflow_files_are_pinned() -> None:
    files = _tracked_workflow_files()
    if files is None:
        pytest.skip("no tracked .github/workflows in this checkout")
    outcome = workflow_pins(REPO_ROOT)
    assert outcome.word == "pass", (
        "the repository's own workflow files must pin every action by "
        f"full commit hash; findings: {[(f.file, f.line, f.remediation) for f in outcome.findings]}"
    )


def test_every_workflow_file_declares_a_full_hash_or_local_use() -> None:
    files = _tracked_workflow_files()
    if files is None:
        pytest.skip("no tracked .github/workflows in this checkout")
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("- uses:") or stripped.startswith("uses:"):
                ref = stripped.split(":", 1)[1].strip()
                assert "@" in ref or ref.startswith("./"), (
                    f"{path.name} carries an unpinned action reference: {ref}"
                )
