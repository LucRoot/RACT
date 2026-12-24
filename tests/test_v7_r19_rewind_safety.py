"""A rewind never destroys what it cannot give back, and says what it did.

Each test names the loss it guards against: a file the pre-rewind snapshot
could not hold, a tree that could not be snapshotted first, a target pruned
mid-rewind, a failure part way through, a conversation with no way back, a
nested repository, a case-only rename, a change in how files are listed, a
folder that turns into a link, another session's conversation, the memory
arena, a masked request, and credentials.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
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
    (ws / "b.txt").write_text("bee\n", encoding="utf-8")
    return ws


def _plain(tmp_path: Path) -> Path:
    ws = tmp_path / "plain"
    ws.mkdir()
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    return ws


def _manifest(ws: Path, snap_id: str) -> dict[str, Any]:
    path = tree_snapshot.store_dir(ws) / "snaps" / f"{snap_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _object(ws: Path, name: str) -> Path:
    return tree_snapshot.store_dir(ws) / "objects" / name[:2] / name[2:]


# ------------------------------------------------------------ P1-1


def test_a_file_the_pre_rewind_snapshot_cannot_hold_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    monkeypatch.setattr(tree_snapshot, "MAX_FILE_BYTES", 64)
    (ws / "huge.bin").write_bytes(b"z" * 100)  # made after, too big to hold
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert (ws / "huge.bin").read_bytes() == b"z" * 100
    assert ("huge.bin", "kept: no copy to undo the removal") in result.kept
    assert "huge.bin" not in result.removed


# ------------------------------------------------------------ P1-2


def test_a_tree_that_cannot_be_snapshotted_first_is_not_rewound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    (ws / "new.txt").write_text("new\n", encoding="utf-8")
    monkeypatch.setattr(tree_snapshot, "MAX_SNAPSHOT_BYTES", 4)
    preview = tree_snapshot.rewind(ws, snap.snapshot, scope="code", preview=True)
    assert preview.blocked and "cannot be snapshotted first" in preview.blocked
    assert "nothing was changed" in preview.lines(preview=True)[0]
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert result.blocked
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"
    assert (ws / "new.txt").exists()


# ------------------------------------------------------------ P1-3


def test_the_pre_rewind_snapshot_never_prunes_the_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "KEEP_SNAPSHOTS", 1)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert result.restored == ["a.txt"] and not result.refused
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"


def test_a_missing_copy_stops_the_rewind_before_any_write(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    (ws / "b.txt").write_text("changed\n", encoding="utf-8")
    _object(ws, _manifest(ws, snap.snapshot)["files"]["b.txt"]["o"]).unlink()
    count = len(tree_snapshot.snapshots(ws))
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert result.blocked and "b.txt" in result.blocked
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"  # nothing written
    assert len(tree_snapshot.snapshots(ws)) == count


# ------------------------------------------------------------ P1-4


def test_a_failed_write_is_recorded_masked_and_the_rewind_goes_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    (ws / "b.txt").write_text("changed\n", encoding="utf-8")
    real = os.replace

    def failing(src: Any, dst: Any) -> None:
        if str(dst).endswith("a.txt"):
            raise PermissionError(13, "Access is denied", str(tmp_path / "secret"))
        real(src, dst)

    monkeypatch.setattr(os, "replace", failing)
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert ("a.txt", "Access is denied") in result.refused
    assert "b.txt" in result.restored
    assert (ws / "b.txt").read_text(encoding="utf-8") == "bee\n"
    assert str(tmp_path) not in "\n".join(result.lines())
    assert result.before  # the rewind still says how to go back


# ------------------------------------------------------------ P1-5 and P2-4


def _conversation(ws: Path, session: str, intent: str, fact: str) -> None:
    record = tree_snapshot.session_record(ws, session)
    arena = tree_snapshot.memory_arena(ws, session)
    record.parent.mkdir(parents=True, exist_ok=True)
    arena.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"intent": intent}), encoding="utf-8")
    arena.write_text(json.dumps({"facts": [fact]}), encoding="utf-8")


def test_a_conversation_rewind_can_be_rewound_and_the_arena_goes_back(
    tmp_path: Path,
) -> None:
    ws = _repo(tmp_path)
    _conversation(ws, "s1", "first", "early fact")
    snap = tree_snapshot.take(ws, session_id="s1")
    _conversation(ws, "s1", "second", "later fact")
    result = tree_snapshot.rewind(
        ws, snap.snapshot, scope="conversation", session_id="s1"
    )
    arena = tree_snapshot.memory_arena(ws, "s1").read_text(encoding="utf-8")
    assert "later fact" not in arena and "early fact" in arena
    assert result.before
    tree_snapshot.rewind(ws, result.before, scope="conversation", session_id="s1")
    record = tree_snapshot.session_record(ws, "s1").read_text(encoding="utf-8")
    assert json.loads(record) == {"intent": "second"}
    assert "later fact" in tree_snapshot.memory_arena(ws, "s1").read_text(
        encoding="utf-8"
    )


def test_a_conversation_with_no_copy_is_never_overwritten_or_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws, session_id="s2")  # no record yet
    _conversation(ws, "s2", "big", "x" * 200)
    monkeypatch.setattr(tree_snapshot, "MAX_CONVERSATION_BYTES", 16)
    result = tree_snapshot.rewind(
        ws, snap.snapshot, scope="conversation", session_id="s2"
    )
    assert tree_snapshot.session_record(ws, "s2").exists()
    assert any("could not be kept" in why for _p, why in result.kept)


# ------------------------------------------------------------ P1-6


def test_a_nested_repository_is_never_copied_or_written(tmp_path: Path) -> None:
    ws = _plain(tmp_path)
    nested = ws / "vendor" / "lib"
    nested.mkdir(parents=True)
    _git(nested, "init", "-q")
    (nested / "x.py").write_text("x = 1\n", encoding="utf-8")
    _git(nested, "add", "x.py")
    _git(
        nested,
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "user.name=t",
        "commit",
        "-qm",
        "x",
    )
    (ws / "sub" / ".RACT").mkdir(parents=True)
    (ws / "sub" / ".RACT" / "s.json").write_text("{}", encoding="utf-8")

    def state() -> dict[str, bytes]:
        return {
            p.relative_to(nested / ".git").as_posix(): p.read_bytes()
            for p in (nested / ".git").rglob("*")
            if p.is_file()
        }

    before = state()
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    files = _manifest(ws, snap.snapshot)["files"]
    assert not any(".git/" in rel or ".RACT/" in rel for rel in files)
    assert "vendor/lib/x.py" in files
    (nested / "x.py").write_text("x = 2\n", encoding="utf-8")
    tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert (nested / "x.py").read_text(encoding="utf-8") == "x = 1\n"
    assert state() == before
    assert (ws / "sub" / ".RACT" / "s.json").exists()
    # A hostile entry under any .git or .ract part is refused.
    for bad in ("vendor/lib/.git/config", "a/.Git/HEAD", "a/.ract/x"):
        assert tree_snapshot._write_target_problem(ws, bad)


# ------------------------------------------------------------ P1-7


def test_a_case_only_rename_outside_git_keeps_the_content(tmp_path: Path) -> None:
    ws = _plain(tmp_path)
    (ws / "Readme.md").write_text("keep me\n", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    os.rename(ws / "Readme.md", ws / "README.tmp")
    os.rename(ws / "README.tmp", ws / "README.md")
    tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    texts = [
        p.read_text(encoding="utf-8")
        for p in ws.iterdir()
        if p.name.lower() == "readme.md"
    ]
    assert "keep me\n" in texts


# ------------------------------------------------------------ P2-1


def test_removal_is_refused_when_files_are_listed_another_way(tmp_path: Path) -> None:
    ws = _plain(tmp_path)
    snap = tree_snapshot.take(ws)  # a folder walk
    _git(ws, "init", "-q")
    (ws / "made.txt").write_text("new\n", encoding="utf-8")
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert (ws / "made.txt").exists()
    assert any(p == "made.txt" and "another way" in why for p, why in result.kept)


# ------------------------------------------------------------ P2-2


def test_a_folder_that_moves_between_check_and_write_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    monkeypatch.setattr(tree_snapshot, "_same_place", lambda a, b: False)
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert ("a.txt", "a folder on the way became a link or junction") in result.refused
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"
    assert not [p for p in ws.iterdir() if p.name.endswith(".ract-tmp")]


# ------------------------------------------------------------ P2-3


def test_another_sessions_conversation_is_not_rewound(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    _conversation(ws, "other", "theirs", "fact")
    snap = tree_snapshot.take(ws, session_id="other")
    _conversation(ws, "other", "theirs later", "fact 2")
    result = tree_snapshot.rewind(
        ws, snap.snapshot, scope="conversation", session_id="mine"
    )
    record = tree_snapshot.session_record(ws, "other").read_text(encoding="utf-8")
    assert json.loads(record) == {"intent": "theirs later"}
    assert any("session other" in item for item in result.not_covered)
    assert tree_snapshot.snapshots(ws)[-1]["session"] == "other"


def test_the_store_lock_waits_and_a_freed_lock_is_taken(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "LOCK_WAIT_SECONDS", 0.2)
    store = tree_snapshot.store_dir(ws)
    store.mkdir(parents=True)
    src = str(Path(tree_snapshot.__file__).resolve().parents[1])
    hold = (
        "import sys, time; sys.path.insert(0, sys.argv[1]);"
        "from pathlib import Path; from ract import tree_snapshot\n"
        "with tree_snapshot._store_lock(Path(sys.argv[2])):\n"
        "    print('held', flush=True); time.sleep(600)\n"
    )
    holder = subprocess.Popen(
        [sys.executable, "-c", hold, src, str(store)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "held"
        busy = tree_snapshot.take(ws)
        assert not busy.taken and "another RACT" in (busy.reason or "")
    finally:
        holder.kill()  # ends however it ends: the system frees the lock
        holder.wait(30)
    assert tree_snapshot.take(ws).taken
    assert not (store / "lock").exists()  # no lock folder is made any more


# ------------------------------------------------------------ P2-5


class _Tty:
    def isatty(self) -> bool:
        return True


def _repl(ws: Path, answers: list[str]) -> tuple[Any, Any, list[str]]:
    from tests.test_repl import _session

    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    session, _calls, console = _session(config=ws / "ract.yaml")
    typed = list(answers)

    def read_line(_prompt: str) -> str:
        if not typed:
            raise EOFError
        return typed.pop(0)

    session._read_line = read_line
    sent: list[str] = []
    session._run_intent = lambda intent, **_kw: sent.append(intent) or 0
    return session, console, sent


def test_a_masked_request_is_shown_whole_and_never_sent_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    long_tail = " ".join(f"word{n}" for n in range(60))
    tree_snapshot.take(
        ws, request=f"use sk-{'a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6'} {long_tail}"
    )
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    monkeypatch.setattr(sys, "stdin", _Tty())
    session, console, sent = _repl(ws, ["1", "code", "y", "y"])
    session.handle("/rewind")
    assert "word59" in console.text  # shown whole, not cut to a line
    assert "masked as a secret" in console.text
    assert sent == []


# ------------------------------------------------------------ P2-6


def test_credentials_are_never_copied(tmp_path: Path) -> None:
    ws = _plain(tmp_path)
    secret = [
        ".ssh/id_rsa",
        "sub/.aws/config",
        "home/.config/gcloud/creds.json",
        ".npmrc",
        ".yarnrc.yml",
        "infra/prod.tfvars",
        "infra/terraform.tfstate",
        "secrets.yaml",
        "my-service-account-key.json",
        "deploy_key",
        "api_key",
        "keys/id_ed25519.bak",
        "credentials",
        ".htpasswd",
    ]
    for rel in [*secret, "src/id_utils.py"]:
        (ws / rel).parent.mkdir(parents=True, exist_ok=True)
        (ws / rel).write_text("x\n", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    files = _manifest(ws, snap.snapshot)["files"]
    assert "src/id_utils.py" in files
    assert not [rel for rel in secret if rel in files]
    for rel in secret:
        assert tree_snapshot._write_target_problem(ws, rel), rel


# ------------------------------------------------------------ P2-7


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_the_store_is_private(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    store = tree_snapshot.store_dir(ws)
    assert (store.stat().st_mode & 0o777) == 0o700
    assert (
        _manifest_path := store / "snaps" / f"{snap.snapshot}.json"
    ).stat().st_mode & 0o777 == 0o600
    for path in (store / "objects").rglob("*"):
        assert path.stat().st_mode & 0o777 == (0o700 if path.is_dir() else 0o600)


# ------------------------------------------------------------ P3


def test_a_deep_or_damaged_manifest_is_ignored(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snaps = tree_snapshot.store_dir(ws) / "snaps"
    snaps.mkdir(parents=True)
    (snaps / "20260101T000000000000Z-abcdef.json").write_text(
        "[" * 100000, encoding="utf-8"
    )
    (snaps / "notes.txt").write_text("not a manifest", encoding="utf-8")
    assert tree_snapshot.snapshots(ws) == []
    assert tree_snapshot.take(ws).taken
    assert (snaps / "notes.txt").exists()


def test_prune_keeps_every_object_when_a_kept_manifest_is_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "KEEP_SNAPSHOTS", 2)
    first = tree_snapshot.take(ws)
    assert first.snapshot
    first_object = _object(ws, _manifest(ws, first.snapshot)["files"]["a.txt"]["o"])
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    second = tree_snapshot.take(ws)
    assert second.snapshot
    (tree_snapshot.store_dir(ws) / "snaps" / f"{second.snapshot}.json").write_text(
        "{", encoding="utf-8"
    )
    (ws / "a.txt").write_text("three\n", encoding="utf-8")
    tree_snapshot.take(ws)  # three manifests: the first is pruned
    assert first_object.exists()


@pytest.mark.skipif(os.name != "nt", reason="Windows name rules")
def test_a_name_windows_reads_differently_is_refused() -> None:
    assert tree_snapshot._text_problem("a./b.txt")
    assert tree_snapshot._text_problem("a/b.txt ")
    assert tree_snapshot._text_problem(".git./config")


def test_a_snapshot_entry_records_ctime_and_inode(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    assert set(_manifest(ws, snap.snapshot)["files"]["a.txt"]) == {
        "o",
        "n",
        "m",
        "c",
        "i",
    }


def test_only_the_first_iteration_of_a_loop_run_is_snapshotted(tmp_path: Path) -> None:
    ws = _repo(tmp_path)

    class _Run:
        pass

    run = _Run()
    assert tree_snapshot.before_turn(ws, "a", session_id=None, can_write=True, run=run)
    assert (
        tree_snapshot.before_turn(ws, "b", session_id=None, can_write=True, run=run)
        is None
    )
    assert tree_snapshot.before_turn(
        ws, "c", session_id=None, can_write=True, run=_Run()
    )
    assert [r["request"] for r in tree_snapshot.snapshots(ws)] == ["c", "a"]


def test_a_snapshot_failure_never_stops_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RecursionError("deep")

    monkeypatch.setattr(tree_snapshot, "take", broken)
    result = tree_snapshot.before_turn(ws, "x", session_id=None, can_write=True)
    assert (
        result is not None
        and not result.taken
        and "RecursionError" in (result.reason or "")
    )


def test_a_rollback_run_is_snapshotted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ract import ract_runner, turn_context

    ws = _repo(tmp_path)
    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    monkeypatch.setattr(ract_runner, "_run_ract", lambda *_a, **_k: None)
    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(
            ws / "ract.yaml", "undo it", rollback=True, session_id="s"
        )
    assert [r["request"] for r in tree_snapshot.snapshots(ws)] == ["undo it"]


def test_the_old_turn_rewind_without_a_terminal_needs_a_number(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    session, console, _sent = _repl(ws, [])
    session.handle("/rewind --yes")
    assert "name the turn" in console.text
