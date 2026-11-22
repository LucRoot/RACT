"""The extension manifest: what a repository extension declares it needs (V7-18).

A governed extension that comes from a repository (a hook, an MCP server, a
verifier adapter, a playbook, a role) may carry a ``permissions`` object
with five closed keys:

- ``read``: file patterns the extension reads.
- ``write``: file patterns the extension writes.
- ``network``: hosts the extension contacts.
- ``env``: environment variable names passed in from the operator's
  environment.
- ``executes``: whether the extension runs anything (a hook or a command
  always does; this records it).

RACT enforces what it controls. The environment handed to a declared
extension is the safe base plus the RACT context plus exactly the declared
names taken from the operator's environment; nothing else is passed. The
working directory stays inside the project. RACT's own HTTP goes through
the egress ledger. A subprocess is not confined by any of that: only a
sandbox backend that enforces (today the Linux bubblewrap backend) makes
"cannot read files, cannot reach the network" true, and where no such
backend runs the report says ``declared, not enforced`` and never
``enforced``.

An extension that declares nothing reports as ``undeclared (refused)``.
The refusal is real where authority is involved: a policy hook (one with
``can_block``) without a declaration is refused and a refused policy hook
denies, because a hook that can deny or ask must first say what it needs.
An observer hook that declares nothing keeps the standing behaviour: it
receives the standing scrubbed environment and has no authority to deny,
ask or approve, so refusing it would add no safety and break every
repository that already ships a plain hook. This reading is recorded in
the v0.7 release notes.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# A declaration is data from a repository: closed keys, short values.
_MAX_LIST_ENTRIES = 16
_MAX_ENTRY_CHARS = 256
_KEYS = frozenset({"read", "write", "network", "env", "executes"})
_LIST_KEYS = frozenset({"read", "write", "network", "env"})
_NAME = re.compile(r"^[A-Za-z0-9_.:+/*?\[\]-]{1,256}$")


@dataclass(frozen=True)
class Permissions:
    """What an extension declares it needs. ``None`` fields were not declared."""

    read: tuple[str, ...] = ()
    write: tuple[str, ...] = ()
    network: tuple[str, ...] = ()
    env: tuple[str, ...] = ()
    executes: bool | None = None

    def summary(self) -> str:
        """The declaration in plain words, for the trust prompt and the report."""
        parts: list[str] = []
        if self.read:
            parts.append(f"reads {', '.join(self.read)}")
        if self.write:
            parts.append(f"writes {', '.join(self.write)}")
        if self.network:
            parts.append(f"contacts {', '.join(self.network)}")
        if self.env:
            parts.append(f"receives {', '.join(self.env)}")
        if self.executes:
            parts.append("executes its command")
        if not parts:
            return "declares nothing beyond its command"
        return "; ".join(parts)


def parse_permissions(raw: Any, *, kind: str) -> tuple[Permissions | None, str | None]:
    """Parse one declaration. ``(None, reason)`` when it is refused.

    A refusal names the problem in words: an unknown key, a value of the
    wrong type, a list that is too long, an entry that is too long or
    carries characters a file pattern or host name does not use.
    """
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, f"the {kind} permissions are not one object"
    unknown = sorted(set(raw) - _KEYS)
    if unknown:
        return None, f"the {kind} permissions have unknown keys: {', '.join(unknown)}"
    values: dict[str, Any] = {}
    for key in sorted(_LIST_KEYS & set(raw)):
        entries = raw[key]
        if not isinstance(entries, list) or not all(
            isinstance(item, str) for item in entries
        ):
            return None, f"the {kind} permissions {key} is not a list of names"
        if len(entries) > _MAX_LIST_ENTRIES:
            return None, f"the {kind} permissions {key} list has too many entries"
        for item in entries:
            if len(item) > _MAX_ENTRY_CHARS or not _NAME.match(item):
                return (
                    None,
                    f"the {kind} permissions {key} has a declared name that is too long or is not a plain name",
                )
        values[key] = tuple(entries)
    if "executes" in raw and not isinstance(raw["executes"], bool):
        return None, f"the {kind} permissions executes is not true or false"
    return (
        Permissions(
            read=values.get("read", ()),
            write=values.get("write", ()),
            network=values.get("network", ()),
            env=values.get("env", ()),
            executes=raw.get("executes"),
        ),
        None,
    )


def cut_env_to_declaration(
    base_env: dict[str, str],
    host_env: dict[str, str],
    declared: Permissions | None,
    context: dict[str, str],
) -> dict[str, str]:
    """The environment a declared extension receives.

    The safe base, the RACT context names, and exactly the declared names
    taken from the operator's environment. Without a declaration the base
    environment stands as it is today.
    """
    env = dict(base_env)
    env.update({f"RACT_{k.upper()}": str(v) for k, v in context.items()})
    if declared is None:
        return env
    for name in declared.env:
        value = host_env.get(name)
        if value is not None:
            env[name] = value
    return env


def enforcing_backend(*, system: str | None = None) -> tuple[Any | None, str]:
    """``(backend, "")`` when a backend here can enforce a declaration."""
    from ract.security.command_sandbox import enforcing_backend as _backend

    return _backend(system=system)


def _state_for(declared: Permissions | None) -> tuple[str, str]:
    """The doctor state words for one extension, and the backend name or reason."""
    if declared is None:
        return "undeclared (refused)", ""
    backend, why = enforcing_backend()
    if backend is not None:
        name = getattr(backend, "name", "sandbox") or "sandbox"
        return f"declared and enforced by {name}", name
    return f"declared, not enforced ({why})", ""


def extension_states(root: Path | str) -> list[dict[str, Any]]:
    """Every governed extension of this repository and its manifest state.

    One record per extension: ``kind``, ``name``, ``command`` (the escaped
    line the trust prompt shows), ``state`` (one of the three words) and
    ``declaration`` (the plain-words summary, empty when undeclared). A
    file that cannot be read is reported, never skipped silently.
    """
    root = Path(root)
    states: list[dict[str, Any]] = []
    hooks = root / ".ract" / "hooks"
    if hooks.is_dir():
        for path in sorted(hooks.glob("*.json")):
            declared: Permissions | None = None
            reason = ""
            command = "(unreadable hook file)"
            try:
                if path.is_symlink() or not path.is_file():
                    reason = "the hook file is a link or missing"
                else:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        command = " ".join(
                            str(part) for part in data.get("command", [])
                        )
                        declared, parse_refusal = parse_permissions(
                            data.get("permissions"), kind="hook"
                        )
                        reason = parse_refusal or ""
            except (OSError, ValueError, RecursionError) as exc:
                reason = f"the hook file could not be read: {exc}"
            state, _ = _state_for(declared)
            states.append(
                {
                    "kind": "hook",
                    "name": path.stem[:64],
                    "command": command,
                    "state": state,
                    "declaration": declared.summary() if declared else "",
                    "refused": reason,
                }
            )
    config = _load_config(root)
    for name, spec in sorted((config.get("mcp_servers") or {}).items()):
        if not isinstance(spec, dict):
            continue
        declared, parse_reason = parse_permissions(
            spec.get("permissions"), kind="server"
        )
        if spec.get("transport") == "sse":
            command = str(spec.get("url", ""))
        else:
            command = " ".join(
                str(part) for part in [spec.get("command", ""), *spec.get("args", [])]
            )
        state, _ = _state_for(declared)
        states.append(
            {
                "kind": "mcp",
                "name": str(name)[:64],
                "command": command,
                "state": state,
                "declaration": declared.summary() if declared else "",
                "refused": parse_reason or "",
            }
        )
    return states


def _load_config(root: Path) -> dict[str, Any]:
    path = root / "ract.yaml"
    if not path.is_file():
        return {}
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # noqa: BLE001 -- the report says the config is unreadable
        print(f"[extensions] could not read {path}: {exc}", flush=True)
        return {}
    return data if isinstance(data, dict) else {}


def hook_permissions_line(declared: Permissions | None) -> str:
    """The trust-prompt line for one hook's declaration."""
    if declared is None:
        return "(no permissions declared)"
    return declared.summary()
