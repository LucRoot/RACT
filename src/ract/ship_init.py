"""``ract ship init``: write a starter ``ract.ship.yaml`` (ADR-0052).

The starter lists the built-in gates that need no outside tool. It is written
once and never over anything: a file, a folder or a link already at that name
is a refusal, and so is a project folder that is itself a link. The write goes
to a temporary file in the same folder and is then linked into place, so a
failed write leaves no partial file and a file that appeared meanwhile is not
replaced. The manifest is never marked trusted here: nothing is written to the
trust store or the user state folder.
"""

from __future__ import annotations

import errno
import json
import os
import stat
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import TextIO

from ract.atomic_write import _mode_for
from ract.ship_manifest import MANIFEST_NAME

EXIT_WRITTEN = 0
EXIT_REFUSED = 2
INIT_SCHEMA = "ract.ship.init/1"

# (id, phase, blocking, what it checks)
_GATES: tuple[tuple[str, str, bool, str], ...] = (
    (
        "hidden-text",
        "static",
        True,
        "invisible or direction-changing characters in tracked text, and "
        "phrases aimed at coding agents (a heuristic).",
    ),
    (
        "workflow-pins",
        "static",
        True,
        "every `uses:` in .github/workflows names a pinned commit.",
    ),
    (
        "lockfile",
        "dependencies",
        False,
        "a lockfile exists for each dependency manifest.",
    ),
    (
        "secrets",
        "secrets",
        True,
        "secret-shaped text in tracked files (path and line, never the value).",
    ),
    (
        "trust-inventory",
        "hooks",
        False,
        "lists the hooks, servers and commands this repository brings.",
    ),
    (
        "provenance",
        "provenance",
        False,
        "signed provenance files verify; an unsigned one fails the gate.",
    ),
    (
        "unverified",
        "artifact",
        True,
        "no held sketch change is waiting to be promoted.",
    ),
)

_HEADER = f"""\
# {MANIFEST_NAME}: the checks `ract ship check` runs before you ship.
#
# Every gate below is built in and needs no outside tool (git is read for the
# list of tracked files). Each gate has a phase (gates run in a fixed phase
# order), and `blocking: true` means a failure stops the check.
#
# More gates exist but start a program the repository names, so they run only
# when you pass `--allow-commands` to `ract ship check`: a `command` gate, the
# `coverage` and `mutation` gates, and a gate that names a verifier adapter.
# Add one only after reading what it runs.
#
# This file must be trusted before it runs: read it, then run `ract trust`.
"""


def starter_text() -> str:
    """The starter manifest: UTF-8 text with LF line endings."""
    parts = [_HEADER, "\ngates:\n"]
    for gate_id, phase, blocking, note in _GATES:
        flag = "true" if blocking else "false"
        comment = textwrap.wrap(f"Checks: {note}", 74)
        parts.append(
            "".join(f"  # {line}\n" for line in comment) + f"  - id: {gate_id}\n"
            f"    phase: {phase}\n"
            "    kind: builtin\n"
            f"    blocking: {flag}\n"
        )
    return "".join(parts)


_REPARSE_SYMLINK = 0xA000000C
_REPARSE_MOUNT_POINT = 0xA0000003
# Errors that mean "this folder cannot hold hard links" (a FAT drive, a share):
# only these fall back to a create that refuses an existing name.
_NO_LINKS_ERRNO = frozenset(
    code
    for code in (
        errno.EPERM,
        errno.EXDEV,
        getattr(errno, "ENOTSUP", None),
        getattr(errno, "EOPNOTSUPP", None),
    )
    if code is not None
)
_NO_LINKS_WINERROR = frozenset({1, 50})  # invalid function, not supported


