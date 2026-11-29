"""A snapshot of the whole working tree before each turn that can write, and ``/rewind``.

LR:: ``/undo`` and the step checkpoints keep only the files RACT's own
writers replaced or created (``undo_backup.save_before_replace``). A file a
shell command changed during a turn (a formatter, a code generator, ``mv``,
``rm``) was never saved, so nothing could put it back. Before each turn that
can write, the whole tree is now copied into a content store: one file per
distinct content, named by its SHA-256, and one manifest per snapshot that
maps each relative path to its content. ``/rewind`` puts the tree back as a
snapshot holds it, removes the files made after it, and can put back the
session record (the conversation) too.

The store lives in the user state folder, keyed by the repository's
resolved path, never in the workspace, and never in the repository's own
git data: no commit, ref, index entry or stash is made. Git is used only to
read which files it ignores (``git ls-files``, which writes nothing).

What a snapshot leaves out is said, never hidden: files git ignores, links
and junctions (not followed), secret-shaped files such as ``.env`` (not
copied into another folder), files over ``MAX_FILE_BYTES``, and ``.git`` and
``.ract``. A tree over ``MAX_FILES`` files or ``MAX_SNAPSHOT_BYTES`` bytes is
not snapshotted at all, and the turn says so.

A manifest is read as hostile data, whoever wrote it: the id is a name, the
manifest is size-capped and its schema closed, it must name this
repository, every path passes ``undo_backup.check_entry`` (no absolute
path, no ``..``, no ``.git`` or ``.ract``, no route out of the workspace
through a link or junction), a target that is itself a link is never
written through, every content name is 64 hex digits, and content is
written only when its SHA-256 matches its name.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ract.atomic_write import write_atomic
from ract.undo_backup import check_entry, repository_key, require_name

SCHEMA = "ract.snapshot/1"
KEEP_SNAPSHOTS = 20
# A file over this size is left out of the snapshot and named.
MAX_FILE_BYTES = 8 * 1024 * 1024
# A tree over either bound is not snapshotted at all, and the turn says so.
MAX_FILES = 20_000
MAX_SNAPSHOT_BYTES = 256 * 1024 * 1024
# A manifest larger than this is not read.
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
# The session record kept with a snapshot, for a conversation rewind.
MAX_CONVERSATION_BYTES = 4 * 1024 * 1024
# The request kept to re-propose; a longer one is shown, never sent again.
MAX_REQUEST_CHARS = 4000
# Lists in an event: at most this many entries, then a count of the rest.
EVENT_LIST_LIMIT = 200

_OBJECT_NAME = re.compile(r"^[0-9a-f]{64}$")
_ENTRY_KEYS = {"o", "n", "m"}
_TOP_KEYS = {
    "schema",
    "root",
    "id",
    "time",
    "kind",
    "request",
    "request_cut",
    "git",
    "files",
    "skipped",
    "conversation",
}
_SCOPES = ("code", "conversation", "both")

# What no snapshot covers, said on every rewind.
ALWAYS_NOT_COVERED = (
    "changes a command made outside this workspace",
    "effects outside the files: network requests, pushes, messages, "
    "installed packages, databases and services",
    "the repository's .git (commits, refs, index, stash) and RACT's .ract "
    "folder, which a snapshot never copies or writes",
    "file permissions and times, and empty folders made since: only file "
    "contents are put back",
)


def store_dir(root: Path | str) -> Path:
    """This repository's snapshot store, in the user state folder."""
    from ract.core.keys import _default_state_dir

    digest = hashlib.sha256(repository_key(root).encode("utf-8")).hexdigest()[:16]
    return _default_state_dir() / "snapshots" / digest


def _object_path(store: Path, name: str) -> Path:
    return store / "objects" / name[:2] / name[2:]


def _manifest_path(store: Path, snap_id: str) -> Path:
    return store / "snaps" / f"{snap_id}.json"


def _is_link(path: Path) -> bool:
    from ract.workspace_path import _is_link_or_junction

    return _is_link_or_junction(path)


def session_record(root: Path, session_id: str) -> Path:
    """Where the session record of *session_id* lives in this workspace."""
    return (
        root / ".ract" / "sessions" / f"{require_name(session_id, 'session id')}.json"
    )


# ------------------------------------------------------------------ listing


