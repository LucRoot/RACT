"""Plan mode, held by the tool gate (V7-R20).

LR:: Plan mode used to be only the REPL sending each turn as a dry run, so
it held only as long as the REPL sent the flag. Now a REPL turn in plan
mode holds it in this process while the turn runs (``held``), and
``run_tool`` asks ``allowed`` before every call: a tool that changes
nothing and is tier 0 (a read tool) runs; a write runs only when every
path it touches is a Markdown file directly in the project's ``plans``
folder; every other write and every command (tier 3) is denied and
recorded as a ``policy.decided`` deny from the ``plan_mode`` layer. No
model output reaches ``held``: only the operator's mode does. It is per
process: a ``ract run`` in another process is not held.

The plan of a plan mode turn is written to ``plans/<hash>.md`` (``write``),
named by the first 16 characters of the plan's hash, the hash its approval
is kept under. It is a file in the project, so a later turn reads it with
the read tools after the conversation is cut or summarised. The whole plan
is also kept in the user state folder, so ``/approve`` runs exactly the
plan the file shows (``load_for_approval``, ``approving``).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ract.core.threat_model import CapabilityTier

PLANS_DIR = "plans"
HINT = (
    "plan mode reads the project and writes only the plan, as a .md file "
    "in plans/; the operator leaves plan mode at a terminal"
)
# The largest plan file or stored plan /approve reads.
MAX_PLAN_BYTES = 1024 * 1024

_lock = threading.Lock()
# How many holds are open: plan mode is on while any is.
_holds = 0
# The plan /approve is running, taken once by the run (``take_approved``).
_pending: Approved | None = None


class PlanRefused(Exception):
    """``/approve`` refused a plan; the message says why in plain words."""


@dataclass(frozen=True)
class Approved:
    """A plan the operator approved: its full hash, the plan and its intent."""

    digest: str
    plan: Any
    profile: str | None
    intent: str


def on() -> bool:
    """True while a plan mode hold is open in this process."""
    return _holds > 0


@contextmanager
def held(active: bool) -> Iterator[None]:
    """Hold plan mode (when *active*) for every tool call until the block ends.

    Plan mode is on while any hold is open. It is a count, not a flag: a
    ``held(False)`` inside a hold changes nothing, and holds that end in
    any order leave plan mode off only when the last one ends. It is
    process-wide, not per thread, so a turn's worker threads are held too.
    """
    global _holds
    if not active:
        yield
        return
    with _lock:
        _holds += 1
    try:
        yield
    finally:
        with _lock:
            _holds -= 1


def _case_sensitive() -> bool:
    """True where file names differ by case (not Windows, not macOS)."""
    return not (os.name == "nt" or sys.platform == "darwin")


def _same(name: str, wanted: str) -> bool:
    if _case_sensitive():
        return name == wanted
    return name.casefold() == wanted.casefold()


def in_plans_folder(project_dir: Path, file_path: Path) -> bool:
    """True when *file_path* is under the project's top-level ``plans`` folder."""
    try:
        parts = file_path.relative_to(project_dir).parts
    except ValueError:
        return False
    return bool(parts) and _same(parts[0], PLANS_DIR)


def is_plan_file(root: Path | str, rel: str) -> bool:
    """True when *rel*, as the file system reads it in *root*, is a plan file.

    A plan file is ``plans/<name>.md`` directly in the project's ``plans``
    folder. Links are followed first, so a ``plans`` link that points
    elsewhere is not the plans folder. The names are compared exactly
    where the file system tells cases apart, and without case elsewhere.
    """
    from ract.held_out import path_key

    try:
        key = path_key(rel, root)
    except (OSError, ValueError) as exc:
        print(f"[plan mode] a path could not be read: {_masked(exc)}", flush=True)
        return False
    parts = key.split("/")
    if len(parts) != 2 or not _same(parts[0], PLANS_DIR):
        return False
    name = parts[1] if _case_sensitive() else parts[1].casefold()
    return name.endswith(".md") and len(name) > len(".md")


def allowed(spec: Any, args: Any, root: Path | str) -> tuple[bool, str]:
    """Whether plan mode lets this call run, and why (``run_tool`` asks it)."""
    if not spec.mutates:
        if spec.tier is CapabilityTier.TIER_0_READ:
            return True, "plan mode lets a read tool run"
        return False, "plan mode runs no command"
    from ract.tools.write import targets

    try:
        paths = targets(spec.name, args)
    except Exception as exc:  # noqa: BLE001 -- unreadable paths are a deny
        print(
            f"[plan mode] the paths of {spec.name} were not read: {_masked(exc)}",
            flush=True,
        )
        return False, "plan mode could not read the paths this call writes"
    if paths and all(is_plan_file(root, p) for p in paths):
        return True, "plan mode lets a plan file in plans/ be written"
    return False, "plan mode writes only .md files directly in plans/"


