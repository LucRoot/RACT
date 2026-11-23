"""The destructive-command guard (V7-R07): a hard floor no rule can lift.

A command the model proposes runs as an argument list, never through a shell
(the matcher refuses shells and inline code). So nothing expands ``$HOME``,
``~`` or ``%USERPROFILE%``: such a word reaches the program as written, and
the operator reading the command, the model writing it and a later shell can
disagree about what it names. Glob characters are not expanded either; a
``*`` or ``[id]`` is a literal file name, judged like any other.

For each program in :data:`COVERED`, the guard picks out the words the
program writes to, deletes, moves or changes (its *targets*: an operand, the
destination only, or the value of an output option such as ``-o``, ``-C``,
``-d`` or ``-t``). Every target must be plain and inside the workspace:

- a word with ``$``, a backtick, a leading ``~`` or ``%NAME%`` is refused
  (it cannot be judged as a shell would judge it, so it is not guessed);
- an empty word is refused;
- the filesystem root (``/``, ``C:\\``, a bare drive), the user's home
  folder and, for a delete, the workspace root itself are refused;
- a remote target (``host:path``) is refused;
- any other path that resolves outside the workspace is refused.

Programs not in :data:`COVERED` are not guarded. This guard reads command
words only; a script the model writes and then runs does whatever its code
says. The sandbox, where one enforces, is the real boundary (docs/SECURITY.md).
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

_EXPANDS = re.compile(r"[$`]|^~|%[A-Za-z_][A-Za-z0-9_]*%")
_REMOTE = re.compile(r"^[^/\\:]{2,}:")
_WINDOWS_SWITCHES = {"/s", "/q", "/f", "/p", "/a"}

# How each covered program names its targets.
#   "all": every operand; "dest": only the last operand (or the -t value);
#   "second": the second operand; "after_first": every operand but the first.
#   options: option -> "target" (its value is a target) or "skip" (a value
#   that is not a target).
_TARGET = "target"
_SKIP = "skip"
_PROGRAMS: dict[str, tuple[str, dict[str, str], str]] = {
    # name: (operands, options, verb)
    "rm": ("all", {}, "delete"),
    "rmdir": ("all", {}, "delete"),
    "del": ("all", {}, "delete"),
    "erase": ("all", {}, "delete"),
    "rd": ("all", {}, "delete"),
    "unlink": ("all", {}, "delete"),
    "shred": (
        "all",
        {"-n": _SKIP, "--iterations": _SKIP, "-s": _SKIP, "--size": _SKIP},
        "delete",
    ),
    "srm": ("all", {}, "delete"),
    "trash": ("all", {}, "delete"),
    "trash-put": ("all", {}, "delete"),
    "rimraf": ("all", {}, "delete"),
    "wipefs": ("all", {}, "wipe"),
    "mkfs": ("all", {"-t": _SKIP}, "format"),
    "format": ("all", {}, "format"),
    "takeown": ("all", {"/f": _TARGET, "/d": _SKIP}, "take ownership of"),
    "icacls": ("first", {}, "change the permissions of"),
    "cipher": ("all", {}, "wipe"),
    "mv": (
        "all",
        {"-t": _TARGET, "--target-directory": _TARGET, "-S": _SKIP, "--suffix": _SKIP},
        "move or overwrite",
    ),
    "move": ("all", {}, "move or overwrite"),
    "ren": ("all", {}, "rename"),
    "cp": (
        "dest",
        {"-t": _TARGET, "--target-directory": _TARGET, "-S": _SKIP, "--suffix": _SKIP},
        "write to",
    ),
    "copy": ("dest", {}, "write to"),
    "install": (
        "dest",
        {
            "-t": _TARGET,
            "--target-directory": _TARGET,
            "-m": _SKIP,
            "--mode": _SKIP,
            "-o": _SKIP,
            "--owner": _SKIP,
            "-g": _SKIP,
            "--group": _SKIP,
        },
        "write to",
    ),
    "ln": ("dest", {"-t": _TARGET, "--target-directory": _TARGET}, "write to"),
    "robocopy": ("second", {}, "write to"),
    "xcopy": ("second", {}, "write to"),
    "truncate": (
        "all",
        {"-s": _SKIP, "--size": _SKIP, "-r": _SKIP, "--reference": _SKIP},
        "truncate",
    ),
    "tee": ("all", {}, "write to"),
    "sort": (
        "none",
        {"-o": _TARGET, "--output": _TARGET, "-k": _SKIP, "-t": _SKIP, "-T": _TARGET},
        "write to",
    ),
    "curl": (
        "none",
        {
            "-o": _TARGET,
            "--output": _TARGET,
            "--output-dir": _TARGET,
            "-H": _SKIP,
            "-d": _SKIP,
            "-X": _SKIP,
            "-u": _SKIP,
            "-A": _SKIP,
            "-e": _SKIP,
        },
        "write to",
    ),
    "wget": (
        "none",
        {
            "-O": _TARGET,
            "--output-document": _TARGET,
            "-P": _TARGET,
            "--directory-prefix": _TARGET,
            "-o": _TARGET,
            "--output-file": _TARGET,
        },
        "write to",
    ),
    "tar": (
        "none",
        {"-C": _TARGET, "--directory": _TARGET, "-f": _SKIP, "--file": _SKIP},
        "extract into",
    ),
    "unzip": ("none", {"-d": _TARGET}, "extract into"),
    "7z": ("none", {}, "extract into"),
    "chmod": ("after_first", {"--reference": _SKIP}, "change"),
    "chown": ("after_first", {"--reference": _SKIP}, "change"),
    "chgrp": ("after_first", {"--reference": _SKIP}, "change"),
    "chattr": ("after_first", {}, "change"),
}
_WRAPPER_APPLETS = {"busybox", "toybox"}
_RUNNERS = {"npx", "pnpx", "bunx", "pnpm", "yarn"}
_GIT_GLOBAL_VALUE = {
    "-C",
    "-c",
    "--git-dir",
    "--work-tree",
    "--namespace",
    "--exec-path",
}

#: The programs this guard covers, for the docs and for tests.
COVERED = frozenset(
    {
        *_PROGRAMS,
        "find",
        "git clean",
        "git worktree remove",
        "dd",
        "rsync",
        "python -m zipfile",
    }
)


def _name(word: str) -> str:
    base = Path(word.replace("\\", "/")).name.lower()
    for suffix in (".exe", ".cmd", ".bat", ".com"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    if base.startswith("mkfs."):
        return "mkfs"
    return base


def _option_kind(word: str, options: dict[str, str]) -> tuple[str | None, str, bool]:
    """(kind, value, value_attached) for an option word, kind None when not listed.

    Handles ``--opt=value``, ``-tVALUE`` (a listed short option with its value
    attached) and any unambiguous prefix of a listed long option (``--targ``).
    """
    name, eq, value = word.partition("=")
    if name in options:
        return options[name], value, bool(eq)
    if name.startswith("--") and len(name) > 3:
        matches = [o for o in options if o.startswith("--") and o.startswith(name)]
        if len(matches) == 1:
            return options[matches[0]], value, bool(eq)
    if not name.startswith("--") and len(word) > 2:
        short = word[:2]
        if short in options:
            return options[short], word[2:], True
    return None, "", False


def _split(
    name: str, args: list[str], options: dict[str, str]
) -> tuple[list[str], list[str], set[str]]:
    """(operands, option targets, flags) of a command's words."""
    operands: list[str] = []
    targets: list[str] = []
    flags: set[str] = set()
    pending: str | None = None
    after_dashes = False
    windows = sys.platform == "win32"
    for word in args:
        if pending is not None:
            if pending == _TARGET:
                targets.append(word)
            pending = None
            continue
        if not after_dashes and word == "--":
            after_dashes = True
            continue
        if windows and not after_dashes and word.startswith("/") and len(word) >= 2:
            lowered = word.lower()
            parts = ["/" + p for p in lowered.split("/") if p]
            if (
                all(p in _WINDOWS_SWITCHES or p.startswith("/w:") for p in parts)
                or lowered in options
            ):
                for part in parts:
                    flags.add(part)
                    if part.startswith("/w:"):
                        targets.append(word[3:])
                if lowered in options and options[lowered] == _TARGET:
                    pending = _TARGET
                elif lowered in options:
                    pending = _SKIP
                continue
        if not after_dashes and word.startswith("-") and len(word) > 1:
            kind, value, attached = _option_kind(word, options)
            flags.add(word.split("=", 1)[0].lower() if word.startswith("--") else word)
            if kind is not None:
                if attached:
                    if kind == _TARGET:
                        targets.append(value)
                else:
                    pending = kind
            elif name == "7z" and word.startswith("-o") and len(word) > 2:
                targets.append(word[2:])
            continue
        operands.append(word)
    return operands, targets, flags


