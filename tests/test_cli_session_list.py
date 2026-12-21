"""Tests for the ract session list CLI verb."""

from __future__ import annotations


import json
import subprocess
import sys


def test_cli_session_list_shows_saved_sessions(tmp_path):
    store = tmp_path / "sessions"
    store.mkdir()
    (store / "session-abc.json").write_text(
        json.dumps({"intent": "test"}), encoding="utf-8"
    )

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "session",
            "list",
            "--store",
            str(store),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "session-abc" in result.stdout


def test_cli_session_list_empty_store(tmp_path):
    store = tmp_path / "sessions"
    store.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ract.cli",
            "session",
            "list",
            "--store",
            str(store),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "No sessions found" in result.stdout


# RACT v0.7.0 - Evidence and Replay
