"""A non-contention lock error ends cleanly in each caller: no traceback.

``file_lock.lock_exclusive`` re-raises any error that is not contention, with
its own reason. Three callers used to catch only their own busy error, so the
raw OSError reached the user as a traceback. Each one now ends in its own way:
the run marker falls back to an id, the held list raises SketchError, and the
snapshot store raises StoreBusy. Every test here stubs the lock to fail with
EINVAL, which is not contention, and asserts the clean ending.
"""

from __future__ import annotations

import errno
import io
import os
import time
from pathlib import Path

import pytest

from ract import file_lock, sketch, tree_snapshot
from ract.loop_controller import LoopController
from ract.sketch import SketchError


def _einval(_fd: int, **_kwargs: object) -> None:
    raise OSError(errno.EINVAL, "Invalid argument")


def test_the_loop_run_marker_falls_back_to_an_id_when_its_lock_faults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(file_lock, "lock_exclusive", _einval)
    ctrl = object.__new__(LoopController)
    ctrl.run_dir = tmp_path / "run"
    run_id = ctrl._resolve_or_mint_run_id()
    assert isinstance(run_id, str) and run_id
    assert "Invalid argument" in capsys.readouterr().out


def test_a_sketch_held_list_lock_fault_is_a_sketch_error_naming_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("LOCALAPPDATA", str(state))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setattr(file_lock, "lock_exclusive", _einval)
    repo = tmp_path / "repo"
    repo.mkdir()
    with pytest.raises(SketchError, match="Invalid argument"):
        sketch._locked(repo).__enter__()


def test_a_promote_drop_with_a_lock_fault_says_so_and_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = tmp_path / "state"
    monkeypatch.setenv("LOCALAPPDATA", str(state))
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setattr(file_lock, "lock_exclusive", _einval)
    repo = tmp_path / "repo"
    repo.mkdir()
    stream = io.StringIO()
    sketch._drop(repo, "abc123", stream)
    assert "nothing was dropped" in stream.getvalue()
    assert "Invalid argument" in stream.getvalue()


def test_a_snapshot_store_lock_fault_is_store_busy_with_the_reason_logged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    monkeypatch.setattr(file_lock, "lock_exclusive", _einval)
    fd = os.open(tmp_path / "store.lock", os.O_RDWR | os.O_CREAT)
    try:
        with pytest.raises(tree_snapshot.StoreBusy, match="see the log"):
            tree_snapshot._take_lock(fd, time.monotonic() + 5)
    finally:
        os.close(fd)
    assert "Invalid argument" in capsys.readouterr().out