def _judge_target(
    word: str, workspace: Path, verb: str, *, deleting: bool
) -> str | None:
    if word.strip() == "":
        return f"it would {verb} an empty target"
    if _EXPANDS.search(word):
        return (
            f"it would {verb} {word!r}, which only a shell would expand; commands "
            "run without a shell, so it is refused rather than guessed"
        )
    if _REMOTE.match(word) and not re.match(r"^[A-Za-z]:", word):
        return f"it would {verb} {word!r}, a remote target that cannot be checked"
    root = Path(os.path.realpath(workspace))
    target = Path(os.path.realpath(root / word))
    if target.anchor and target == Path(target.anchor):
        return f"it would {verb} the filesystem root"
    if re.fullmatch(r"[A-Za-z]:[\\/]?", word):
        return f"it would {verb} a whole drive"
    if target == Path(os.path.realpath(Path.home())):
        return f"it would {verb} your home folder"
    if target == root:
        if deleting:
            return f"it would {verb} the whole workspace"
        return None
    try:
        target.relative_to(root)
    except ValueError:
        return f"it would {verb} {word!r}, which is outside the workspace"
    return None


def _first(reasons: list[str | None]) -> str | None:
    return next((r for r in reasons if r), None)


def _judge_all(
    words: list[str], workspace: Path, verb: str, *, deleting: bool = False
) -> str | None:
    return _first([_judge_target(w, workspace, verb, deleting=deleting) for w in words])


