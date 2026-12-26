"""A snapshot of the whole working tree before each turn that can write, and ``/rewind``.

LR:: ``/undo`` and the step checkpoints keep only the files RACT's own
writers replaced or created (``undo_backup.save_before_replace``). A file a
shell command changed during a turn (a formatter, a code generator, ``mv``,
``rm``) was never saved, so nothing could put it back. Before each turn that
can write, the whole tree is now copied into a content store: one file per
distinct content, named by its SHA-256, and one manifest per snapshot that
maps each relative path to its content. ``/rewind`` puts the tree back as a
snapshot holds it, removes the files made after it, and can put back the
conversation (the session record and its memory arena) too.

The store lives in the user state folder, keyed by the repository's
resolved path, never in the workspace, and never in the repository's own
git data: no commit, ref, index entry or stash is made. Git is used only to
read which files it ignores (``git ls-files``, which writes nothing).

What a snapshot leaves out is said, never hidden: files git ignores, links
and junctions (not followed), secret-shaped files and credentials folders
(``SECRET_RULE``, not copied into another folder), files over
``MAX_FILE_BYTES``, and every folder named ``.git`` or ``.ract`` at any
depth. A tree over ``MAX_FILES`` files or ``MAX_SNAPSHOT_BYTES`` bytes is
not snapshotted at all, and the turn says so.

A rewind never destroys what it cannot give back. Before it writes, it
checks that the tree as it is now fits a snapshot, reads and verifies every
copy it will write, and then snapshots the tree as it is now. If any of
that fails, nothing is changed. A file is overwritten or removed only when
that new snapshot holds its content; any other file is kept and named.

A manifest is read as hostile data, whoever wrote it: the id is a name, the
manifest is size-capped and its schema closed, it must name this
repository, every path passes ``undo_backup.check_entry`` and the stricter
rules here (no ``.git`` or ``.ract`` part at any depth, no credentials
folder, no route through a link or junction, checked again just before
each write), every content name is 64 hex digits, and content is written
only when its SHA-256 matches its name.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import weakref
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ract import file_lock
from ract.undo_backup import check_entry, repository_key, require_name
from ract.workspace_path import SSH_KEY_NAMES

SCHEMA = "ract.snapshot/1"
KEEP_SNAPSHOTS = 20
# A file over this size is left out of the snapshot and named.
MAX_FILE_BYTES = 8 * 1024 * 1024
# A tree over either bound is not snapshotted at all, and the turn says so.
MAX_FILES = 20_000
MAX_SNAPSHOT_BYTES = 256 * 1024 * 1024
# A manifest larger than this is not read.
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
# The session record or memory arena kept with a snapshot.
MAX_CONVERSATION_BYTES = 4 * 1024 * 1024
# The request kept to re-propose; a longer one is shown, never sent again.
MAX_REQUEST_CHARS = 4000
# Lists in an event: at most this many entries, then a count of the rest.
EVENT_LIST_LIMIT = 200
# The store lock: a file in the store, held with the system's file lock.
STORE_LOCK_NAME = "store.lock"
# A taker waits this long for the store lock, then is told to try again.
LOCK_WAIT_SECONDS = 15.0
# Between two tries for the store lock.
_LOCK_PAUSE_SECONDS = 0.05
# git ls-files must list the tree within this, or no snapshot is taken.
GIT_LIST_TIMEOUT_SECONDS = 60.0

_OBJECT_NAME = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_NAME = re.compile(r"^\d{8}T\d{12}Z-[0-9a-f]{6}\.json$")
_ENTRY_KEYS = {"o", "n", "m", "c", "i"}
_CONVERSATION_KEYS = {"session", "o", "memory"}
_TOP_KEYS = {
    "schema",
    "root",
    "id",
    "time",
    "kind",
    "request",
    "request_cut",
    "request_masked",
    "git",
    "files",
    "skipped",
    "conversation",
}
_SCOPES = ("code", "conversation", "both")

# Folder names never copied or written, at any depth (casefolded, with
# trailing dots and spaces removed, as Windows reads a name).
_STATE_FOLDERS = frozenset({".git", ".ract"})
_SECRET_FOLDERS = frozenset({".ssh", ".aws", ".gnupg", ".docker", ".kube", ".azure"})
_SECRET_NAMES = frozenset(
    {
        "credentials",
        "credentials.json",
        "local.settings.json",
        ".npmrc",
        ".htpasswd",
        ".pgpass",
        "kubeconfig",
        "ract.yaml",
        "ract.yml",
    }
)
# Every OpenSSH private key name, each also with any extension. Not
# "identity": identity.py is source.
_KEY_FILES = tuple(sorted(SSH_KEY_NAMES - {"identity"}))
_SECRET_GLOBS = (
    "kubeconfig.*",
    "*.kubeconfig",
    ".yarnrc",
    ".yarnrc.*",
    "*.tfvars",
    "*.tfvars.json",
    "*.tfstate",
    "*.tfstate.backup",
    "*.ovpn",
    "*.p8",
    "secrets.json",
    "secrets.yaml",
    "secrets.yml",
    "secrets.toml",
    "secrets.ini",
    "secrets.env",
    "secrets.txt",
    "*service*account*key*.json",
    "*service*account*cred*.json",
    "deploy_key",
    "*private_key",
    "*secret_key",
    "*api_key",
    "*ssh_key",
    *_KEY_FILES,
    *(f"{name}.*" for name in _KEY_FILES),
    "client_secret*.json",
    # Not *service?account*.json: service_account_schema.json is not a key.
    "*service?account.json",
    "*serviceaccount.json",
    "*firebase-adminsdk*.json",
    # Cloud console key downloads (user_accessKeys.csv, credentials.csv).
    "*accesskeys.csv",
    "*credentials.csv",
)
# Data files only: credentials.py, token.py or api_key.py is source and is
# not named. A data file is one of these suffixes.
_DATA_SUFFIXES = (".txt", ".json", ".yaml", ".yml", ".toml", ".ini", ".env")
_DATA_STEMS = (
    "credentials",
    "credentials.*",
    "credentials-*",
    "credentials_*",
    "*_credentials",
    "*-credentials",
    "secrets",
    "secrets.*",
    "secrets-*",
    "secrets_*",
    "secret",
    ".secrets",
    "*.secret",
    "key",
    "keyfile",
    "sa-key",
    "sa_key",
    "*-sa-key",
    "*_sa_key",
    "*apikey",
    "*api-key",
    "*secret-key",
    "*private-key",
    "*access_key",
    "*access-key",
    "*api_keys",
    "*api-keys",
    "*access_keys",
    "*secret_keys",
    "*private_keys",
    "token",
    "auth",
    "*access_token",
    "*access-token",
    "*auth_token",
    "*auth-token",
    "*refresh_token",
    "*refresh-token",
    "*api_token",
    "*api-token",
    "*bot_token",
    "*bot-token",
    "*id_token",
    "*id-token",
    "password",
    "passwords",
    "*_password",
    "*-password",
    "*_passwords",
    "*-passwords",
)
_DATA_GLOBS = tuple(stem + suffix for stem in _DATA_STEMS for suffix in _DATA_SUFFIXES)
# A bare key or token name is often ordinary data (sort_key.json,
# design_token.json): only a .txt or .env file is presumed to hold one, and a
# public key is not a secret.
_TEXT_SUFFIXES = (".txt", ".env")
_TEXT_STEMS = ("*_key", "*-key", "*_token", "*-token")
_TEXT_GLOBS = tuple(stem + suffix for stem in _TEXT_STEMS for suffix in _TEXT_SUFFIXES)
_PUBLIC_KEY_GLOBS = ("*public_key.*", "*public-key.*")
# A data file in a folder named secrets, at any depth (secrets/prod.json), is
# presumed secret, schema or not; source and prose there are not.
_SECRET_DATA_FOLDERS = frozenset({"secrets"})
# Said in the docs and on a rewind, word for word with the code above.
SECRET_RULE = (
    "secret-shaped files (as RACT names them everywhere, such as .env, "
    "*.pem, *.key, *.p12, .netrc and .pypirc), the folders .ssh, .aws, "
    ".gnupg, .docker, .kube, .azure and .config/gcloud at any depth, and "
    "the names credentials, credentials.json, local.settings.json, .npmrc, "
    ".htpasswd, .pgpass, kubeconfig, kubeconfig.*, *.kubeconfig, ract.yaml, "
    "ract.yml, .yarnrc, .yarnrc.*, *.tfvars, *.tfvars.json, *.tfstate, "
    "*.tfstate.backup, *.ovpn, *.p8, secrets.json (and .yaml, .yml, .toml, "
    ".ini, .env, .txt), *service*account*key*.json, "
    "*service*account*cred*.json, *service?account.json, "
    "*serviceaccount.json, *firebase-adminsdk*.json, client_secret*.json, "
    "*accesskeys.csv, *credentials.csv, deploy_key, *private_key, "
    "*secret_key, *api_key, *ssh_key, id_dsa, id_ecdsa, id_ecdsa_sk, "
    "id_ed25519, id_ed25519_sk, id_rsa and id_xmss (and each with any "
    "extension), the data files (.txt, .json, .yaml, .yml, .toml, .ini or "
    ".env) named credentials, credentials.*, credentials-*, credentials_*, "
    "*_credentials, *-credentials, secrets, secrets.*, secrets-*, secrets_*, "
    "secret, .secrets, *.secret, key, keyfile, sa-key, sa_key, *-sa-key, "
    "*_sa_key, *apikey, *api-key, *secret-key, *private-key, *access_key, "
    "*access-key, *api_keys, *api-keys, *access_keys, *secret_keys, "
    "*private_keys, token, auth, *access_token, *access-token, *auth_token, "
    "*auth-token, *refresh_token, *refresh-token, *api_token, *api-token, "
    "*bot_token, *bot-token, *id_token, *id-token, password, passwords, "
    "*_password, *-password, *_passwords or *-passwords, the .txt and .env "
    "files named *_key, *-key, *_token or *-token (not *public_key or "
    "*public-key), and every data file in a folder named secrets, every one "
    "also with .bak"
)

# What no snapshot covers, said on every rewind.
ALWAYS_NOT_COVERED = (
    "changes a command made outside this workspace",
    "effects outside the files: network requests, pushes, messages, "
    "installed packages, databases and services",
    "every .git folder (commits, refs, index, stash) and RACT's .ract "
    "folders, at any depth, which a snapshot never copies or writes",
    "file permissions and times, and empty folders made since: only file "
    "contents are put back",
)


def _fold(rel: str) -> str:
    """*rel* as the file system compares names: casefolded on Windows and macOS."""
    return rel.casefold() if os.name == "nt" or sys.platform == "darwin" else rel


def _masked(exc: BaseException) -> str:
    """A failure in words, masked and cut, with no path in it."""
    from ract.redaction import redact

    if isinstance(exc, OSError) and exc.strerror:
        text = exc.strerror
    else:
        text = type(exc).__name__
    return redact(text)[:200]


def store_dir(root: Path | str) -> Path:
    """This repository's snapshot store, in the user state folder."""
    from ract.core.keys import _default_state_dir

    digest = hashlib.sha256(repository_key(root).encode("utf-8")).hexdigest()[:16]
    return _default_state_dir() / "snapshots" / digest


