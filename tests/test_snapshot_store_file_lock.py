"""The snapshot store lock is the operating system's file lock.

The system lets go of it when its holder ends, however it ends, so a killed
RACT never leaves the project busy; takers in threads and in processes get
in one at a time; a thread may take it again inside itself; a folder named
``lock`` from an earlier build is not looked at.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from ract import file_lock, tree_snapshot

_WAIT = 30.0
_SRC = str(Path(tree_snapshot.__file__).resolve().parents[1])

# A holder in another process: takes the store lock, says so, then either
# waits to be killed or logs each turn it holds the lock.
_HOLDER = """
import sys, time, os
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from ract import tree_snapshot
store, mode = Path(sys.argv[2]), sys.argv[3]
if mode == "hold":
    with tree_snapshot._store_lock(store):
        print("held", flush=True)
        time.sleep(600)
else:
    log, go = Path(sys.argv[4]), Path(sys.argv[5])
    print("ready", flush=True)
    while not go.exists():  # both start their turns together
        time.sleep(0.005)
    for _ in range(int(mode)):
        with tree_snapshot._store_lock(store):
            with open(log, "a", encoding="utf-8") as out:
                out.write(f"in {os.getpid()}\\n")
            time.sleep(0.1)
            with open(log, "a", encoding="utf-8") as out:
                out.write(f"out {os.getpid()}\\n")
