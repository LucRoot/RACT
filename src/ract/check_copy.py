"""The harness's own check runs on a copy the tools cannot write.

LR:: When the harness runs a step's acceptance check itself (a claim in a
step summary or in the turn's answer that the tests pass, or the tests a
request names), the command runs in a fresh copy of the folder the step
worked in, made after the step's tools ended, in a temporary folder outside
that folder. The tools are rooted in the step's folder, so nothing a model
calls can reach the copy, and every file in the copy is made read-only
where the platform allows (folders stay writable, so a test runner can keep
its caches). The copy leaves out ``.git``, ``.ract``, virtual environments
and cache folders; links are not copied, and the record counts what was
left out. The copy then gets a fresh git repository of its own (``git
init`` and one commit with a fixed identity, hooks off, no user or system
configuration, no remote), so tests that use git work and never touch the
project's repository; when that cannot be made the check is not run.
It is bounded (``MAX_FILES`` files, ``MAX_BYTES`` bytes, ``MAX_SECONDS``
seconds to make); past a bound, or when the copy cannot be
made, the check is not run and the reason says so. It never runs in place.
Each copy is recorded as a ``check.copied`` trace event (the source, what
was checked, the file count, the bytes, a digest of the copied files, and
whether the copy was removed) and removed when the check ends.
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
MAX_SECONDS = 60.0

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

_CURRENT: ContextVar[Path | None] = ContextVar("ract_check_copy", default=None)


@dataclass
class CheckCopy:
    """One copy: where it is, or why there is none."""

    source: str
    path: Path | None = None
    reason: str = ""
    files: int = 0
    bytes: int = 0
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


def _make(root: Path, into: Path, made: CheckCopy) -> str:
    """Copy *root* into *into*; "" when done, else why not."""
    deadline = time.monotonic() + MAX_SECONDS
    digest = hashlib.sha256()
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        keep: list[str] = []
        for name in sorted(dirs):
            child = here / name
            if name in SKIPPED_DIRS or child.is_symlink() or _is_venv(child):
                made.skipped += 1
                continue
            if os.path.normcase(os.path.realpath(child)) != os.path.normcase(
                os.path.abspath(child)
            ):
                made.skipped += 1  # a junction: not followed
                continue
            keep.append(name)
        dirs[:] = keep
        rel_dir = here.relative_to(root)
        (into / rel_dir).mkdir(parents=True, exist_ok=True)
        for name in sorted(files):
            if time.monotonic() > deadline:
                return f"making the copy took longer than {MAX_SECONDS:.0f} s"
            src = here / name
            # A worktree's .git is a file that points at the repository.
            if name in SKIPPED_DIRS or src.is_symlink() or not src.is_file():
                made.skipped += 1
                continue
            made.files += 1
            if made.files > MAX_FILES:
                return f"the folder has more than {MAX_FILES} files to copy"
            data = src.read_bytes()
            made.bytes += len(data)
            if made.bytes > MAX_BYTES:
                return f"the folder holds more than {MAX_BYTES // 2**20} MiB to copy"
            rel = (rel_dir / name).as_posix()
            digest.update(rel.encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(data).digest())
            dest = into / rel_dir / name
            dest.write_bytes(data)
            os.chmod(dest, stat.S_IREAD | stat.S_IRGRP | stat.S_IROTH)
    made.digest = digest.hexdigest()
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


def _git_init(tree: Path, made: CheckCopy) -> str:
    """Give the copy a fresh repository of its own; "" when done, else why not.

    ``git init`` with no template, then one commit of the copied tree with a
    fixed identity and date: hooks off and no signing (``run_git``'s
    hardening), no user or system configuration, no remote. Each git call is
    bounded by ``MAX_SECONDS``. Tests that use git then see a repository,
    and it is never the project's.
    """
    import subprocess

    from ract.git_run import run_git

    env = {
        **_IDENTITY,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CEILING_DIRECTORIES": str(tree.parent),
    }
    steps = (
        ("init", "-q", "--template="),
        ("add", "-A"),
        ("commit", "-q", "--no-verify", "--allow-empty", "-m", "RACT check copy"),
    )
    try:
        for args in steps:
            done = run_git(
                *args, cwd=tree, extra_env=env, timeout=MAX_SECONDS, text=True
            )
            if done.returncode != 0:
                first = (done.stderr or "").strip().splitlines()[:1]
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
def snapshot(root: Path | str, source: str) -> Iterator[CheckCopy]:
    """A read-only copy of *root* for the harness's check, bound while it runs.

    Yields the copy (``made`` true, ``path`` set) or, when none could be
    made, one with ``reason`` set: the caller then runs nothing.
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
                why = _make(root, temp / "tree", made) or _git_init(temp / "tree", made)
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


__all__ = ["MAX_BYTES", "MAX_FILES", "CheckCopy", "current", "snapshot"]
