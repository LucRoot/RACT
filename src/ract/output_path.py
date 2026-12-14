"""Where a command may write a file whose path the caller names.

A flag like ``--output PATH`` writes wherever it is pointed. When a model's
command can reach it, that is a write into the repository's hooks, RACT's own
settings or a file the user cares about. ``output_problem`` says why a target
is refused, in plain words, or returns an empty string when it may be written:
inside one of the allowed folders, not into ``.git`` or ``.ract``, not over
``ract.yaml``, ``ract.ship.yaml`` or ``policy.yaml``, and not a file that has
other names (a hard link).
"""

from __future__ import annotations

import sys
from pathlib import Path

PROTECTED_NAMES = frozenset({"ract.yaml", "ract.ship.yaml", "policy.yaml"})
PROTECTED_FOLDERS = frozenset({".git", ".ract"})
EXIT_REFUSED = 2


def _inside(path: Path, folder: Path) -> bool:
    try:
        path.relative_to(folder)
    except ValueError:
        return False
    return True


_DEVICE_NAMES = frozenset(
    {"con", "prn", "aux", "nul", "clock$"}
    | {f"com{n}" for n in range(10)}
    | {f"lpt{n}" for n in range(10)}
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
    try:
        resolved = Path(target).resolve()
        folders = [Path(home).resolve() for home in homes]
    except (OSError, RuntimeError, ValueError):
        return f"{flag} {shown} cannot be read as a path"
    tail = resolved.parts[1:] if resolved.drive else resolved.parts
    if any(":" in part for part in tail) or any(
        part.lower().split(".")[0] in _DEVICE_NAMES for part in tail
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
    inner = resolved.relative_to(home).parts if home is not None else tail
    parts = {part.lower() for part in inner}
    if parts & PROTECTED_FOLDERS or resolved.name.lower() in PROTECTED_NAMES:
        return (
            f"{flag} {shown} would write RACT's own settings or the "
            "repository's hooks; name another file"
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
    ``.ract``, over RACT's settings or through a hard link. Without a person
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
