"""V7-41: the minimal profile edits and runs (v0.7 WP4), tests first.

Under ``--profile minimal`` the step agent loop is offered the smallest set that can edit and run: the read
tools, the edit and write tools, and run_tests. It is not offered git, delete, move, lint, build or the
other run tools. The standard profile is offered every registered tool, as before.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import ract.tools.command  # noqa: F401
import ract.tools.git_tools  # noqa: F401
import ract.tools.read  # noqa: F401
import ract.tools.web_tools  # noqa: F401
import ract.tools.write  # noqa: F401
from ract import tools as tool_layer
from ract.tools import loop as tool_loop

MINIMAL = frozenset(
    {
        "read_file",
        "list_dir",
        "glob",
        "grep",
        "edit_file",
        "write_file",
        "apply_patch",
        "run_tests",
    }
)


def _project_files(ws: Path) -> dict[str, bytes]:
    """Every file under the workspace except git's own data and RACT's config and state."""
    skipped = (".git", ".ract", "ract.yaml")
    return {
        str(path.relative_to(ws)): path.read_bytes()
        for path in sorted(ws.rglob("*"))
        if path.is_file()
        and not any(part in skipped for part in path.relative_to(ws).parts)
    }


def test_the_minimal_step_loop_offers_the_edit_and_run_set_only() -> None:
    offered = tool_loop.work_tools("minimal")
    assert set(offered) == set(MINIMAL)


def test_the_standard_step_loop_offers_every_registered_tool() -> None:
    assert set(tool_loop.work_tools("standard")) == set(tool_layer.REGISTRY)
    assert set(tool_loop.work_tools()) == set(tool_layer.REGISTRY)


def test_an_unknown_profile_is_refused_by_the_step_loop() -> None:
    with pytest.raises(ValueError, match="profile"):
        tool_loop.work_tools("everything")


def test_no_minimal_tool_is_a_git_or_network_or_delete_tool() -> None:
    forbidden = [
        name
        for name in MINIMAL
        if name.startswith(("git_", "web_")) or name.startswith("delete")
    ]
    assert not forbidden, forbidden


def test_minimal_run_keeps_the_edit_guard_and_stops_safely(
    tmp_path: Path, fake_model_server
) -> None:  # noqa: ANN001
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    from tests.test_session_turn import _repo  # noqa: PLC0415

    server = fake_model_server("j4_fix_test")
    ws = _repo(tmp_path, server.base_url)
    # The step agent loop is off unless the project turns it on (agent.step_tools).
    config = ws / "ract.yaml"
    config.write_text(
        config.read_text(encoding="utf-8") + "agent:\n  step_tools: true\n",
        encoding="utf-8",
    )
    before = _project_files(ws)
    state = tmp_path / "state"
    state.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE"):
        env[key] = str(state)
    env["PYTHONPATH"] = str(Path(tool_layer.__file__).resolve().parents[2])
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "-p",
            "fix the failing test",
            "--profile",
            "minimal",
            "--accept-edits",
        ],
        cwd=ws,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
    )
    assert result.returncode == 0, result.stderr
    # The scenario's edit carries a placeholder digest; the schema refuses it, so no file changes.
    assert _project_files(ws) == before, "a refused edit changed a project file"
    assert "expected_digest" in result.stderr, "the stale-digest refusal did not show"
    assert len(server.requests) >= 2, (
        "the minimal run did not reach the edit and run steps"
    )