def _git_listing(root: Path) -> list[str] | None:
    """Tracked and untracked files git does not ignore, or None outside git."""
    from ract.git_run import run_git

    try:
        # Outside a work tree ls-files fails, and the tree is walked instead.
        listed = run_git(
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            cwd=root,
        )
    except OSError as exc:
        print(f"[tree_snapshot] git could not list the files: {exc}", flush=True)
        return None
    if listed.returncode != 0:
        return None
    names = listed.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted({name for name in names if name})


def _walk_listing(root: Path, skipped: list[tuple[str, str]]) -> list[str]:
    """Every file under *root* outside .git and .ract, links not followed."""
    found: list[str] = []
    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        rel_dir = here.relative_to(root).as_posix()
        keep = []
        for name in sorted(dirs):
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            if rel_dir == "." and name in (".git", ".ract"):
                continue
            if _is_link(here / name):
                skipped.append((rel, "a link or junction, not followed"))
                continue
            keep.append(name)
        dirs[:] = keep
        for name in sorted(files):
            found.append(name if rel_dir == "." else f"{rel_dir}/{name}")
    return found


def _text_problem(rel: str) -> str | None:
    """The path-text part of ``check_entry``, without touching the disk."""
    from ract.undo_backup import _is_device_name

    if not rel or "\x00" in rel:
        return "not a path"
    text = rel.replace("\\", "/")
    if text.startswith("/") or (len(text) > 1 and text[1] == ":"):
        return "an absolute path"
    if os.name == "nt" and ":" in text:
        return "a name with a ':' stream suffix"
    parts = text.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return "a path with an empty, '.' or '..' part"
    if parts[0].casefold() in (".git", ".ract"):
        return f"a path under {parts[0]}/"
    if os.name == "nt" and any(_is_device_name(part) for part in parts):
        return "a Windows device name"
    return None


def _folder_problem(
    root: Path, folder: str, cache: dict[str, str | None]
) -> str | None:
    """Why files in *folder* (relative) are not copied, one disk check per folder."""
    if folder in cache:
        return cache[folder]
    if folder == "":
        cache[folder] = None
        return None
    head, _, _name = folder.rpartition("/")
    problem = _folder_problem(root, head, cache)
    if problem is None and _is_link(root / folder):
        problem = "in a linked or junctioned folder, not followed"
    cache[folder] = problem
    return problem


def _why_left_out(
    root: Path, rel: str, cache: dict[str, str | None] | None = None
) -> str | None:
    """Why *rel* is not snapshotted (and so never removed by a rewind), or None.

    The same refusals as ``check_entry``: the text is checked first, then
    each folder on the way once (a link or junction is not followed), then
    the file itself.
    """
    from ract.workspace_path import is_secret_shaped

    problem = _text_problem(rel)
    if problem is not None:
        return problem
    folder = rel.replace("\\", "/").rpartition("/")[0]
    problem = _folder_problem(root, folder, {} if cache is None else cache)
    if problem is not None:
        return problem
    if is_secret_shaped(rel):
        return "a secret-shaped file is not copied"
    return None


_REPARSE_POINT = 0x400


