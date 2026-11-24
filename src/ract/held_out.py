"""Held-out checks: files the model is never shown (``verify.held_out``).

LR:: ``verify.held_out`` in ract.yaml lists project paths (a file, or a
folder and everything under it). Every path is compared the way the file
system reads it (``path_key``): resolved against the project root (links
followed), ``.`` and ``..`` and repeated slashes folded, trailing dots and
spaces of each part dropped on Windows, and case ignored. The read tools
refuse to read them (a hard link to one included) and leave them out of
every listing and search, the write tools refuse to change them, the
model's ``run_tests`` and verifier tools refuse to name them, and they are
removed from a step's worktree (``executor.worktree``); only the harness's
own check runs them. The list is read from the operator's ract.yaml (bound
for the step by the executor) and from the ract.yaml in the folder the
tools work in: both count.

The settings fail closed: an unknown key under ``verify``, an entry that is
not a relative path inside the project, and a ract.yaml that cannot be
read, is larger than ``CONFIG_CAP_BYTES`` or does not parse all raise
``HeldOutConfigError``, and the tools and the run refuse with that reason.
A missing ract.yaml names no held-out path.

The context files given to a single-reply step and the keyword retrieval
leave them out, and a step whose target is one is refused before any
request. The model's ``run_tests`` passes each held-out path to pytest as
``--ignore``; with another runner a run that names no tests is refused, and
any output line that names a held-out path is left out of what the model
is shown.
"""

from __future__ import annotations

import os
import posixpath
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

CONFIG_CAP_BYTES = 1024 * 1024
MAX_ENTRIES = 500
# How many held-out files a hard-link check compares at most.
MAX_LINK_CHECK = 10_000
KNOWN_KEYS = frozenset({"held_out"})

REFUSAL = (
    "is a held-out check (verify.held_out): RACT never shows it to the "
    "model or lets a tool change it; only the harness runs it"
)

_BOUND: ContextVar[tuple[str, ...]] = ContextVar("ract_held_out", default=())


class HeldOutConfigError(ValueError):
    """The verify settings cannot be read as they must be: nothing runs."""


def path_key(rel: str, root: Path | str | None = None) -> str:
    """*rel* as the file system reads it, relative to *root*, posix, case kept.

    With *root* the path is resolved there (links followed); a path that
    leaves it starts with ``../``. Without, the spelling alone is folded:
    ``.``, ``..`` and repeated slashes, and on Windows the trailing dots
    and spaces of each part, which Windows drops when it opens a file.
    """
    text = rel.replace(chr(92), "/")
    if root is not None:
        base = os.path.realpath(root)
        full = os.path.realpath(os.path.join(base, text))
        try:
            text = os.path.relpath(full, base).replace(os.sep, "/")
        except ValueError:
            return "../" + text  # another drive: outside
    text = posixpath.normpath(text) if text.strip() else "."
    parts = text.split("/")
    if os.name == "nt":
        parts = [p if p in (".", "..") else p.rstrip(". ") for p in parts]
    return "/".join(p for p in parts if p not in ("", "."))


def _norm(text: str) -> str:
    """*text* as a relative posix path (its case is kept)."""
    return path_key(text)


def _bad_entry(item: Any) -> bool:
    if not isinstance(item, str) or not item.strip():
        return True
    norm = _norm(item)
    if not norm or ":" in item or norm == ".." or norm.startswith("../"):
        return True
    if any(ord(c) < 32 for c in item):
        return True  # a control character names no project file
    return item.replace(chr(92), "/").startswith("/")


def entries(config: Any) -> tuple[str, ...]:
    """The held-out paths a loaded ract.yaml names, normalised, once each.

    Entries ``problems`` reports are not kept; ``from_project`` refuses a
    file that has any.
    """
    if not isinstance(config, dict):
        return ()
    verify = config.get("verify")
    raw = verify.get("held_out") if isinstance(verify, dict) else None
    if not isinstance(raw, list):
        return ()
    kept = [_norm(item) for item in raw[:MAX_ENTRIES] if not _bad_entry(item)]
    return tuple(dict.fromkeys(kept))


