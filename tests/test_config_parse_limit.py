"""The repository config parse limit counts a loaded machine's wait (FT-18).

The parse runs in a child process, whose processing time cannot be read on
every platform, so the limit is a wall-clock wait of 30 s. A slow parse stub
stands in for a busy machine: it answers after a simulated wait, or is
stopped when that wait passes the limit it was given.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from ract import bounded_parse, trust


def _slow(wait: float, calls: list[float]) -> Any:
    """A stand-in for subprocess.run that takes *wait* seconds of wall time."""

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        limit = kwargs["timeout"]
        calls.append(limit)
        if wait > limit:
            raise subprocess.TimeoutExpired(argv, limit)
        out = json.dumps({"data": {"project": {"name": "demo"}}}).encode()
        return subprocess.CompletedProcess(argv, 0, out, b"")

    return run


def _config(tmp_path: Path) -> Path:
    path = tmp_path / "ract.yaml"
    path.write_text("project:\n  name: demo\n", encoding="utf-8")
    return path


def test_a_parse_slow_in_wall_time_is_accepted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[float] = []
    monkeypatch.setattr(bounded_parse.subprocess, "run", _slow(7.0, calls))
    data, refusal = trust.load_config_file(_config(tmp_path))
    assert refusal is None
    assert data == {"project": {"name": "demo"}}
    assert calls == [bounded_parse.CONFIG_PARSE_SECONDS]


def test_a_parse_over_the_limit_is_refused_and_says_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bounded_parse.subprocess, "run", _slow(31.0, []))
    data, refusal = trust.load_config_file(_config(tmp_path))
    assert data == {}
    assert refusal is not None
    assert "the parse ran past 30 s and was stopped" in refusal


def test_an_over_limit_parse_loads_no_extensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bounded_parse.subprocess, "run", _slow(31.0, []))
    root = tmp_path
    _config(root)
    items = trust.trust_items(root, config_path=root / "ract.yaml")
    assert trust.refused_items(items)


def test_the_size_limit_and_the_ship_gate_limit_are_unchanged() -> None:
    assert bounded_parse.PARSE_SECONDS == 5.0
    assert bounded_parse.CONFIG_PARSE_SECONDS == 30.0