def _plain_stat(path: str) -> tuple[os.stat_result | None, str | None]:
    """One ``lstat``: the stat of a plain file, or why it is left out (None, None when absent)."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"could not be read: {exc.strerror or exc}"
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    ):
        return None, "a link or junction, not followed"
    if not stat.S_ISREG(info.st_mode):
        return None, None  # a folder (a submodule) or a device: not a file to copy
    return info, None


def _listing(
    root: Path,
) -> tuple[dict[str, os.stat_result], list[tuple[str, str]], bool]:
    """``(files to copy with their stat, files left out with why, git used)``."""
    skipped: list[tuple[str, str]] = []
    names = _git_listing(root)
    used_git = names is not None
    if names is None:
        names = _walk_listing(root, skipped)
    files: dict[str, os.stat_result] = {}
    cache: dict[str, str | None] = {}
    prefix = os.fspath(root)
    for rel in names:
        why = _why_left_out(root, rel, cache)
        info = None
        if why is None:
            info, why = _plain_stat(os.path.join(prefix, rel))
        if why is not None:
            skipped.append((rel, why))
        elif info is not None:
            files[rel] = info
        # else: deleted from the tree but still in the index, or not a file
    return files, skipped, used_git


# ------------------------------------------------------------------ take


@dataclass
class SnapshotResult:
    """What one snapshot did."""

    taken: bool
    snapshot: str | None = None
    files: int = 0
    size: int = 0
    skipped: list[tuple[str, str]] = field(default_factory=list)
    reason: str | None = None

    def event_data(self) -> dict[str, Any]:
        """The ``checkpoint.created`` data: counts and paths, never a digest."""
        shown = self.skipped[:EVENT_LIST_LIMIT]
        return {
            "checkpoint": self.snapshot,
            "taken": self.taken,
            "files": self.files,
            "bytes": self.size,
            "skipped": [{"path": p, "reason": why} for p, why in shown],
            "skipped_more": max(0, len(self.skipped) - len(shown)),
            "reason": self.reason,
        }

    def note(self) -> str | None:
        """One line for the turn when the snapshot was not taken, else None."""
        if self.taken:
            return None
        return (
            f"no snapshot before this turn: {self.reason}; /rewind cannot go back to it"
        )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _put_object(store: Path, data: bytes) -> str:
    name = _sha256(data)
    target = _object_path(store, name)
    if not target.is_file() or _is_link(target):
        write_atomic(target, data)
    return name


def _request_text(request: str) -> tuple[str, bool]:
    from ract.redaction import redact

    text = redact(request or "")
    if len(text) > MAX_REQUEST_CHARS:
        return text[:MAX_REQUEST_CHARS], True
    return text, False


def _previous_entries(store: Path, root: Path) -> dict[str, dict[str, Any]]:
    """The newest snapshot's entries, to skip re-reading a file whose size and time match."""
    for row in _manifests(store, root)[::-1]:
        files = row[1].get("files")
        return files if isinstance(files, dict) else {}
    return {}


