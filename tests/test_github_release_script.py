"""Tests for the GitHub release helper script."""

from __future__ import annotations


import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

from github_release import (  # type: ignore[import-not-found]
    _bump_version,
    _read_version,
    _update_changelog,
    _working_tree_is_clean,
    _write_version,
    main,
)


def test_bump_version_patch():
    assert _bump_version("0.1.0", "patch") == "0.1.1"


def test_bump_version_minor():
    assert _bump_version("0.1.0", "minor") == "0.2.0"


def test_bump_version_major():
    assert _bump_version("1.2.3", "major") == "2.0.0"


def test_bump_version_rejects_non_semver():
    with pytest.raises(SystemExit):
        _bump_version("0.1.0-alpha", "patch")


def test_read_version(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('version = "0.2.0"\n', encoding="utf-8")
    assert _read_version(tmp_path) == "0.2.0"


def test_read_version_missing_file(tmp_path):
    with pytest.raises(SystemExit):
        _read_version(tmp_path)


def test_write_version(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nversion = "0.1.0"\n', encoding="utf-8")
    _write_version(tmp_path, "0.1.1")
    assert 'version = "0.1.1"' in pyproject.read_text(encoding="utf-8")


def test_update_changelog_prepends_section(tmp_path):
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text("# Changelog\n\n## [0.1.0]\n- init\n", encoding="utf-8")
    _update_changelog(tmp_path, "0.1.1", "Bug fixes")
    text = changelog.read_text(encoding="utf-8")
    assert "## [0.1.1]" in text
    assert "Bug fixes" in text
    assert "## [0.1.0]" in text


def test_working_tree_is_clean(tmp_path):
    with patch("github_release._run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="")
        assert _working_tree_is_clean(tmp_path) is True


def test_working_tree_is_dirty(tmp_path):
    with patch("github_release._run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout=" M file.py\n")
        assert _working_tree_is_clean(tmp_path) is False


def test_main_dry_run_prints_and_exits(tmp_path, capsys):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('version = "0.1.0"\n', encoding="utf-8")
    assert main(["--project-dir", str(tmp_path), "--dry-run"]) == 0
    captured = capsys.readouterr()
    assert "current version: 0.1.0" in captured.out
    assert "dry run" in captured.out


def test_main_refuses_version_and_bump_together(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('version = "0.1.0"\n', encoding="utf-8")
    with pytest.raises(SystemExit):
        main(["--project-dir", str(tmp_path), "--version", "0.2.0", "--bump", "minor"])


def _nothing_may_run(monkeypatch):
    """Any process start or network call in the script fails the test."""
    import socket
    import subprocess

    import github_release

    def boom(*_a, **_k):
        raise AssertionError("the script started a process or opened a socket")

    monkeypatch.setattr(github_release, "_run", boom)
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket.socket, "connect", boom)


def _project(tmp_path):
    (tmp_path / "pyproject.toml").write_text('version = "0.1.0"\n', encoding="utf-8")
    return ["--project-dir", str(tmp_path), "--version", "0.2.0"]


def test_the_script_refuses_when_the_run_marker_is_set(
    tmp_path, monkeypatch, capsys
):
    _nothing_may_run(monkeypatch)
    monkeypatch.setenv("RACT_RUN_ID", "RUN-COMMAND")
    monkeypatch.setattr("ract.terminal_gate.stream_is_console", lambda _s: True)
    assert main(_project(tmp_path)) == 2
    assert "needs a person at a terminal" in capsys.readouterr().err
    assert 'version = "0.1.0"' in (tmp_path / "pyproject.toml").read_text("utf-8")


def test_the_script_refuses_when_stdin_and_stdout_are_not_a_console(
    tmp_path, monkeypatch, capsys
):
    _nothing_may_run(monkeypatch)
    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr("ract.terminal_gate.stream_is_console", lambda _s: False)
    assert main(_project(tmp_path)) == 2
    assert "needs a person at a terminal" in capsys.readouterr().err
    assert not (tmp_path / "CHANGELOG.md").exists()


def test_the_script_goes_past_the_gate_for_a_person(tmp_path, monkeypatch):
    import github_release

    monkeypatch.delenv("RACT_RUN_ID", raising=False)
    monkeypatch.setattr("ract.terminal_gate.stream_is_console", lambda _s: True)
    monkeypatch.setattr("ract.turn_context.has_reporter", lambda: False)

    class PastTheGate(Exception):
        pass

    def stop(*_a, **_k):
        raise PastTheGate

    # The first thing after the gate; nothing after it runs.
    monkeypatch.setattr(github_release, "_read_version", stop)
    with pytest.raises(PastTheGate):
        main(_project(tmp_path))


def test_a_dry_run_needs_no_terminal(tmp_path, monkeypatch):
    _nothing_may_run(monkeypatch)
    monkeypatch.setattr("ract.terminal_gate.stream_is_console", lambda _s: False)
    assert main([*_project(tmp_path), "--dry-run"]) == 0


# RACT 0.1.1 - Trust and Tooling