def _object_path(store: Path, name: str) -> Path:
    return store / "objects" / name[:2] / name[2:]


def _manifest_path(store: Path, snap_id: str) -> Path:
    return store / "snaps" / f"{snap_id}.json"


def _is_link(path: Path | str) -> bool:
    from ract.workspace_path import _is_link_or_junction

    return _is_link_or_junction(Path(path))


def session_record(root: Path, session_id: str) -> Path:
    """Where the session record of *session_id* lives in this workspace."""
    name = require_name(session_id, "session id")
    return root / ".ract" / "sessions" / f"{name}.json"


def memory_arena(root: Path, session_id: str) -> Path:
    """Where the memory arena of *session_id* lives in this workspace."""
    name = require_name(session_id, "session id")
    return root / ".ract" / "memory" / f"{name}.json"


# ------------------------------------------------------------------ the store


def _private_dir(path: Path) -> None:
    """Make *path* (and its parents); on POSIX the store's folders are 0700."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)


def _write_private(path: Path, data: bytes, *, sync: bool) -> None:
    """Write a store file whole: an exclusive temporary file (0600), then one rename.

    Objects are not synced, since every read checks their digest; a
    manifest is.
    """
    _private_dir(path.parent)
    handle, temp = tempfile.mkstemp(prefix=".", suffix=".ract-tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            if sync:
                out.flush()
                os.fsync(out.fileno())
        os.replace(temp, path)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError as exc:
            print(f"[tree_snapshot] a temporary file stays: {_masked(exc)}", flush=True)
        raise


class StoreBusy(Exception):
    """Another RACT holds this project's snapshot store."""


_held = threading.local()


@contextmanager
def _store_lock(store: Path) -> Iterator[None]:
    """Hold the store for take, prune and rewind; re-entrant within a thread.

    The lock is the operating system's exclusive lock on the file
    ``store.lock`` (``file_lock``, as for RACT's other state files). The
    system lets go of it when its holder ends, however it ends, so there is
    no stale lock to judge or break and no clock to trust. A ``lock``
    folder left by an earlier build is not looked at.
    """
    depth: dict[str, int] = getattr(_held, "depth", None) or {}
    _held.depth = depth
    key = os.fspath(store)
    if depth.get(key):
        depth[key] += 1
        try:
            yield
        finally:
            depth[key] -= 1
        return
    fd = _locked_file(store)
    try:
        try:
            depth[key] = 1
            yield
        finally:
            depth[key] = 0
            file_lock.unlock(fd, what="the snapshot store")
    finally:
        _close(fd)


def _locked_file(store: Path) -> int:
    """Open and lock the store's lock file; the open file stays locked.

    A file removed or replaced while it was being locked is not the store's
    lock any more, so it is let go and the one now at the name is tried.
    """
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    path = store / STORE_LOCK_NAME
    while True:
        try:
            _private_dir(store)
        except OSError as exc:
            print(f"[tree_snapshot] the store was not made: {_masked(exc)}", flush=True)
            raise StoreBusy(
                "this project's snapshot store cannot be locked; see the log"
            ) from None
        fd = _open_lock_file(path)
        try:
            _take_lock(fd, deadline)
            if _same_file(fd, path):
                return fd
            file_lock.unlock(fd, what="a replaced snapshot store lock")
        except BaseException:
            _close(fd)
            raise
        _close(fd)
        if time.monotonic() >= deadline:
            raise StoreBusy("another RACT is using this project's snapshots; try again")
        time.sleep(_LOCK_PAUSE_SECONDS)


def _same_file(fd: int, path: Path) -> bool:
    try:
        held, named = os.stat(fd), os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return (held.st_dev, held.st_ino) == (named.st_dev, named.st_ino)


def _close(fd: int) -> None:
    try:
        os.close(fd)
    except OSError as exc:
        print(
            f"[tree_snapshot] the store lock was not closed: {_masked(exc)}", flush=True
        )


