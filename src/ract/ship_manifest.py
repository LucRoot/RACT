"""ract.ship.yaml: the ship manifest, read as hostile input (v0.7 WP6, ADR-0052 D1, V7-22).

The manifest sits at the project root under that exact name. It is read with the workspace-reader
rules: at most 64 KiB, checked before parsing; one YAML mapping through ``safe_load``; a closed key
set at every level, so an unknown or a missing key is refused and named. It names gates; it never
names a shell string. Its digest is the trust item of kind ``ship`` (``ract.trust``), so a cloned
repository's manifest is untrusted until ``ract trust`` and a change to it makes it untrusted again.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ract.untrusted_file import UntrustedFileRefused, read_untrusted

MANIFEST_NAME = "ract.ship.yaml"
MAX_MANIFEST_BYTES = 64 * 1024
# D2: the phases, in the order they run.
PHASES: tuple[str, ...] = (
    "static",
    "dependencies",
    "secrets",
    "actions",
    "hooks",
    "build",
    "test",
    "provenance",
    "artifact",
)
KINDS: tuple[str, ...] = ("builtin", "adapter", "command")
_TOP_KEYS = frozenset({"gates"})
_GATE_KEYS = frozenset({"id", "phase", "kind", "blocking"})
# Gate kinds whose card has not landed: named so the refusal says where they come from.
_NOT_IN_THIS_BUILD = {
    "command": "command gates come with V7-29 (behind --allow-commands)",
    "adapter": "adapter gates come with V7-26",
}


class ManifestError(ValueError):
    """The manifest was refused. The message names the key or the rule, in plain words."""


@dataclass(frozen=True)
class Gate:
    id: str
    phase: str
    kind: str
    blocking: bool


@dataclass(frozen=True)
class Manifest:
    path: Path
    digest: str
    gates: tuple[Gate, ...]

    def ordered(self) -> list[Gate]:
        """The gates in run order: the fixed phase order, manifest order inside a phase."""
        rank = {phase: n for n, phase in enumerate(PHASES)}
        return sorted(self.gates, key=lambda gate: rank[gate.phase])


def manifest_path(root: Path | str) -> Path:
    return Path(root) / MANIFEST_NAME


def manifest_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_manifest_bytes(root: Path | str) -> bytes | None:
    """The manifest's bytes, or None when the project has none.

    Raises ManifestError for a link, a path that leaves the project, something that is not a
    file, or a file over 64 KiB (checked before anything is parsed).
    """
    path = manifest_path(root)
    try:
        return read_untrusted(path, root=root, max_bytes=MAX_MANIFEST_BYTES)
    except UntrustedFileRefused as exc:
        raise ManifestError(f"{MANIFEST_NAME} {exc.reason}") from None


def load_manifest(root: Path | str, known_builtins: frozenset[str]) -> Manifest | None:
    """The project's manifest, checked; None when the project has none.

    *known_builtins* is the set of built-in gate ids this build has; a ``builtin`` gate with
    another id is refused and named.
    """
    data = read_manifest_bytes(root)
    if data is None:
        return None
    return parse_manifest(data, manifest_path(root), known_builtins)


def parse_manifest(data: bytes, path: Path, known_builtins: frozenset[str]) -> Manifest:
    import yaml

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise ManifestError(f"{MANIFEST_NAME} is not UTF-8") from None
    try:
        documents = list(yaml.safe_load_all(text))
    except yaml.YAMLError as exc:
        raise ManifestError(
            f"{MANIFEST_NAME} is not valid YAML: {_first_line(exc)}"
        ) from None
    if len(documents) != 1 or not isinstance(documents[0], dict):
        raise ManifestError(f"{MANIFEST_NAME} must be one YAML mapping")
    top: dict[Any, Any] = documents[0]
    _closed(top, _TOP_KEYS, "the manifest")
    gates_raw = top["gates"]
    if not isinstance(gates_raw, list) or not gates_raw:
        raise ManifestError("gates must be a non-empty list")
    gates: list[Gate] = []
    seen: set[str] = set()
    for n, raw in enumerate(gates_raw, start=1):
        where = f"gate {n}"
        if not isinstance(raw, dict):
            raise ManifestError(f"{where} must be a mapping")
        _closed(raw, _GATE_KEYS, where)
        gate_id, phase, kind, blocking = (
            raw["id"],
            raw["phase"],
            raw["kind"],
            raw["blocking"],
        )
        if not isinstance(gate_id, str) or not gate_id or len(gate_id) > 64:
            raise ManifestError(f"{where}: id must be a name of 1 to 64 characters")
        if not all(c.isalnum() or c in "_-." for c in gate_id):
            raise ManifestError(
                f"{where}: id {gate_id!r} may hold letters, digits, _ - . only"
            )
        if gate_id in seen:
            raise ManifestError(f"{where}: id {gate_id!r} is used twice")
        seen.add(gate_id)
        if phase not in PHASES:
            raise ManifestError(
                f"{where} ({gate_id}): phase must be one of {', '.join(PHASES)}"
            )
        if kind not in KINDS:
            raise ManifestError(
                f"{where} ({gate_id}): kind must be one of {', '.join(KINDS)}"
            )
        if kind in _NOT_IN_THIS_BUILD:
            raise ManifestError(f"{where} ({gate_id}): {_NOT_IN_THIS_BUILD[kind]}")
        if kind == "builtin" and gate_id not in known_builtins:
            known = ", ".join(sorted(known_builtins)) or "none in this build"
            raise ManifestError(
                f"{where}: no built-in gate is named {gate_id!r} (known: {known})"
            )
        if not isinstance(blocking, bool):
            raise ManifestError(f"{where} ({gate_id}): blocking must be true or false")
        gates.append(Gate(gate_id, phase, kind, blocking))
    return Manifest(path=path, digest=manifest_digest(data), gates=tuple(gates))


def _closed(mapping: dict[Any, Any], keys: frozenset[str], where: str) -> None:
    unknown = sorted(str(k) for k in mapping if k not in keys)
    if unknown:
        raise ManifestError(f"{where}: unknown key {', '.join(unknown)}")
    missing = sorted(k for k in keys if k not in mapping)
    if missing:
        raise ManifestError(f"{where}: missing key {', '.join(missing)}")


def _first_line(exc: Exception) -> str:
    return str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__


__all__ = [
    "Gate",
    "KINDS",
    "MANIFEST_NAME",
    "MAX_MANIFEST_BYTES",
    "Manifest",
    "ManifestError",
    "PHASES",
    "load_manifest",
    "manifest_digest",
    "manifest_path",
    "parse_manifest",
    "read_manifest_bytes",
]
