"""ract.ship.yaml: the ship manifest, read as hostile input (v0.7 WP6, ADR-0052 D1, V7-22).

The manifest sits at the project root under that exact name. It is read with the workspace-reader
rules: at most 64 KiB, checked before parsing; one YAML mapping through ``safe_load``; a closed key
set at every level, so an unknown or a missing key is refused and named. It names gates; it never
names a shell string. Its digest is the trust item of kind ``ship`` (``ract.trust``), so a cloned
repository's manifest is untrusted until ``ract trust`` and a change to it makes it untrusted again.
"""

from __future__ import annotations

import hashlib
import re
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
_GATE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_GATE_KEYS = frozenset({"id", "phase", "kind", "blocking", "command"})
# The keys every gate entry needs; only a command gate carries command.
_GATE_REQUIRED = frozenset({"id", "phase", "kind", "blocking"})
# Gate kinds whose card has not landed: named so the refusal says where they come from.
_NOT_IN_THIS_BUILD: dict[str, str] = {}
# An adapter gate's id is the name of the verifier adapter it runs.
_ADAPTER_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")


class ManifestError(ValueError):
    """The manifest was refused. The message names the key or the rule, in plain words."""


@dataclass(frozen=True)
class Gate:
    id: str
    phase: str
    kind: str
    blocking: bool
    command: tuple[str, ...] = ()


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
        documents = list(yaml.load_all(text, Loader=_strict_loader()))
    except ManifestError:
        raise
    except (yaml.YAMLError, RecursionError, ValueError, TypeError) as exc:
        # Deep nesting (RecursionError) and a huge integer (ValueError) are refusals
        # in words, never a traceback and never exit 1 (D3).
        raise ManifestError(
            f"{MANIFEST_NAME} is not valid YAML: {_yaml_problem(exc)}"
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
        _closed(raw, _GATE_KEYS, where, required=_GATE_REQUIRED)
        gate_id, phase, kind, blocking = (
            raw["id"],
            raw["phase"],
            raw["kind"],
            raw["blocking"],
        )
        if not isinstance(gate_id, str) or not gate_id or len(gate_id) > 64:
            raise ManifestError(f"{where}: id must be a name of 1 to 64 characters")
        if not _GATE_ID.fullmatch(gate_id):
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
        if kind == "adapter" and not _ADAPTER_NAME.fullmatch(gate_id):
            raise ManifestError(
                f"{where}: an adapter gate's id is the adapter's name "
                "(lower-case letters, digits and dashes)"
            )
        if kind == "builtin" and gate_id not in known_builtins:
            known = ", ".join(sorted(known_builtins)) or "none in this build"
            raise ManifestError(
                f"{where}: no built-in gate is named {gate_id!r} (known: {known})"
            )
        if not isinstance(blocking, bool):
            raise ManifestError(f"{where} ({gate_id}): blocking must be true or false")
        command: tuple[str, ...] = ()
        if kind == "command":
            raw_command = raw.get("command")
            if isinstance(raw_command, str):
                raise ManifestError(
                    f"{where} ({gate_id}): command must be an argv list of words, "
                    "never a shell string"
                )
            if (
                not isinstance(raw_command, list)
                or not raw_command
                or not all(isinstance(part, str) and part for part in raw_command)
            ):
                raise ManifestError(
                    f"{where} ({gate_id}): command must be a non-empty list of words"
                )
            command = tuple(raw_command)
        elif "command" in raw:
            raise ManifestError(
                f"{where} ({gate_id}): only a command gate carries command"
            )
        gates.append(Gate(gate_id, phase, kind, blocking, command))
    return Manifest(path=path, digest=manifest_digest(data), gates=tuple(gates))


def _strict_loader() -> Any:
    """``safe_load`` with the YAML features a hostile manifest could hide behind removed.

    A key given twice is refused (``safe_load`` keeps the last silently), as are merge
    keys and aliases (a gate's fields must be written under it), keys that are not plain
    names, and the YAML 1.1 booleans: only ``true`` and ``false`` are booleans here.
    """
    import yaml

    from ract.config_errors import safe_loader  # noqa: PLC0415

    class Strict(safe_loader()):  # type: ignore[misc]
        def compose_node(self, parent: Any, index: Any) -> Any:
            if self.check_event(yaml.AliasEvent):
                raise ManifestError(
                    f"{MANIFEST_NAME}: anchors and aliases are not allowed"
                )
            return super().compose_node(parent, index)

        def construct_mapping(self, node: Any, deep: bool = False) -> Any:
            seen: set[str] = set()
            for key, _value in node.value:
                if key.tag == "tag:yaml.org,2002:merge":
                    raise ManifestError(
                        f"{MANIFEST_NAME}: merge keys (<<) are not allowed"
                    )
                if not isinstance(key, yaml.ScalarNode):
                    raise ManifestError(f"{MANIFEST_NAME}: a key must be a plain name")
                if key.value in seen:
                    raise ManifestError(
                        f"{MANIFEST_NAME}: key {key.value!r} appears twice"
                    )
                seen.add(key.value)
            return super().construct_mapping(node, deep=deep)

    bool_tag = "tag:yaml.org,2002:bool"
    Strict.yaml_implicit_resolvers = {
        first: [(tag, rx) for tag, rx in resolvers if tag != bool_tag]
        for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }
    Strict.add_implicit_resolver(bool_tag, re.compile(r"^(?:true|false)$"), list("tf"))
    return Strict


def _closed(
    mapping: dict[Any, Any],
    keys: frozenset[str],
    where: str,
    *,
    required: frozenset[str] | None = None,
) -> None:
    unknown = sorted(str(k) for k in mapping if k not in keys)
    if unknown:
        raise ManifestError(f"{where}: unknown key {', '.join(unknown)}")
    missing = sorted(
        k for k in (required if required is not None else keys) if k not in mapping
    )
    if missing:
        raise ManifestError(f"{where}: missing key {', '.join(missing)}")


def _yaml_problem(exc: Exception) -> str:
    from ract.config_errors import yaml_problem  # noqa: PLC0415

    return yaml_problem(exc)


def untrusted_reason(root: Path | str, *, hint: bool = True) -> str:
    """Why ``ract ship`` will not run an untrusted manifest, in plain words.

    The trust screen refuses a manifest it cannot show whole (too many
    gates, an argv over its cap) or whose gates hold hidden characters.
    Such a manifest is never trusted, whatever the operator answers, so the
    reason is named instead of pointing at ``ract trust``, which could not
    help. Otherwise the manifest is not trusted here or changed since; with
    *hint* the way to trust it follows.
    """
    import sys  # noqa: PLC0415

    from ract import trust  # noqa: PLC0415

    try:
        items = trust.trust_items(Path(root))
    except Exception as exc:  # noqa: BLE001 -- only the wording depends on it
        print(
            f"[ship] the manifest's trust item was not read: {type(exc).__name__}",
            file=sys.stderr,
        )
        items = []
    mark = "(refused: "
    for item in items:
        if item.kind != "ship" or not item.refused:
            continue
        detail = item.detail
        if mark in detail:
            detail = detail[detail.index(mark) + len(mark) :].removesuffix(")")
        return (
            f"{MANIFEST_NAME} cannot be trusted as it is: {detail}; "
            "trusting it does not change that"
        )
    plain = f"{MANIFEST_NAME} is not trusted here (or changed since)"
    if not hint:
        return plain
    return f"{plain}; review it, then run `ract trust`, or pass --trust-project for this run"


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
    "untrusted_reason",
]
