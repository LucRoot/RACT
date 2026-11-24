"""The harness's own check runs on a copy the tools cannot write.

LR:: When the harness runs a step's acceptance check itself (at the end of
every step that worked with the tools, for a claim in the turn's answer
that a check passes, or for the tests a request names), the command runs in
a fresh copy of the folder the step worked in, made after the step's tools
ended, in a temporary folder outside that folder (as ``tempfile.mkdtemp``
makes it). The tools are rooted in the step's folder, so nothing a model
calls can reach the copy, and every copied file is made read-only where the
platform allows. Folders are not write-protected (on Windows a folder's
read-only flag does not stop new files), so a test runner can keep its
caches, and a test that writes a fixture file that already exists fails
there.

What is copied: every file but those under ``.git``, ``.ract`` and cache
folders (``SKIPPED_DIRS``); links are not followed or copied, and the
record counts what was left out. Project files count against ``MAX_FILES``
and ``MAX_BYTES``; dependency folders (``node_modules`` and any folder
holding ``pyvenv.cfg``) are copied too and count against the larger
``DEP_MAX_FILES`` and ``DEP_MAX_BYTES``. Making the copy is bounded by
``MAX_SECONDS``. Held-out checks (``verify.held_out``) are never in a
step's worktree; with *held_from* (the project) every held-out path in the
copy is deleted, whatever the step left there, and filled again from the
project, so the check always runs the operator's own held-out checks.

The copy then gets a fresh git repository of its own (``git init`` with no
template and one commit with a fixed identity and date, hooks off, no
signing, no user or system configuration, no remote), so tests that use git
work and never touch the project's repository. The commit leaves out the
dependency folders and ``.env*``, ``*.pem`` and ``*.key`` files (through
``.git/info/exclude``); those files are in the copy while the check runs
and are removed with it.

Past a bound, or when the copy or its repository cannot be made, the check
is not run and the reason says so; it is never run in place and never a
pass. Each copy is recorded as a ``check.copied`` trace event and removed
when the check ends.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_FILES = 20_000
MAX_BYTES = 512 * 1024 * 1024
DEP_MAX_FILES = 400_000
DEP_MAX_BYTES = 4 * 1024 * 1024 * 1024
MAX_SECONDS = 300.0

# Folders a check copy leaves out (by name, at any depth).
SKIPPED_DIRS = frozenset(
    {
        ".git",
        ".ract",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".hypothesis",
        ".tox",
        ".nox",
    }
)
# Folders copied as dependencies (by name), besides any virtual environment.
DEP_DIRS = frozenset({"node_modules"})
# Kept out of the copy's commit (the files stay in the copy while it runs).
GIT_EXCLUDED = (
    "/node_modules/",
    "node_modules/",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
)

_CURRENT: ContextVar[Path | None] = ContextVar("ract_check_copy", default=None)


@dataclass
class CheckCopy:
    """One copy: where it is, or why there is none."""

    source: str
    path: Path | None = None
    reason: str = ""
    files: int = 0
    bytes: int = 0
    dep_files: int = 0
    dep_bytes: int = 0
    skipped: int = 0
    digest: str = ""
    removed: str = ""
    # "fresh" once the copy has its own repository, else empty.
    git: str = ""

    @property
    def made(self) -> bool:
        return self.path is not None

    def event(self) -> dict[str, Any]:
        """The ``check.copied`` payload."""
        return {
            "source": self.source[:200],
            "outcome": "copied" if self.made else "not_run",
            "reason": _safe(self.reason)[:300],
            "files": self.files,
            "bytes": self.bytes,
            "dep_files": self.dep_files,
            "dep_bytes": self.dep_bytes,
            "skipped": self.skipped,
            "tree_digest": self.digest,
            "removed": self.removed,
            "git": self.git,
        }


def _safe(text: str) -> str:
    from ract.session_events import safe_text

    return safe_text(text)


def current() -> Path | None:
    """The copy the harness's check runs in now, or None outside such a check."""
    return _CURRENT.get()


def _inside(child: Path, parent: Path) -> bool:
    try:
        Path(os.path.realpath(child)).relative_to(os.path.realpath(parent))
    except ValueError:
        return False
    return True


def _is_venv(folder: Path) -> bool:
    return (folder / "pyvenv.cfg").is_file()


def _junction(path: Path) -> bool:
    return os.path.normcase(os.path.realpath(path)) != os.path.normcase(
        os.path.abspath(path)
    )