def _hashed(plan: Any, intent: str, profile: str | None) -> dict[str, Any]:
    """What a plan's hash covers: every field of every step, the intent, the profile."""
    from ract.plan_serializers import plan_to_dict
    from ract.profiles import STANDARD

    return {
        "intent": intent,
        "profile": profile or STANDARD,
        "plan": plan_to_dict(plan),
    }


def digest_of(plan: Any, *, intent: str, profile: str | None) -> str:
    """SHA-256 of the canonical JSON of the plan, its intent and its profile.

    Every field a step runs with is in it (the action, the target, the
    provider hint, the tool call and whether it is an agent step), with
    the plan's assumption, confidence and whether it was planned. The
    plan file is named by its first 16 characters.
    """
    from ract.canonical import dumps_jcs

    return hashlib.sha256(dumps_jcs(_hashed(plan, intent, profile))).hexdigest()


def _shown(value: Any) -> str:
    """*value* on one line, with control characters escaped."""
    from ract.session_events import safe_text

    return safe_text(" ".join(str(value).split()))


def _tool_line(tool_call: Any) -> str:
    """A tool call as one line: its server, tool and arguments, escaped and capped."""
    from ract.canonical import dumps_jcs

    if tool_call is None:
        return "tool call: none"
    if not isinstance(tool_call, dict):
        return f"tool call: {_cap(_shown(tool_call))}"
    server, _, tool = str(tool_call.get("name", "")).rpartition("/")
    others = {k: v for k, v in tool_call.items() if k not in ("name", "arguments")}

    def as_json(value: Any) -> str:
        try:
            return dumps_jcs(value).decode("utf-8")
        except (TypeError, ValueError):
            return repr(value)

    line = (
        f"tool call: server {_shown(server) or 'none'}, tool {_shown(tool)}, "
        f"arguments {_cap(_shown(as_json(tool_call.get('arguments'))))}"
    )
    if others:
        line += f", other fields {_cap(_shown(as_json(others)))}"
    return line


