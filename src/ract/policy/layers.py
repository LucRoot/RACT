"""Deny-wins layered precedence for commands (V7-R01, ADR-0048 D3).

Rules come from layers in a fixed order, highest first:

1. **user**: ``config.yaml`` in the user config folder (:func:`ract.policy.config_dir`).
   It holds deny rules for every project, a switch that turns tier 3 off, a
   ceiling on the session mode and the strict sandbox setting. It can only
   narrow.
2. **project**: the project's signed policy (``.ract/policy.yaml``), the only
   layer that can allow a tier-3 command.
3. **session**: approvals given in this session, which can only add within
   what the project allows (``ract.policy.allowlist.SessionApprovals``).

Within one decision a deny beats an ask, and an ask beats an allow, whatever
layer each comes from and whatever order the rules are written in. No layer
below another can loosen what the one above set: a project allow never lifts
a user deny, and a session approval is consulted only after the project's
rules have matched. Matching is on the normalised argv (the matcher's
``_prefix``), never on the raw command text.

The user file is hostile input like any other file: it is read with a size
cap and parsed in a bounded child process. A user file that exists but cannot
be read or does not fit its closed schema fails closed: tier 3 is refused for
every project, and the reason says why. No organisation layer above the user
exists in this release.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

USER = "user"
PROJECT = "project"
SESSION = "session"
LAYERS = (USER, PROJECT, SESSION)

MAX_USER_CONFIG_BYTES = 64 * 1024
MAX_USER_DENY_RULES = 256
MAX_ARGV_PARTS = 32
MAX_PART_CHARS = 512
_MODES = ("ask", "allowlist")
# Keys the user file may hold. ``operator_key`` is the pin written by
# ``ract.policy.operator_key``; ``release`` is read by ``ract release``
# (:func:`release_requires_approval`); the rest are this layer's.
_USER_KEYS = frozenset(
    {
        "operator_key",
        "commands",
        "tier3",
        "max_mode",
        "release",
        "sandbox",
    }
)


def sandbox_setting(entry: Any) -> bool | None:
    """``sandbox.strict`` from a ``sandbox`` entry (V7-R08).

    True or False; False when the entry or the key is absent; None when the
    entry is not a mapping of known keys or the value is not a boolean (the
    caller refuses: a strict value that cannot be read never reads as off).
    """
    if entry is None:
        return False
    if not isinstance(entry, dict) or set(entry) - {"strict"}:
        return None
    value = entry.get("strict", False)
    return value if isinstance(value, bool) else None


def release_setting(entry: Any) -> bool | None:
    """``release.require_approval`` from a ``release`` entry.

    True or False; False when the entry or the key is absent; None when
    the entry is not a mapping of known keys or the value is not a
    boolean (the caller refuses).
    """
    if entry is None:
        return False
    if not isinstance(entry, dict) or set(entry) - {"require_approval"}:
        return None
    value = entry.get("require_approval", False)
    return value if isinstance(value, bool) else None


def release_requires_approval(config: Path | None = None) -> tuple[bool, str]:
    """The user layer's ``release.require_approval``: (on, refusal).

    A missing file is off. A file that cannot be read or parsed, or a
    value that is not true or false, gives a refusal (fail closed).
    """
    from ract.bounded_parse import Unparsed, parse  # noqa: PLC0415
    from ract.untrusted_file import (  # noqa: PLC0415
        UntrustedFileRefused,
        read_untrusted,
    )

    path = user_config_file(config)
    where = f"your user configuration {path}"
    try:
        raw = read_untrusted(path, max_bytes=MAX_USER_CONFIG_BYTES)
    except UntrustedFileRefused as exc:
        return False, f"{where} is not read ({exc.reason})"
    if raw is None:
        return False, ""
    try:
        data = parse("yaml", raw.decode("utf-8", "replace"))
    except Unparsed as exc:
        return False, f"{where} could not be parsed ({exc.reason})"
    if data is not None and not isinstance(data, dict):
        return False, f"{where} is not a mapping"
    entry = data.get("release") if isinstance(data, dict) else None
    setting = release_setting(entry)
    if setting is None:
        return False, (
            f"release.require_approval in your user configuration {path} "
            "must be true or false"
        )
    return setting, ""


@dataclass(frozen=True)
class UserRules:
    """The user layer: deny rules, the tier-3 switch and the mode ceiling.

    ``refusal`` is set when the user file could not be used; then every
    tier-3 command is refused with that reason (fail closed).
    """

    deny: tuple[tuple[str, ...], ...] = ()
    tier3_off: bool = False
    max_mode: str = "allowlist"
    refusal: str = ""
    source: str = ""
    # V7-R08: tier-3 commands run only inside an enforcing sandbox.
    sandbox_strict: bool = False

    def allows_tier3(self) -> str:
        """Empty when tier 3 may run under this layer, else the reason it may not."""
        if self.refusal:
            return self.refusal
        if self.tier3_off:
            return "tier 3 is turned off in your user configuration (tier3: disabled)"
        return ""


def user_config_file(config: Path | None = None) -> Path:
    from ract.policy import config_dir  # noqa: PLC0415

    return (config or config_dir()) / "config.yaml"


def _argv(value: Any) -> tuple[str, ...] | None:
    """A deny rule's argv: a list of 1 to 32 plain strings, or None when it is not one."""
    if isinstance(value, str):
        value = value.split()
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_ARGV_PARTS:
        return None
    parts: list[str] = []
    for part in value:
        if not isinstance(part, str) or not part or len(part) > MAX_PART_CHARS:
            return None
        if any(ord(ch) < 0x20 or ch == "\x7f" for ch in part):
            return None
        parts.append(part)
    return tuple(parts)