"""


def _repo(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=ws, check=True)
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    return ws


def _store(tmp_path: Path) -> Path:
    store = tree_snapshot.store_dir(_repo(tmp_path))
    store.mkdir(parents=True, exist_ok=True)
    return store


_started: list[subprocess.Popen[str]] = []


@pytest.fixture(autouse=True)
def _end_holders() -> Iterator[None]:
    """Every holder this test started ends with it, pass or fail."""
    yield
    while _started:
        proc = _started.pop()
        proc.kill()
        proc.communicate(timeout=_WAIT)


def _holder(store: Path, *args: str) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, _SRC, str(store), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    _started.append(proc)
    return proc


def _says(proc: subprocess.Popen[str], word: str) -> None:
    assert proc.stdout is not None
    assert proc.stdout.readline().strip() == word


def _held_by(store: Path) -> subprocess.Popen[str]:
    proc = _holder(store, "hold")
    _says(proc, "held")
    return proc


def test_a_killed_holder_frees_the_lock_at_once(tmp_path: Path) -> None:
    store = _store(tmp_path)
    proc = _held_by(store)
    proc.kill()
    proc.wait(_WAIT)
    started = time.monotonic()
    with tree_snapshot._store_lock(store):
        waited = time.monotonic() - started
    assert waited < 5.0  # no stale age to wait out


def test_a_lock_held_by_another_process_blocks_for_its_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.5)
    proc = _held_by(store)
    try:
        started = time.monotonic()
        with pytest.raises(tree_snapshot.StoreBusy, match="try again"):
            with tree_snapshot._store_lock(store):
                pass
        waited = time.monotonic() - started
        assert 0.5 <= waited < 3.0
    finally:
        proc.kill()
        proc.wait(_WAIT)


def test_two_processes_get_in_one_at_a_time(tmp_path: Path) -> None:
    store = _store(tmp_path)
    log, go = tmp_path / "turns.txt", tmp_path / "go"
    procs = [_holder(store, "8", str(log), str(go)) for _ in range(2)]
    for proc in procs:
        _says(proc, "ready")
    go.write_text("", encoding="utf-8")
    for proc in procs:
        assert proc.wait(_WAIT * 2) == 0
    words = log.read_text(encoding="utf-8").split()
    turns = [words[i : i + 4] for i in range(0, len(words), 4)]
    assert len(turns) == 2 * 8  # every turn of both processes, none torn
    for word, pid, word2, pid2 in turns:  # each "in" is followed by its own "out"
        assert (word, word2) == ("in", "out") and pid == pid2
    assert len({turn[1] for turn in turns}) == 2


def test_three_threads_get_in_one_at_a_time(tmp_path: Path) -> None:
    store = _store(tmp_path)
    inside = 0
    most = 0
    entered = 0
    guard = threading.Lock()
    start = threading.Barrier(3)

    def hold() -> None:
        nonlocal inside, most, entered
        start.wait()
        with tree_snapshot._store_lock(store):
            with guard:
                inside += 1
                entered += 1
                most = max(most, inside)
            time.sleep(0.2)
            with guard:
                inside -= 1

    workers = [threading.Thread(target=hold) for _ in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(_WAIT)
    assert (most, entered) == (1, 3)


def test_a_thread_takes_it_again_inside_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.2)
    seen: list[str] = []

    def other() -> None:
        try:
            with tree_snapshot._store_lock(store):
                seen.append("in")
        except tree_snapshot.StoreBusy:
            seen.append("busy")

    with tree_snapshot._store_lock(store):
        with tree_snapshot._store_lock(store):
            worker = threading.Thread(target=other)
            worker.start()
            worker.join(_WAIT)
        worker = threading.Thread(target=other)  # still held after the inner one
        worker.start()
        worker.join(_WAIT)
    assert seen == ["busy", "busy"]
    with tree_snapshot._store_lock(store):
        pass


def test_a_separate_open_in_the_same_process_is_kept_out(tmp_path: Path) -> None:
    store = _store(tmp_path)

    class _Held(Exception):
        def __init__(self, tries: int) -> None:
            super().__init__(tries)

    with tree_snapshot._store_lock(store):
        fd = os.open(store / tree_snapshot.STORE_LOCK_NAME, os.O_RDWR)
        try:
            with pytest.raises(_Held):
                file_lock.lock_exclusive(fd, contended=_Held, retries=1)
        finally:
            os.close(fd)


def test_a_lock_folder_from_an_earlier_build_is_not_looked_at(tmp_path: Path) -> None:
    store = _store(tmp_path)
    old = store / "lock"
    old.mkdir()
    (old / "owner").write_text(json.dumps({"token": "earlier"}), encoding="utf-8")
    with tree_snapshot._store_lock(store):
        pass
    assert json.loads((old / "owner").read_text(encoding="utf-8")) == {
        "token": "earlier"
    }


def test_a_link_at_the_lock_file_is_not_followed(tmp_path: Path) -> None:
    store = _store(tmp_path)
    target = tmp_path / "elsewhere.txt"
    target.write_text("keep\n", encoding="utf-8")
    try:
        (store / tree_snapshot.STORE_LOCK_NAME).symlink_to(target)
    except OSError:
        pytest.skip("this account cannot make a link")
    with pytest.raises(tree_snapshot.StoreBusy, match="cannot be locked"):
        with tree_snapshot._store_lock(store):
            pass
    assert target.read_text(encoding="utf-8") == "keep\n"


@pytest.mark.skipif(sys.platform == "win32", reason="an open file cannot be removed")
def test_a_lock_file_replaced_while_it_is_taken_is_not_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The holder ends up holding the file at the name, so a newcomer that
    locks that file is kept out rather than let in beside it."""
    store = _store(tmp_path)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.3)
    real_take = tree_snapshot._take_lock
    swapped: list[bool] = []

    def take_then_swap(fd: int, deadline: float) -> None:
        real_take(fd, deadline)
        if not swapped:  # the file is replaced just after it was locked
            swapped.append(True)
            path = store / tree_snapshot.STORE_LOCK_NAME
            path.unlink()
            path.write_bytes(b"")

    monkeypatch.setattr(tree_snapshot, "_take_lock", take_then_swap)
    seen: list[str] = []

    def other() -> None:
        try:
            with tree_snapshot._store_lock(store):
                seen.append("in")
        except tree_snapshot.StoreBusy:
            seen.append("busy")

    with tree_snapshot._store_lock(store):
        worker = threading.Thread(target=other)
        worker.start()
        worker.join(_WAIT)
    assert swapped and seen == ["busy"]


def test_a_store_that_cannot_be_made_is_busy_not_a_crash(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(tree_snapshot.StoreBusy, match="cannot be locked"):
        with tree_snapshot._store_lock(blocker / "store"):
            pass


def test_a_lock_file_that_never_stays_the_same_ends_in_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Checking that the locked file is the one at the name is bounded too."""
    store = _store(tmp_path)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.3)
    monkeypatch.setattr(tree_snapshot, "_same_file", lambda _fd, _path: False)
    box: list[BaseException] = []

    def take() -> None:
        try:
            with tree_snapshot._store_lock(store):
                pass
        except tree_snapshot.StoreBusy as exc:
            box.append(exc)

    worker = threading.Thread(target=take, daemon=True)
    worker.start()
    worker.join(10)
    assert not worker.is_alive(), "the lock loop never ended"
    assert box and "try again" in str(box[0])
