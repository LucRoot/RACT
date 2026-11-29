"""`ract run --mode git` is refused before the run does anything.

A run asked for git mode in a project whose ract.yaml does not enable it (or
that is not a git repository) used to plan, write its files and only then
fail at the commit. The refusal now comes first: no model request, no file
written, the configuration exit code.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from tests.ux import run_baseline as rb

_IDENTITY = ["-c", "user.name=d", "-c", "user.email=d@example.invalid"]


_GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "d",
    "GIT_AUTHOR_EMAIL": "d@example.invalid",
    "GIT_COMMITTER_NAME": "d",
    "GIT_COMMITTER_EMAIL": "d@example.invalid",
}


def _ract(ws: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    env.update(_GIT_IDENTITY)
    env["NO_COLOR"] = "1"
    env["COLUMNS"] = "200"
    return subprocess.run(
        [sys.executable, "-m", "ract.cli", *args],
        cwd=ws,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=240,
        env=env,
        stdin=subprocess.DEVNULL,
    )


def _tree(ws: Path) -> dict[str, str]:
    """Every file under *ws* (the .git folder too) and its content hash."""
    out: dict[str, str] = {}
    for path in sorted(ws.rglob("*")):
        if path.is_file():
            rel = path.relative_to(ws).as_posix()
            out[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _commit_all(ws: Path) -> None:
    subprocess.run(["git", "add", "-A"], cwd=ws, check=True, capture_output=True)
    subprocess.run(
        ["git", *_IDENTITY, "commit", "-q", "-m", "config"],
        cwd=ws,
        check=True,
        capture_output=True,
    )


def _refused(result: subprocess.CompletedProcess[str], words: str) -> None:
    out = " ".join((result.stdout + result.stderr).split())
    assert result.returncode == 2, result.stdout + result.stderr
    assert words in out, out
    # Refused before the run: no trace was opened, so none is named.
    assert "ract trace" not in out, out


def test_git_mode_not_enabled_is_refused_before_anything(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = rb._workspace(tmp_path, "ws", git=True, files=rb.CALC_FILES)
    rb._configure(ws, server.base_url, "fake-coder")
    _commit_all(ws)
    before = _tree(ws)

    result = _ract(
        ws,
        "run",
        "--config",
        "ract.yaml",
        "--yolo",
        "--mode",
        "git",
        "tests/test_calc.py::test_add fails, fix it",
    )

    _refused(result, "git_mode: true")
    assert server.requests == []
    assert _tree(ws) == before


def test_git_mode_outside_a_repository_is_refused_before_anything(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = rb._workspace(tmp_path, "ws", git=False, files=rb.CALC_FILES)
    rb._configure(ws, server.base_url, "fake-coder")
    with (ws / "ract.yaml").open("a", encoding="utf-8") as fh:
        fh.write("git_mode: true\n")
    before = _tree(ws)

    result = _ract(
        ws,
        "run",
        "--config",
        "ract.yaml",
        "--yolo",
        "--mode",
        "git",
        "tests/test_calc.py::test_add fails, fix it",
    )

    _refused(result, "git repository")
    assert server.requests == []
    assert _tree(ws) == before


def test_git_mode_enabled_runs_and_commits(
    tmp_path: Path, fake_model_server: Any
) -> None:
    server = fake_model_server("baseline_j4_today")
    ws = rb._workspace(tmp_path, "ws", git=True, files=rb.CALC_FILES)
    rb._configure(ws, server.base_url, "fake-coder")
    with (ws / "ract.yaml").open("a", encoding="utf-8") as fh:
        fh.write("git_mode: true\n")
    _commit_all(ws)

    result = _ract(
        ws,
        "run",
        "--config",
        "ract.yaml",
        "--yolo",
        "--mode",
        "git",
        "tests/test_calc.py::test_add fails, fix it",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert server.requests
    assert "return a + b" in (ws / "src" / "calc.py").read_text(encoding="utf-8")
    subject = subprocess.run(
        ["git", "log", "-1", "--format=%s"],
        cwd=ws,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert subject.startswith("RACT:"), subject
    status = subprocess.run(
        ["git", "status", "--porcelain", "--", "src/calc.py"],
        cwd=ws,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert status == "", status


def test_loop_with_git_mode_is_refused(tmp_path: Path, fake_model_server: Any) -> None:
    # The loop builds its own harness and would ignore git mode silently.
    server = fake_model_server("baseline_j4_today")
    ws = rb._workspace(tmp_path, "ws", git=True, files=rb.CALC_FILES)
    rb._configure(ws, server.base_url, "fake-coder")
    with (ws / "ract.yaml").open("a", encoding="utf-8") as fh:
        fh.write("git_mode: true\n")
    _commit_all(ws)
    before = _tree(ws)

    result = _ract(
        ws,
        "run",
        "--config",
        "ract.yaml",
        "--yolo",
        "--loop",
        "--mode",
        "git",
        "tests/test_calc.py::test_add fails, fix it",
    )

    assert result.returncode == 2, result.stdout + result.stderr
    assert "--loop and --mode git" in result.stderr
    assert server.requests == []
    assert _tree(ws) == before
