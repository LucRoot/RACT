"""An extension that fails denies the action it guarded (V7-R02).

A policy hook, a before-request model hook or an MCP server that crashes,
times out, prints a malformed or oversized answer or cannot be reached is a
denial of the action, never a pass. The denial is recorded in the run's
trace (``extension.denied``) with the extension, what failed and the action.

When the failed extension was a hook that guards an action (a policy hook
before a step, a before-request hook before a model request) and an
operator is at a real terminal, the operator is asked once, default no,
whether to allow that one action anyway. A yes is a human act and is
recorded (``extension.allowed_once``). The question is never put in a
headless run or a run that reports to a caller; ``--yolo`` approves tool
calls but never answers it; and an answer is never kept for a later
action. A failed MCP server is a denial with no such question: it gave no
usable answer, so there is nothing to allow.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List

# Extension kinds as the events name them.
POLICY_HOOK = "policy_hook"
MODEL_HOOK = "model_hook"
MCP_SERVER = "mcp_server"

_TEXT_CAP = 300


def _short(text: str, cap: int = _TEXT_CAP) -> str:
    from ract.redaction import redact  # noqa: PLC0415

    return " ".join(redact(str(text)).split())[:cap]


def record_denied(kind: str, extension: str, failure: str, action: str) -> None:
    """Record that *extension* failed and so denied *action* (``extension.denied``)."""
    from ract.trace import sink  # noqa: PLC0415

    sink.emit(
        "extension.denied",
        {
            "extension_kind": kind,
            "extension": _short(extension, 64),
            "failure": _short(failure),
            "action": _short(action, 200),
        },
    )


def offer_override(
    kind: str,
    extension: str,
    failure: str,
    action: str,
    ask: Callable[[str], bool | None],
    *,
    label: str = "",
) -> bool:
    """Ask the operator once whether to allow *action* although *extension* failed.

    *label* is how the question names it (``policy hook guard``). *ask* is the terminal question (``hook_system.operator_ask("allow_once")`` unless a
    caller supplied its own); it returns None when no one can be asked, and
    then the action stays denied. Only a True answer allows it, and that is
    recorded as the operator's act. Nothing is kept for the next action.
    """
    from ract.session_events import safe_text  # noqa: PLC0415

    question = (
        f"{safe_text(label or extension)} failed ({safe_text(_short(failure, 200))}), "
        f"so {safe_text(_short(action, 120))} is denied. Allow it this once? [y/N] "
    )
    try:
        answer = ask(question)
    except Exception as exc:  # noqa: BLE001 -- a broken question is a no
        print(f"[extensions] the override question failed: {exc}", flush=True)
        return False
    if answer is not True:
        return False
    from ract.trace import sink  # noqa: PLC0415

    sink.emit(
        "extension.allowed_once",
        {
            "extension_kind": kind,
            "extension": _short(extension, 64),
            "failure": _short(failure),
            "action": _short(action, 200),
            "by": "operator",
        },
    )
    return True


def settle_failures(
    results: List[Dict[str, Any]],
    *,
    kind: str,
    action: str,
    ask: Callable[[str], bool | None],
) -> List[Dict[str, Any]]:
    """The policy results with each failed hook's denial recorded and offered once.

    A result whose denial came from a failure (``failure``) is recorded as
    ``extension.denied``; when the operator then allows the action this once,
    that result's decision becomes ``allow`` in the returned copy (an allow
    changes nothing else: the other hooks still decide). A clean deny, an
    ask and a refused file are returned unchanged.
    """
    settled: List[Dict[str, Any]] = []
    for result in results:
        failure = result.get("failure")
        if not (result.get("can_block") and failure):
            settled.append(result)
            continue
        name = str(result.get("name", "?"))
        label = f"policy hook {name}" if kind == POLICY_HOOK else f"model hook {name}"
        record_denied(kind, name, str(failure), action)
        if result.get("interrupted"):
            # The turn was cancelled: nothing to offer, the action stays denied.
            settled.append(result)
            continue
        if offer_override(kind, name, str(failure), action, ask, label=label):
            settled.append({**result, "decision": "allow", "allowed_once": True})
        else:
            settled.append(result)
    return settled
