"""The destructive-command guard (V7-R07): a hard floor no rule can lift.

A command the model proposes runs as an argument list, never through a shell
(the matcher refuses shells and inline code). So nothing expands ``$HOME``,
``~`` or ``%USERPROFILE%``: such a word reaches the program as written, and
the operator reading the command, the model writing it and a later shell can
disagree about what it names. Glob characters are not expanded either; a
``*`` or ``[id]`` is a literal file name.

For each program in :data:`COVERED` (programs that delete, wipe, move,
overwrite, download, extract or change permissions), **every word that can
name a place** must be a plain path inside the workspace: each operand, each
option's value (``-o ../x``, ``--target=/etc``) and the path part of an option
cluster (``-t/etc``, ``-o..``). The guard does not try to know which word a
program writes to; it judges all of them. So copying *from* outside the
workspace with one of these programs is refused too: copy such files in
yourself. Skipped: plain options without a path, URLs (``scheme://``) and, on
Windows, the program's own ``/x`` switches.

A judged word is refused when it has ``$``, a backtick, a leading ``~`` or
``%NAME%`` (it cannot be judged as a shell would, so it is not guessed), when
it is empty, when it is a remote target (``host:path``), when it is the
filesystem root, a whole drive or the user's home folder, when it is the
workspace root itself for a program that deletes, and when it resolves
outside the workspace. ``tar -P`` (absolute member names) is refused.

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
_WINDOWS_SWITCH = re.compile(r"^/[A-Za-z?][A-Za-z0-9-]*(:.*)?$")
# Programs that take /x switches (Windows-native); others never do, so /etc is a path.
_SWITCH_PROGRAMS = {
    "del",
    "erase",
    "rd",
    "rmdir",
    "format",
    "cipher",
    "move",
    "copy",
    "ren",
    "robocopy",
    "xcopy",
    "takeown",
    "icacls",
}
_ENV_WORD = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")

_DELETE = {
    "rm",
    "rmdir",
    "del",
    "erase",
    "rd",
    "unlink",
    "shred",
    "srm",
    "trash",
    "trash-put",
    "rimraf",
    "wipefs",
    "mkfs",
    "format",
    "cipher",
}
_OTHER = {
    "mv",
    "move",
    "ren",
    "cp",
    "copy",
    "install",
    "ln",
    "robocopy",
    "xcopy",
    "truncate",
    "tee",
    "sort",
    "curl",
    "wget",
    "tar",
    "unzip",
    "7z",
    "rsync",
    "chmod",
    "chown",
    "chgrp",
    "chattr",
    "takeown",
    "icacls",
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
_PYTHONS = {"python", "python3", "py", "pypy", "pypy3"}

#: The programs this guard covers, for the docs and for tests.
COVERED = frozenset(
    {
        *_DELETE,
        *_OTHER,
        "find -delete",
        "find -fprint",
        "git clean",
        "git worktree remove",
        "dd",
        "gio trash",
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
    if re.fullmatch(r"(python|pypy)[0-9.]*w?", base):
        return re.sub(r"[0-9.]*w?$", "", base)
    return base


def _place_words(
    args: list[str], *, symbolic_modes: bool = False, switches: bool = False
) -> list[str]:
    """Every word of *args* that can name a place (see the module docstring)."""
    windows = sys.platform == "win32"
    out: list[str] = []
    after_dashes = False
    for word in args:
        if not after_dashes and word == "--":
            after_dashes = True
            continue
        if "://" in word:
            continue
        if not after_dashes and switches and windows and _WINDOWS_SWITCH.match(word):
            _switch, _sep, value = word.partition(":")
            if value:
                out.append(value)
            continue
        if not after_dashes and word.startswith("-") and len(word) > 1:
            if symbolic_modes and re.fullmatch(r"-[rwxXst]+", word):
                continue
            _option, eq, value = word.partition("=")
            if eq:
                out.append(value)
                continue
            # A path attached to an option cluster: -t/etc, -o.., -C..\x
            cut = min((i for i, c in enumerate(word) if c in "/\\."), default=None)
            if cut is not None and cut > 1:
                out.append(word[cut:])
            continue
        out.append(word)
    return out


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
    if re.fullmatch(r"[A-Za-z]:[\\/]?", word):
        return f"it would {verb} a whole drive"
    root = Path(os.path.realpath(workspace))
    target = Path(os.path.realpath(root / word))
    if target.anchor and target == Path(target.anchor):
        return f"it would {verb} the filesystem root"
    if target == Path(os.path.realpath(Path.home())):
        return f"it would {verb} your home folder"
    if target == root:
        return f"it would {verb} the whole workspace" if deleting else None
    try:
        target.relative_to(root)
    except ValueError:
        return (
            f"it would {verb} {word!r}, which is outside the workspace (a program "
            "that deletes, moves, writes or changes files may name only places "
            "inside the workspace, sources included)"
        )
    return None


def _judge_all(
    words: list[str], workspace: Path, verb: str, *, deleting: bool = False
) -> str | None:
    for word in words:
        why = _judge_target(word, workspace, verb, deleting=deleting)
        if why:
            return why
    return None


def _git(args: list[str], env: dict[str, str], workspace: Path) -> str | None:
    """git clean and git worktree remove: every place word, global options included."""
    places = [env[k] for k in ("GIT_DIR", "GIT_WORK_TREE") if k in env]
    i = 0
    while i < len(args) and args[i].startswith("-"):
        name, eq, value = args[i].partition("=")
        if name in _GIT_GLOBAL_VALUE:
            if not eq:
                i += 1
                value = args[i] if i < len(args) else ""
            if name != "-c":
                places.append(value)
        i += 1
    rest = args[i:]
    if rest[:1] == ["clean"]:
        return _judge_all(places + _place_words(rest[1:]), workspace, "clean")
    if rest[:2] == ["worktree", "remove"]:
        return _judge_all(
            places + _place_words(rest[2:]), workspace, "remove", deleting=True
        )
    return None


def _find(args: list[str], workspace: Path) -> str | None:
    deletes = "-delete" in args or any(
        args[k] in {"-exec", "-execdir", "-ok", "-okdir"}
        and k + 1 < len(args)
        and _name(args[k + 1]) in {"rm", "rmdir", "unlink", "shred"}
        for k in range(len(args))
    )
    prints = any(a in {"-fprint", "-fprint0", "-fprintf", "-fls"} for a in args)
    if not (deletes or prints):
        return None
    return _judge_all(
        _place_words(args), workspace, "delete under" if deletes else "write to"
    )


def judge(
    argv: list[str], workspace: Path | str, env_words: list[str] | tuple[str, ...] = ()
) -> str | None:
    """Why *argv* is refused as a destructive command, or None when it is not refused.

    *argv* has its wrappers (``env``, ``nice`` and the like) already removed;
    *env_words* are the ``NAME=value`` words those wrappers set.
    """
    words = [str(a) for a in argv]
    env = {m.group(1): m.group(2) for w in env_words if (m := _ENV_WORD.match(str(w)))}
    workspace = Path(workspace)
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
        return _git(args, env, workspace)
    if name == "find":
        return _find(args, workspace)
    if name == "gio" and args[:1] == ["trash"]:
        return _judge_all(_place_words(args[1:]), workspace, "delete", deleting=True)
    if name == "dd":
        return _judge_all(
            [a.split("=", 1)[1] for a in args if a.startswith("of=")],
            workspace,
            "overwrite",
        )
    if name in _PYTHONS:
        if "zipfile" in args and "-m" in args[: args.index("zipfile")]:
            rest = args[args.index("zipfile") + 1 :]
            return _judge_all(_place_words(rest), workspace, "write to")
        return None
    if name == "tar" and any(
        w == "--absolute-names"
        or (w.startswith("-") and not w.startswith("--") and "P" in w[1:])
        or (not w.startswith("-") and i == 0 and "P" in w)
        for i, w in enumerate(args)
    ):
        return "tar -P would write members at absolute paths, anywhere on the machine"
    if name == "cipher" and not any(w.lower().startswith("/w") for w in args):
        return None
    switches = name in _SWITCH_PROGRAMS
    if name in _DELETE:
        return _judge_all(
            _place_words(args, switches=switches), workspace, "delete", deleting=True
        )
    if name in _OTHER:
        modes = name in {"chmod", "chown", "chgrp", "chattr"}
        return _judge_all(
            _place_words(args, symbolic_modes=modes, switches=switches),
            workspace,
            "write to or change",
        )
    return None


__all__ = ["COVERED", "judge"]
