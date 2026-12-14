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


def output_problem(target: Path, homes: list[Path], flag: str) -> str:
    """Why *target* may not be written, in plain words; empty when it may."""
    from ract.session_events import safe_text

    shown = safe_text(str(target))
    try:
        resolved = Path(target).resolve()
        folders = [Path(home).resolve() for home in homes]
    except (OSError, RuntimeError, ValueError):
        return f"{flag} {shown} cannot be read as a path"
    home = next((f for f in folders if _inside(resolved, f)), None)
    if home is None:
        return (
            f"{flag} {shown} is outside this project and the RACT state folder; "
            "name a file inside the project"
        )
    parts = {part.lower() for part in resolved.relative_to(home).parts}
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
    """None when *target* is None or may be written under the current project.

    Otherwise print one plain line to stderr and return 2; the caller writes
    nothing. The project is the current folder.
    """
    if target is None:
        return None
    problem = output_problem(Path(target), [Path.cwd()], flag)
    if not problem:
        return None
    print(f"[ract] {problem}.", file=sys.stderr)
    return EXIT_REFUSED


__all__ = ["output_problem", "refuse_output", "PROTECTED_FOLDERS", "PROTECTED_NAMES"]
