"""Held-out checks: files the model is never shown (``verify.held_out``).

LR:: ``verify.held_out`` in ract.yaml lists project paths (a file, or a
folder and everything under it). The read tools refuse to read them and
leave them out of every listing and search, the write tools refuse to
change them, and the model's ``run_tests`` refuses to name them; only the
harness's own check runs them, through the grant's test rule. The list is
read from the operator's ract.yaml (bound for the step by the executor) and
from the ract.yaml in the folder the tools work in, whichever names more:
both count. The file is read with a size cap; a file that cannot be read or
parsed names no held-out path here, and the configuration check reports it
where ract.yaml is loaded.

Not built: context assembly outside the tools (the context files a single
completion step is given) does not consult this list, and a run of the
grant's whole test rule by the model's ``run_tests`` runs held-out tests
with the others and shows their output.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

CONFIG_CAP_BYTES = 1024 * 1024
MAX_ENTRIES = 500

REFUSAL = (
    "is a held-out check (verify.held_out): RACT never shows it to the "
    "model or lets a tool change it; only the harness runs it"
)

_BOUND: ContextVar[tuple[str, ...]] = ContextVar("ract_held_out", default=())


def _norm(text: str) -> str:
    """*text* as a relative posix path, case folded, without ``./``."""
    posix = text.replace("\\", "/").strip()
    while posix.startswith("./"):
        posix = posix[2:]
    return posix.strip("/").casefold()


def entries(config: Any) -> tuple[str, ...]:
    """The held-out paths a loaded ract.yaml names, normalised, once each.

    An entry that is not text, is empty, is absolute or climbs out with
    ``..`` names nothing inside the project and is not kept;
    ``problems`` says so.
    """
    if not isinstance(config, dict):
        return ()
    verify = config.get("verify")
    raw = verify.get("held_out") if isinstance(verify, dict) else None
    if not isinstance(raw, list):
        return ()
    kept: list[str] = []
    for item in raw[:MAX_ENTRIES]:
        if not isinstance(item, str):
            continue
        norm = _norm(item)
        if not norm or ":" in norm or ".." in norm.split("/"):
            continue
        if item.replace("\\", "/").startswith("/"):
            continue
        kept.append(norm)
    return tuple(dict.fromkeys(kept))


def problems(config: Any) -> list[str]:
    """Plain words for a ``verify.held_out`` that is not a list of project paths."""
    if not isinstance(config, dict) or "verify" not in config:
        return []
    verify = config.get("verify")
    if not isinstance(verify, dict):
        return ["'verify' must be a mapping, such as 'verify: {held_out: [...]}'."]
    if "held_out" not in verify:
        return []
    raw = verify.get("held_out")
    if not isinstance(raw, list):
        return ["'verify.held_out' must be a list of project paths."]
    out: list[str] = []
    if len(raw) > MAX_ENTRIES:
        out.append(
            f"'verify.held_out' has {len(raw)} entries; only the first "
            f"{MAX_ENTRIES} are read."
        )
    kept = len(entries(config))
    named = len({_norm(i) for i in raw[:MAX_ENTRIES] if isinstance(i, str)})
    if kept < named or any(not isinstance(i, str) for i in raw[:MAX_ENTRIES]):
        out.append(
            "'verify.held_out' has entries that are not relative paths inside "
            "the project; those are not held out."
        )
    return out


def from_project(root: Path | str | None) -> tuple[str, ...]:
    """The held-out paths in *root*'s ract.yaml; empty when it cannot be read."""
    if root is None:
        return ()
    import yaml

    path = Path(root) / "ract.yaml"
    try:
        with path.open("rb") as handle:
            data = handle.read(CONFIG_CAP_BYTES + 1)
    except OSError:
        return ()  # no ract.yaml here: the bound list still applies
    if len(data) > CONFIG_CAP_BYTES:
        return ()
    try:
        return entries(yaml.safe_load(data.decode("utf-8")))
    except (UnicodeDecodeError, yaml.YAMLError, ValueError) as exc:
        print(f"[held_out] ract.yaml was not read: {type(exc).__name__}", flush=True)
        return ()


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


def is_held_out(rel: str, paths: tuple[str, ...]) -> bool:
    """True when *rel* is one of *paths* or under one of them."""
    if not paths:
        return False
    norm = _norm(rel)
    return any(norm == p or norm.startswith(p + "/") for p in paths)


__all__ = [
    "REFUSAL",
    "bound",
    "entries",
    "from_project",
    "is_held_out",
    "paths_for",
    "problems",
]