def _open_lock_file(path: Path) -> int:
    """Open the store's lock file, made if missing; a link is never followed."""
    try:
        if _is_link(path):
            raise OSError(f"{path.name} is a link")
        flags = os.O_RDWR | os.O_CREAT
        flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        return os.open(path, flags, 0o600)
    except OSError as exc:
        print(
            f"[tree_snapshot] the store lock was not opened: {_masked(exc)}", flush=True
        )
        raise StoreBusy(
            "this project's snapshot store cannot be locked; see the log"
        ) from None


def _take_lock(fd: int, deadline: float) -> None:
    """Try for the lock until *deadline* (time.monotonic) has passed."""
    while True:
        try:
            file_lock.lock_exclusive(fd, contended=_Contended, retries=1)
            return
        except _Contended:
            if time.monotonic() >= deadline:
                raise StoreBusy(
                    "another RACT is using this project's snapshots; try again"
                ) from None
            time.sleep(_LOCK_PAUSE_SECONDS)
        except OSError as exc:
            # A lock fault that is not contention: log the masked reason, then
            # the same clean StoreBusy the folder path gives.
            print(f"[tree_snapshot] the store lock failed: {_masked(exc)}", flush=True)
            raise StoreBusy(
                "this project's snapshot store cannot be locked; see the log"
            ) from None


class _Contended(Exception):
    """One try for the store lock found it held."""

    def __init__(self, tries: int) -> None:
        super().__init__(f"held after {tries} try")


# ------------------------------------------------------------------ rules


def _part_problem(part: str) -> str | None:
    if os.name == "nt" and part.rstrip(" .") != part:
        return "a name ending in a dot or a space, which Windows reads differently"
    if part.rstrip(" .").casefold() in _STATE_FOLDERS:
        return _STATE_REASON
    return None


_STATE_REASON = "a .git or .ract folder, never copied or written"


def _text_problem(rel: str) -> str | None:
    """The path-text rules, without touching the disk."""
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
    for part in parts:
        problem = _part_problem(part)
        if problem is not None:
            return problem
    if os.name == "nt" and any(_is_device_name(part) for part in parts):
        return "a Windows device name"
    return None


def _secret_problem(rel: str) -> str | None:
    """Why *rel* is never copied or restored as a secret, or None (``SECRET_RULE``)."""
    from ract.workspace_path import is_secret_shaped

    parts = [part.rstrip(" .").casefold() for part in rel.replace("\\", "/").split("/")]
    folders = parts[:-1]
    if any(part in _SECRET_FOLDERS for part in folders) or any(
        a == ".config" and b == "gcloud" for a, b in zip(folders, folders[1:])
    ):
        return "in a credentials folder, not copied"
    name = parts[-1]
    bare = name[: -len(".bak")] if name.endswith(".bak") else name
    data_file = bare.endswith(_DATA_SUFFIXES)
    if (
        is_secret_shaped(rel)
        or is_secret_shaped(bare)
        or bare in _SECRET_NAMES
        or any(fnmatch.fnmatchcase(bare, glob) for glob in _SECRET_GLOBS)
        or any(fnmatch.fnmatchcase(bare, glob) for glob in _DATA_GLOBS)
        or (
            any(fnmatch.fnmatchcase(bare, glob) for glob in _TEXT_GLOBS)
            and not any(fnmatch.fnmatchcase(bare, glob) for glob in _PUBLIC_KEY_GLOBS)
        )
        or (data_file and any(part in _SECRET_DATA_FOLDERS for part in folders))
    ):
        return "a secret-shaped file is not copied"
    return None


def is_secret_path(rel: str) -> bool:
    """True when ``SECRET_RULE`` names the root-relative path *rel*.

    The one rule for a file that is never copied out of the tree: a snapshot
    leaves it out, and so does the request context a model is shown.
    """
    return _secret_problem(rel) is not None


_MISSING = object()


def _folder_problem(root: Path, folder: str, cache: dict[str, Any]) -> str | None:
    """Why files in *folder* (relative) are not copied, one disk check per folder."""
    hit = cache.get(folder, _MISSING)
    if hit is not _MISSING:
        return hit
    problem: str | None = None
    current = ""
    for part in folder.split("/") if folder else []:
        current = f"{current}/{part}" if current else part
        found = cache.get(current, _MISSING)
        if found is _MISSING:
            found = (
                "in a linked or junctioned folder, not followed"
                if _is_link(root / current)
                else None
            )
            cache[current] = found
        problem = found
        if problem is not None:
            break
    cache[folder] = problem
    return problem


def _why_left_out(
    root: Path, rel: str, cache: dict[str, Any] | None = None
) -> str | None:
    """Why *rel* is not snapshotted (and so never removed by a rewind), or None."""
    problem = _text_problem(rel)
    if problem is not None:
        return problem
    folder = rel.replace("\\", "/").rpartition("/")[0]
    problem = _folder_problem(root, folder, {} if cache is None else cache)
    if problem is not None:
        return problem
    return _secret_problem(rel)


_REPARSE_POINT = 0x400