def parse_user_rules(data: Any, source: str = "") -> UserRules:
    """The user layer from parsed YAML data; a wrong shape is a refusal, never a guess."""

    def refused(why: str) -> UserRules:
        return UserRules(
            refusal=f"your user configuration {source or 'config.yaml'} {why}; "
            "tier 3 is refused until it is fixed",
            source=source,
        )

    if data is None:
        return UserRules(source=source)
    if not isinstance(data, dict):
        return refused("is not a mapping")
    unknown = sorted(str(k) for k in data if k not in _USER_KEYS)
    if unknown:
        return refused(f"has keys it does not know ({', '.join(unknown[:5])})")
    deny: list[tuple[str, ...]] = []
    commands = data.get("commands")
    if commands is not None:
        if not isinstance(commands, dict) or set(commands) - {"deny"}:
            return refused("has a commands entry other than a deny list")
        rules = commands.get("deny", [])
        if rules is None:
            rules = []
        if not isinstance(rules, list) or len(rules) > MAX_USER_DENY_RULES:
            return refused(
                "has a commands.deny that is not a list of at most 256 rules"
            )
        for rule in rules:
            argv = _argv(rule.get("argv") if isinstance(rule, dict) else rule)
            if argv is None:
                return refused("has a deny rule that is not a list of plain words")
            deny.append(argv)
    if release_setting(data.get("release")) is None:
        return refused("has a release entry that is not true or false")
    strict = sandbox_setting(data.get("sandbox"))
    if strict is None:
        return refused("has a sandbox entry other than strict: true or false")
    tier3 = data.get("tier3", "enabled")
    if tier3 not in ("enabled", "disabled"):
        return refused("has tier3 set to something other than enabled or disabled")
    max_mode = data.get("max_mode", "allowlist")
    if max_mode not in _MODES:
        return refused("has max_mode set to something other than ask or allowlist")
    return UserRules(
        deny=tuple(deny),
        tier3_off=tier3 == "disabled",
        max_mode=str(max_mode),
        source=source,
        sandbox_strict=strict,
    )


def load_user_rules(config: Path | None = None) -> UserRules:
    """Read the user layer as hostile input; a missing file is an empty layer."""
    from ract.bounded_parse import Unparsed, parse  # noqa: PLC0415
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    path = user_config_file(config)
    try:
        raw = read_untrusted(path, max_bytes=MAX_USER_CONFIG_BYTES)
    except UntrustedFileRefused as exc:
        return UserRules(
            refusal=f"your user configuration {path} is not read ({exc.reason}); "
            "tier 3 is refused until it is fixed",
            source=str(path),
        )
    if raw is None:
        return UserRules(source=str(path))
    try:
        data = parse("yaml", raw.decode("utf-8", "replace"))
    except Unparsed as exc:
        print(f"[policy] {path} could not be parsed: {exc.reason}", file=sys.stderr)
        return UserRules(
            refusal=f"your user configuration {path} could not be parsed "
            f"({exc.reason}); tier 3 is refused until it is fixed",
            source=str(path),
        )
    return parse_user_rules(data, str(path))


_strict_seen: dict[str, tuple[Any, str]] = {}


def strict_writes(config: Path | None = None) -> str:
    """Why the jail treats this machine as strict, or "" when it does not (V7-R08).

    "on" when ``sandbox.strict`` is true; "unreadable" when the user file
    exists but cannot be used (never looser: it is read as strict). The
    answer is kept while the file's size and modification time stay the
    same, so a write does not parse the file each time.
    """
    import os  # noqa: PLC0415

    path = user_config_file(config)
    try:
        info = os.lstat(path)
        stamp: Any = (info.st_size, info.st_mtime_ns, info.st_ino)
    except FileNotFoundError:
        return ""
    except OSError as exc:
        print(f"[policy] {path} could not be examined: {exc}", file=sys.stderr)
        return "unreadable"
    seen = _strict_seen.get(str(path))
    if seen is not None and seen[0] == stamp:
        return seen[1]
    user = load_user_rules(config)
    answer = "unreadable" if user.refusal else "on" if user.sandbox_strict else ""
    _strict_seen[str(path)] = (stamp, answer)
    return answer


def user_deny(user: UserRules, inner: list[str]) -> tuple[str, ...] | None:
    """The first user deny rule that covers the command, if any (see ``deny_matches``)."""
    from ract.policy.matcher import deny_matches  # noqa: PLC0415

    for rule in user.deny:
        if deny_matches(rule, inner):
            return rule
    return None


def cap_mode(mode: str, user: UserRules) -> str:
    """The session mode after the user ceiling: allowlist only if the user allows it."""
    return (
        "allowlist" if mode == "allowlist" and user.max_mode == "allowlist" else "ask"
    )


__all__ = [
    "LAYERS",
    "PROJECT",
    "SESSION",
    "USER",
    "UserRules",
    "cap_mode",
    "load_user_rules",
    "parse_user_rules",
    "sandbox_setting",
    "strict_writes",
    "user_config_file",
    "user_deny",
]
