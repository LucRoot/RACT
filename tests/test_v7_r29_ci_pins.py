"""V7-R29: the repository's own workflow files pin every action by full commit.

The ship gate ``workflow-pins`` is run on this repository as a test, and on a
temporary repository with an unpinned action, which must not pass.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from ract.ship_gates import workflow_pins

REPO = Path(__file__).resolve().parents[1]
PINNED = "actions/checkout@fbc6f3992d24b796d5a048ff273f7fcc4a7b6c09 # v5"
UNPINNED = "actions/checkout@v5"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, timeout=60
    )


def _repo_with_workflow(root: Path, uses: str) -> None:
    workflows = root / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "ci.yml").write_text(
        f"name: ci\non: push\njobs:\n  test:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: {uses}\n",
        encoding="utf-8",
    )
    _git(root, "init", "-q")
    _git(root, "add", ".github/workflows/ci.yml")


def _in_git_checkout(root: Path) -> bool:
    """True when ``root`` is inside a git work tree that git can read."""
    if shutil.which("git") is None:
        return False
    try:
        done = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


@pytest.mark.skipif(
    not _in_git_checkout(REPO),
    reason="the source tree is not a git checkout, so the gate gives not_run",
)
def test_the_repositorys_own_workflows_are_pinned() -> None:
    outcome = workflow_pins(REPO)
    assert outcome.word == "pass", outcome


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_an_unpinned_action_in_a_tracked_workflow_does_not_pass(tmp_path: Path) -> None:
    _repo_with_workflow(tmp_path, UNPINNED)
    outcome = workflow_pins(tmp_path)
    assert outcome.word != "pass", outcome
    assert len(outcome.findings) == 1


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_a_pinned_action_in_a_tracked_workflow_passes(tmp_path: Path) -> None:
    _repo_with_workflow(tmp_path, PINNED)
    outcome = workflow_pins(tmp_path)
    assert outcome.word == "pass", outcome
