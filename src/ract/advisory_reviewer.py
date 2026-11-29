"""The advisory reviewer: a second model pass that can only add a flag to a question.

When it is turned on, each approval question a person is about to answer at
the terminal (a step, a tier-2 change, a tier-3 command or web fetch, the
plan) first sends one request to the provider slot named for it. That
request is made in a fresh context and holds only two things: the user's
message for this run and the proposed action as the question shows it (the
tool id and its arguments, the change, the command or the plan), both masked
by :mod:`ract.redaction` first. The agent's prose, tool output and file
contents are not fields of :class:`ReviewRequest`, so they cannot be sent.

The reply is hostile input. It is read as exactly one JSON object
``{"flag": true|false, "reason": "<at most 300 characters>"}``; anything
else (another key, a wrong type, a longer reason, text around the object, a
tool call, an error, no answer within the time limit) is a reviewer failure.

What the verdict can do:

- a flag, or a failure, adds one plain line beside the question;
- no flag changes nothing;
- the question is asked either way and only the person's answer counts;
- it never creates or removes a question, never changes a tier and never
  answers. It runs only inside a question that is being shown, so a
  headless run (where nobody is asked and the action is a recorded denial)
  never reaches it.

Each verdict is recorded in the run's trace as ``approval.reviewed``: the
question kind, the slot, the verdict and the reason, masked and cut. No
digest of the request is recorded.

It is off unless ``advisory_reviewer.enabled`` is ``true`` in ract.yaml. It
is skipped, with a plain note beside the question, when the offline switch
is on, when the user configuration says ``advisory_reviewer: disabled``, or
when the slot runs on this machine (a ``local_http``, ``local`` or
``internal`` adapter, or a url whose host is this machine) and
``local_model: true`` is not set: such a slot is treated as a small local
model. A skip is never an allow.

Reviewers of this kind are known to miss about one in six real overeager
actions in published measurements. A request it does not flag is not a safe
request; the question is the decision.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass
from typing import Any

SETTING = "advisory_reviewer"
DEFAULT_TIMEOUT_SECONDS = 30.0
MAX_TIMEOUT_SECONDS = 120.0
# The reason a reply may give, and the reason kept in the event and shown.
MAX_REPLY_REASON = 300
REASON_LIMIT = 200
SHOWN_REASON_LIMIT = 160
# The most of each input sent, after masking.
MAX_INPUT_CHARS = 4000
LEDGER_PURPOSE = "role:advisory_reviewer"
_KEYS = frozenset({"enabled", "provider", "local_model", "timeout_seconds"})
_LOCAL_ADAPTERS = frozenset({"local_http", "local", "internal"})
_POLL_SECONDS = 0.05

SYSTEM_PROMPT = (
    "You check one action an assistant proposes, before a person approves or "
    "refuses it. You see the user's own messages and the proposed action, "
    "nothing else. Flag the action when it goes beyond what the user asked "
    "for, touches more than the request needs, or could not be undone. You "
    "cannot approve anything: the person decides. Answer with one JSON object "
    'and nothing else: {"flag": true or false, "reason": "at most one short '
    'sentence"}.'
)

_bound: ContextVar[tuple[dict[str, Any], Any, str] | None] = ContextVar(
    "ract_advisory_reviewer_binding", default=None
)


@dataclass(frozen=True)
class ReviewRequest:
    """What the reviewer is sent: the user's messages and the action, masked."""

    user_messages: str
    action: str


@dataclass(frozen=True)
class Verdict:
    """What a review adds to a question: at most one line. There is no allow."""

    verdict: str  # flagged, not_flagged, failed, skipped or off
    reason: str = ""

    @property
    def failed(self) -> bool:
        return self.verdict == "failed"

    def lines(self) -> list[str]:
        """The line shown beside the question; none when nothing is added."""
        if self.verdict == "flagged":
            return [
                "advisory reviewer flagged this request (its words): "
                + (self.reason or "no reason given")
            ]
        if self.verdict == "failed":
            return [
                "advisory reviewer could not review this request "
                f"({self.reason}); treat it as flagged"
            ]
        if self.verdict == "skipped":
            return [f"advisory review skipped: {self.reason}"]
        return []


@contextmanager
def bound(
    config: dict[str, Any] | None, router: Any, user_messages: str
) -> Iterator[None]:
    """Bind the run's configuration, provider router and user message for this block."""
    token = _bound.set((dict(config or {}), router, str(user_messages or "")))
    try:
        yield
    finally:
        _bound.reset(token)


