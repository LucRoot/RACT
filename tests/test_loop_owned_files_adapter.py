"""A loop may change a file it created in an earlier iteration of the same run.

The project is a git repository with only a README committed. Iteration 1 creates
src/pkg/__init__.py through the substrate. Iteration 2 (a later milestone of the
same loop run) must be able to change that file: it is the loop's own work, and
the earlier version is saved first.

Two protections stay as they are and must stay green: a file from a resumed run
(a new process reading an existing .ract) is protected, and a user's own untracked
file that the loop did not make is protected.

The loop keeps one record of the files its iterations added for the whole
loop run (``remember_loop_files``); without it, as in a resumed run, the apply
refuses iteration 2's change with "is yours and untracked, so git has no copy
to restore it from".
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ract.executor.substrate_adapter import run_via_substrate
from ract.harness import Harness
from ract.manager import Plan, Step
from tests.test_substrate_adapter import (
    _FakeAdapter,
    _FakeRouter,
    _write_config,
)

INIT = "src/pkg/__init__.py"


def _init_repo_with_only_a_readme(root: Path) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
    }
    for cmd in (
        ["git", "init", "-q", "-b", "main"],
        ["git", "config", "user.email", "t@t"],
        ["git", "config", "user.name", "t"],
        ["git", "config", "commit.gpgsign", "false"],
    ):
        subprocess.run(cmd, cwd=root, check=True, capture_output=True, env=env)
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    subprocess.run(
        ["git", "add", "-A"], cwd=root, check=True, capture_output=True, env=env
    )
    subprocess.run(
        ["git", "commit", "-q", "-m", "readme"],
        cwd=root,
        check=True,
        capture_output=True,
        env=env,
    )


def _harness(root: Path, content: str):
    _write_config(root)
    h_rooted = Harness.from_config_path(root / "ract.yaml")
    assert h_rooted.is_ok(), h_rooted.error
    harness = h_rooted.unwrap()
    harness.executor.router = _FakeRouter(_FakeAdapter(response_content=content))
    return harness


def _plan(artifact: str) -> Plan:
    return Plan(
        assumption="milestone step",
        confidence=0.9,
        steps=[
            Step(
                action=f"write {artifact}",
                provider_hint="chat",
                expected_artifact=artifact,
            )
        ],
    )


def test_a_later_iteration_may_change_a_file_the_loop_created(tmp_path: Path) -> None:
    from ract.executor.substrate_adapter import remember_loop_files

    _init_repo_with_only_a_readme(tmp_path)
    # The loop holds one record of the files its iterations added for the
    # whole loop run, and every turn of the run is made inside it.
    loop_added: dict[str, str] = {}
    with remember_loop_files(loop_added):
        first = run_via_substrate(
            _harness(tmp_path, "VERSION = 1\n"), "milestone one", _plan(INIT)
        )
    assert first.is_ok(), first.error
    assert (tmp_path / INIT).read_text(encoding="utf-8") == "VERSION = 1\n"
    assert INIT in loop_added

    # The same loop run, the next milestone: the file is the loop's own work.
    with remember_loop_files(loop_added):
        second = run_via_substrate(
            _harness(tmp_path, "VERSION = 2\n"), "milestone two", _plan(INIT)
        )
    assert second.is_ok(), second.error
    assert (tmp_path / INIT).read_text(encoding="utf-8") == "VERSION = 2\n"


def test_undo_brings_back_what_the_earlier_iteration_wrote(tmp_path: Path) -> None:
    from ract import undo_backup
    from ract.executor.substrate_adapter import remember_loop_files

    _init_repo_with_only_a_readme(tmp_path)
    loop_added: dict[str, str] = {}
    with remember_loop_files(loop_added):
        run_via_substrate(
            _harness(tmp_path, "VERSION = 1\n"), "milestone one", _plan(INIT)
        )
        with undo_backup.turn(tmp_path):
            second = run_via_substrate(
                _harness(tmp_path, "VERSION = 2\n"), "milestone two", _plan(INIT)
            )
    assert second.is_ok(), second.error
    undo_backup.undo(tmp_path)
    assert (tmp_path / INIT).read_text(encoding="utf-8") == "VERSION = 1\n"


def test_a_file_the_user_put_in_place_of_the_loops_stays_protected(
    tmp_path: Path,
) -> None:
    from ract.executor.substrate_adapter import remember_loop_files

    _init_repo_with_only_a_readme(tmp_path)
    loop_added: dict[str, str] = {}
    with remember_loop_files(loop_added):
        run_via_substrate(
            _harness(tmp_path, "VERSION = 1\n"), "milestone one", _plan(INIT)
        )
    # Between iterations the user replaces the loop's file with their own.
    (tmp_path / INIT).unlink()
    (tmp_path / INIT).write_text("MINE = True\n", encoding="utf-8")
    with remember_loop_files(loop_added):
        second = run_via_substrate(
            _harness(tmp_path, "VERSION = 2\n"), "milestone two", _plan(INIT)
        )
    assert not second.is_ok(), "the user's own file must not be overwritten"
    assert "untracked" in (second.error or ""), second.error
    assert (tmp_path / INIT).read_text(encoding="utf-8") == "MINE = True\n"


def test_a_resumed_run_keeps_protection_for_a_file_it_did_not_make(
    tmp_path: Path,
) -> None:
    _init_repo_with_only_a_readme(tmp_path)
    run_via_substrate(_harness(tmp_path, "VERSION = 1\n"), "milestone one", _plan(INIT))

    # A new process reading the saved state: nothing carries over from the first run.
    resumed = run_via_substrate(
        _harness(tmp_path, "VERSION = 2\n"), "resumed", _plan(INIT)
    )
    assert not resumed.is_ok(), "a resumed run must not change a file it did not make"
    assert "untracked" in (resumed.error or ""), resumed.error


def test_a_users_own_untracked_file_stays_protected(tmp_path: Path) -> None:
    _init_repo_with_only_a_readme(tmp_path)
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "mine.txt").write_text("my own notes\n", encoding="utf-8")

    result = run_via_substrate(
        _harness(tmp_path, "changed\n"), "touch notes", _plan("notes/mine.txt")
    )
    assert not result.is_ok(), (
        "a file the user made and did not commit must not be changed"
    )
    assert (tmp_path / "notes" / "mine.txt").read_text(
        encoding="utf-8"
    ) == "my own notes\n"
