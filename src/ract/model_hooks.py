"""Hooks before and after each model request (V7-R22).

A hook file in ``.ract/hooks`` whose phase is ``before-request`` or
``after-request`` runs around every model request of a harness run. It is
read and started as any other hook (``ract.hook_system``): it must declare
its permissions, it gets only the declared environment, its output is
capped and redacted.

What the hook gets is a copy, as one JSON object on its stdin and as
``RACT_*`` names: the request id, the attempt number, the provider, the
model and the request digest; after the request also the response digest
and the token usage. It never gets the request or reply text unless its
own declaration says ``model_body: true``.

A hook cannot change the trace, the request or the reply. The request is
digested before a hook runs and sent as those bytes, the trace is written
here, in the harness process, and a hook's output is ignored with one
exception: a before-request hook with ``can_block`` is a policy hook, and
it can deny the request (or ask the operator) under the rule of every
policy hook. An allow changes nothing, and an error, a timeout or a
malformed answer is a denial (V7-R02), which an operator at a terminal
may allow this once. Each hook's verdict is recorded (``model.hook``).

With no hook bound, or no model-request hook file in the folder, nothing
runs and nothing is recorded: a run without hooks pays one listing of
the hooks folder per request, or nothing when no folder is bound.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ract.hook_system import AFTER_REQUEST, BEFORE_REQUEST, HookManager

Question = Callable[[str], Optional[bool]]

# The run's hooks and who answers its questions, bound by the harness
# for the length of a run. Process-wide on purpose, like the trace writer: a
# model request made on another thread of the run still meets its hooks.
_bound: Optional[Tuple[HookManager, Optional[Question]]] = None
# The request the next reply belongs to, for the after-request hooks.
_last_request: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "ract_model_hooks_last_request", default=None
)


@contextmanager
def bound(
    hooks: Optional[HookManager], question: Optional[Question] = None
) -> Iterator[None]:
    """Run the model-request hooks of *hooks* for the requests made inside the block."""
    global _bound
    previous = _bound
    _bound = (hooks, question) if hooks is not None else None
    try:
        yield
    finally:
        _bound = previous


def _context(event: Dict[str, Any]) -> Dict[str, str]:
    """The event as ``RACT_*`` names: flat strings, the usage split in two."""
    flat: Dict[str, str] = {}
    for key, value in event.items():
        if key == "usage" and isinstance(value, dict):
            for part in ("input_tokens", "output_tokens"):
                count = value.get(part)
                flat[part] = "" if count is None else str(count)
            continue
        flat[key] = "" if value is None else str(value)
    return flat


def _verdict(result: Dict[str, Any]) -> str:
    if result.get("can_block"):
        return str(result.get("decision", "deny"))
    if result.get("returncode") == -2:
        return "refused"
    return "observed"


def _record(phase: str, event: Dict[str, Any], results: List[Dict[str, Any]]) -> None:
    """One ``model.hook`` event per hook: its verdict, never its output."""
    from ract.trace import sink  # noqa: PLC0415

    for result in results:
        reason = str(result.get("reason") or "")
        if not reason and result.get("returncode") == -2:
            reason = str(result.get("stderr") or "")
        sink.emit(
            "model.hook",
            {
                "phase": phase,
                "hook": str(result.get("name", "?"))[:64],
                "request_id": str(event.get("request_id", "")),
                "attempt": int(event.get("attempt") or 0),
                "request_digest": str(event.get("request_digest", "")),
                "response_digest": event.get("response_digest"),
                "verdict": _verdict(result),
                "reason": reason[:300],
                "failure": str(result.get("failure") or "")[:300],
                "body_given": bool(result.get("body_given", False)),
            },
        )


def before_request(
    *, provider: str, model: str, attempt: int, request_digest: str, body: bytes
) -> None:
    """Run the before-request hooks; raise ``RequestDenied`` when the request may not go.

    The request id is made here and kept for the reply's after-request hooks.
    """
    request = {
        "request_id": uuid.uuid4().hex[:16],
        "attempt": attempt,
        "provider": provider,
        "model": model,
        "request_digest": request_digest,
    }
    _last_request.set(request)
    binding = _bound
    if binding is None or not binding[0].has_hooks(BEFORE_REQUEST):
        return
    from ract import hook_system  # noqa: PLC0415
    from ract.extension_failure import MODEL_HOOK, settle_failures  # noqa: PLC0415
    from ract.session_events import safe_text  # noqa: PLC0415
    from ract.trace.model_record import RequestDenied  # noqa: PLC0415

    hooks, question = binding
    event = {"event": BEFORE_REQUEST, **request}
    try:
        results = hooks.run_hooks(
            BEFORE_REQUEST,
            _context(event),
            event=event,
            body=body.decode("utf-8", errors="replace"),
        )
    except Exception as exc:  # noqa: BLE001 -- hooks that cannot run deny
        raise RequestDenied(
            f"the before-request hooks could not run ({type(exc).__name__}), "
            "so the model request was denied; nothing was sent"
        ) from exc
    _record(BEFORE_REQUEST, event, results)
    ask = question or hook_system.ask_operator
    action = f"model request {request['request_id']} (attempt {attempt})"
    settled = settle_failures(results, kind=MODEL_HOOK, action=action, ask=ask)
    decision, reason = hook_system.policy_decision(settled)
    if decision == "ask" and (
        ask(f"{safe_text(reason)}. Send the model request anyway? [y/N] ") is True
    ):
        return
    if decision != "allow":
        raise RequestDenied(
            f"the model request was denied by {safe_text(reason)}; nothing was sent"
        )


def after_request(*, response_digest: str, usage: Dict[str, Any], raw: bytes) -> None:
    """Run the after-request hooks as observers: their output and exit are ignored."""
    binding = _bound
    if binding is None:
        return
    hooks, _question = binding
    try:
        if not hooks.has_hooks(AFTER_REQUEST):
            return
        request = _last_request.get() or {}
        event = {
            "event": AFTER_REQUEST,
            "request_id": request.get("request_id", ""),
            "attempt": request.get("attempt", 0),
            "provider": request.get("provider", ""),
            "model": request.get("model", ""),
            "request_digest": request.get("request_digest", ""),
            "response_digest": response_digest,
            "usage": dict(usage),
        }
        results = hooks.run_hooks(
            AFTER_REQUEST,
            _context(event),
            event=event,
            body=raw.decode("utf-8", errors="replace"),
        )
        _record(AFTER_REQUEST, event, results)
    except Exception as exc:  # noqa: BLE001 -- an observer never stops the run
        print(f"[model_hooks] the after-request hooks failed: {exc}", flush=True)