def _git(args: list[str], workspace: Path) -> str | None:
    """git clean and git worktree remove, after any global options."""
    targets: list[str] = []
    i = 0
    while i < len(args) and args[i].startswith("-"):
        name, eq, value = args[i].partition("=")
        if name in _GIT_GLOBAL_VALUE:
            if not eq:
                i += 1
                value = args[i] if i < len(args) else ""
            if name in {"-C", "--work-tree", "--git-dir"}:
                targets.append(value)
        i += 1
    rest = args[i:]
    if not rest:
        return None
    if rest[0] == "clean":
        operands, _t, flags = _split("git", rest[1:], {"-e": _SKIP, "--exclude": _SKIP})
        forced = "--force" in flags or any(
            f.startswith("-") and not f.startswith("--") and "f" in f[1:] for f in flags
        )
        if not forced:
            return None
        why = _judge_all(targets, workspace, "clean", deleting=False)
        return why or _judge_all(operands, workspace, "clean", deleting=False)
    if rest[:2] == ["worktree", "remove"]:
        operands, _t, _f = _split("git", rest[2:], {})
        return _judge_all(targets + operands, workspace, "remove", deleting=True)
    return None


def _find(args: list[str], workspace: Path) -> str | None:
    starts: list[str] = []
    i = 0
    while i < len(args) and (args[i] in {"-H", "-L", "-P"} or args[i].startswith("-O")):
        i += 1
    for word in args[i:]:
        if word.startswith(("-", "(", "!")):
            break
        starts.append(word)
    starts = starts or ["."]
    targets = [
        args[k + 1]
        for k in range(len(args) - 1)
        if args[k] in {"-fprint", "-fprint0", "-fprintf", "-fls"}
    ]
    deletes = "-delete" in args or any(
        args[k] in {"-exec", "-execdir", "-ok", "-okdir"}
        and k + 1 < len(args)
        and _name(args[k + 1]) in {"rm", "rmdir", "unlink", "shred"}
        for k in range(len(args))
    )
    why = _judge_all(targets, workspace, "write to")
    if why or not deletes:
        return why
    return _judge_all(starts, workspace, "delete under", deleting=False)


