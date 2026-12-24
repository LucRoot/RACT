"""A rewind keeps a file that changed after its own snapshot, and its store lock ends.

The file changed between the snapshot a rewind takes first and the write
is kept and named; that snapshot hashes every file and re-checks every
copy. The store lock always ends: in the holder's hands, or in a plain
"busy" when it cannot be taken. Plus the narrower secret rule, folder and
file swaps, and Ctrl-C part way.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from ract import tree_snapshot


def _git(ws: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ws, capture_output=True, text=True, check=True
    ).stdout


def _repo(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    _git(ws, "init", "-q")
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    return ws


def _plain(tmp_path: Path) -> Path:
    ws = tmp_path / "plain"
    ws.mkdir()
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    return ws


def _manifest(ws: Path, snap_id: str) -> dict[str, Any]:
    path = tree_snapshot.store_dir(ws) / "snaps" / f"{snap_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


# ------------------------------------------------------------ the lock ends


_HOLD = """
import sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from ract import tree_snapshot
with tree_snapshot._store_lock(Path(sys.argv[2])):
    print("held", flush=True)
    time.sleep(600)
"""


def _held_elsewhere(store: Path) -> subprocess.Popen[str]:
    src = str(Path(tree_snapshot.__file__).resolve().parents[1])
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD, src, str(store)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
    except BaseException:
        proc.kill()
        proc.communicate(timeout=30)
        raise
    return proc


def test_a_lock_held_by_another_process_ends_in_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.3)
    store = tree_snapshot.store_dir(ws)
    store.mkdir(parents=True)
    holder = _held_elsewhere(store)
    box: list[Any] = []
    worker = threading.Thread(
        target=lambda: box.append(tree_snapshot.take(ws)), daemon=True
    )
    worker.start()
    worker.join(timeout=10)
    holder.kill()
    holder.communicate(timeout=30)
    assert not worker.is_alive(), "the lock loop never ended"
    assert box and not box[0].taken and "another RACT" in (box[0].reason or "")


def test_two_breakers_never_hold_the_lock_together(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    store = tree_snapshot.store_dir(ws)
    lock = store / "lock"
    lock.mkdir(parents=True)
    old = time.time() - 3600
    os.utime(lock, (old, old))
    inside = 0
    most = 0
    guard = threading.Lock()
    start = threading.Barrier(3)

    def hold() -> None:
        nonlocal inside, most
        start.wait()
        with tree_snapshot._store_lock(store):
            with guard:
                inside += 1
                most = max(most, inside)
            time.sleep(0.2)
            with guard:
                inside -= 1

    workers = [threading.Thread(target=hold) for _ in range(3)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    assert most == 1


def test_a_live_holder_is_not_broken_however_long_it_holds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    store = tree_snapshot.store_dir(ws)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 1.0)
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with tree_snapshot._store_lock(store):
            held.set()
            release.wait(5)

    holder = threading.Thread(target=hold)
    holder.start()
    held.wait(5)
    try:
        other = tree_snapshot.take(ws)  # waits its whole 1.0 s
        assert not other.taken and "another RACT" in (other.reason or "")
    finally:
        release.set()
        holder.join(5)


def test_a_lock_dated_in_the_future_does_not_block(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    lock = tree_snapshot.store_dir(ws) / "lock"
    lock.mkdir(parents=True)
    later = time.time() + 3600
    os.utime(lock, (later, later))
    assert tree_snapshot.take(ws).taken


def test_a_lock_is_released_only_by_its_holder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import file_lock

    ws = _repo(tmp_path)
    store = tree_snapshot.store_dir(ws)
    store.mkdir(parents=True)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.2)
    holder = _held_elsewhere(store)
    try:
        fd = os.open(store / tree_snapshot.STORE_LOCK_NAME, os.O_RDWR)
        try:
            file_lock.unlock(fd, what="a test")  # not the holder: no effect
        finally:
            os.close(fd)
        assert not tree_snapshot.take(ws).taken
    finally:
        holder.kill()
        holder.communicate(timeout=30)
    assert tree_snapshot.take(ws).taken


# ------------------------------------------------------ changed during it


def test_a_file_changed_after_the_pre_rewind_snapshot_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    (ws / "made.txt").write_text("made\n", encoding="utf-8")
    real = tree_snapshot.take

    def take_then_edit(*args: Any, **kwargs: Any) -> Any:
        done = real(*args, **kwargs)
        if kwargs.get("kind") == "rewind":
            (ws / "a.txt").write_text("edited during\n", encoding="utf-8")
            (ws / "made.txt").write_text("edited too\n", encoding="utf-8")
        return done

    monkeypatch.setattr(tree_snapshot, "take", take_then_edit)
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "edited during\n"
    assert (ws / "made.txt").read_text(encoding="utf-8") == "edited too\n"
    assert ("a.txt", "kept: changed during the rewind") in result.kept
    assert ("made.txt", "kept: changed during the rewind") in result.kept


def test_the_pre_rewind_snapshot_hashes_every_file(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    tree_snapshot.take(ws)
    path = ws / "a.txt"
    info = path.stat()
    path.write_text("ONE\n", encoding="utf-8")  # same size
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))
    before = tree_snapshot.take(ws, kind="rewind")
    assert before.snapshot
    entry = _manifest(ws, before.snapshot)["files"]["a.txt"]
    assert entry["o"] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_pre_rewind_snapshot_rewrites_a_damaged_copy(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    first = tree_snapshot.take(ws)
    assert first.snapshot
    name = _manifest(ws, first.snapshot)["files"]["a.txt"]["o"]
    copy = tree_snapshot.store_dir(ws) / "objects" / name[:2] / name[2:]
    copy.write_bytes(b"bad\n")  # same size, wrong content
    tree_snapshot.take(ws, kind="rewind")
    assert hashlib.sha256(copy.read_bytes()).hexdigest() == name


# ------------------------------------------------------------ links


def _link_dir(link: Path, target: Path) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        if os.name != "nt":
            return False
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True
    )
    return made.returncode == 0


def test_no_folder_is_made_through_a_junction(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    if not _link_dir(ws / "door", away):
        pytest.skip("this machine cannot make a directory link or junction")
    with pytest.raises(Exception):
        tree_snapshot._restore_write(ws, "door/new/x.txt", b"x")
    assert not (away / "new").exists()


# ------------------------------------------------------------ secrets


def test_the_secret_rule_covers_backups_and_more(tmp_path: Path) -> None:
    ws = _plain(tmp_path)
    secret = [
        "server.pem.bak",
        "site.key.bak",
        ".netrc.bak",
        ".pypirc.bak",
        "store.p12.bak",
        "state/x.tfstate.backup",
        "vars/a.tfvars.json",
        ".pgpass",
        "kubeconfig",
        "vpn/office.ovpn",
        "AuthKey_ABC.p8",
        "ract.yaml",
        "secrets.toml",
        "id_rsa",
        "id_rsa.pub",
        "deploy_key",
    ]
    plain = [
        "secrets.py",
        "id_rsa_parser.py",
        "primary_key",
        "service_account_schema.json",
    ]
    for rel in [*secret, *plain]:
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text("x\n", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    files = _manifest(ws, snap.snapshot)["files"]
    assert [rel for rel in secret if rel in files] == []
    assert [rel for rel in plain if rel not in files] == []


# ------------------------------------------------------------ swaps and names


def test_a_file_that_became_a_folder_and_back_is_restored(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    (ws / "x").write_text("x file\n", encoding="utf-8")
    (ws / "y").mkdir()
    (ws / "y" / "z.txt").write_text("z\n", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    (ws / "x").unlink()
    (ws / "x").mkdir()
    (ws / "x" / "f.txt").write_text("made\n", encoding="utf-8")
    (ws / "y" / "z.txt").unlink()
    (ws / "y").rmdir()
    (ws / "y").write_text("y file\n", encoding="utf-8")
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert (ws / "x").read_text(encoding="utf-8") == "x file\n", result.lines()
    assert (ws / "y" / "z.txt").read_text(encoding="utf-8") == "z\n", result.lines()


def test_git_mode_does_not_list_ract_folders_one_by_one(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    (ws / "sub" / ".ract").mkdir(parents=True)
    (ws / "sub" / ".ract" / "s.json").write_text("{}", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    assert not [p for p, _why in snap.skipped if ".ract" in p]


def test_a_temporary_file_of_ract_is_not_snapshotted(tmp_path: Path) -> None:
    ws = _plain(tmp_path)
    (ws / ".a.txt.abc.ract-tmp").write_text("half\n", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    assert list(_manifest(ws, snap.snapshot)["files"]) == ["a.txt"]


def test_a_file_swapped_while_it_is_copied_is_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _plain(tmp_path)
    real = os.fstat

    class _Other:
        def __init__(self, info: Any) -> None:
            self._info = info
            self.st_ino = info.st_ino + 1

        def __getattr__(self, name: str) -> Any:
            return getattr(self._info, name)

    monkeypatch.setattr(os, "fstat", lambda fd: _Other(real(fd)))
    snap = tree_snapshot.take(ws)
    assert ("a.txt", "changed while it was copied") in snap.skipped


# ------------------------------------------------------------ the REPL


class _Tty:
    def isatty(self) -> bool:
        return True


def _repl(ws: Path, answers: list[str]) -> tuple[Any, Any]:
    from tests.test_repl import _session

    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    session, _calls, console = _session(config=ws / "ract.yaml")
    typed = list(answers)

    def read_line(_prompt: str) -> str:
        if not typed:
            raise EOFError
        return typed.pop(0)

    session._read_line = read_line
    session._run_intent = lambda intent, **_kw: 0
    return session, console


def test_ctrl_c_part_way_says_what_was_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    (ws / "b.txt").write_text("bee\n", encoding="utf-8")
    tree_snapshot.take(ws, request="first line of it\nsecond line of it")
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    (ws / "b.txt").write_text("changed\n", encoding="utf-8")
    real = tree_snapshot._restore_write
    calls: list[str] = []

    def stop_on_second(base: Path, rel: str, data: bytes) -> None:
        calls.append(rel)
        if len(calls) == 2:
            raise KeyboardInterrupt
        real(base, rel, data)

    monkeypatch.setattr(tree_snapshot, "_restore_write", stop_on_second)
    monkeypatch.setattr(sys, "stdin", _Tty())
    session, console = _repl(ws, ["1", "code", "y"])
    session.handle("/rewind")
    assert "second line of it" not in console.text.split("rewind to which")[0]
    assert "rewind interrupted; what was done so far" in console.text
    assert f"put back {calls[0]}" in console.text
    assert "is kept as snapshot" in console.text
