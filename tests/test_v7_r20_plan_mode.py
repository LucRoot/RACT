"""V7-R20: plan mode and the approval of a plan.

What holds today: plan mode never asks; an approval is a record in the user
state folder, keyed by the plan's hash, so a file planted in the repository
cannot approve a plan, and an approval survives a new process. Plan mode
sends each turn as a dry run: the turn is planned and no step is run, so a
plan mode turn changes no source file. It does not scope writes to a plans
folder; no step runs at all.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from ract import plan_approval_store
from ract.harness import Harness
from ract.manager import Plan
from ract.plan_gate import approval_needed
from ract.ract_runner import run_ract
from ract.rooted import Rooted
from tests.test_plan_gate import _steps
from tests.test_ract_runner import _write_config
from tests.test_repl import _session
from tests.test_session_turn import _repo as _workspace


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "state"
    home.mkdir()
    for key in (
        "LOCALAPPDATA",
        "APPDATA",
        "HOME",
        "USERPROFILE",
        "XDG_STATE_HOME",
        "XDG_CONFIG_HOME",
    ):
        monkeypatch.setenv(key, str(home))
    return home


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "ract.yaml").write_text("name: sample\n", encoding="utf-8")
    return root


def test_plan_mode_never_asks(state: Path) -> None:
    assert approval_needed(_steps(3), mode="plan") is False


def test_the_approval_store_is_in_the_state_folder_not_the_repository(
    state: Path, tmp_path: Path
) -> None:
    root = _repo(tmp_path)
    path = plan_approval_store.approvals_path(root, "session-one")
    assert state in path.parents
    assert root not in path.parents


def test_a_planted_approval_in_the_repository_is_not_read(
    state: Path, tmp_path: Path
) -> None:
    root = _repo(tmp_path)
    planted = root / ".ract" / "approvals" / "session-one.json"
    planted.parent.mkdir(parents=True)
    planted.write_text(json.dumps({"abc": []}), encoding="utf-8")
    assert plan_approval_store.load(root, "session-one") == {}


def test_an_approval_survives_a_new_process(state: Path, tmp_path: Path) -> None:
    root = _repo(tmp_path)
    plan_approval_store.remember(root, "session-one", "a" * 64, [2])
    # A new process reads the same state folder: the approval is still there.
    assert plan_approval_store.load(root, "session-one") == {"a" * 64: [2]}


def test_plan_mode_sends_each_turn_as_a_dry_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    session, _, _ = _session()
    session.handle("/mode plan")
    assert session.state.dry_run is True
    argv = session.build_run_argv("fix add")
    assert "--dry-run" in argv
    assert "--auto" not in argv and "--ask" not in argv


def test_a_dry_run_turn_plans_and_runs_no_step(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    plan = Plan(assumption="a plan", confidence=0.9, steps=_steps(2))
    harness = MagicMock(spec=Harness)
    harness.planner = MagicMock()
    harness.planner.plan.return_value = Rooted(
        value=plan, assumption="planned", confidence=0.9
    )
    with patch(
        "ract.ract_runner.Harness.from_config_path",
        return_value=Rooted(value=harness, assumption="loaded", confidence=1.0),
    ):
        result = run_ract(config_path, "fix add", dry_run=True)
    assert isinstance(result.unwrap(), Plan)
    harness.planner.plan.assert_called_once()
    harness.run.assert_not_called()


def test_a_real_plan_mode_turn_changes_no_source_file(
    state: Path, tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = _workspace(tmp_path, server.base_url)
    before = {p: p.read_bytes() for p in (ws / "src").rglob("*") if p.is_file()}
    run_ract(ws / "ract.yaml", "fix add", dry_run=True)
    after = {p: p.read_bytes() for p in (ws / "src").rglob("*") if p.is_file()}
    assert after == before
