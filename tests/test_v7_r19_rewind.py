"""Checkpoint and rewind of the whole working tree.

``/undo`` and the step checkpoints keep only what RACT's own writers
replaced. A snapshot of the whole tree, taken before each turn that can
write, lets ``/rewind`` put back a file a shell command changed too, and
says plainly what it cannot cover. The store is in the user state folder
(pointed at a temporary folder for the test run by conftest), never in the
repository's own git data.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from ract import tree_snapshot
from ract.session_events import KINDS, RESERVED_KINDS


def _git(ws: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=ws, capture_output=True, text=True, check=True
    ).stdout


def _repo(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    _git(ws, "init", "-q")
    _git(ws, "config", "user.email", "t@example.invalid")
    _git(ws, "config", "user.name", "t")
    (ws / "a.txt").write_text("one\n", encoding="utf-8")
    (ws / ".gitignore").write_text("build/\n", encoding="utf-8")
    _git(ws, "add", "a.txt", ".gitignore")
    _git(ws, "commit", "-q", "-m", "first")
    return ws


def _shell(ws: Path, code: str) -> None:
    """A command the model ran: RACT's writers never saw what it changed."""
    subprocess.run([sys.executable, "-c", code], cwd=ws, check=True)


def _git_state(ws: Path) -> tuple[str, str, bytes, str]:
    return (
        _git(ws, "for-each-ref"),
        _git(ws, "stash", "list"),
        (ws / ".git" / "index").read_bytes(),
        _git(ws, "log", "--all", "--format=%H"),
    )


def test_rewind_restores_a_file_changed_by_a_shell_command(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    (ws / "notes.md").write_text("untracked work\n", encoding="utf-8")
    git_before = _git_state(ws)
    snap = tree_snapshot.take(ws, request="tidy the notes")
    assert snap.taken and snap.snapshot

    _shell(
        ws,
        "import pathlib, os;"
        "pathlib.Path('a.txt').write_text('changed by a command\\n');"
        "os.remove('notes.md');"
        "pathlib.Path('made.txt').write_text('new\\n')",
    )
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")

    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"
    assert (ws / "notes.md").read_text(encoding="utf-8") == "untracked work\n"
    assert not (ws / "made.txt").exists()
    assert sorted(result.restored) == ["a.txt", "notes.md"]
    assert result.removed == ["made.txt"]
    assert result.refused == []
    # The user's repository is untouched: no ref, stash, index or commit.
    assert _git_state(ws) == git_before
    # The store is in the user state folder, not the workspace.
    assert ws not in tree_snapshot.store_dir(ws).parents


def test_rewind_lists_what_it_cannot_undo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "MAX_FILE_BYTES", 64)
    (ws / "big.bin").write_bytes(b"x" * 100)
    (ws / ".env").write_text("TOKEN=not-copied\n", encoding="utf-8")
    (ws / "build").mkdir()
    (ws / "build" / "out.o").write_bytes(b"ignored")
    snap = tree_snapshot.take(ws)
    assert dict(snap.skipped) == {
        "big.bin": "larger than 0 MiB",
        ".env": "a secret-shaped file is not copied",
    }

    (ws / "big.bin").write_bytes(b"y" * 100)
    (ws / ".env").write_text("TOKEN=changed\n", encoding="utf-8")
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    text = "\n".join(result.lines())

    assert "changes a command made outside this workspace" in text
    assert "network requests, pushes, messages" in text
    assert "files git ignores" in text
    assert "big.bin: larger than" in text
    assert ".env: a secret-shaped file is not copied" in text
    # What a snapshot left out is left alone, never removed or overwritten.
    assert (ws / "big.bin").read_bytes() == b"y" * 100
    assert (ws / ".env").read_text(encoding="utf-8") == "TOKEN=changed\n"
    assert (ws / "build" / "out.o").exists()


def test_a_tree_over_the_bound_is_not_snapshotted_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "MAX_SNAPSHOT_BYTES", 4)
    result = tree_snapshot.take(ws)
    assert not result.taken and result.snapshot is None
    assert "over the 0 MiB a snapshot holds" in (result.reason or "")
    assert "no snapshot before this turn" in (result.note() or "")
    assert tree_snapshot.snapshots(ws) == []
    monkeypatch.setattr(tree_snapshot, "MAX_SNAPSHOT_BYTES", 1 << 30)
    monkeypatch.setattr(tree_snapshot, "MAX_FILES", 1)
    assert "over the 1 a snapshot holds" in (tree_snapshot.take(ws).reason or "")