def _cap(value: str, limit: int = 2000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f" [cut at {limit} characters; all of it is in the hash]"


def text(plan: Any, digest: str, intent: str, profile: str | None) -> str:
    """The plan file's text: its hash and every field the hash covers, one per line."""
    from ract.profiles import STANDARD

    lines = [
        f"# Plan {digest[:16]}",
        "",
        "Written in plan mode. Every field below is in the full hash",
        "of this plan, which an approval of it is kept under:",
        digest,
        "",
        f"/approve {digest[:16]} at a terminal runs exactly this plan.",
        "",
        f"intent: {_cap(_shown(intent))}",
        f"profile: {_shown(profile or STANDARD)}",
        f"assumption: {_cap(_shown(plan.assumption))}",
        f"confidence: {float(plan.confidence)!r}",
        f"planned: {'yes' if getattr(plan, 'planned', True) else 'no'}",
        "",
    ]
    for n, step in enumerate(plan.steps, start=1):
        lines += [
            f"{n}. {_cap(_shown(step.action))}",
            f"   target: {_shown(step.expected_artifact) or 'none'}",
            f"   provider: {_shown(step.provider_hint) or 'none'}",
            f"   agent: {'yes' if getattr(step, 'agent', False) else 'no'}",
            f"   {_tool_line(step.tool_call)}",
        ]
    return "\n".join(lines) + "\n"


def _stored_path(root: Path | str, name: str) -> Path:
    """Where the whole plan behind ``plans/<name>.md`` is kept: the user state folder."""
    from ract import undo_backup
    from ract.core.keys import _default_state_dir

    key = undo_backup.repository_key(root)
    folder = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    return _default_state_dir() / "plans" / folder / f"{name}.json"


def write(
    root: Path | str,
    plan: Any,
    *,
    profile: str | None = None,
    intent: str = "",
) -> str | None:
    """Write *plan* to ``plans/<hash>.md`` in *root*; the relative path, or None.

    The whole plan, its profile and its intent are kept in the user state
    folder under the same name, for ``/approve``. None (with the reason
    printed) when the plans folder is not a folder in the project or a
    file cannot be written; the turn still ends with its plan.
    """
    from ract.atomic_write import write_atomic
    from ract.plan_serializers import plan_to_dict
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    try:
        digest = digest_of(plan, intent=intent, profile=profile)
    except (TypeError, ValueError) as exc:
        print(f"[plan mode] the plan was not written: {_masked(exc)}", flush=True)
        return None
    rel = f"{PLANS_DIR}/{digest[:16]}.md"
    if not is_plan_file(root, rel):
        print(f"[plan mode] {rel} is not in the project's plans folder", flush=True)
        return None
    stored = {
        "digest": digest,
        "profile": profile,
        "intent": intent,
        "plan": plan_to_dict(plan),
    }
    try:
        kept = _stored_path(root, digest[:16])
        kept.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(kept, json.dumps(stored).encode("utf-8"))
        full = require_workspace_path(root, rel, purpose="write")
        full.parent.mkdir(exist_ok=True)
        shown = text(plan, digest, intent, profile)
        write_atomic(full, shown.encode("utf-8"))
    except (OSError, TypeError, ValueError, WorkspacePathRefused) as exc:
        print(
            f"[plan mode] the plan was not written to {rel}: {_masked(exc)}", flush=True
        )
        return None
    return rel


def load_for_approval(root: Path | str, name: str) -> Approved:
    """The plan ``plans/<name>.md`` shows, checked; PlanRefused when it may not run.

    *name* is the 16 characters of the file's name. The plan file is read
    as untrusted input (no link, size capped). The whole plan kept in the
    user state folder when it was planned must still have the hash it
    was kept under, which covers every field of every step, its intent
    and its profile, and the file must be exactly the text that plan
    gives, so the plan that runs is the plan the operator read, field by
    field. A plan file or kept plan changed after planning is refused;
    plan again.
    """
    from ract.plan_serializers import plan_from_dict
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted

    if not re.fullmatch(r"[0-9a-f]{16}", name):
        raise PlanRefused(
            "/approve takes the 16 characters of a plan file's name in plans/"
        )
    rel = f"{PLANS_DIR}/{name}.md"
    missing = f"no plan named {name} was planned here"
    changed = f"{rel} was changed after planning; plan again"
    if not is_plan_file(root, rel):
        raise PlanRefused(f"{rel} is not in the project's plans folder")
    try:
        shown = read_untrusted(Path(root) / rel, root=root, max_bytes=MAX_PLAN_BYTES)
        kept = read_untrusted(_stored_path(root, name), max_bytes=MAX_PLAN_BYTES)
    except UntrustedFileRefused as exc:
        raise PlanRefused(f"the plan was not read: {exc.reason}") from None
    if shown is None or kept is None:
        raise PlanRefused(missing)
    try:
        stored = json.loads(kept.decode("utf-8"))
        digest = str(stored["digest"])
        profile = stored["profile"]
        plan = plan_from_dict(stored["plan"])
        intent = str(stored["intent"])
        if profile is not None and not isinstance(profile, str):
            raise TypeError("the profile is not a name")
        computed = digest_of(plan, intent=intent, profile=profile)
        expected = text(plan, digest, intent, profile)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        print(f"[plan mode] the kept plan was not read: {_masked(exc)}", flush=True)
        raise PlanRefused(missing) from None
    if computed != digest or not digest.startswith(name):
        raise PlanRefused(changed)
    try:
        written = shown.decode("utf-8")
    except UnicodeDecodeError:
        raise PlanRefused(changed) from None
    if written != expected:
        raise PlanRefused(changed)
    return Approved(digest=digest, plan=plan, profile=profile, intent=intent)


def pending_approval() -> Approved | None:
    """The approved plan waiting for its run, or None."""
    return _pending


@contextmanager
def approving(approved: Approved) -> Iterator[None]:
    """Offer *approved* to the next run in this process until the block ends."""
    global _pending
    with _lock:
        _pending = approved
    try:
        yield
    finally:
        with _lock:
            _pending = None


def take_approved(profile: str | None) -> Approved | None:
    """The approved plan for this run, taken once; PlanRefused under another profile."""
    global _pending

    with _lock:
        approved, _pending = _pending, None
    if approved is None:
        return None
    again = digest_of(approved.plan, intent=approved.intent, profile=profile)
    if again != approved.digest:
        raise PlanRefused(
            "the approved plan was planned under another profile; plan again"
        )
    return approved


def _masked(exc: BaseException) -> str:
    """The failure text, masked before it is cut, safe to print."""
    from ract import redaction
    from ract.session_events import safe_text

    return safe_text(redaction.body(str(exc), 300))


__all__ = [
    "HINT",
    "PLANS_DIR",
    "Approved",
    "PlanRefused",
    "allowed",
    "approving",
    "digest_of",
    "held",
    "in_plans_folder",
    "is_plan_file",
    "load_for_approval",
    "on",
    "pending_approval",
    "take_approved",
    "write",
]