def _rsync(args: list[str], workspace: Path) -> str | None:
    options = {
        "--backup-dir": _TARGET,
        "--temp-dir": _TARGET,
        "-T": _TARGET,
        "--partial-dir": _TARGET,
        "--log-file": _TARGET,
        "-e": _SKIP,
        "--rsh": _SKIP,
        "--exclude": _SKIP,
        "--include": _SKIP,
        "--filter": _SKIP,
        "-f": _SKIP,
    }
    operands, targets, flags = _split("rsync", args, options)
    if not operands:
        return None
    words = targets + operands[-1:]
    if "--remove-source-files" in flags:
        words += operands[:-1]
    return _judge_all(words, workspace, "write to")


def judge(argv: list[str], workspace: Path | str) -> str | None:
    """Why *argv* is refused as a destructive command, or None when it is not refused.

    *argv* has its wrappers (``env``, ``nice`` and the like) already removed.
    """
    words = [str(a) for a in argv]
    workspace = Path(workspace)
    # busybox rm, toybox rm, npx rimraf: the applet or package is the program.
    while words and _name(words[0]) in _WRAPPER_APPLETS | _RUNNERS:
        runner = _name(words[0]) in _RUNNERS
        words = words[1:]
        if runner:
            while words and words[0].startswith("-"):
                words = words[1:]
            if words and words[0] in {"exec", "dlx", "run"}:
                words = words[1:]
    if not words:
        return None
    name = _name(words[0])
    args = words[1:]
    if name == "git":
        return _git(args, workspace)
    if name == "find":
        return _find(args, workspace)
    if name == "rsync":
        return _rsync(args, workspace)
    if name == "gio" and args[:1] == ["trash"]:
        return _judge_all(args[1:], workspace, "delete", deleting=True)
    if name == "dd":
        targets = [a.split("=", 1)[1] for a in args if a.startswith("of=")]
        return _judge_all(targets, workspace, "overwrite")
    if (
        name in {"python", "python3", "py"}
        and args[:2] == ["-m", "zipfile"]
        and "-e" in args
    ):
        return _judge_all(args[-1:], workspace, "extract into")
    if name not in _PROGRAMS:
        return None
    shape, options, verb = _PROGRAMS[name]
    operands, targets, flags = _split(name, args, options)
    deleting = verb in {"delete", "wipe", "format"}
    if name in {"chmod", "chown", "chgrp"} and any(
        f.startswith("--reference") for f in flags
    ):
        shape = "all"
    if name == "cipher" and not any(f.startswith("/w:") for f in flags):
        return None
    if shape == "all":
        chosen = operands
    elif shape == "dest":
        chosen = [] if targets else operands[-1:]
    elif shape == "second":
        chosen = operands[1:2]
    elif shape == "first":
        chosen = operands[:1]
    elif shape == "after_first":
        chosen = operands[1:]
    else:
        chosen = []
    if name == "7z" and not targets:
        return None
    return _judge_all(targets + chosen, workspace, verb, deleting=deleting)


__all__ = ["COVERED", "judge"]
