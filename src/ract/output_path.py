"""Where a command may write a file whose path the caller names.

A flag like ``--output PATH`` writes wherever it is pointed. When a model's
command can reach it, that is a write into the repository's hooks, RACT's own
settings or a file the user cares about. ``output_problem`` says why a target
is refused, in plain words, or returns an empty string when it may be written:
inside one of the allowed folders, not into a place the write tools also
protect (``ract.protected_paths``: ``.git``, ``.ract``, agent instruction and
configuration files, hooks, CI and test or build configuration, RACT's own
settings), and not a file that has other names (a hard link).
"""

from __future__ import annotations

import sys
from pathlib import Path

from ract.protected_paths import PROTECTED_OUTPUT_FOLDERS, PROTECTED_OUTPUT_NAMES

# The same list the write tools use (``ract.protected_paths``): agent
# instruction and configuration files, hooks, environment loaders, test and
# build configuration, and RACT's own settings.
PROTECTED_NAMES = PROTECTED_OUTPUT_NAMES
PROTECTED_FOLDERS = PROTECTED_OUTPUT_FOLDERS
# Refused at any depth, even in a folder above every home.
_ANY_DEPTH = frozenset({".git", ".ract"})
EXIT_REFUSED = 2


def _windows_name(path: Path) -> Path | None:
    """*path* with every part named the way Windows reads it.

    Windows drops trailing dots and spaces from each name, so ``AGENTS.md.``
    is ``AGENTS.md`` there. The rule is applied on every system so one check
    serves all of them. ``.`` and ``..`` keep their meaning. None when a part
    is nothing but dots and spaces (it names no file).
    """
    parts: list[str] = []
    for part in path.parts[1:] if path.anchor else path.parts:
        if ":" in part:
            # pathlib would read ``c:x`` as a new drive when it joins the
            # parts again, and drop everything before it.
            return None
        if part in (".", ".."):
            parts.append(part)
            continue
        cleaned = part.rstrip(". ")
        if not cleaned:
            return None
        parts.append(cleaned)
    return Path(path.anchor, *parts)


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
    except ValueError:
        return False
    return True


_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "clock$", "conin$", "conout$"}
    | {f"com{n}" for n in [*"0123456789", "\u00b9", "\u00b2", "\u00b3"]}
    | {f"lpt{n}" for n in [*"0123456789", "\u00b9", "\u00b2", "\u00b3"]}
)


def output_problem(
    target: Path, homes: list[Path], flag: str, *, confine: bool = True
) -> str:
    """Why *target* may not be written, in plain words; empty when it may.

    With *confine*, the target must also lie inside one of *homes*. Without
    it (a person at a terminal chose the path), only the protected places,
    stream and device names and hard links are refused.
    """
    from ract.session_events import safe_text

    shown = safe_text(str(target))
    raw = Path(target)
    below = raw.parts[1:] if raw.anchor else raw.parts
    if any(":" in part for part in below) or (raw.drive and not raw.root):
        return (
            f"{flag} {shown} has a colon in a file or folder name; a colon "
            "is not allowed in a file or folder name here (on Windows it "
            "names a stream), even for a person at a terminal; name a plain "
            "file"
        )
    try:
        named = _windows_name(Path(target))
        # Resolve the long form (8.3 short names expand here), then read each
        # part the Windows way again.
        resolved = _windows_name(named.resolve()) if named is not None else None
        folders = [Path(home).resolve() for home in homes]
    except (OSError, RuntimeError, ValueError):
        return f"{flag} {shown} cannot be read as a path"
    if resolved is None:
        return f"{flag} {shown} cannot be read as a path"
    tail = resolved.parts[1:] if resolved.drive else resolved.parts
    if any(":" in part for part in tail) or any(
        part.lower().split(".")[0].rstrip(" ") in _DEVICE_NAMES for part in tail
    ):
        return (
            f"{flag} {shown} names a stream or a device rather than a file; "
            "name a plain file"
        )
    home = next((f for f in folders if _inside(resolved, f)), None)
    if confine and home is None:
        where = ", ".join(safe_text(str(f)) for f in folders)
        return (
            f"{flag} {shown} is outside the folder this command may write "
            f"to ({where}); run it from the folder you want to write in, "
            "or name a file inside it"
        )
    if home is not None:
        refused = {p.lower() for p in resolved.relative_to(home).parts}
        refused &= PROTECTED_FOLDERS
    else:
        # A person chose a path outside every home. The folders far above
        # the file are the person's own (a project kept under ``venv`` is
        # fine), so the protected list is held to the two folders nearest
        # the file (``.github/workflows/ci.yml``); ``.git`` and ``.ract``
        # are refused at any depth. Names are refused either way. A file
        # three or more folders below a protected one is the person's call.
        near = {p.lower() for p in tail[-3:-1]} & PROTECTED_FOLDERS
        refused = near | ({p.lower() for p in tail} & _ANY_DEPTH)
    if refused or resolved.name.lower() in PROTECTED_NAMES:
        return (
            f"{flag} {shown} would write RACT's own settings, the "
            "repository's hooks or an agent's instruction or configuration "
            "file; name another file"
        )
    try:
        if resolved.is_file() and resolved.stat().st_nlink > 1:
            return (
                f"{flag} {shown} is a hard link, so writing it would change "
                "another file too; name another file"
            )
    except OSError as exc:
        return f"{flag} {shown} cannot be checked: {safe_text(str(exc))}"
    return ""


def refuse_output(target: Path | None, flag: str = "--output") -> int | None:
    """None when *target* is None or may be written; else one plain line and 2.

    A person at a terminal may name any plain file, except inside ``.git`` or
    ``.ract``, in a protected folder near the file, over a protected name or
    through a hard link. Without a person
    at a terminal (a model's command, a script, a pipe), the file must also
    be inside the current folder. The caller writes nothing on a refusal.
    """
    if target is None:
        return None
    from ract.terminal_gate import person_at_terminal

    problem = output_problem(
        Path(target), [Path.cwd()], flag, confine=not person_at_terminal()
    )
    if not problem:
        return None
    print(f"[ract] {problem}.", file=sys.stderr)
    return EXIT_REFUSED


__all__ = ["output_problem", "refuse_output", "PROTECTED_FOLDERS", "PROTECTED_NAMES"]
