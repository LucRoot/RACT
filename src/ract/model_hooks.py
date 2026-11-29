"""Hooks before and after each model request (V7-R22).

A hook file in ``.ract/hooks`` whose phase is ``before-request`` or
``after-request`` runs around every model request of a harness run. It is
read and started as any other hook (``ract.hook_system``): it must declare
its permissions, it gets only the declared environment, its output is
capped and redacted.

What the hook gets is a copy, as one JSON object on its stdin and as
``RACT_*`` names: the request id, the attempt number, the provider, the
model and the request digest; after the request also the response digest
and the token usage. Both digests are the trace's: HMAC-SHA256 under the
project's item key, so a hook cannot confirm a guess at the text with
them. It never gets the request or reply text unless its own declaration
says ``model_body: true``.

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

import threading
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ract.hook_system import AFTER_REQUEST, BEFORE_REQUEST, HookManager
from ract.trace.item_key import ALG

Question = Callable[[str], Optional[bool]]

_Binding = Tuple[Optional[HookManager], Optional[Question]]

# Each run's hooks and who answers its questions, bound by the harness for the
# length of the run. A run's own thread, and every thread it starts (they copy
# its context), carry its binding, and a context that carries one always uses
# it, even after the run ended: one run's request never meets another run's
# hooks, and never loses its own.
_mine: ContextVar[Optional[_Binding]] = ContextVar(
    "ract_model_hooks_binding", default=None
)
# The runs still open. Runs can overlap (a cancelled turn's worker still
# finishing while the next turn runs); each removes only its own entry when it
# ends, so nothing is left behind. A request from a context with no binding
# while any run is open was made outside its run's context: it is denied and
# recorded, never routed to another run's hooks. With no run open (the
# doctor's probe) there are no hooks.
_active: List[_Binding] = []
_active_lock = threading.Lock()
# The request the next reply belongs to, for the after-request hooks.
_last_request: ContextVar[Optional[Dict[str, Any]]] = ContextVar(
    "ract_model_hooks_last_request", default=None
)


@contextmanager
def bound(
    hooks: Optional[HookManager], question: Optional[Question] = None
) -> Iterator[None]:
    """Run the model-request hooks of *hooks* for the requests made inside the block."""
    entry: _Binding = (hooks, question)
    token = _mine.set(entry)
    with _active_lock:
        _active.append(entry)
    try:
        yield
    finally:
        with _active_lock:
            for index in range(len(_active) - 1, -1, -1):
                if _active[index] is entry:
                    del _active[index]
                    break
        try:
            _mine.reset(token)
        except ValueError:
            # Left in another context (a generator closed elsewhere): the
            # entry above is gone, which is what decides; this one is stale.
            _mine.set(None)


def current_hooks() -> Tuple[bool, Optional[HookManager]]:
    """(bound, hooks): whether this context carries a run's binding, and its hooks."""
    mine = _mine.get()
    return (mine is not None, mine[0] if mine is not None else None)


def bind_here(hooks: Optional[HookManager], question: Optional[Question]) -> None:
    """Bind *hooks* in this context only, for a worker thread whose context ends with it.

    Unlike :func:`bound`, nothing is added to the open runs, so a worker
    left running after its caller gave up never makes another context's
    request look like one made outside its run.
    """
    _mine.set((hooks, question))


# A request with no binding of its own while a run is open.
OUTSIDE = "the model request was made outside its run's context"
# A request whose turn was cancelled before it could be sent.
CANCELLED = "the model request was interrupted before it was sent; nothing was sent"


def _binding() -> Tuple[bool, Optional[Tuple[HookManager, Optional[Question]]]]:
    """(outside, binding): the hooks a request made here meets.

    *outside* is True when this context carries no run's binding while some
    run is open; the request is then denied. Otherwise *binding* is this
    context's run's hooks, or None when it has none (or no run is open).
    """
    mine = _mine.get()
    if mine is not None:
        hooks, question = mine
        return False, ((hooks, question) if hooks is not None else None)
    with _active_lock:
        any_open = bool(_active)
    return any_open, None


def bound_hooks() -> Tuple[bool, Optional[HookManager]]:
    """(outside, hooks): this context's run's hooks, as :func:`_binding` decides.

    Used by the pre-compact hooks (V7-R17), which meet the same run's hooks
    as its model requests do.
    """
    outside, binding = _binding()
    return outside, (binding[0] if binding is not None else None)


def outside_open_run() -> bool:
    """True when this context carries no run's binding while some run is open."""
    return _binding()[0]