class _Copier:
    """Copies files into the copy, counting project and dependency files apart."""

    def __init__(self, into: Path, made: CheckCopy) -> None:
        self.into = into
        self.made = made
        self.deadline = time.monotonic() + MAX_SECONDS
        self.digest = hashlib.sha256()
        self.venvs: list[str] = []

    def file(self, src: Path, rel: str, dep: bool) -> str:
        """Copy one file; "" when done, else why the copy stops."""
        made = self.made
        if time.monotonic() > self.deadline:
            return f"making the copy took longer than {MAX_SECONDS:.0f} s"
        size = src.stat().st_size
        if dep:
            made.dep_files += 1
            made.dep_bytes += size
            if made.dep_files > DEP_MAX_FILES:
                return f"the dependency folders hold more than {DEP_MAX_FILES} files"
            if made.dep_bytes > DEP_MAX_BYTES:
                return (
                    "the dependency folders hold more than "
                    f"{DEP_MAX_BYTES // 2**30} GiB"
                )
        else:
            made.files += 1
            made.bytes += size
            if made.files > MAX_FILES:
                return f"the folder has more than {MAX_FILES} files to copy"
            if made.bytes > MAX_BYTES:
                return f"the folder holds more than {MAX_BYTES // 2**20} MiB to copy"
        dest = self.into / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dep:
            shutil.copyfile(src, dest)
        else:
            data = src.read_bytes()
            self.digest.update(rel.encode("utf-8") + b"\0")
            self.digest.update(hashlib.sha256(data).digest())
            dest.write_bytes(data)
        os.chmod(dest, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
        return ""

    def tree(self, root: Path, start: Path, dep: bool = False) -> str:
        """Copy *start* (inside *root*); "" when done, else why not."""
        for folder, dirs, files in os.walk(start, followlinks=False):
            here = Path(folder)
            keep: list[str] = []
            for name in sorted(dirs):
                child = here / name
                if name in SKIPPED_DIRS or child.is_symlink() or _junction(child):
                    self.made.skipped += 1
                    continue
                if not dep and (name in DEP_DIRS or _is_venv(child)):
                    if _is_venv(child):
                        self.venvs.append(child.relative_to(root).as_posix())
                    why = self.tree(root, child, dep=True)
                    if why:
                        return why
                    continue
                keep.append(name)
            dirs[:] = keep
            (self.into / here.relative_to(root)).mkdir(parents=True, exist_ok=True)
            for name in sorted(files):
                src = here / name
                # A worktree's .git is a file that points at the repository.
                if name in SKIPPED_DIRS or src.is_symlink() or not src.is_file():
                    self.made.skipped += 1
                    continue
                why = self.file(src, (here / name).relative_to(root).as_posix(), dep)
                if why:
                    return why
        return ""


def _make(
    root: Path, into: Path, made: CheckCopy, held_from: Path | None = None
) -> tuple[str, list[str]]:
    """Copy *root* into *into*; ("" when done, else why not, the venvs copied)."""
    copier = _Copier(into, made)
    why = copier.tree(root, root)
    if not why and held_from is not None:
        why = _held_out_into(held_from, copier)
    made.digest = copier.digest.hexdigest()
    return why, copier.venvs


def _held_out_into(project: Path, copier: _Copier) -> str:
    """Replace every held-out path in the copy with the project's own.

    Whatever the step's folder held under a held-out path (a planted file
    included) is deleted from the copy first; then the project's files are
    copied, so the check always runs the operator's held-out checks.
    """
    from ract import held_out

    try:
        paths = held_out.from_project(project)
    except held_out.HeldOutConfigError as exc:
        return str(exc)
    for rel in paths:
        planted = copier.into / held_out.path_key(rel)
        if planted.is_dir() and not planted.is_symlink():
            if _remove(planted) != "removed":
                return f"the copy's {rel} could not be cleared"
        elif planted.exists() or planted.is_symlink():
            try:
                os.chmod(planted, stat.S_IWRITE | stat.S_IREAD)
                planted.unlink()
            except OSError as exc:
                return f"the copy's {rel} could not be cleared ({type(exc).__name__})"
        source = project / rel
        if not source.exists():
            continue
        if source.is_symlink() or _junction(source):
            copier.made.skipped += 1
            continue
        if source.is_file():
            why = copier.file(source, held_out.path_key(rel), False)
        else:
            why = copier.tree(project, source)
        if why:
            return why
    return ""


# The fixed identity and date of the copy's one commit.
_IDENTITY = {
    "GIT_AUTHOR_NAME": "RACT check copy",
    "GIT_AUTHOR_EMAIL": "check-copy@localhost",
    "GIT_COMMITTER_NAME": "RACT check copy",
    "GIT_COMMITTER_EMAIL": "check-copy@localhost",
    "GIT_AUTHOR_DATE": "2000-01-01T00:00:00Z",
    "GIT_COMMITTER_DATE": "2000-01-01T00:00:00Z",
}


def _git_init(tree: Path, made: CheckCopy, venvs: list[str]) -> str:
    """Give the copy a fresh repository of its own; "" when done, else why not.

    ``git init`` with no template, then one commit of the copied tree with a
    fixed identity and date: hooks off and no signing (``run_git``'s
    hardening), no user or system configuration, no remote. The commit
    leaves out ``GIT_EXCLUDED`` and the copied virtual environments. Each
    git call is bounded by ``MAX_SECONDS``. Tests that use git then see a
    repository, and it is never the project's.
    """
    import subprocess

    from ract.git_run import run_git

    env = {
        **_IDENTITY,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CEILING_DIRECTORIES": str(tree.parent),
    }
    try:
        done = run_git(
            "init", "-q", "--template=", cwd=tree, extra_env=env, timeout=MAX_SECONDS
        )
        if done.returncode == 0:
            info = tree / ".git" / "info"
            info.mkdir(parents=True, exist_ok=True)
            lines = [*GIT_EXCLUDED, *(f"/{venv}/" for venv in venvs)]
            (info / "exclude").write_text("\n".join(lines) + "\n", encoding="utf-8")
            for args in (
                ("add", "-A"),
                ("commit", "-q", "--no-verify", "--allow-empty", "-m", "check copy"),
            ):
                done = run_git(
                    *args, cwd=tree, extra_env=env, timeout=MAX_SECONDS, text=True
                )
                if done.returncode != 0:
                    break
        if done.returncode != 0:
            err = done.stderr
            text = err.decode("utf-8", "replace") if isinstance(err, bytes) else err
            first = (text or "").strip().splitlines()[:1]
            why = first[0][:200] if first else f"exit {done.returncode}"
            return f"a git repository for the copy could not be made ({why})"
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"a git repository for the copy could not be made ({type(exc).__name__})"
    made.git = "fresh"
    return ""


def _remove(path: Path) -> str:
    """Remove the copy; "removed", or why it is still there."""
    errors: list[str] = []

    def _again(func: Any, name: str, exc: Any) -> None:
        try:
            os.chmod(name, stat.S_IWRITE | stat.S_IREAD)
            func(name)
        except OSError as again:
            errors.append(f"{name}: {again}")

    shutil.rmtree(path, onerror=_again)
    if path.exists():
        why = errors[0] if errors else "it is still there"
        print(f"[check_copy] the check copy was not removed: {why}", flush=True)
        return "not removed"
    return "removed"


def _record(made: CheckCopy) -> None:
    from ract.trace.sink import emit

    try:
        emit("check.copied", made.event())
    except Exception as exc:  # noqa: BLE001 - the trace keeps its own failure
        print(f"[check_copy] check.copied was not recorded: {exc}", flush=True)


@contextmanager
def snapshot(
    root: Path | str, source: str, *, held_from: Path | str | None = None
) -> Iterator[CheckCopy]:
    """A read-only copy of *root* for the harness's check, bound while it runs.

    Yields the copy (``made`` true, ``path`` set) or, when none could be
    made, one with ``reason`` set: the caller then runs nothing. With
    *held_from*, held-out checks missing from *root* are taken from there.
    """
    root = Path(root)
    made = CheckCopy(source=source)
    temp: Path | None = None
    try:
        if not root.is_dir():
            made.reason = "the folder to check is not there"
        else:
            temp = Path(tempfile.mkdtemp(prefix="ract-check-"))
            if _inside(temp, root):
                made.reason = (
                    "the temporary folder is inside the folder to check, so "
                    "the copy would be in reach of the tools"
                )
            else:
                project = Path(held_from) if held_from is not None else None
                why, venvs = _make(root, temp / "tree", made, project)
                why = why or _git_init(temp / "tree", made, venvs)
                if why:
                    made.reason = why
                else:
                    made.path = temp / "tree"
    except OSError as exc:
        made.reason = f"the copy could not be made ({type(exc).__name__})"
        made.path = None
    token = _CURRENT.set(made.path)
    try:
        yield made
    finally:
        _CURRENT.reset(token)
        if temp is not None:
            made.removed = _remove(temp)
        _record(made)


__all__ = [
    "DEP_MAX_BYTES",
    "DEP_MAX_FILES",
    "MAX_BYTES",
    "MAX_FILES",
    "CheckCopy",
    "current",
    "snapshot",
]