def problems(config: Any) -> list[str]:
    """Plain words for verify settings that are not as they must be."""
    if not isinstance(config, dict) or "verify" not in config:
        return []
    verify = config.get("verify")
    if not isinstance(verify, dict):
        return ["'verify' must be a mapping, such as 'verify: {held_out: [...]}'."]
    out: list[str] = []
    unknown = sorted(str(k) for k in verify if k not in KNOWN_KEYS)
    if unknown:
        out.append(
            f"'verify' has keys RACT does not read ({', '.join(unknown)[:200]}); "
            "the only key is 'held_out'."
        )
    if "held_out" not in verify:
        return out
    raw = verify.get("held_out")
    if not isinstance(raw, list):
        return [*out, "'verify.held_out' must be a list of project paths."]
    if len(raw) > MAX_ENTRIES:
        out.append(
            f"'verify.held_out' has {len(raw)} entries; at most {MAX_ENTRIES} "
            "are allowed."
        )
    if any(_bad_entry(item) for item in raw):
        out.append(
            "'verify.held_out' has entries that are not relative paths inside "
            "the project."
        )
    return out


def from_project(root: Path | str | None) -> tuple[str, ...]:
    """The held-out paths in *root*'s ract.yaml; HeldOutConfigError when unsure.

    No ract.yaml names none. A file that cannot be read, is too large, does
    not parse, or whose verify settings ``problems`` reports raises.
    """
    if root is None:
        return ()
    import yaml

    path = Path(root) / "ract.yaml"
    try:
        with path.open("rb") as handle:
            data = handle.read(CONFIG_CAP_BYTES + 1)
    except FileNotFoundError:
        return ()  # no ract.yaml here: the bound list still applies
    except OSError as exc:
        raise HeldOutConfigError(
            f"ract.yaml could not be read ({type(exc).__name__}), so the "
            "verify settings are not known; nothing is shown or run"
        ) from exc
    if len(data) > CONFIG_CAP_BYTES:
        raise HeldOutConfigError(
            f"ract.yaml is larger than {CONFIG_CAP_BYTES // 1024} KiB, so the "
            "verify settings are not known; nothing is shown or run"
        )
    try:
        config = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:
        raise HeldOutConfigError(
            f"ract.yaml does not parse ({type(exc).__name__}), so the verify "
            "settings are not known; nothing is shown or run"
        ) from exc
    found = problems(config)
    if found:
        raise HeldOutConfigError(" ".join(found) + " Nothing is shown or run.")
    return entries(config)


@contextmanager
def bound(paths: tuple[str, ...]) -> Iterator[None]:
    """Hold *paths* out for the tools called inside this block."""
    token = _BOUND.set(tuple(dict.fromkeys((*_BOUND.get(), *paths))))
    try:
        yield
    finally:
        _BOUND.reset(token)


def paths_for(root: Path | str | None) -> tuple[str, ...]:
    """The bound held-out paths and those *root*'s ract.yaml names."""
    return tuple(dict.fromkeys((*_BOUND.get(), *from_project(root))))


def resolved(paths: tuple[str, ...], root: Path | str | None) -> tuple[str, ...]:
    """*paths* as ``path_key`` reads them in *root*, for repeated checks."""
    return tuple(dict.fromkeys(path_key(p, root) for p in paths))


def is_held_out(
    rel: str, paths: tuple[str, ...], root: Path | str | None = None
) -> bool:
    """True when *rel* is one of *paths* or under one of them.

    With *root* both are resolved there first; without, both are compared
    after ``path_key``'s folding of the spelling. Case is ignored.
    """
    if not paths:
        return False
    norm = path_key(rel, root).casefold()
    for path in paths:
        key = path_key(path, root).casefold()
        if norm == key or norm.startswith(key + "/"):
            return True
    return False


def held_files(root: Path | str, paths: tuple[str, ...]) -> list[Path]:
    """The files under *paths* in *root*, at most ``MAX_LINK_CHECK``."""
    base = Path(root)
    found: list[Path] = []
    for rel in paths:
        target = base / rel
        if target.is_file():
            found.append(target)
        elif target.is_dir():
            for folder, _dirs, files in os.walk(target, followlinks=False):
                found.extend(Path(folder) / name for name in files)
                if len(found) >= MAX_LINK_CHECK:
                    return found[:MAX_LINK_CHECK]
    return found


def links_to_held_out(
    full: Path | str, root: Path | str, paths: tuple[str, ...]
) -> bool:
    """True when *full* is a hard link to a held-out file in *root*.

    Only a file with more than one link is compared, against each held-out
    file (``os.path.samefile``). A file that cannot be examined counts as one.
    """
    if not paths:
        return False
    try:
        if os.stat(full).st_nlink < 2:
            return False
        return any(os.path.samefile(full, held) for held in held_files(root, paths))
    except OSError:
        return True


__all__ = [
    "REFUSAL",
    "HeldOutConfigError",
    "bound",
    "entries",
    "from_project",
    "held_files",
    "is_held_out",
    "links_to_held_out",
    "path_key",
    "paths_for",
    "problems",
    "resolved",
]