def _is_link(path: Path) -> bool:
    """A symbolic link or a junction; other reparse points (cloud folders) are not links."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, "st_file_attributes", 0) & 0x400:
        tag = getattr(info, "st_reparse_tag", 0)
        return tag in (_REPARSE_SYMLINK, _REPARSE_MOUNT_POINT)
    return False


def _link_reason(folder: Path) -> str | None:
    """Why *folder* may not be written to: it, or a folder above it, is a link."""
    for part in (folder, *folder.parents):
        if _is_link(part):
            return (
                f"the folder {part} is a link, so the project folder is not "
                "the one it seems to be; go to the real folder and run it there"
            )
    return None


def _links_unavailable(exc: OSError) -> bool:
    return exc.errno in _NO_LINKS_ERRNO or getattr(exc, "winerror", 0) in (
        _NO_LINKS_WINERROR
    )


def _exists_reason(folder: Path) -> str:
    return f"{MANIFEST_NAME} already exists in {folder}; nothing was changed"


def _refusal_reason(folder: Path, target: Path) -> str | None:
    reason = _link_reason(folder)
    if reason is not None:
        return reason
    if os.path.lexists(target):
        return _exists_reason(folder)
    return None


def _create_exclusive(target: Path, data: bytes) -> None:
    """Create *target* with *data*, refusing any name that exists (a link included).

    Raises FileExistsError when something is there. The file is removed again
    when the write fails.
    """
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    handle = os.open(target, flags, 0o666)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        try:
            target.unlink(missing_ok=True)
        except OSError as exc:
            print(f"[ship init] {target} stays: {exc}", file=sys.stderr)
        raise


def _write_new(folder: Path, target: Path, data: bytes) -> str | None:
    """Write *data* to *target* if nothing is there; the refusal reason, or None."""
    temp: Path | None = None
    try:
        handle, name = tempfile.mkstemp(
            prefix=f".{MANIFEST_NAME}.", suffix=".ract-tmp", dir=folder
        )
        temp = Path(name)
        with os.fdopen(handle, "wb") as stream:
            if os.name != "nt":
                os.fchmod(stream.fileno(), _mode_for(target))
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        # The folder may have been swapped for a link since the first check.
        reason = _link_reason(folder)
        if reason is not None:
            return reason
        try:
            os.link(temp, target)  # fails when anything is at the name
        except FileExistsError:
            return _exists_reason(folder)
        except OSError as exc:
            if not _links_unavailable(exc):
                raise
            if os.name == "nt":
                os.rename(temp, target)  # refuses an existing name
                temp = None
            else:
                _create_exclusive(target, data)
        return None
    except FileExistsError:
        return _exists_reason(folder)
    except OSError as exc:
        return (
            f"{MANIFEST_NAME} could not be written in {folder} ({exc.strerror or exc})"
        )
    finally:
        if temp is not None:
            try:
                temp.unlink(missing_ok=True)
            except OSError as exc:
                print(
                    f"[ship init] the temporary file {temp} stays: {exc}",
                    file=sys.stderr,
                )


def init_project(
    folder: Path,
    *,
    out: TextIO,
    json_output: bool = False,
    width: int | None = None,
    agree_with: Path | None = None,
) -> int:
    """``ract ship init`` for the project at *folder*; the exit code.

    *agree_with* is the folder ``ract ship check`` reads (the resolved root):
    when *folder* leads somewhere else through a link, nothing is written.
    """
    from ract.ship_cli import _screen_width, _shown, _wrap

    width = width or _screen_width()
    target = folder / MANIFEST_NAME
    reason = _refusal_reason(folder, target)
    if (
        reason is None
        and agree_with is not None
        and os.path.normcase(os.path.realpath(folder))
        != os.path.normcase(str(agree_with))
    ):
        reason = (
            f"the folder {folder} leads to a different project folder "
            "through a link; go to the real folder and run it there"
        )
    if reason is None:
        reason = _write_new(folder, target, starter_text().encode("utf-8"))
    if reason is not None:
        if json_output:
            print(
                json.dumps(
                    {"schema": "ract.refusal/1", "command": "init", "reason": reason},
                    indent=2,
                ),
                file=sys.stderr,
            )
        else:
            for line in _wrap(_shown(f"not written: {reason}"), width):
                print(line, file=sys.stderr)
        return EXIT_REFUSED
    steps = [
        "Read it, then run `ract trust` to trust it "
        "(or pass --trust-project to `ract ship check` for one run).",
        "Run `ract ship check`.",
    ]
    if json_output:
        document = {
            "schema": INIT_SCHEMA,
            "path": str(target),
            "trusted": False,
            "next": steps,
            "exit": EXIT_WRITTEN,
        }
        print(json.dumps(document, indent=2), file=out)
        return EXIT_WRITTEN
    print("ship init: wrote", file=out)
    for line in _wrap(_shown(str(target)), max(width - 2, 20)):
        print(f"  {line}", file=out)
    print("", file=out)
    print("It is not trusted yet. Next:", file=out)
    for number, step in enumerate(steps, start=1):
        for n, line in enumerate(_wrap(step, max(width - 5, 20))):
            print(f"  {number}. {line}" if n == 0 else f"     {line}", file=out)
    return EXIT_WRITTEN


__all__ = [
    "EXIT_REFUSED",
    "EXIT_WRITTEN",
    "init_project",
    "starter_text",
]