def _plain_stat(path: str) -> tuple[os.stat_result | None, str | None]:
    """One ``lstat``: the stat of a plain file, or why it is left out (None, None when absent)."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        return None, f"could not be read: {_masked(exc)}"
    if (
        stat.S_ISLNK(info.st_mode)
        or getattr(info, "st_file_attributes", 0) & _REPARSE_POINT
    ):
        return None, "a link or junction, not followed"
    if not stat.S_ISREG(info.st_mode):
        return None, None  # a folder (a nested repository) or a device: not a file
    return info, None


# ------------------------------------------------------------------ listing


def _git_listing(root: Path, *, report: bool = True) -> list[str] | None:
    """Tracked and untracked files git does not ignore, or None outside git.

    With *report* false a git that cannot start is not printed here: the
    caller says it once in its own words.
    """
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
            timeout=GIT_LIST_TIMEOUT_SECONDS,
        )
    except OSError as exc:
        if report:
            print(
                f"[tree_snapshot] git could not list the files: {_masked(exc)}",
                flush=True,
            )
        return None
    if listed.returncode != 0:
        return None
    names = listed.stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return sorted({name for name in names if name})


def _walk_listing(
    root: Path, skipped: list[tuple[str, str]], skip_dirs: Iterable[str] = ()
) -> list[str]:
    """Every file under *root*: no .git or .ract folder at any depth, links not followed.

    A folder named in *skip_dirs* (in any letter case) is not entered and not
    reported.
    """
    found: list[str] = []
    skip = frozenset(name.casefold() for name in skip_dirs)
    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        rel_dir = here.relative_to(root).as_posix()
        keep = []
        for name in sorted(dirs):
            if name.casefold() in skip:
                continue
            rel = name if rel_dir == "." else f"{rel_dir}/{name}"
            problem = _part_problem(name)
            if problem is not None:
                # A .git or .ract folder is said once, in ALWAYS_NOT_COVERED.
                if problem != _STATE_REASON:
                    skipped.append((rel, problem))
                continue
            if _is_link(here / name):
                skipped.append((rel, "a link or junction, not followed"))
                continue
            secret = _secret_problem(f"{rel}/x")
            if secret is not None and secret.startswith("in a credentials folder"):
                skipped.append((rel, "a credentials folder, not copied"))
                continue
            keep.append(name)
        dirs[:] = keep
        for name in sorted(files):
            found.append(name if rel_dir == "." else f"{rel_dir}/{name}")
    return found


def _in_repository(root: Path) -> bool:
    """True when *root* or a folder above it holds a ``.git`` entry."""
    here = Path(os.path.abspath(root))
    return any(os.path.lexists(folder / ".git") for folder in (here, *here.parents))


def _ignored_by_repository(root: Path) -> bool:
    """True when the enclosing git repository ignores the folder *root* itself."""
    from ract.git_run import run_git

    try:
        checked = run_git(
            "check-ignore", "-q", "--", ".", cwd=root, timeout=GIT_LIST_TIMEOUT_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"[tree_snapshot] git check-ignore failed: {_masked(exc)}", flush=True)
        return False
    return checked.returncode == 0


# Projects whose git listing timed out once: walked at once after that.
_GIT_TIMED_OUT: set[str] = set()

GIT_UNLISTED_NOTE = (
    "git could not list the project's files, so .gitignore is not applied; "
    "secret-shaped files and ignored folders are still left out"
)
IGNORED_PROJECT_NOTE = (
    "the project folder is ignored by the enclosing git repository; "
    "no file is sent as context"
)


def readable_files(
    root: Path, skip_dirs: Iterable[str] = ()
) -> tuple[list[tuple[str, os.stat_result]], str | None]:
    """The plain files under *root* that may be shown to a model, and a note or None.

    Each is ``(relative path, lstat result)``. In a git work tree git lists
    them (tracked and untracked, never a file git ignores; a nested
    repository or submodule is a folder, not a file, and is not listed).
    When the enclosing repository ignores *root* itself nothing is listed
    and the note says so. Outside git, or when git cannot list in a
    repository, the tree is walked without entering a folder whose
    casefolded name is in *skip_dirs*; then the note says that .gitignore
    was not applied. A git timeout is remembered for *root*, and later
    calls walk at once. Either way no name has a ``.git`` or ``.ract`` part,
    passes through a linked or junctioned folder, is itself a link or
    junction, or is named by ``SECRET_RULE``.
    """
    note: str | None = None
    key = os.path.abspath(root)
    names: list[str] | None = None
    if key not in _GIT_TIMED_OUT:
        try:
            names = _git_listing(root, report=False)
        except subprocess.TimeoutExpired:
            _GIT_TIMED_OUT.add(key)
            names = None
    if names is None:
        if _in_repository(root):
            note = GIT_UNLISTED_NOTE
        names = _walk_listing(root, [], skip_dirs)
    elif not names and _ignored_by_repository(root):
        note = IGNORED_PROJECT_NOTE
    found: list[tuple[str, os.stat_result]] = []
    cache: dict[str, Any] = {}
    prefix = os.fspath(root)
    for rel in names:
        if _why_left_out(root, rel, cache) is not None:
            continue
        info, _why = _plain_stat(os.path.join(prefix, rel))
        if info is not None:
            found.append((rel, info))
    return found, note


@dataclass
class _Listing:
    files: dict[str, os.stat_result]
    skipped: list[tuple[str, str]]
    git: bool
    # Why the tree cannot be snapshotted (over a bound), or None.
    problem: str | None = None


def _listing(root: Path) -> _Listing:
    """What a snapshot of *root* would copy and leave out, without reading any file."""
    skipped: list[tuple[str, str]] = []
    try:
        names = _git_listing(root)
    except subprocess.TimeoutExpired:
        return _Listing(
            {},
            [],
            True,
            problem=f"git did not list the files within {GIT_LIST_TIMEOUT_SECONDS:g} s",
        )
    used_git = names is not None
    if names is None:
        names = _walk_listing(root, skipped)
    files: dict[str, os.stat_result] = {}
    cache: dict[str, Any] = {}
    prefix = os.fspath(root)
    total = 0
    for rel in names:
        if rel.endswith(".ract-tmp"):
            continue  # a temporary file of RACT's own, never a file of the tree
        why = _why_left_out(root, rel, cache)
        if why == _STATE_REASON:
            continue  # said once, in ALWAYS_NOT_COVERED
        info = None
        if why is None:
            info, why = _plain_stat(os.path.join(prefix, rel))
        if why is None and info is not None and info.st_size > MAX_FILE_BYTES:
            why = f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB"
        if why is not None:
            skipped.append((rel, why))
        elif info is not None:
            files[rel] = info
            total += info.st_size
    listing = _Listing(files, skipped, used_git)
    if len(files) > MAX_FILES:
        listing.problem = (
            f"the tree has {len(files)} files, over the {MAX_FILES} a snapshot holds"
        )
    elif total > MAX_SNAPSHOT_BYTES:
        listing.problem = (
            f"the tree is over the {MAX_SNAPSHOT_BYTES // (1024 * 1024)} MiB a "
            "snapshot holds"
        )
    return listing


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


def _put_object(store: Path, data: bytes, *, verify: bool = False) -> str:
    """Keep *data*; with *verify*, a copy already there is trusted only once re-hashed."""
    name = _sha256(data)
    target = _object_path(store, name)
    try:
        present = (
            not _is_link(target)
            and target.is_file()
            and target.stat().st_size == len(data)
        )
    except OSError:
        present = False
    if present and verify:
        present = _read_object(store, name, len(data)) is not None
    if not present:
        _write_private(target, data, sync=False)
    return name


def _request_text(request: str) -> tuple[str, bool, bool]:
    """The request as kept: masked, cut; and whether it was cut, and masked."""
    from ract.redaction import redact

    raw = request or ""
    text = redact(raw)
    masked = text != raw
    if len(text) > MAX_REQUEST_CHARS:
        return text[:MAX_REQUEST_CHARS], True, masked
    return text, False, masked


def _newest(store: Path, root: Path) -> dict[str, Any] | None:
    """The newest readable manifest of this repository, reading no other."""
    snaps = store / "snaps"
    if not snaps.is_dir() or _is_link(snaps):
        return None
    key = repository_key(root)
    names = sorted(
        (p for p in snaps.iterdir() if _MANIFEST_NAME.match(p.name)), reverse=True
    )
    for path in names:
        data = _load(path)
        if data is not None and data.get("root") == key and data.get("id") == path.stem:
            return data
    return None


def _entry_for(info: os.stat_result, name: str, size: int) -> dict[str, Any]:
    return {
        "o": name,
        "n": size,
        "m": info.st_mtime_ns,
        "c": info.st_ctime_ns,
        "i": info.st_ino,
    }


def take(
    root: Path | str,
    *,
    request: str = "",
    session_id: str | None = None,
    kind: str = "turn",
    prune_after: bool = True,
    conversation: Any = _MISSING,
) -> SnapshotResult:
    """Snapshot the whole tree of *root* into the content store.

    Over ``MAX_FILES`` files or ``MAX_SNAPSHOT_BYTES`` bytes nothing is kept
    and the result says why. *session_id* names the session whose record and
    memory arena are kept for a conversation rewind; *conversation*, when
    given, is that conversation as ``read_conversation`` read it earlier
    (the turn snapshot reads it on the turn's own thread, at turn start).
    """
    base = Path(os.path.realpath(root))
    store = store_dir(base)
    try:
        with _store_lock(store):
            return _take(
                base, store, request, session_id, kind, prune_after, conversation
            )
    except StoreBusy as exc:
        return SnapshotResult(taken=False, reason=str(exc))


def read_conversation(
    root: Path | str, session_id: str | None
) -> dict[str, Any] | None:
    """The session record and memory arena bytes of *session_id* now, each capped.

    None when there is no session, or either cannot be kept (a link, or over
    ``MAX_CONVERSATION_BYTES``); a missing file is None in the result.
    """
    if session_id is None:
        return None
    base = Path(os.path.realpath(root))
    try:
        paths = {
            "record": session_record(base, session_id),
            "memory": memory_arena(base, session_id),
        }
    except ValueError:
        return None
    read: dict[str, Any] = {"session": session_id}
    for key, path in paths.items():
        try:
            if _is_link(path):
                return None
            if not path.is_file():
                read[key] = None
                continue
            with open(path, "rb") as handle:
                data = handle.read(MAX_CONVERSATION_BYTES + 1)
        except OSError:
            return None
        if len(data) > MAX_CONVERSATION_BYTES:
            return None
        read[key] = data
    return read


def _take(
    base: Path,
    store: Path,
    request: str,
    session_id: str | None,
    kind: str,
    prune_after: bool,
    conversation_read: Any = _MISSING,
) -> SnapshotResult:
    from ract import turn_context

    listing = _listing(base)
    if listing.problem is not None:
        return SnapshotResult(taken=False, reason=listing.problem)
    # The snapshot before a rewind is what the rewind gives back from, so it
    # hashes every file and re-checks every copy: a stat can miss an edit.
    careful = kind == "rewind"
    newest = None if careful else _newest(store, base)
    previous = newest.get("files") if newest is not None else None
    previous = previous if isinstance(previous, dict) else {}
    skipped = list(listing.skipped)
    entries: dict[str, dict[str, Any]] = {}
    for rel, info in listing.files.items():
        if turn_context.cancelled():
            # The turn was stopped: its snapshot stops too, and keeps nothing.
            return SnapshotResult(taken=False, reason="the turn was stopped")
        old = previous.get(rel)
        if (
            isinstance(old, dict)
            and old.get("n") == info.st_size
            and old.get("m") == info.st_mtime_ns
            and old.get("c") == info.st_ctime_ns
            and old.get("i") == info.st_ino
            and isinstance(old.get("o"), str)
            and _OBJECT_NAME.match(old["o"])
        ):
            # The newest snapshot names this content, so pruning kept it; a
            # copy that is gone anyway stops a rewind before it writes.
            entries[rel] = _entry_for(info, old["o"], info.st_size)
            continue
        try:
            with open(base / rel, "rb") as handle:
                opened = os.fstat(handle.fileno())
                if (opened.st_ino, opened.st_dev) != (info.st_ino, info.st_dev):
                    skipped.append((rel, "changed while it was copied"))
                    continue
                data = handle.read(MAX_FILE_BYTES + 1)
        except OSError as exc:
            skipped.append((rel, f"could not be read: {_masked(exc)}"))
            continue
        if len(data) > MAX_FILE_BYTES:
            skipped.append((rel, f"larger than {MAX_FILE_BYTES // (1024 * 1024)} MiB"))
            continue
        name = _put_object(store, data, verify=careful)
        entries[rel] = _entry_for(info, name, len(data))
    if conversation_read is not _MISSING:
        conversation = _keep_read(store, conversation_read)
    elif session_id is not None:
        conversation = _keep_conversation(store, base, session_id)
    else:
        conversation = None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    snap_id = f"{stamp}-{uuid.uuid4().hex[:6]}"
    text, cut, masked = _request_text(request)
    manifest = {
        "schema": SCHEMA,
        "root": repository_key(base),
        "id": snap_id,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kind": kind if kind in ("turn", "rewind") else "turn",
        "request": text,
        "request_cut": cut,
        "request_masked": masked,
        "git": listing.git,
        "files": entries,
        "skipped": [{"path": p, "reason": why} for p, why in skipped],
        "conversation": conversation,
    }
    _write_private(
        _manifest_path(store, snap_id),
        json.dumps(manifest, indent=1).encode("utf-8"),
        sync=True,
    )
    if prune_after:
        prune(base)
    return SnapshotResult(
        taken=True,
        snapshot=snap_id,
        files=len(entries),
        size=sum(int(e["n"]) for e in entries.values()),
        skipped=skipped,
    )


def _keep_file(store: Path, path: Path) -> tuple[bool, str | None]:
    """``(kept, content name)``: (True, None) when there is no file to keep."""
    if _is_link(path):
        return False, None
    if not path.is_file():
        return True, None
    if path.stat().st_size > MAX_CONVERSATION_BYTES:
        return False, None
    return True, _put_object(store, path.read_bytes(), verify=True)


def _keep_read(store: Path, read: Any) -> dict[str, Any] | None:
    """Keep a conversation ``read_conversation`` read; None when it was not readable."""
    if not isinstance(read, dict) or not isinstance(read.get("session"), str):
        return None
    names: dict[str, str | None] = {}
    for key in ("record", "memory"):
        data = read.get(key)
        names[key] = (
            _put_object(store, data, verify=True) if isinstance(data, bytes) else None
        )
    return {"session": read["session"], "o": names["record"], "memory": names["memory"]}


def _keep_conversation(
    store: Path, base: Path, session_id: str
) -> dict[str, Any] | None:
    """The session record and memory arena as they are now, or None when not kept."""
    try:
        record = session_record(base, session_id)
        arena = memory_arena(base, session_id)
    except ValueError:
        return None
    kept_record, record_name = _keep_file(store, record)
    kept_arena, arena_name = _keep_file(store, arena)
    if not (kept_record and kept_arena):
        return None
    return {"session": session_id, "o": record_name, "memory": arena_name}


def _named_objects(data: dict[str, Any]) -> set[str]:
    named: set[str] = set()
    files = data.get("files")
    for entry in files.values() if isinstance(files, dict) else []:
        if isinstance(entry, dict) and isinstance(entry.get("o"), str):
            named.add(entry["o"])
    conversation = data.get("conversation")
    if isinstance(conversation, dict):
        for key in ("o", "memory"):
            if isinstance(conversation.get(key), str):
                named.add(conversation[key])
    return named


def prune(root: Path | str, keep: int | None = None) -> None:
    """Keep the newest *keep* (``KEEP_SNAPSHOTS``) snapshots and the contents they name.

    Only files named like a manifest count. Nothing is pruned at or under
    *keep*, and no content is removed when any kept manifest cannot be read
    (it may name that content).
    """
    keep = KEEP_SNAPSHOTS if keep is None else keep
    base = Path(os.path.realpath(root))
    store = store_dir(base)
    snaps = store / "snaps"
    if not snaps.is_dir() or _is_link(snaps):
        return
    try:
        with _store_lock(store):
            manifests = sorted(
                p
                for p in snaps.iterdir()
                if _MANIFEST_NAME.match(p.name) and not _is_link(p)
            )
            if len(manifests) <= keep:
                return
            for old in manifests[: len(manifests) - keep]:
                old.unlink(missing_ok=True)
            named: set[str] = set()
            for path in manifests[len(manifests) - keep :]:
                data = _load(path)
                if data is None:
                    return  # it may name content: keep every object
                named |= _named_objects(data)
            objects = store / "objects"
            if not objects.is_dir() or _is_link(objects):
                return
            for folder in objects.iterdir():
                if not folder.is_dir() or _is_link(folder):
                    continue
                for item in folder.iterdir():
                    name = folder.name + item.name
                    if (
                        _OBJECT_NAME.match(name)
                        and name not in named
                        and not _is_link(item)
                    ):
                        item.unlink(missing_ok=True)
    except StoreBusy as exc:
        print(f"[tree_snapshot] not pruned now: {exc}", flush=True)


# ------------------------------------------------------------------ read


def _load(path: Path) -> dict[str, Any] | None:
    """A manifest's data when it is a plain, bounded, well-formed file, else None."""
    try:
        if _is_link(path) or not path.is_file():
            return None
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != _TOP_KEYS or data["schema"] != SCHEMA:
        return None
    return data


def _manifests(store: Path, root: Path) -> list[tuple[Path, dict[str, Any]]]:
    snaps = store / "snaps"
    if not snaps.is_dir() or _is_link(snaps):
        return []
    key = repository_key(root)
    found = []
    for path in sorted(p for p in snaps.iterdir() if _MANIFEST_NAME.match(p.name)):
        data = _load(path)
        if data is None or data.get("root") != key or data.get("id") != path.stem:
            continue
        found.append((path, data))
    return found


def snapshots(root: Path | str) -> list[dict[str, Any]]:
    """This repository's snapshots, newest first.

    Each row: id, time, kind, request, request_cut, request_masked, and
    session (the session whose conversation it kept, or None).
    """
    base = Path(os.path.realpath(root))
    rows = []
    for _path, data in _manifests(store_dir(base), base):
        request = data.get("request")
        conversation = data.get("conversation")
        session = (
            conversation.get("session")
            if isinstance(conversation, dict)
            and isinstance(conversation.get("session"), str)
            else None
        )
        rows.append(
            {
                "id": data["id"],
                "time": _local_time(data["id"]),
                "kind": "rewind" if data.get("kind") == "rewind" else "turn",
                "request": request if isinstance(request, str) else "",
                "request_cut": data.get("request_cut") is not False,
                "request_masked": data.get("request_masked") is not False,
                "session": session,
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
    """What a rewind put back, removed, kept, refused, and could not cover."""

    snapshot: str
    scope: str
    restored: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    # Files left as they are because nothing could give them back.
    kept: list[tuple[str, str]] = field(default_factory=list)
    refused: list[tuple[str, str]] = field(default_factory=list)
    not_covered: list[str] = field(default_factory=list)
    conversation: list[str] = field(default_factory=list)
    # Why nothing was changed at all, or None.
    blocked: str | None = None
    before: str | None = None
    request: str = ""
    request_cut: bool = False
    request_masked: bool = False

    def lines(self, *, preview: bool = False) -> list[str]:
        """Plain lines for the person: what goes back, what goes, what stays, what cannot."""
        if self.blocked is not None:
            out = [f"rewind refused, nothing was changed: {self.blocked}"]
        else:
            put, gone = ("puts back", "removes") if preview else ("put back", "removed")
            out = [f"{put} {p}" for p in self.restored]
            out += [f"{gone} {p} (made after the snapshot)" for p in self.removed]
            out += [f"conversation: {line}" for line in self.conversation]
            out += [f"kept {p}: {why}" for p, why in self.kept]
            out += [f"refused {p!r}: {why}" for p, why in self.refused]
            if not (
                self.restored
                or self.removed
                or self.kept
                or self.refused
                or self.conversation
            ):
                out.append("nothing differs from the snapshot")
        out.append("cannot undo:")
        out += [f"- {item}" for item in self.not_covered]
        return out

    def event_skipped(self) -> list[dict[str, str]]:
        rows = [*self.refused, *self.kept]
        if self.blocked is not None:
            rows.insert(0, ("(the tree)", self.blocked))
        return [{"path": p, "reason": why} for p, why in rows[:EVENT_LIST_LIMIT]]


def _read_object(store: Path, name: object, size: object = None) -> bytes | None:
    """The content named *name*, only when its digest matches its name."""
    if not isinstance(name, str) or not _OBJECT_NAME.match(name):
        return None
    path = _object_path(store, name)
    try:
        if _is_link(path) or not path.is_file():
            return None
        if path.stat().st_size > max(MAX_FILE_BYTES, MAX_CONVERSATION_BYTES):
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if _sha256(data) != name or (size is not None and len(data) != size):
        return None
    return data


def _file_digest(path: Path) -> str | None:
    try:
        return _sha256(path.read_bytes())
    except OSError:
        return None


def _link_on_the_way(base: Path, rel: str) -> bool:
    """True when a folder on the way to *rel*, or *rel* itself, is a link or junction."""
    current = base
    for part in rel.replace("\\", "/").split("/"):
        current = current / part
        if _is_link(current):
            return True
    return False


def _write_target_problem(base: Path, rel: str) -> str | None:
    """Why *rel* may not be written or removed in *base*; None when it may."""
    problem = _text_problem(rel)
    if problem is None and _secret_problem(rel) is not None:
        problem = "a secret-shaped name or credentials folder is never restored"
    if problem is None:
        problem = check_entry(base, base, rel)
    if problem is not None:
        return problem
    if _link_on_the_way(base, rel):
        return "a path through a link or junction"
    target = base / rel
    if target.exists() and not (target.is_file() or target.is_dir()):
        return "not a plain file in the workspace"
    return None


class _Moved(Exception):
    """A folder on the way became a link between the check and the write."""


def _same_place(a: str, b: str) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(
        os.path.realpath(b)
    )


def _restore_write(base: Path, rel: str, data: bytes) -> None:
    """Write *data* at *rel*: checked again just before the temporary file and the rename.

    The temporary file is made in the target's folder; its real folder must
    be the one expected inside the workspace, and no folder on the way may
    have become a link in between.
    """
    from ract.atomic_write import _mode_for

    target = base / rel
    parent = target.parent
    if _link_on_the_way(base, rel):
        raise _Moved
    # Folders are made one part at a time, each checked before the next, so
    # none is ever made through a link or junction.
    current = base
    for part in rel.replace("\\", "/").split("/")[:-1]:
        current = current / part
        if _is_link(current):
            raise _Moved
        if not current.exists():
            current.mkdir()
            if _is_link(current):
                raise _Moved
    if target.is_dir() and not _is_link(target):
        target.rmdir()  # an empty folder where the file was; one with files stays
    expected = os.path.join(os.fspath(base), *rel.replace("\\", "/").split("/")[:-1])
    handle, temp = tempfile.mkstemp(prefix=".", suffix=".ract-tmp", dir=parent)
    try:
        with os.fdopen(handle, "wb") as out:
            if not _same_place(os.path.dirname(temp), expected):
                raise _Moved
            if os.name != "nt":
                os.fchmod(out.fileno(), _mode_for(target))  # type: ignore[attr-defined]
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if _link_on_the_way(base, rel):
            raise _Moved
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError as exc:
            print(f"[tree_snapshot] a temporary file stays: {_masked(exc)}", flush=True)
        raise


def _restore_unlink(base: Path, rel: str) -> None:
    if _link_on_the_way(base, rel):
        raise _Moved
    (base / rel).unlink(missing_ok=True)


def _attempt(result: RewindResult, rel: str, action: Any) -> bool:
    """Run *action*; a failure is recorded as refused (masked, no path) and the rewind goes on."""
    try:
        action()
    except _Moved:
        result.refused.append((rel, "a folder on the way became a link or junction"))
        return False
    except OSError as exc:
        result.refused.append((rel, _masked(exc)))
        return False
    return True


def rewind(
    root: Path | str,
    snapshot: object,
    *,
    scope: str = "both",
    session_id: str | None = None,
    preview: bool = False,
    progress: list[RewindResult] | None = None,
) -> RewindResult:
    """Put the tree (and with *scope* the conversation of *session_id*) back as *snapshot* holds it.

    With *preview* nothing is written: the result says what would happen,
    including a refusal. Only the conversation of *session_id*, the current
    session, is rewound. A bad id or scope, or a store another RACT holds,
    raises ValueError. The result is put in *progress* as soon as it exists,
    so a caller interrupted part way can still say what was done.
    """
    if scope not in _SCOPES:
        raise ValueError(
            f"{scope!r} is not a rewind scope: use code, conversation or both"
        )
    snap_id = require_name(snapshot, "snapshot")
    base = Path(os.path.realpath(root))
    store = store_dir(base)
    try:
        with _store_lock(store):
            return _rewind(base, store, snap_id, scope, session_id, preview, progress)
    except StoreBusy as exc:
        raise ValueError(str(exc)) from None


def _rewind(
    base: Path,
    store: Path,
    snap_id: str,
    scope: str,
    session_id: str | None,
    preview: bool,
    progress: list[RewindResult] | None = None,
) -> RewindResult:
    data = _load(_manifest_path(store, snap_id))
    if (
        data is None
        or data.get("root") != repository_key(base)
        or data.get("id") != snap_id
    ):
        raise ValueError(f"no snapshot {snap_id!r} is recorded for this repository")
    raw_request = data.get("request")
    result = RewindResult(
        snapshot=snap_id,
        scope=scope,
        request=raw_request if isinstance(raw_request, str) else "",
        request_cut=data.get("request_cut") is not False,
        request_masked=data.get("request_masked") is not False,
    )
    if progress is not None:
        progress.append(result)
    result.not_covered.extend(ALWAYS_NOT_COVERED)
    if data.get("git") is True:
        result.not_covered.append("files git ignores, which a snapshot does not copy")
    result.not_covered.append(f"files a snapshot never copies: {SECRET_RULE}")
    left_out: set[str] = set()
    skipped_raw = data.get("skipped")
    for item in skipped_raw if isinstance(skipped_raw, list) else []:
        if isinstance(item, dict) and isinstance(item.get("path"), str):
            left_out.add(_fold(item["path"]))
            reason = item.get("reason") if isinstance(item.get("reason"), str) else ""
            result.not_covered.append(f"{item['path']}: {reason or 'left out'}")
    code = scope in ("code", "both")
    talk = scope in ("conversation", "both")
    conversation = _conversation_plan(data, session_id, result) if talk else None

    # 1. The tree as it is now must fit a snapshot, or nothing is changed.
    now = _listing(base)
    if now.problem is not None:
        result.blocked = (
            f"the tree as it is now cannot be snapshotted first: {now.problem}"
        )
        return result
    # 2. Every copy that will be written is read and checked before any write.
    files = data.get("files")
    if code and not isinstance(files, dict):
        result.blocked = "the snapshot's file list is not readable"
        return result
    writes = _plan_writes(base, store, files, result) if code else []
    if code and result.blocked is not None:
        return result
    if conversation is not None:
        for _path, name in conversation:
            if name is not None and _read_object(store, name) is None:
                result.blocked = "the snapshot's copy of the conversation is missing or does not match"
                return result
    # 3. The tree as it is now is snapshotted, so every change can be given back.
    before_files: dict[str, Any] = {}
    before_talk: dict[str, Any] | None = None
    if preview:
        before_files = {rel: True for rel in now.files}
    else:
        before = take(
            base,
            request="(the tree before a rewind)",
            # The current session's conversation too, so this can be rewound.
            session_id=session_id,
            kind="rewind",
            prune_after=False,
        )
        if not before.taken or before.snapshot is None:
            result.blocked = (
                f"the tree as it is now could not be snapshotted first: {before.reason}"
            )
            return result
        result.before = before.snapshot
        kept_now = _load(_manifest_path(store, before.snapshot)) or {}
        raw_files = kept_now.get("files")
        before_files = raw_files if isinstance(raw_files, dict) else {}
        raw_talk = kept_now.get("conversation")
        before_talk = raw_talk if isinstance(raw_talk, dict) else None
    try:
        if code:
            assert isinstance(files, dict)
            _apply_code(
                base,
                store,
                data,
                files,
                writes,
                now,
                left_out,
                before_files,
                result,
                preview,
            )
        if conversation is not None:
            assert session_id is not None  # a plan exists only for the current session
            _apply_conversation(
                base, store, session_id, conversation, before_talk, result, preview
            )
    finally:
        if not preview:
            prune(base)
    return result


_CHANGED = "kept: changed during the rewind"


def _guard(store: Path, kept: Any, path: Path, no_copy: str) -> str | None:
    """Why the file at *path* must be kept, or None when it may be replaced or removed.

    Run just before each write or removal. Nothing there: nothing to lose.
    Otherwise the file as it is now must hash to the pre-rewind snapshot's
    copy (*kept*: its content name, or True in a preview, where the snapshot
    is not taken), and that copy must read back whole.
    """
    if not os.path.lexists(path) or (path.is_dir() and not _is_link(path)):
        return None
    if kept is True:
        return None
    name = kept.get("o") if isinstance(kept, dict) else kept
    if not isinstance(name, str):
        return no_copy
    if _file_digest(path) != name:
        return _CHANGED
    size = kept.get("n") if isinstance(kept, dict) else None
    if _read_object(store, name, size) is None:
        return no_copy
    return None


def _plan_writes(
    base: Path, store: Path, files: Any, result: RewindResult
) -> list[tuple[str, dict[str, Any]]]:
    """The entries to write, each copy read and verified; a bad copy blocks the rewind."""
    writes: list[tuple[str, dict[str, Any]]] = []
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
        if _read_object(store, entry["o"], entry["n"]) is None:
            result.blocked = (
                f"the snapshot's copy of {rel} is missing or does not match"
            )
            return writes
        writes.append((rel, entry))
    return writes


def _apply_code(
    base: Path,
    store: Path,
    data: dict[str, Any],
    files: dict[str, Any],
    writes: list[tuple[str, dict[str, Any]]],
    now: _Listing,
    left_out: set[str],
    before_files: dict[str, Any],
    result: RewindResult,
    preview: bool,
) -> None:
    kept_now = {_fold(rel): entry for rel, entry in before_files.items()}
    held = {_fold(rel) for rel in files if isinstance(rel, str)}
    same: set[tuple[int, int]] = set()
    for rel in files:
        if isinstance(rel, str):
            info, _why = _plain_stat(os.path.join(os.fspath(base), rel))
            if info is not None:
                same.add((info.st_dev, info.st_ino))
    mode_changed = data.get("git") is not now.git
    for rel, info in now.files.items():
        folded = _fold(rel)
        if folded in held or folded in left_out or (info.st_dev, info.st_ino) in same:
            continue
        if mode_changed:
            result.kept.append(
                (
                    rel,
                    "kept: the snapshot listed files another way (git or a folder "
                    "walk), so it cannot tell what was made since",
                )
            )
            continue
        why = _write_target_problem(base, rel)
        if why is not None:
            result.refused.append((rel, why))
            continue
        guard = _guard(
            store, kept_now.get(folded), base / rel, "kept: no copy to undo the removal"
        )
        if guard is not None:
            result.kept.append((rel, guard))
            continue
        if preview or _attempt(result, rel, lambda r=rel: _restore_unlink(base, r)):
            result.removed.append(rel)
    # A file the snapshot of now could not hold (too large, unreadable) and the
    # target does not name is never removed: it is kept and named.
    for rel, why in now.skipped:
        folded = _fold(rel)
        if (
            why.startswith(("larger than", "could not be read"))
            and folded not in held
            and folded not in left_out
        ):
            result.kept.append((rel, "kept: no copy to undo the removal"))
    # Writes come after removals, so a file that became a folder (or the
    # other way round) is put back whole.
    for rel, entry in writes:
        target = base / rel
        guard = _guard(
            store, kept_now.get(_fold(rel)), target, "kept: no copy to undo the change"
        )
        if guard is not None:
            result.kept.append((rel, guard))
            continue
        content = None if preview else _read_object(store, entry["o"], entry["n"])
        if not preview and content is None:
            result.refused.append(
                (rel, "the snapshot's copy is missing or does not match")
            )
            continue
        if preview or _attempt(
            result, rel, lambda r=rel, c=content: _restore_write(base, r, c)
        ):
            result.restored.append(rel)


def _conversation_plan(
    data: dict[str, Any], session_id: str | None, result: RewindResult
) -> list[tuple[str, str | None]] | None:
    """``[(which, content name)]`` for the current session's conversation, or None."""
    kept = data.get("conversation")
    if not isinstance(kept, dict) or set(kept) != _CONVERSATION_KEYS:
        result.not_covered.append("the conversation: the snapshot kept no record of it")
        return None
    if session_id is None or kept.get("session") != session_id:
        result.not_covered.append(
            f"the conversation of session {kept.get('session')!s}: only the current "
            "session's conversation is rewound"
        )
        return None
    names = [kept.get("o"), kept.get("memory")]
    if any(
        n is not None and not (isinstance(n, str) and _OBJECT_NAME.match(n))
        for n in names
    ):
        result.not_covered.append(
            "the conversation: the snapshot's record is not readable"
        )
        return None
    return [("record", names[0]), ("memory", names[1])]


def _apply_conversation(
    base: Path,
    store: Path,
    session: str,
    plan: list[tuple[str, str | None]],
    before_talk: dict[str, Any] | None,
    result: RewindResult,
    preview: bool,
) -> None:
    from ract.workspace_state import StateDirRefused, check_state_path

    words = {"record": "the session record", "memory": "the memory arena"}
    for which, name in plan:
        try:
            path = (
                session_record(base, session)
                if which == "record"
                else memory_arena(base, session)
            )
            check_state_path(path)
        except (ValueError, StateDirRefused, OSError) as exc:
            result.refused.append((words[which], _masked(exc)))
            continue
        if not preview and before_talk is None:
            result.kept.append(
                (words[which], "kept: the conversation as it is now could not be kept")
            )
            continue
        now_digest = _file_digest(path) if path.is_file() else None
        if now_digest == name:
            continue
        kept = (
            True
            if preview
            else (before_talk or {}).get("o" if which == "record" else "memory")
        )
        guard = _guard(store, kept, path, "kept: no copy to undo the change")
        if guard is not None:
            result.kept.append((words[which], guard))
            continue
        rel = path.relative_to(base).as_posix()
        if name is None:
            if not path.exists():
                continue
            if preview or _attempt(
                result, rel, lambda p=path: p.unlink(missing_ok=True)
            ):
                result.conversation.append(
                    f"{words[which]} made after the snapshot is removed"
                )
            continue
        content = None if preview else _read_object(store, name)
        if not preview and content is None:
            result.refused.append(
                (words[which], "the snapshot's copy is missing or does not match")
            )
            continue
        if preview or _attempt(
            result, rel, lambda r=rel, c=content: _restore_write(base, r, c)
        ):
            result.conversation.append(f"{words[which]} is put back as it was")


# ------------------------------------------------------------------ turns

# The turn snapshot runs beside the turn's first model request, so it never
# delays it. Every route that can change the workspace calls
# ``wait_for_snapshot`` before it acts: ``tools.run_tool`` for a tool that
# can write or run a command, the executor's gate for an MCP tool, and
# ``undo_backup.TurnBackup.save``, which every RACT writer into the tree
# calls before it replaces or creates a file. A model request or a
# read-only tool never waits.
_pending_lock = threading.Lock()
_pending: list[threading.Thread] = []


class SnapshotWaitStopped(Exception):
    """The turn was stopped while a write waited for its snapshot."""


def start_before_turn(
    root: Path | str,
    intent: str,
    *,
    session_id: str | None,
    can_write: bool,
    run: Any = None,
) -> threading.Thread | None:
    """Start ``before_turn`` in a thread; ``finish_turn_snapshot`` joins it.

    The thread runs in a copy of the caller's context, so the
    ``checkpoint.created`` event and the note reach the same turn.
    """
    if not can_write:
        return None
    import contextvars

    # The conversation is read here, on the turn's own thread, before the
    # turn runs: the copy kept is the turn-start one by construction.
    conversation = read_conversation(root, session_id)
    context = contextvars.copy_context()
    thread = threading.Thread(
        target=context.run,
        args=(_snapshot_thread, root, intent),
        kwargs={"session_id": session_id, "run": run, "conversation": conversation},
        name="ract-turn-snapshot",
        daemon=True,
    )
    # Listed under the lock as it starts, so no wait sees it not yet alive.
    with _pending_lock:
        thread.start()
        _pending.append(thread)
    return thread


def wait_for_snapshot() -> None:
    """Return once no turn snapshot is still running.

    Called before anything changes the workspace. A turn stopped (Ctrl-C)
    while it waits raises ``SnapshotWaitStopped``, so the write never
    happens. The wait is bounded by the snapshot's own bounds.
    """
    from ract import turn_context

    me = threading.current_thread()
    while True:
        with _pending_lock:
            _pending[:] = [t for t in _pending if t.is_alive()]  # drop ended ones
            running = [t for t in _pending if t is not me]
        if not running:
            return
        for thread in running:
            while thread.is_alive():
                if turn_context.cancelled():
                    raise SnapshotWaitStopped(
                        "the turn was stopped while it waited for the snapshot"
                    )
                thread.join(0.05)


def finish_turn_snapshot(thread: threading.Thread | None) -> None:
    """Join the turn's snapshot thread at the end of the turn: none outlives it."""
    if thread is None:
        return
    from ract import turn_context

    # In short joins, so a Ctrl-C reaches this thread. A stopped turn does
    # not wait for its snapshot (stuck in git or the store lock, say): the
    # thread stays listed, so every later write still waits for it to end.
    while thread.is_alive():
        if turn_context.cancelled():
            return
        thread.join(0.05)
    with _pending_lock:
        if thread in _pending:
            _pending.remove(thread)


# The run whose first iteration was snapshotted: a --loop run's later
# iterations share its trace writer and take no snapshot of their own, so
# they never push the interactive snapshots out of KEEP_SNAPSHOTS.
_snapshotted_runs: weakref.WeakSet[Any] = weakref.WeakSet()


def _snapshot_thread(
    root: Path | str,
    intent: str,
    *,
    session_id: str | None,
    run: Any,
    conversation: Any,
) -> None:
    """The snapshot thread's body: any failure is a masked note, never a traceback."""
    try:
        before_turn(
            root,
            intent,
            session_id=session_id,
            can_write=True,
            run=run,
            conversation=conversation,
        )
    except BaseException as exc:  # noqa: BLE001 -- a thread must not die with a traceback
        print(f"note: the snapshot before this turn failed: {_masked(exc)}", flush=True)


def before_turn(
    root: Path | str,
    intent: str,
    *,
    session_id: str | None,
    can_write: bool,
    run: Any = None,
    conversation: Any = _MISSING,
) -> SnapshotResult | None:
    """Snapshot the tree before a turn that can write, and report it.

    In a session the result is a ``checkpoint.created`` event; elsewhere a
    snapshot that was not taken is one ``note:`` line. A turn that cannot
    write (a plan, a question) takes none, and neither does a later
    iteration of the run *run* (a --loop run). A failure to snapshot never
    stops the turn: it is said plainly instead.
    """
    if not can_write:
        return None
    if run is not None:
        try:
            if run in _snapshotted_runs:
                return None
            _snapshotted_runs.add(run)
        except TypeError:
            pass  # a run object that cannot be tracked: every iteration snapshots
    from ract import turn_context

    try:
        result = take(
            root, request=intent, session_id=session_id, conversation=conversation
        )
    except Exception as exc:  # noqa: BLE001 -- a snapshot must never stop the turn
        result = SnapshotResult(taken=False, reason=f"it failed: {_masked(exc)}")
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
    "SECRET_RULE",
    "SnapshotResult",
    "StoreBusy",
    "before_turn",
    "memory_arena",
    "prune",
    "rewind",
    "session_record",
    "snapshots",
    "store_dir",
    "take",
]
