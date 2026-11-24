"""Plan mode, held by the tool gate (V7-R20).

LR:: Plan mode used to be only the REPL sending each turn as a dry run, so
it held only as long as the REPL sent the flag (``/loop`` does not). Now a
REPL turn in plan mode holds it for the whole process while the turn runs
(``held``), and ``run_tool`` asks ``allowed`` before every call: a tool
that changes nothing and is tier 0 (a read tool) runs; a write runs only
when every path it touches is a Markdown file directly in the project's
``plans`` folder; every other write and every command (tier 3) is denied
and recorded as a ``policy.decided`` deny from the ``plan_mode`` layer.
No model output reaches ``held``: only the operator's mode does.

The plan of a plan mode turn is written to ``plans/<hash>.md`` (``write``),
named by the first 16 characters of the plan's hash, the hash its approval
is kept under. It is a file in the project, so a later turn reads it with
the read tools after the conversation is cut or summarised.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ract.core.threat_model import CapabilityTier

PLANS_DIR = "plans"
HINT = (
    "plan mode reads the project and writes only the plan, as a .md file "
    "in plans/; the operator leaves plan mode at a terminal"
)

_lock = threading.Lock()
_on = False


def on() -> bool:
    """True while a plan mode turn runs in this process."""
    return _on


@contextmanager
def held(active: bool) -> Iterator[None]:
    """Hold plan mode (when *active*) for every tool call until the block ends.

    It is process-wide, not per thread, so a turn's worker threads and the
    steps they start are held too. The value before the block comes back
    after it.
    """
    global _on
    with _lock:
        before = _on
        _on = bool(active)
    try:
        yield
    finally:
        with _lock:
            _on = before


def is_plan_file(root: Path | str, rel: str) -> bool:
    """True when *rel*, as the file system reads it in *root*, is a plan file.

    A plan file is ``plans/<name>.md`` directly in the project's ``plans``
    folder. Links are followed first, so a ``plans`` link that points
    elsewhere is not the plans folder.
    """
    from ract.held_out import path_key

    try:
        key = path_key(rel, root)
    except (OSError, ValueError) as exc:
        print(f"[plan mode] a path could not be read: {_masked(exc)}", flush=True)
        return False
    parts = key.split("/")
    if len(parts) != 2 or parts[0].casefold() != PLANS_DIR:
        return False
    name = parts[1].casefold()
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


def text(steps: list[Any], digest: str) -> str:
    """The plan file's text: its hash and one numbered line per step."""
    from ract.session_events import safe_text

    lines = [
        f"# Plan {digest[:16]}",
        "",
        "Written in plan mode. The full hash of this plan,",
        "which an approval of it is kept under:",
        digest,
        "",
    ]
    for step in steps:
        action = safe_text(" ".join(str(step.action).split()))
        target = f" ({safe_text(str(step.target))})" if step.target else ""
        lines.append(f"{step.n}. {action}{target}")
    return "\n".join(lines) + "\n"


def write(root: Path | str, plan: Any, *, profile: str | None = None) -> str | None:
    """Write *plan* to ``plans/<hash>.md`` in *root*; the relative path, or None.

    None (with the reason printed) when the plans folder is not a folder
    in the project or the file cannot be written; the turn still ends with
    its plan.
    """
    from ract.approval_callback import _plan_steps
    from ract.atomic_write import write_atomic
    from ract.ui.plan_approval_view import plan_hash
    from ract.workspace_path import WorkspacePathRefused, require_workspace_path

    steps = _plan_steps(plan)
    digest = plan_hash(steps, profile=profile)
    rel = f"{PLANS_DIR}/{digest[:16]}.md"
    if not is_plan_file(root, rel):
        print(f"[plan mode] {rel} is not in the project's plans folder", flush=True)
        return None
    try:
        full = require_workspace_path(root, rel, purpose="write")
        full.parent.mkdir(exist_ok=True)
        write_atomic(full, text(steps, digest).encode("utf-8"))
    except (OSError, WorkspacePathRefused) as exc:
        print(
            f"[plan mode] the plan was not written to {rel}: {_masked(exc)}", flush=True
        )
        return None
    return rel


def _masked(exc: BaseException) -> str:
    """The failure text, masked before it is cut, safe to print."""
    from ract import redaction
    from ract.session_events import safe_text

    return safe_text(redaction.body(str(exc), 300))


__all__ = ["HINT", "PLANS_DIR", "allowed", "held", "is_plan_file", "on", "write"]