def take(
    root: Path | str,
    *,
    request: str = "",
    session_id: str | None = None,
    kind: str = "turn",
) -> SnapshotResult:
    """Snapshot the whole tree of *root* into the content store.

    Over ``MAX_FILES`` files or ``MAX_SNAPSHOT_BYTES`` bytes nothing is kept
    and the result says why. *session_id* names the session record kept for a
    conversation rewind.
    """
    base = Path(os.path.realpath(root))
    store = store_dir(base)
    files, skipped, used_git = _listing(base)
    if len(files) > MAX_FILES:
        return SnapshotResult(
            taken=False,
            reason=f"the tree has {len(files)} files, over the {MAX_FILES} a snapshot holds",
        )
    previous = _previous_entries(store, base)
    entries: dict[str, dict[str, Any]] = {}
    total = 0
    for rel, info in files.items():
        path = base / rel
        if info.st_size > MAX_FILE_BYTES:
            skipped.append((rel, f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB"))
            continue
        total += info.st_size
        if total > MAX_SNAPSHOT_BYTES:
            return SnapshotResult(
                taken=False,
                reason=(
                    "the tree is over the "
                    f"{MAX_SNAPSHOT_BYTES // (1024 * 1024)} MiB a snapshot holds"
                ),
            )
        old = previous.get(rel)
        if (
            isinstance(old, dict)
            and old.get("n") == info.st_size
            and old.get("m") == info.st_mtime_ns
            and isinstance(old.get("o"), str)
            and _OBJECT_NAME.match(old["o"])
        ):
            # The newest snapshot names this content, so pruning kept it; a
            # copy that is gone anyway is refused and named by the rewind.
            entries[rel] = {"o": old["o"], "n": info.st_size, "m": info.st_mtime_ns}
            continue
        try:
            data = path.read_bytes()
        except OSError as exc:
            skipped.append((rel, f"could not be read: {exc.strerror or exc}"))
            continue
        entries[rel] = {
            "o": _put_object(store, data),
            "n": len(data),
            "m": info.st_mtime_ns,
        }
    conversation = None
    if session_id is not None:
        conversation = _keep_conversation(store, base, session_id)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    snap_id = f"{stamp}-{uuid.uuid4().hex[:6]}"
    text, cut = _request_text(request)
    manifest = {
        "schema": SCHEMA,
        "root": repository_key(base),
        "id": snap_id,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind if kind in ("turn", "rewind") else "turn",
        "request": text,
        "request_cut": cut,
        "git": used_git,
        "files": entries,
        "skipped": [{"path": p, "reason": why} for p, why in skipped],
        "conversation": conversation,
    }
    write_atomic(
        _manifest_path(store, snap_id), json.dumps(manifest, indent=1).encode("utf-8")
    )
    prune(base)
    return SnapshotResult(
        taken=True,
        snapshot=snap_id,
        files=len(entries),
        size=sum(int(e["n"]) for e in entries.values()),
        skipped=skipped,
    )


def _keep_conversation(
    store: Path, base: Path, session_id: str
) -> dict[str, Any] | None:
    """The session record as it is now: its content name, or None when there is none."""
    try:
        record = session_record(base, session_id)
    except ValueError:
        return None
    if _is_link(record) or not record.is_file():
        return {"session": session_id, "o": None}
    if record.stat().st_size > MAX_CONVERSATION_BYTES:
        return None
    return {"session": session_id, "o": _put_object(store, record.read_bytes())}


def prune(root: Path | str, keep: int | None = None) -> None:
    """Keep the newest *keep* (``KEEP_SNAPSHOTS``) snapshots and the contents they name."""
    keep = KEEP_SNAPSHOTS if keep is None else keep
    base = Path(os.path.realpath(root))
    store = store_dir(base)
    snaps = store / "snaps"
    if not snaps.is_dir():
        return
    manifests = sorted(
        p for p in snaps.iterdir() if p.suffix == ".json" and not _is_link(p)
    )
    for old in manifests[: max(0, len(manifests) - keep)]:
        old.unlink(missing_ok=True)
    named: set[str] = set()
    for _path, data in _manifests(store, base, any_root=True):
        files = data.get("files")
        for entry in (files or {}).values() if isinstance(files, dict) else []:
            if isinstance(entry, dict) and isinstance(entry.get("o"), str):
                named.add(entry["o"])
        conversation = data.get("conversation")
        if isinstance(conversation, dict) and isinstance(conversation.get("o"), str):
            named.add(conversation["o"])
    objects = store / "objects"
    if not objects.is_dir():
        return
    for folder in objects.iterdir():
        if not folder.is_dir() or _is_link(folder):
            continue
        for item in folder.iterdir():
            if folder.name + item.name not in named and not _is_link(item):
                item.unlink(missing_ok=True)


# ------------------------------------------------------------------ read


def _load(path: Path) -> dict[str, Any] | None:
    """A manifest's data when it is a plain, bounded, well-formed file, else None."""
    if _is_link(path) or not path.is_file():
        return None
    if path.stat().st_size > MAX_MANIFEST_BYTES:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or set(data) != _TOP_KEYS or data["schema"] != SCHEMA:
        return None
    return data


def _manifests(
    store: Path, root: Path, *, any_root: bool = False
) -> list[tuple[Path, dict[str, Any]]]:
    snaps = store / "snaps"
    if not snaps.is_dir() or _is_link(snaps):
        return []
    key = repository_key(root)
    found = []
    for path in sorted(snaps.glob("*.json")):
        data = _load(path)
        if data is None:
            continue
        if not any_root and (data.get("root") != key or data.get("id") != path.stem):
            continue
        found.append((path, data))
    return found


def snapshots(root: Path | str) -> list[dict[str, Any]]:
    """This repository's snapshots, newest first: id, time, kind, request, request_cut."""
    base = Path(os.path.realpath(root))
    rows = []
    for _path, data in _manifests(store_dir(base), base):
        request = data.get("request")
        rows.append(
            {
                "id": data["id"],
                "time": _local_time(data["id"]),
                "kind": data.get("kind") if data.get("kind") == "rewind" else "turn",
                "request": request if isinstance(request, str) else "",
                "request_cut": data.get("request_cut") is True,
            }
        )
    rows.reverse()
    return rows


def _local_time(snap_id: str) -> str:
    try:
        made = datetime.strptime(snap_id.split("-", 1)[0], "%Y%m%dT%H%M%S%fZ")
    except ValueError:
        return ""
    return made.replace(tzinfo=timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M")


# ------------------------------------------------------------------ rewind


@dataclass
class RewindResult:
    """What a rewind put back, removed, refused, and could not cover."""

    snapshot: str
    scope: str
    restored: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)
    not_covered: list[str] = field(default_factory=list)
    conversation: str | None = None
    before: str | None = None
    request: str = ""
    request_cut: bool = False

    def lines(self, *, preview: bool = False) -> list[str]:
        """Plain lines for the person: what goes back, what goes, what cannot."""
        put, gone = ("puts back", "removes") if preview else ("put back", "removed")
        out = [f"{put} {p}" for p in self.restored]
        out += [f"{gone} {p} (made after the snapshot)" for p in self.removed]
        if self.conversation:
            out.append(f"conversation: {self.conversation}")
        out += [f"refused {p!r}: {why}" for p, why in self.refused]
        if not (self.restored or self.removed or self.refused or self.conversation):
            out.append("the files are already as the snapshot holds them")
        out.append("cannot undo:")
        out += [f"- {item}" for item in self.not_covered]
        return out

    def event_skipped(self) -> list[dict[str, str]]:
        return [
            {"path": p, "reason": why} for p, why in self.refused[:EVENT_LIST_LIMIT]
        ]


def _read_object(store: Path, name: object, size: object = None) -> bytes | None:
    """The content named *name*, only when its digest matches its name."""
    if not isinstance(name, str) or not _OBJECT_NAME.match(name):
        return None
    path = _object_path(store, name)
    if _is_link(path) or not path.is_file():
        return None
    if path.stat().st_size > max(MAX_FILE_BYTES, MAX_CONVERSATION_BYTES):
        return None
    data = path.read_bytes()
    if _sha256(data) != name or (size is not None and len(data) != size):
        return None
    return data


def _file_digest(path: Path) -> str | None:
    try:
        return _sha256(path.read_bytes())
    except OSError:
        return None


def _write_target_problem(base: Path, rel: str) -> str | None:
    """Why *rel* may not be written or removed in *base*; None when it may."""
    from ract.workspace_path import is_secret_shaped

    problem = check_entry(base, base, rel)
    if problem is not None:
        return problem
    if is_secret_shaped(rel):
        return "a secret-shaped name is never restored"
    target = base / rel
    current = base
    for part in Path(rel).parts:
        current = current / part
        if _is_link(current):
            return "a path through a link or junction"
    if target.exists() and not target.is_file():
        return "not a plain file in the workspace"
    return None


def rewind(
    root: Path | str,
    snapshot: object,
    *,
    scope: str = "both",
    preview: bool = False,
) -> RewindResult:
    """Put the tree (and with *scope* the conversation) back as *snapshot* holds it.

    With *preview* nothing is written: the result says what would happen.
    Before anything is written the tree as it is now is snapshotted, so a
    rewind can itself be rewound. A bad id or scope raises ValueError.
    """
    if scope not in _SCOPES:
        raise ValueError(
            f"{scope!r} is not a rewind scope: use code, conversation or both"
        )
    snap_id = require_name(snapshot, "snapshot")
    base = Path(os.path.realpath(root))
    store = store_dir(base)
    data = _load(_manifest_path(store, snap_id))
    if (
        data is None
        or data.get("root") != repository_key(base)
        or data.get("id") != snap_id
    ):
        raise ValueError(f"no snapshot {snap_id!r} is recorded for this repository")
    raw_request = data.get("request")
    request = raw_request if isinstance(raw_request, str) else ""
    result = RewindResult(
        snapshot=snap_id,
        scope=scope,
        request=request,
        request_cut=data.get("request_cut") is True,
    )
    result.not_covered.extend(ALWAYS_NOT_COVERED)
    if data.get("git") is True:
        result.not_covered.append("files git ignores, which a snapshot does not copy")
    skipped_raw = data.get("skipped")
    left_out: set[str] = set()
    for item in skipped_raw if isinstance(skipped_raw, list) else []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            left_out.add(item["path"])
            reason = item.get("reason") if isinstance(item.get("reason"), str) else ""
            result.not_covered.append(f"{item['path']}: {reason or 'left out'}")
    if not preview:
        before = take(base, request="(the tree before a rewind)", kind="rewind")
        result.before = before.snapshot
        if not before.taken:
            result.not_covered.append(
                f"the tree as it was before this rewind: {before.reason}"
            )
    if scope in ("code", "both"):
        _rewind_code(base, store, data, left_out, result, preview)
    if scope in ("conversation", "both"):
        _rewind_conversation(base, store, data, result, preview)
    return result


def _rewind_code(
    base: Path,
    store: Path,
    data: dict[str, Any],
    left_out: set[str],
    result: RewindResult,
    preview: bool,
) -> None:
    files = data.get("files")
    if not isinstance(files, dict):
        result.refused.append(("files", "the snapshot's file list is not readable"))
        return
    for rel, entry in files.items():
        if not isinstance(rel, str):
            result.refused.append((repr(rel), "not a path"))
            continue
        why = _write_target_problem(base, rel)
        if why is None and (not isinstance(entry, dict) or set(entry) != _ENTRY_KEYS):
            why = "the snapshot's entry is not readable"
        if why is not None:
            result.refused.append((rel, why))
            continue
        target = base / rel
        if target.is_file() and _file_digest(target) == entry["o"]:
            continue  # already as the snapshot holds it
        content = _read_object(store, entry["o"], entry["n"])
        if content is None:
            result.refused.append(
                (rel, "the snapshot's copy is missing or does not match")
            )
            continue
        if not preview:
            write_atomic(target, content)
        result.restored.append(rel)
    now, _skipped, _git = _listing(base)
    for rel in now:
        if rel in files or rel in left_out:
            continue
        why = _write_target_problem(base, rel)
        if why is not None:
            result.refused.append((rel, why))
            continue
        if not preview:
            (base / rel).unlink(missing_ok=True)
        result.removed.append(rel)


def _rewind_conversation(
    base: Path,
    store: Path,
    data: dict[str, Any],
    result: RewindResult,
    preview: bool,
) -> None:
    from ract.workspace_state import check_state_path

    kept = data.get("conversation")
    if not isinstance(kept, dict) or set(kept) != {"session", "o"}:
        result.not_covered.append("the conversation: the snapshot kept no record of it")
        return
    try:
        record = session_record(base, kept["session"])
        check_state_path(record)
    except ValueError as exc:
        result.refused.append(("conversation", str(exc)))
        return
    if kept["o"] is None:
        if record.is_file():
            if not preview:
                record.unlink()
            result.conversation = (
                "the session record made after the snapshot is removed"
            )
        return
    content = _read_object(store, kept["o"])
    try:
        parsed = json.loads(content.decode("utf-8")) if content is not None else None
    except ValueError:
        parsed = None
    if not isinstance(parsed, dict):
        result.refused.append(
            ("conversation", "the snapshot's copy is missing or does not match")
        )
        return
    if record.is_file() and _file_digest(record) == kept["o"]:
        return
    if not preview:
        write_atomic(record, content)  # type: ignore[arg-type]
    result.conversation = "the session record is put back as it was"


# ------------------------------------------------------------------ turns


def before_turn(
    root: Path | str,
    intent: str,
    *,
    session_id: str | None,
    can_write: bool,
) -> SnapshotResult | None:
    """Snapshot the tree before a turn that can write, and report it.

    In a session the result is a ``checkpoint.created`` event; elsewhere a
    snapshot that was not taken is one ``note:`` line. A turn that cannot
    write (a plan, a question) takes none. A failure to snapshot never stops
    the turn: it is said plainly instead.
    """
    if not can_write:
        return None
    from ract import turn_context

    try:
        result = take(root, request=intent, session_id=session_id)
    except (OSError, ValueError) as exc:
        from ract.redaction import redact

        result = SnapshotResult(
            taken=False, reason=f"it failed: {redact(str(exc))[:200]}"
        )
    if turn_context.has_reporter():
        turn_context.report("checkpoint.created", result.event_data())
    else:
        note = result.note()
        if note is not None:
            print(f"note: {note}", flush=True)
    return result


def scopes() -> Iterable[str]:
    return _SCOPES


__all__ = [
    "ALWAYS_NOT_COVERED",
    "KEEP_SNAPSHOTS",
    "MAX_FILE_BYTES",
    "MAX_FILES",
    "MAX_SNAPSHOT_BYTES",
    "RewindResult",
    "SnapshotResult",
    "before_turn",
    "prune",
    "rewind",
    "session_record",
    "snapshots",
    "store_dir",
    "take",
]
