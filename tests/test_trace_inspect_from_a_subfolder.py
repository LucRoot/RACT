"""``ract trace inspect`` finds a run from a subfolder of its repository.

The repository is the current folder or the nearest one above it with a
ract.yaml, the same lookup ``ract trace verify``, ``replay`` and ``ract eval
compare`` use; inspect used the current folder only.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_v7_12_trace_inspect import RUN_ID, _ract  # noqa: E402


def _workspace_with_a_run(tmp_path: Path) -> Path:
    from ract.trace import sink
    from ract.trace.run_trace import run_trace

    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    with run_trace(ws, RUN_ID):
        sink.emit("prompt.sent", {"n": 1})
        sink.emit("run.completed", {"reason": "done"})
    return ws


def test_inspect_finds_the_run_from_a_subfolder(tmp_path: Path) -> None:
    ws = _workspace_with_a_run(tmp_path)
    result = _ract(ws / "src", "inspect", RUN_ID)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "halt: done" in result.stdout


def test_inspect_from_a_subfolder_finds_what_verify_finds(tmp_path: Path) -> None:
    ws = _workspace_with_a_run(tmp_path)
    verify = _ract(ws / "src", "verify", RUN_ID)
    inspect = _ract(ws / "src", "inspect", RUN_ID)
    assert verify.returncode == 0, verify.stdout + verify.stderr
    assert inspect.returncode == 0, inspect.stdout + inspect.stderr


def test_inspect_from_the_repository_root_still_works(tmp_path: Path) -> None:
    ws = _workspace_with_a_run(tmp_path)
    result = _ract(ws, "inspect", RUN_ID)
    assert result.returncode == 0, result.stdout + result.stderr