def _words(text: str, limit: int = 160) -> str:
    """A hook's own words for a person: hidden characters shown as escapes, cut short."""
    from ract.session_events import visible_text  # noqa: PLC0415

    shown = visible_text(str(text))
    if len(shown) > limit:
        shown = shown[:limit] + "..."
    return shown


def _denial_text(settled: List[Dict[str, Any]], fallback: str) -> str:
    """Why the request was denied: RACT's words, and a policy hook's own marked as its."""
    for result in settled:
        if not result.get("can_block") or result.get("decision") not in ("deny", "ask"):
            continue
        name = _words(str(result.get("name", "?")), 64)
        failure = result.get("failure")
        if failure:
            return f"policy hook {name}: {_words(str(failure), 200)}"
        if result.get("returncode") == -2:
            return f"policy hook {name}: {_words(str(result.get('reason') or ''), 200)}"
        said = str(result.get("reason") or "")
        verb = "denied" if result.get("decision") == "deny" else "asked"
        if not said:
            return f"policy hook {name} {verb} it"
        return f'policy hook {name} {verb} it, in its words: "{_words(said)}"'
    return _words(fallback, 200)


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


# What the trace says for a verdict. A hook's own words (its reason, its
# output) are never recorded: a hook given the request text could copy it out.
_HARNESS_REASONS = {
    "deny": "the hook denied the request",
    "ask": "the hook asked for approval",
}


def _record(phase: str, event: Dict[str, Any], results: List[Dict[str, Any]]) -> None:
    """One ``model.hook`` event per hook: its verdict, never its output."""
    from ract.trace import sink  # noqa: PLC0415

    for result in results:
        verdict = _verdict(result)
        reason = _HARNESS_REASONS.get(verdict, "")
        if result.get("failure"):
            reason = str(result["failure"])
        elif verdict == "refused" or (
            verdict == "deny" and result.get("returncode") == -2
        ):
            # Written by RACT when it refused the file, never by the hook.
            reason = str(result.get("stderr") or "")
        sink.emit(
            "model.hook",
            {
                "phase": phase,
                "hook": str(result.get("name", "?"))[:64],
                "request_id": str(event.get("request_id", "")),
                "attempt": int(event.get("attempt") or 0),
                "request_digest": str(event.get("request_digest", "")),
                # Both digests come from the recorder, keyed under the
                # project's item key (ract.trace.item_key).
                "request_digest_alg": ALG if event.get("request_digest") else None,
                "response_digest": event.get("response_digest"),
                "response_digest_alg": (
                    ALG if event.get("response_digest") is not None else None
                ),
                "verdict": verdict,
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
    outside, binding = _binding()
    if outside:
        from ract.trace.model_record import RequestDenied  # noqa: PLC0415

        _record(
            BEFORE_REQUEST,
            {**request},
            [
                {
                    "name": "",
                    "can_block": True,
                    "decision": "deny",
                    "failure": OUTSIDE,
                }
            ],
        )
        raise RequestDenied(f"{OUTSIDE}, so it was denied; nothing was sent")
    if binding is None or not binding[0].has_hooks(BEFORE_REQUEST):
        return
    from ract import hook_system  # noqa: PLC0415
    from ract.extension_failure import MODEL_HOOK, settle_failures  # noqa: PLC0415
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
    from ract import turn_context  # noqa: PLC0415

    if turn_context.cancelled():
        # Abandoned while its hooks ran: nothing is sent, and nothing is
        # recorded, since the caller's run may already have ended.
        raise RequestDenied(CANCELLED)
    _record(BEFORE_REQUEST, event, results)
    ask = question or hook_system.operator_ask("model_request_ask")
    action = f"model request {request['request_id']} (attempt {attempt})"
    settled = settle_failures(
        results,
        kind=MODEL_HOOK,
        action=action,
        ask=question or hook_system.operator_ask("allow_once"),
    )
    decision, reason = hook_system.policy_decision(settled)
    if decision == "allow":
        return
    if decision == "ask":
        asks = [r for r in settled if r.get("decision") == "ask"]
        why = _denial_text(asks, reason)
        if ask(f"{why}. Send the model request anyway? [y/N] ") is True:
            return
        raise RequestDenied(
            f"the model request was not approved: {why}; nothing was sent"
        )
    denies = [r for r in settled if r.get("decision") == "deny"]
    raise RequestDenied(
        f"the model request was denied by {_denial_text(denies, reason)}; "
        "nothing was sent"
    )


def after_request(*, response_digest: str, usage: Dict[str, Any], raw: bytes) -> None:
    """Run the after-request hooks as observers: their output and exit are ignored."""
    _outside, binding = _binding()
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
