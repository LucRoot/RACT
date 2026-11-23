"""The destructive-command guard (V7-R07): a hard floor no rule can lift.

A command the model proposes runs as an argument list, never through a shell
(the matcher refuses shells and inline code). So nothing expands ``$HOME``,
``~``, a glob or a command substitution: such a word reaches the program as
it is written. That is safe for most programs and dangerous for the ones that
delete, overwrite or recurse, because the operator reading the command, the
model writing it and a later shell disagree about what it names.

For a program that deletes, overwrites, forces or recurses, every target word
must be plain and must resolve inside the workspace:

- a word that a shell would expand (``$``, a backtick, a leading ``~``, glob
  characters, ``%NAME%``) is refused: it cannot be judged as the shell would
  judge it, so it is not judged at all;
- an empty word is refused (``rm -rf "$UNSET/"`` after expansion);
- the filesystem root, the user's home folder and the workspace root itself
  are refused outright;
- any other path that resolves outside the workspace is refused.

This guard reads command text. A script the model writes and then runs
does whatever its code says, and this guard never sees inside it; the
sandbox, where one enforces, is the real boundary (docs/SECURITY.md).
"""

from __future__ import annotations

import os
import re
from pathlib import Path

# Programs whose operands are deleted (or, for the overwrite set, replaced).
_DELETE = {"rm", "rmdir", "del", "erase", "rd", "unlink", "shred", "trash", "srm"}
_OVERWRITE = {"mv", "cp", "install", "truncate", "dd", "ln", "rsync", "tee"}
_RECURSIVE_CHANGE = {"chmod", "chown", "chgrp", "chattr"}
_TARGET_OPTIONS = {"-t", "--target-directory"}
_EXPANDS = re.compile(r"[$`*?\[\]{}]|^~|%[A-Za-z_][A-Za-z0-9_]*%")
# Options that take a value, so the value is not a target.
_VALUE_OPTIONS = {
    "rsync": {"-e", "--rsh", "--exclude", "--include", "--filter", "-f"},
    "find": set(),
    "cp": {"-t", "--target-directory", "-S", "--suffix"},
    "mv": {"-t", "--target-directory", "-S", "--suffix"},
    "truncate": {"-s", "--size", "-r", "--reference"},
    "install": {"-m", "--mode", "-o", "--owner", "-g", "--group", "-t"},
    "chmod": set(),
    "chown": set(),
}


def _name(word: str) -> str:
    base = Path(word.replace("\\", "/")).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if base.endswith(suffix):
            return base[: -len(suffix)]
    return base


def _operands(name: str, args: list[str]) -> tuple[list[str], set[str]]:
    """The target words of a command, and the flags seen (lower case)."""
    flags: set[str] = set()
    operands: list[str] = []
    takes_value = _VALUE_OPTIONS.get(name, set())
    skip = False
    take_target = False
    after_dashes = False
    for word in args:
        if take_target:
            take_target = False
            operands.append(word)
            continue
        if skip:
            skip = False
            continue
        if not after_dashes and word == "--":
            after_dashes = True
            continue
        if not after_dashes and word.startswith("-") and len(word) > 1:
            flags.add(word.lower())
            option, _, value = word.partition("=")
            if option in _TARGET_OPTIONS:
                # The value names where things are written: it is a target.
                if value:
                    operands.append(value)
                else:
                    take_target = True
                continue
            if option in takes_value and not value:
                skip = True
            continue
        if (
            name in {"del", "erase", "rd", "rmdir"}
            and word.startswith("/")
            and len(word) == 2
        ):
            flags.add(word.lower())  # Windows switches such as /s and /q
            continue
        operands.append(word)
    return operands, flags


def _has_short(flags: set[str], letter: str) -> bool:
    """True when a short flag cluster (``-fdx``) holds *letter*."""
    return any(
        f.startswith("-") and not f.startswith("--") and letter in f[1:] for f in flags
    )


def _find_targets(args: list[str]) -> tuple[list[str], bool]:
    """``find``'s start paths, and whether it deletes (``-delete`` or ``-exec rm``)."""
    starts: list[str] = []
    for word in args:
        if word.startswith(("-", "(", "!")):
            break
        starts.append(word)
    deletes = "-delete" in args or any(
        args[i] in {"-exec", "-execdir", "-ok", "-okdir"}
        and i + 1 < len(args)
        and _name(args[i + 1]) in _DELETE
        for i in range(len(args))
    )
    return (starts or ["."]), deletes


def _judge_target(word: str, workspace: Path, verb: str) -> str | None:
    if word.strip() == "":
        return f"{verb} an empty target"
    if _EXPANDS.search(word):
        return (
            f"{verb} {word!r}, which only a shell would expand; commands run "
            "without a shell, so it is refused rather than guessed"
        )
    root = Path(os.path.realpath(workspace))
    target = Path(os.path.realpath(root / word))
    anchor = Path(target.anchor) if target.anchor else None
    if anchor is not None and target == anchor:
        return f"{verb} the filesystem root"
    home = Path(os.path.realpath(Path.home()))
    if target == home:
        return f"{verb} your home folder"
    if target == root:
        return f"{verb} the whole workspace"
    try:
        target.relative_to(root)
    except ValueError:
        return f"{verb} {word!r}, which is outside the workspace"
    return None


def judge(argv: list[str], workspace: Path | str) -> str | None:
    """Why *argv* is refused as a destructive command, or None when it is not refused.

    *argv* has its wrappers (``env``, ``nice`` and the like) already removed.
    """
    if not argv:
        return None
    name = _name(argv[0])
    args = [str(a) for a in argv[1:]]
    workspace = Path(workspace)
    if name == "find":
        starts, deletes = _find_targets(args)
        if not deletes:
            return None
        targets, verb = starts, "find would delete under"
    elif name == "git" and args and args[0] == "clean":
        _ops, flags = _operands("git", args[1:])
        if not _has_short(flags, "f") and "--force" not in flags:
            return None
        ops = [w for w in args[1:] if not w.startswith("-")]
        targets, verb = (ops or ["."]), "git clean would delete"
        # Cleaning the whole workspace is what git clean is for; only paths outside are refused.
        return next(
            (
                why
                for why in (_judge_target(t, workspace, verb) for t in targets)
                if why and not why.endswith("the whole workspace")
            ),
            None,
        )
    elif name == "dd":
        targets = [a.split("=", 1)[1] for a in args if a.startswith("of=")]
        verb = "dd would overwrite"
        if not targets:
            return None
    elif name in _DELETE:
        targets, _flags = _operands(name, args)
        verb = f"{name} would delete"
        if not targets:
            return None
    elif name in _OVERWRITE:
        targets, flags = _operands(name, args)
        if name == "rsync" and not any(f.startswith("--delete") for f in flags):
            targets = targets[-1:]
        verb = f"{name} would write to"
        if name in {"mv"}:
            verb = f"{name} would move or overwrite"
        if not targets:
            return None
    elif name in _RECURSIVE_CHANGE:
        operands, flags = _operands(name, args)
        recursive = "--recursive" in flags or _has_short(flags, "r")
        targets = operands[1:]
        verb = f"{name} would change" + (" recursively" if recursive else "")
        if not targets:
            return None
    else:
        return None
    for target in targets:
        why = _judge_target(target, workspace, verb)
        if why:
            return why
    return None


__all__ = ["judge"]
