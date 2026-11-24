"""Protected files and the locked check, third reading: simpler and decisive.

Held-out checks must be untracked and ignored by git, so a step's worktree
and its object store never hold them. The check copy always takes them from
the project. A process the model's command starts never outlives it. The
harness's acceptance check decides the step: a failure fails it, and a
check that did not run leaves it unverified. Only the harness's own runs
count for the turn's verification.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from ract import check_copy, held_out
from ract.executor.steps import Executor
from tests.test_j4_named_test_runs import _grant
from tests.test_step_run_tests import env  # noqa: F401  (fixture)
from tests.test_v7_r11_evidence_receipts import _finished
from tests.test_v7_r11_evidence_receipts import _turn as _r11_turn
from tests.test_v7_r11_evidence_receipts import _workspace as _r11_workspace

SECRET = "SECRET_EXPECTED = 42\n"
FAILED_RUN = {"exit_code": 1, "stdout": "===== 1 failed in 0.01s ====="}
PASSED_RUN = {"exit_code": 0, "stdout": ".\n1 passed in 0.21s\n"}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=root,
        capture_output=True,
        text=True,
        timeout=60,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        },
    )


def _repo(tmp_path: Path, *, track: bool) -> Path:
    """A repository whose ract.yaml holds out tests/held."""
    root = tmp_path / "repo"
    (root / "tests" / "held").mkdir(parents=True)
    (root / "src.py").write_text("x = 1\n", encoding="utf-8")
    (root / "tests" / "held" / "test_h.py").write_text(SECRET, encoding="utf-8")
    (root / "ract.yaml").write_text(
        "verify:\n  held_out: [tests/held]\n", encoding="utf-8"
    )
    if not track:
        (root / ".gitignore").write_text("tests/held/\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "start")
    return root


# ------------------------------------------- held-out checks are untracked


def test_a_tracked_held_out_check_refuses_the_run(tmp_path: Path) -> None:
    from ract.executor.worktree import WorktreeError, WorktreeManager

    root = _repo(tmp_path, track=True)
    with pytest.raises(held_out.HeldOutConfigError, match="untrack"):
        held_out.require_untracked(root)
    with pytest.raises(WorktreeError, match="untrack"):
        WorktreeManager(root).create(b"\x01" * 16, "HEAD")


def test_an_untracked_held_out_check_is_not_in_the_step_or_its_git(
    tmp_path: Path,
) -> None:
    from ract.executor.worktree import WorktreeManager, snapshot_working_tree

    root = _repo(tmp_path, track=False)
    held_out.require_untracked(root)
    tree = WorktreeManager(root).create(b"\x02" * 16, snapshot_working_tree(root))
    wt = tree.path
    assert not (wt / "tests" / "held" / "test_h.py").exists()
    assert _git(wt, "show", "HEAD:tests/held/test_h.py").returncode != 0
    blob = _git(root, "hash-object", "tests/held/test_h.py").stdout.strip()
    assert _git(wt, "cat-file", "-e", blob).returncode != 0


def test_a_held_out_check_ignored_by_git_but_not_listed_refuses(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, track=False)
    (root / ".gitignore").write_text("", encoding="utf-8")
    with pytest.raises(held_out.HeldOutConfigError, match="ignore"):
        held_out.require_untracked(root)


# ------------------------------------------------- planted held-out files


def test_a_planted_held_out_file_never_replaces_the_real_one(
    tmp_path: Path,
) -> None:
    project = _repo(tmp_path, track=False)
    step = tmp_path / "step"
    (step / "tests" / "held").mkdir(parents=True)
    (step / "tests" / "held" / "test_h.py").write_text(
        "def test_h():\n    pass\n", encoding="utf-8"
    )
    (step / "tests" / "held" / "extra.py").write_text("x = 1\n", encoding="utf-8")
    with check_copy.snapshot(step, "t", held_from=project) as copy:
        assert copy.path is not None, copy.reason
        held = copy.path / "tests" / "held"
        assert (held / "test_h.py").read_text(encoding="utf-8") == SECRET
        assert not (held / "extra.py").exists()


def test_a_file_the_step_puts_under_a_held_out_path_fails_it(tmp_path: Path) -> None:
    project = _repo(tmp_path, track=False)
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = project
    executor.in_step_worktree = True
    held = Executor._held_out_planted(executor, 0)
    assert held is not None and "tests/held" in (held.error or "")
    executor.in_step_worktree = False  # the project itself holds them
    assert Executor._held_out_planted(executor, 0) is None


# ------------------------------------------ processes never outlive a run


CHILD = (
    "import subprocess, sys\n"
    "subprocess.Popen([sys.executable, '-c', "
    "'import time, pathlib, sys; time.sleep(4); "
    'pathlib.Path(sys.argv[1]).write_text("alive")\', sys.argv[1]], '
    "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, "
    "stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "
    "'DETACHED_PROCESS', 0))\n"
)


def test_a_process_a_command_starts_is_stopped_when_it_ends(tmp_path: Path) -> None:
    from ract.tools.command import ProcessRunner

    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    marker = tmp_path / "alive.txt"
    raw = ProcessRunner().run(
        [sys.executable, str(script), str(marker)],
        cwd=tmp_path,
        env=dict(os.environ),
        timeout_s=30,
    )
    assert raw.exit_code == 0
    time.sleep(6)
    assert not marker.exists(), "a process outlived its command"
    assert raw.outlived == ""
    assert any("left running" in note for note in raw.notes), raw.notes


def test_a_process_that_outlived_its_command_fails_the_step(tmp_path: Path) -> None:
    executor: Any = Executor.__new__(Executor)
    executor.project_dir = tmp_path
    executor.tier_2_approver = None
    run = SimpleNamespace(
        changed_files=[], changes_unknown="", outlived="1 process is still running"
    )
    held = Executor._hold_command_changes(executor, 0, [run])
    assert held is not None and "outlived" in (held.error or "")


# ------------------------------------------- the acceptance check decides


def test_a_failing_acceptance_check_fails_the_step(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _r11_workspace(tmp_path, fake_model_server, "Fixed add().")
    _grant(ws)
    before = (ws / "src" / "calc.py").read_bytes()
    events, runner, _asked = _r11_turn(ws, monkeypatch, [FAILED_RUN], ["y"])

    assert len(runner.calls) == 1
    finished = _finished(events)
    assert finished["outcome"] != "done", finished
    assert (ws / "src" / "calc.py").read_bytes() == before
    errors = " ".join(
        str(e.data.get("message", "")) for e in events if e.kind == "error.surfaced"
    )
    assert "acceptance check failed" in errors


def test_a_declined_acceptance_check_leaves_the_step_unverified(
    tmp_path: Path,
    fake_model_server: Any,
    monkeypatch: pytest.MonkeyPatch,
    env: None,  # noqa: F811
) -> None:
    ws = _r11_workspace(tmp_path, fake_model_server, "Fixed add().")
    _grant(ws)
    events, runner, _asked = _r11_turn(ws, monkeypatch, [PASSED_RUN], ["n", "y"])

    assert runner.calls == []
    not_run = [e.data for e in events if e.kind == "check.not_run"]
    assert len(not_run) == 1 and "declined" in not_run[0]["why"]
    verification = _finished(events)["verification"]
    assert verification["status"] != "verified"
    assert verification["steps_not_checked"][0]["step"] == "step 1"


def test_only_the_harness_runs_count_for_the_turn() -> None:
    from ract.session_turn import verification_record

    model = SimpleNamespace(
        runner="process",
        argv=["pytest"],
        exit_code=0,
        killed_by=None,
        duration_ms=5,
        stdout="1 passed",
        checked_copy=False,
    )
    assert verification_record([model], [0], 0).result().status == "not-run"
    harness = SimpleNamespace(**{**vars(model), "checked_copy": True})
    assert verification_record([harness], [0], 0).result().status == "verified"