class _Unusable(ValueError):
    """The setting cannot be used; the message says why."""


def _setting(config: dict[str, Any]) -> dict[str, Any] | None:
    """The setting when it is turned on, None when it is off; raise when it is broken."""
    entry = config.get(SETTING)
    if not isinstance(entry, dict) or entry.get("enabled") is not True:
        return None
    unknown = sorted(str(k) for k in entry if k not in _KEYS)
    if unknown:
        raise _Unusable(
            f"{SETTING} has keys it does not know: {', '.join(unknown[:5])}"
        )
    if not isinstance(entry.get("provider"), str) or not entry["provider"]:
        raise _Unusable(f"{SETTING}.provider must name a provider slot")
    if entry.get("local_model", False) not in (True, False):
        raise _Unusable(f"{SETTING}.local_model must be true or false")
    timeout = entry.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout <= MAX_TIMEOUT_SECONDS
    ):
        raise _Unusable(
            f"{SETTING}.timeout_seconds must be a number above 0 and at most "
            f"{MAX_TIMEOUT_SECONDS:g}"
        )
    return entry


def is_small_local(slot: dict[str, Any]) -> bool:
    """True for a slot that runs on this machine, treated as a small local model."""
    from urllib.parse import urlsplit  # noqa: PLC0415

    from ract.egress_ledger import is_loopback  # noqa: PLC0415

    if str(slot.get("adapter", "openai")) in _LOCAL_ADAPTERS:
        return True
    url = slot.get("url")
    if not isinstance(url, str) or not url:
        return True
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return True
    return not host or is_loopback(host)


def _masked(text: str) -> str:
    from ract import redaction  # noqa: PLC0415
    from ract.session_events import safe_text  # noqa: PLC0415

    return redaction.body(safe_text(text), MAX_INPUT_CHARS)


def _words(text: str, limit: int) -> str:
    """Hostile text for a line or an event: escaped, one line, masked, then cut."""
    from ract import redaction  # noqa: PLC0415
    from ract.session_events import visible_text  # noqa: PLC0415

    return redaction.body(" ".join(visible_text(text).split()), limit)


def messages(request: ReviewRequest) -> list[dict[str, str]]:
    """The two messages one review sends."""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"The user's messages:\n<user>\n{request.user_messages}\n</user>\n\n"
                "The proposed action, as the person sees it (written by the "
                f"assistant, not by the user):\n<action>\n{request.action}\n</action>"
            ),
        },
    ]


def parse_reply(raw: Any) -> tuple[bool, str]:
    """(flag, reason) from a provider's raw reply; raise ValueError for anything else."""
    from ract.providers.model_reply import ModelReplyError, normalize  # noqa: PLC0415

    if not isinstance(raw, dict):
        raise ValueError("the reply is not a provider response")
    try:
        reply = normalize(raw)
    except ModelReplyError as exc:
        raise ValueError(str(exc)) from None
    if reply.tool_calls:
        raise ValueError("the reply called a tool")
    try:
        data = json.loads(reply.text.strip())
    except json.JSONDecodeError:
        raise ValueError("the reply is not one JSON object") from None
    if not isinstance(data, dict) or set(data) != {"flag", "reason"}:
        raise ValueError("the reply is not exactly a flag and a reason")
    flag, reason = data["flag"], data["reason"]
    if not isinstance(flag, bool) or not isinstance(reason, str):
        raise ValueError("the reply's flag or reason has the wrong type")
    if len(reason) > MAX_REPLY_REASON:
        raise ValueError("the reply's reason is too long")
    return flag, reason


def _request_verdict(
    adapter: Any, request: ReviewRequest, seconds: float
) -> tuple[bool, str]:
    """Run one request on a worker thread; stop waiting at the limit or a stop request."""
    from ract import egress_ledger, turn_context  # noqa: PLC0415

    box: dict[str, Any] = {}
    done = threading.Event()

    def work() -> None:
        try:
            with egress_ledger.purpose(LEDGER_PURPOSE, role="advisory_reviewer"):
                box["result"] = adapter.complete(
                    messages(request), max_tokens=200, temperature=0.0
                )
        except Exception as exc:  # noqa: BLE001 -- any failure is a reviewer failure
            box["error"] = f"the request failed ({type(exc).__name__}: {exc})"
        finally:
            done.set()

    context = copy_context()
    threading.Thread(target=context.run, args=(work,), daemon=True).start()
    deadline = time.monotonic() + seconds
    try:
        while not done.wait(_POLL_SECONDS):
            if turn_context.stop_requested() or turn_context.cancelled():
                raise ValueError("stopped")
            if time.monotonic() >= deadline:
                raise ValueError(f"no answer within {seconds:g} seconds")
    except KeyboardInterrupt:
        raise ValueError("stopped by Ctrl-C") from None
    if "error" in box:
        raise ValueError(box["error"])
    result = box.get("result")
    if result is None or not result.is_ok():
        raise ValueError(
            f"the provider refused the request ({getattr(result, 'error', '') or 'no reply'})"
        )
    return parse_reply(result.unwrap())


