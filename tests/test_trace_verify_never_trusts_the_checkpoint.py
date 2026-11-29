"""A warm ``ract trace verify`` never says VALID for events it did not re-check.

The ``<run>.verify.json`` checkpoint is only a cross-check: every verify walks
the whole chain, so an edit further back than the checkpoint's tail
spot-check window is caught, with or without a checkpoint that was forged to
match.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from ract.runtime import bind_run_id
from ract.trace.verify import _sidecar_path_for, verify_trace
from ract.trace.writer import JsonlEventWriter

RUN = "ab" * 16


def _write(path: Path, n: int) -> None:
    with bind_run_id(RUN):
        writer = JsonlEventWriter(path)
        for i in range(n):
            writer.emit("prompt.sent", {"i": i})
        writer.close()


def _edit_event(path: Path, index: int) -> None:
    lines = path.read_bytes().split(b"\n")
    # The same number of digits, so the file keeps its size and every later
    # offset: the edit a checkpoint's offset and tail window cannot see.
    before = lines[index]
    old = str(json.loads(before)["payload"]["i"])
    new = ("9" if old[0] != "9" else "8") * len(old)
    lines[index] = before.replace(f'"i":{old}'.encode(), f'"i":{new}'.encode(), 1)
    assert lines[index] != before and len(lines[index]) == len(before)
    path.write_bytes(b"\n".join(lines))


def test_an_edit_100_events_before_the_checkpoint_is_caught(tmp_path: Path) -> None:
    path = tmp_path / "events.jsonl"
    _write(path, 300)
    primed = verify_trace(path, run_id_hex=RUN)
    assert primed.status == "VALID"
    assert _sidecar_path_for(path, RUN).is_file()
    _edit_event(path, 300 - 100)
    warm = verify_trace(path, run_id_hex=RUN)
    assert warm.status == "TAMPERED", warm
    assert not warm.is_valid


def test_a_checkpoint_rewritten_to_match_does_not_hide_the_edit(tmp_path: Path) -> None:
    """An edit and a checkpoint rewritten after it (a later valid verify can
    not write one, so it is forged by copying the old one back)."""
    path = tmp_path / "events.jsonl"
    _write(path, 300)
    verify_trace(path, run_id_hex=RUN)
    sidecar = _sidecar_path_for(path, RUN)
    saved = sidecar.read_bytes()
    _edit_event(path, 50)
    sidecar.write_bytes(saved)
    assert verify_trace(path, run_id_hex=RUN).status == "TAMPERED"


def test_the_cli_warm_verify_does_not_exit_0(tmp_path: Path) -> None:
    from ract.trace.run_trace import run_trace

    state = tmp_path / "state"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("RACT_")}
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        env[key] = str(state)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "ract.yaml").write_text("project:\n  name: demo\n", encoding="utf-8")
    old = {k: os.environ.get(k) for k in ("LOCALAPPDATA", "XDG_STATE_HOME")}
    try:
        for key in old:
            os.environ[key] = str(state)
        from ract.trace import sink

        with run_trace(ws, RUN) as writer:
            for i in range(300):
                sink.emit("prompt.sent", {"i": i})
        events = writer.path
    finally:
        for key, value in old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def verify() -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "ract.cli", "trace", "verify", RUN],
            cwd=ws,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )

    first = verify()
    assert first.returncode == 0, first.stdout + first.stderr
    _edit_event(events, 200)
    second = verify()
    assert second.returncode != 0, second.stdout
    assert "status: VALID" not in second.stdout