def test_a_tree_outside_git_is_walked_without_dot_git_or_dot_ract(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "plain"
    (ws / ".ract").mkdir(parents=True)
    (ws / ".ract" / "state.json").write_text("{}", encoding="utf-8")
    (ws / "src").mkdir()
    (ws / "src" / "m.py").write_text("x = 1\n", encoding="utf-8")
    snap = tree_snapshot.take(ws)
    _shell(ws, "import pathlib; pathlib.Path('src/m.py').write_text('x = 2\\n')")
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert result.restored == ["src/m.py"]
    assert (ws / ".ract" / "state.json").exists()
    assert "files git ignores" not in "\n".join(result.lines())


def _hostile(ws: Path, snap_id: str, files: dict[str, Any]) -> None:
    path = tree_snapshot.store_dir(ws) / "snaps" / f"{snap_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["files"] = files
    path.write_text(json.dumps(data), encoding="utf-8")


def test_a_hostile_snapshot_cannot_write_outside_the_workspace(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    entry = json.loads(
        (tree_snapshot.store_dir(ws) / "snaps" / f"{snap.snapshot}.json").read_text(
            encoding="utf-8"
        )
    )["files"]["a.txt"]
    outside = tmp_path / "evil.txt"
    _hostile(
        ws,
        snap.snapshot,
        {
            "a.txt": entry,
            "../evil.txt": entry,
            str(outside): entry,
            ".git/config": entry,
            ".GIT/hooks/pre-commit": entry,
            "x/../../evil.txt": entry,
            "bad.txt": {"o": "../../evil", "n": 4, "m": 0},
            "mismatch.txt": {"o": "0" * 64, "n": 4, "m": 0},
            "extra.txt": {**entry, "path": "/etc/passwd"},
        },
    )
    config = (ws / ".git" / "config").read_bytes()
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    refused = dict(result.refused)
    assert not outside.exists()
    assert (ws / ".git" / "config").read_bytes() == config
    assert not (ws / "bad.txt").exists() and not (ws / "mismatch.txt").exists()
    assert {
        "../evil.txt",
        str(outside),
        ".git/config",
        "x/../../evil.txt",
        "bad.txt",
        "mismatch.txt",
        "extra.txt",
    } <= set(refused)
    # A bad id is refused before any file is read.
    with pytest.raises(ValueError):
        tree_snapshot.rewind(ws, "../snaps/x", scope="code")
    with pytest.raises(ValueError):
        tree_snapshot.rewind(ws, snap.snapshot, scope="everything")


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


def test_rewind_does_not_follow_a_link_out_of_the_workspace(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    away = tmp_path / "away"
    away.mkdir()
    snap = tree_snapshot.take(ws)
    assert snap.snapshot
    entry = json.loads(
        (tree_snapshot.store_dir(ws) / "snaps" / f"{snap.snapshot}.json").read_text(
            encoding="utf-8"
        )
    )["files"]["a.txt"]
    if not _link_dir(ws / "door", away):
        pytest.skip("this machine cannot make a directory link or junction")
    _hostile(ws, snap.snapshot, {"a.txt": entry, "door/x.txt": entry})
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert "door/x.txt" in dict(result.refused)
    assert not (away / "x.txt").exists()
    # A new snapshot names the link and does not follow it.
    (away / "inside.txt").write_text("not mine\n", encoding="utf-8")
    later = tree_snapshot.take(ws)
    assert ("door", "a link or junction, not followed") in later.skipped or any(
        path.startswith("door") for path, _why in later.skipped
    )
    tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert (away / "inside.txt").exists()


def test_conversation_rewind_puts_the_session_record_back(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    record = tree_snapshot.session_record(ws, "repl-1")
    record.parent.mkdir(parents=True)
    record.write_text(json.dumps({"intent": "first"}), encoding="utf-8")
    snap = tree_snapshot.take(ws, request="second", session_id="repl-1")
    record.write_text(json.dumps({"intent": "second"}), encoding="utf-8")
    (ws / "a.txt").write_text("two\n", encoding="utf-8")

    result = tree_snapshot.rewind(
        ws, snap.snapshot, scope="conversation", session_id="repl-1"
    )
    assert json.loads(record.read_text(encoding="utf-8")) == {"intent": "first"}
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"  # code untouched
    assert result.conversation and result.request == "second"

    result = tree_snapshot.rewind(ws, snap.snapshot, scope="both", session_id="repl-1")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"


def test_a_session_with_no_record_yet_loses_the_later_one(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws, session_id="repl-2")
    record = tree_snapshot.session_record(ws, "repl-2")
    record.parent.mkdir(parents=True)
    record.write_text("{}", encoding="utf-8")
    tree_snapshot.rewind(ws, snap.snapshot, scope="conversation", session_id="repl-2")
    assert not record.exists()


def test_a_rewind_can_be_rewound(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("work in progress\n", encoding="utf-8")
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="code")
    assert result.before
    assert tree_snapshot.snapshots(ws)[0]["kind"] == "rewind"
    tree_snapshot.rewind(ws, result.before, scope="code")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "work in progress\n"


def test_preview_writes_nothing(tmp_path: Path) -> None:
    ws = _repo(tmp_path)
    snap = tree_snapshot.take(ws)
    (ws / "a.txt").write_text("two\n", encoding="utf-8")
    count = len(tree_snapshot.snapshots(ws))
    result = tree_snapshot.rewind(ws, snap.snapshot, scope="both", preview=True)
    assert result.restored == ["a.txt"]
    assert (ws / "a.txt").read_text(encoding="utf-8") == "two\n"
    assert len(tree_snapshot.snapshots(ws)) == count


def test_old_snapshots_and_their_contents_are_pruned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    monkeypatch.setattr(tree_snapshot, "KEEP_SNAPSHOTS", 2)
    for n in range(4):
        (ws / "a.txt").write_text(f"v{n}\n", encoding="utf-8")
        tree_snapshot.take(ws)
    assert len(tree_snapshot.snapshots(ws)) == 2
    objects = [
        p for p in (tree_snapshot.store_dir(ws) / "objects").rglob("*") if p.is_file()
    ]
    # Two a.txt versions and one .gitignore remain.
    assert len(objects) == 3


_DIGEST = re.compile(r"[0-9a-f]{40,}")


def test_checkpoint_event_is_registered_and_carries_no_digest(tmp_path: Path) -> None:
    assert "checkpoint.created" in KINDS
    assert "checkpoint.created" not in RESERVED_KINDS
    ws = _repo(tmp_path)
    (ws / ".env").write_text("A=1\n", encoding="utf-8")
    data = tree_snapshot.take(ws).event_data()
    assert data["taken"] is True and data["files"] == 2
    assert data["skipped"] == [
        {"path": ".env", "reason": "a secret-shaped file is not copied"}
    ]
    assert not _DIGEST.search(json.dumps(data))


def test_a_turn_that_can_write_reports_its_snapshot(tmp_path: Path) -> None:
    from ract import turn_context

    ws = _repo(tmp_path)
    seen: list[tuple[str, dict[str, Any]]] = []
    turn_context.bind(None, lambda kind, data: seen.append((kind, data)))
    try:
        assert (
            tree_snapshot.before_turn(ws, "q", session_id=None, can_write=False) is None
        )
        tree_snapshot.before_turn(ws, "fix it", session_id=None, can_write=True)
    finally:
        turn_context.bind(None)
    assert [kind for kind, _ in seen] == ["checkpoint.created"]
    assert tree_snapshot.snapshots(ws)[0]["request"] == "fix it"


def test_ract_run_snapshots_before_the_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pydantic import BaseModel, ConfigDict

    from ract import ract_runner, tools
    from ract.core.threat_model import CapabilityTier

    ws = _repo(tmp_path)
    (ws / "ract.yaml").write_text("providers: {}\n", encoding="utf-8")
    calls: list[dict[str, Any]] = []

    class _NoArgs(BaseModel):
        model_config = ConfigDict(extra="forbid")

    def command(root: Path, _args: Any) -> tools.ToolResult:
        _shell(
            root, "import pathlib; pathlib.Path('a.txt').write_text('by a command\\n')"
        )
        return tools.ToolResult(text="ran", facts={})

    # The command runs as a turn runs one: through the tool gate, which
    # waits for the turn's snapshot before a tool that can write.
    spec = tools.ToolSpec(
        "fake_shell", CapabilityTier.TIER_1_WRITE, _NoArgs, True, 99, command
    )
    monkeypatch.setitem(tools.REGISTRY, "fake_shell", spec)
    monkeypatch.setattr(tools, "_call_tier", lambda *_a: CapabilityTier.TIER_1_WRITE)

    def fake_run(config_path: Path, intent: str, **kwargs: Any) -> Any:
        calls.append(kwargs)
        assert tools.run_tool(ws, "fake_shell", {}).is_ok()
        return None

    monkeypatch.setattr(ract_runner, "_run_ract", fake_run)
    from ract import turn_context

    with turn_context.repository_extensions_off():
        ract_runner._trusted_run(ws / "ract.yaml", "change a", session_id="s-1")
        ract_runner._trusted_run(ws / "ract.yaml", "only plan", dry_run=True)
        ract_runner._trusted_run(ws / "ract.yaml", "a question", ask=True)
    rows = tree_snapshot.snapshots(ws)
    assert [row["request"] for row in rows] == ["change a"]
    tree_snapshot.rewind(ws, rows[0]["id"], scope="code")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"


# ------------------------------------------------------------------ /rewind


class _Tty:
    def isatty(self) -> bool:
        return True

    def readline(self) -> str:
        return ""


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


def _two_snapshots(ws: Path) -> None:
    tree_snapshot.take(ws, request="make a say two")
    _shell(ws, "import pathlib; pathlib.Path('a.txt').write_text('two\\n')")
    tree_snapshot.take(ws, request=f"key sk-{'a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6'} three")
    _shell(ws, "import pathlib; pathlib.Path('a.txt').write_text('three\\n')")


def test_rewind_at_a_terminal_asks_before_it_changes_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    _two_snapshots(ws)
    monkeypatch.setattr(sys, "stdin", _Tty())
    session, console, sent = _repl(ws, ["2", "code", ""])
    session.handle("/rewind")
    assert "make a say two" in console.text
    assert "a1B2c3D4e5F6" not in console.text  # a key in a request is masked
    assert "cannot undo" in console.text
    assert "nothing rewound" in console.text
    assert (ws / "a.txt").read_text(encoding="utf-8") == "three\n"

    session, console, sent = _repl(ws, ["2", "code", "y", ""])
    session.handle("/rewind")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"
    assert "put back a.txt" in console.text
    assert "changes a command made outside this workspace" in console.text
    # The request is re-proposed, and Enter leaves it unsent.
    assert "make a say two" in console.text.split("put back a.txt")[1]
    assert sent == []


def test_rewind_re_proposes_the_request_and_sends_it_only_on_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _repo(tmp_path)
    _two_snapshots(ws)
    monkeypatch.setattr(sys, "stdin", _Tty())
    session, console, sent = _repl(ws, ["2", "both", "y", "y"])
    session.handle("/rewind")
    assert sent == ["make a say two"]


def test_rewind_without_a_terminal_is_refused_unless_asked_by_flag(
    tmp_path: Path,
) -> None:
    ws = _repo(tmp_path)
    _two_snapshots(ws)
    session, console, sent = _repl(ws, [])
    session.handle("/rewind 2")
    assert "needs you at a terminal" in console.text
    assert (ws / "a.txt").read_text(encoding="utf-8") == "three\n"

    session, console, sent = _repl(ws, [])
    session.handle("/rewind 2 --code --yes")
    assert (ws / "a.txt").read_text(encoding="utf-8") == "one\n"
    assert "not sent again" in console.text
    assert sent == []  # never sent again without a person


def test_rewind_emits_session_rewound_with_what_it_cannot_cover(
    tmp_path: Path,
) -> None:
    ws = _repo(tmp_path)
    _two_snapshots(ws)
    session, _console, _sent = _repl(ws, [])
    events: list[tuple[str, dict[str, Any]]] = []

    class _Stream:
        def emit(self, kind: str, data: dict[str, Any], **_kw: Any) -> None:
            events.append((kind, data))

    session._events = _Stream()
    session.handle("/rewind 2 --both --yes")
    kinds = [kind for kind, _ in events]
    assert kinds == ["session.rewound"]
    data = events[0][1]
    assert data["scope"] == "both" and data["to_turn"] == 2
    assert data["restored"] == 1 and data["reproposed"] is False
    assert any("outside this workspace" in item for item in data["not_covered"])
    assert not _DIGEST.search(json.dumps(data))