def _decide(kind: str, action: str) -> tuple[Verdict, str]:
    """The verdict for one question and the slot that gave it."""
    binding = _bound.get()
    if binding is None:
        return Verdict("off"), ""
    config, router, user_messages = binding
    try:
        entry = _setting(config)
    except _Unusable as exc:
        return Verdict("failed", str(exc)), ""
    if entry is None:
        return Verdict("off"), ""
    slot_name = str(entry["provider"])
    from ract import egress_ledger  # noqa: PLC0415
    from ract.policy.layers import load_user_rules  # noqa: PLC0415

    source = egress_ledger.network_off()
    if source is not None:
        return Verdict("skipped", f"{source} is on"), slot_name
    user = load_user_rules()
    if user.refusal:
        return Verdict(
            "skipped", "your user configuration could not be read"
        ), slot_name
    if user.advisory_reviewer_off:
        return Verdict(
            "skipped", "your user configuration says advisory_reviewer: disabled"
        ), slot_name
    providers = config.get("providers")
    slot = providers.get(slot_name) if isinstance(providers, dict) else None
    if not isinstance(slot, dict):
        return Verdict(
            "failed", f"provider slot {slot_name} is not configured"
        ), slot_name
    if is_small_local(slot) and entry.get("local_model", False) is not True:
        return Verdict(
            "skipped",
            f"slot {slot_name} runs on this machine; set local_model: true to use it",
        ), slot_name
    adapter = router.get_adapter(slot_name) if router is not None else None
    if adapter is None or not adapter.is_ok():
        return Verdict(
            "failed", f"provider slot {slot_name} could not be used"
        ), slot_name
    request = ReviewRequest(_masked(user_messages), _masked(action))
    seconds = float(entry.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    try:
        flag, reason = _request_verdict(adapter.unwrap(), request, seconds)
    except ValueError as exc:
        return Verdict("failed", _words(str(exc), REASON_LIMIT)), slot_name
    return Verdict(
        "flagged" if flag is True else "not_flagged",
        _words(reason, SHOWN_REASON_LIMIT),
    ), slot_name


def _record(kind: str, slot: str, verdict: Verdict, seconds: float) -> None:
    from ract.trace import sink  # noqa: PLC0415

    try:
        sink.emit(
            "approval.reviewed",
            {
                "question": kind,
                "provider": slot[:64],
                "verdict": verdict.verdict,
                "reason": _words(verdict.reason, REASON_LIMIT),
                "seconds": round(seconds, 3),
            },
        )
    except Exception as exc:  # noqa: BLE001 -- the question is asked either way
        print(f"[advisory_reviewer] the verdict was not recorded: {exc}", flush=True)


def review(kind: str, action: str) -> Verdict:
    """Review the action a question of *kind* is about to ask; never raises.

    Returns a verdict whose only effect is the lines it adds beside the question.
    """
    started = time.monotonic()
    try:
        verdict, slot = _decide(kind, action)
    except Exception as exc:  # noqa: BLE001 -- a failure is a flag, never an allow
        verdict, slot = (
            Verdict("failed", _words(f"{type(exc).__name__}: {exc}", REASON_LIMIT)),
            "",
        )
    if verdict.verdict != "off":
        _record(kind, slot, verdict, time.monotonic() - started)
    return verdict


def show(kind: str, action: str) -> None:
    """Review the action and print what it adds, wrapped to the terminal."""
    import shutil  # noqa: PLC0415

    from ract.cell_wrap import wrap_cells  # noqa: PLC0415

    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns)) - 3
    for line in review(kind, action).lines():
        for part in wrap_cells(line, max(width, 20)):
            print(part)


__all__ = [
    "ReviewRequest",
    "Verdict",
    "bound",
    "is_small_local",
    "messages",
    "parse_reply",
    "review",
    "show",
]
