"""Tests for the ract doctor --json CLI flag."""

from __future__ import annotations


import json
import subprocess
import sys


def test_cli_doctor_json_returns_valid_checks():
    result = subprocess.run(
        [sys.executable, "-m", "ract.cli", "doctor", "--json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert "passed" in data
    assert "checks" in data
    assert any(check.get("check") == "config_exists" for check in data["checks"])


# RACT v0.7.0 - Evidence and Replay
