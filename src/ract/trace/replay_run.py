"""``ract eval replay <run>``: a recorded run's model requests, built again and answered from the recording.

What it covers, exactly. Each completion request the run recorded is built
again by the current provider code, from the messages, temperature, output
cap, streaming choice and reasoning effort of its kept body, through the
provider slot of the project's current ract.yaml that matches the recorded
provider, adapter and model: the payload code, the reasoning field, the
outbound secret scan, the serialisation, the model record and the reply
parsing all run as in a live run. The bytes the provider would send are
matched, by the request digest made the same way as at record time
(HMAC-SHA256 under the item key of the project the recorded trace is filed
under), against the recording, and the request is answered with the reply
kept for it. A retry the recording holds is answered with its recorded
error and then with its next reply, with no wait between them.

What it does not cover. The planner, the steps and the tools do not run: a
recorded run does not hold its task text or the files it started from, so
nothing here builds a request from them. No tool is called, nothing is
approved and nothing in a recorded reply is acted on; a recorded reply is
untrusted input passed only to the provider's own reply parsing, and none
of its text is shown. Model request hooks do not run (no run binds them
here).

A divergence (exit 1) is one of:

- ``not_in_recording``: the first request the current code builds that is
  not in the recording;
- ``not_asked``: a recorded request the current code does not ask (a retry
  it no longer makes, a request it refuses before sending, a provider slot
  the config no longer has);
- ``read_differently``: a reply the current code reads differently, by the
  finish reason or the token counts it records, or by whether the call
  ends in an error where the recording's last attempt did not (or the
  reverse).

It is reported by its request number and step, in RACT's own words, never
by a digest or a reply's text, and nothing is asked of a model. Exit 0 when
the replay finishes with no divergence; exit 2 when the run cannot be
replayed.

Nothing leaves the machine. The provider's HTTP client is replaced, before
any request, by one that answers from the recording and has no network
code; no HTTP client is made; and the offline switch
(:func:`ract.egress_ledger.set_no_network`) is turned on for the rest of
the process, so any other request to a host that is not this machine is
refused.

The replay writes its own run trace, never into the recorded run: a start
event naming the recorded run, the model record of each request with a
copy of its body and reply kept under the replay's own run id, and an end
event whose reason says how the replay ended. ``ract eval compare`` reads
the pair.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPLAY_SCHEMA = "ract.eval.replay/1"

COVERS = (
    "Each recorded completion request is built again by the current provider "
    "code from its kept messages, matched by its request digest and answered "
    "with its kept reply. The planner, the steps and the tools do not run; no "
    "tool is called and nothing is approved."
)
KEEPS_A_COPY = (
    "The replay keeps a copy of the request bodies and replies under its own run id."
)
NOT_ASKED_AGAIN = "It was never asked of a model."
DOWNGRADE = "a plain digest in a run whose digests are keyed is refused"
# The reasons the replay's end event gives.
END_NO_DIVERGENCE = "replay: no divergence"
END_DIVERGENCE = "replay: divergence"


class ReplayRefused(ValueError):
    """A run that cannot be replayed, in words."""


class ReplayDivergence(Exception):
    """A request the current code built that the recording does not hold."""


@dataclass
class Recorded:
    """One recorded ``model.request`` and the reply kept for it."""

    number: int
    step: int | None
    event_hex: str
    purpose: str
    provider: str
    adapter: str
    model: str
    attempt: int
    request_digest: str
    request_alg: str | None
    key_id: str | None
    body_kept: bool
    body_ref: str
    body_reason: str = ""
    response_digest: str | None = None
    response_alg: str | None = None
    finish: str | None = None
    usage: Any = None
    answered: bool = False
    status: int | None = None
    failure: str | None = None
    retry_after: float | None = None
    reply: bytes = b""


@dataclass
class Call:
    """One provider call: its first request and the retries recorded after it."""

    requests: list[Recorded]
    messages: list[dict[str, Any]] = field(default_factory=list)
    temperature: float = 0.3
    # None: the recorded body carried no cap, so the replay sends none either.
    max_tokens: int | None = 512
    stream: bool = False
    effort: str = "off"
    slot: str | None = None


@dataclass
class Outcome:
    """What a replay found."""

    label: str
    recorded: int
    replayed: int
    replay_run: str
    divergence: dict[str, Any] | None
    notes: list[str] = field(default_factory=list)
    # The run as the person named it (an id or a path); "" means the label.
    given: str = ""

    @property
    def exit(self) -> int:
        return 1 if self.divergence else 0

    @property
    def compare(self) -> str:
        run = _quoted(self.given or self.label)
        return f"ract eval compare {run} {self.replay_run}"


def _shown(text: Any) -> str:
    from ract.trace.inspect import _shown as shown  # noqa: PLC0415

    return shown(text)


def _quoted(text: str) -> str:
    """A run argument as a shell word that names the same run again."""
    shown = _shown(text)
    if re.fullmatch(r"[A-Za-z0-9._:/\\-]+", shown):
        return shown
    return '"' + shown.replace('"', '\\"') + '"'


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _form(value: Any) -> str | None:
    """A recorded digest form: None for a plain digest, else its mark as text."""
    if value is None:
        return None
    return value if isinstance(value, str) else "a value that is not text"


# ---------------------------------------------------------------------------
# Reading the recording
# ---------------------------------------------------------------------------


def _read_recording(events_path: Path) -> tuple[str, list[Recorded]]:
    """The run id and every recorded request, from a trace read as hostile input."""
    from ract.trace.events import ChainBrokenError, EventChain  # noqa: PLC0415
    from ract.trace.inspect import view_from_events  # noqa: PLC0415
    from ract.trace.writer import TraceDocumentRefused, read_trace_document  # noqa: PLC0415

    try:
        doc = read_trace_document(events_path)
    except (TraceDocumentRefused, OSError, MemoryError, ValueError) as exc:
        raise ReplayRefused(
            f"the trace could not be read ({type(exc).__name__})"
        ) from exc
    if doc.refusal_count:
        raise ReplayRefused(
            f"{doc.refusal_count:,} line(s) of the trace were refused, so it is "
            "not replayed"
        )
    if doc.torn_tail:
        raise ReplayRefused(
            "the trace ends in a torn line, so it is not replayed; ract trace "
            "repair --apply trims it"
        )
    events = list(doc.events)
    if not events:
        raise ReplayRefused("the trace holds no event that could be read")
    chain = EventChain(run_id=events[0].run_id)
    try:
        for event in events:
            chain.append(event)
    except (ChainBrokenError, ValueError) as exc:
        raise ReplayRefused(
            "the trace's hash chain does not hold, so it is not replayed"
        ) from exc
    view = view_from_events(events)
    rows = list(view.requests)
    recorded: list[Recorded] = []
    for event in events:
        payload = event.payload if isinstance(event.payload, dict) else {}
        if event.kind == "model.request":
            number = len(recorded) + 1
            row = rows[number - 1] if number <= len(rows) else None
            adapter = payload.get("adapter")
            adapter_name = (
                _text(adapter.get("name")) if isinstance(adapter, dict) else ""
            )
            attempt = payload.get("attempt")
            key_id = payload.get("key_id")
            recorded.append(
                Recorded(
                    number=number,
                    step=row.step_index if row is not None else None,
                    event_hex=event.id.hex(),
                    purpose=_text(payload.get("purpose")) or "completion",
                    provider=_text(payload.get("provider")),
                    adapter=adapter_name,
                    model=_text(payload.get("model")),
                    attempt=attempt if type(attempt) is int and attempt > 0 else 1,
                    request_digest=_text(payload.get("request_digest")),
                    request_alg=_form(payload.get("request_digest_alg")),
                    key_id=key_id if isinstance(key_id, str) else None,
                    body_kept=payload.get("body_kept") is True,
                    body_ref=_text(payload.get("body_ref")),
                    body_reason=_text(payload.get("body_reason")),
                )
            )
        elif event.kind == "model.response" and recorded:
            last = recorded[-1]
            if last.response_digest is None:
                last.response_digest = _text(payload.get("response_digest"))
                last.response_alg = _form(payload.get("response_digest_alg"))
                last.finish = _text(payload.get("finish_reason")) or None
                last.usage = payload.get("usage")
    return events[0].run_id.hex(), recorded


def _replayable_adapters() -> set[str]:
    from ract.providers.openai_provider import OpenAICompatibleProvider  # noqa: PLC0415
    from ract.providers.router import _ADAPTER_CLASSES  # noqa: PLC0415

    return {
        cls.__name__
        for cls in _ADAPTER_CLASSES.values()
        if isinstance(cls, type) and issubclass(cls, OpenAICompatibleProvider)
    }


def _call_starts(recorded: list[Recorded]) -> list[Recorded]:
    """The first request of each call: attempt 1, or the first request recorded."""
    return [r for i, r in enumerate(recorded) if r.attempt == 1 or i == 0]


def _check_kinds(recorded: list[Recorded]) -> None:
    """Refuse a request the replay cannot answer, before any kept file is read."""
    replayable = _replayable_adapters()
    for r in _call_starts(recorded):
        if r.purpose != "completion":
            raise ReplayRefused(
                f"request {r.number:,} is a {_shown(r.purpose)} request; only "
                "completion requests are replayed"
            )
        if r.adapter not in replayable:
            raise ReplayRefused(
                f"request {r.number:,} went through the "
                f"{_shown(r.adapter or 'unnamed')} adapter, which the replay "
                "cannot answer"
            )


def _key_for(recorded: list[Recorded], events_path: Path) -> bytes:
    """The item key the recording's digests were made under."""
    from ract.trace import item_key  # noqa: PLC0415

    forms = [r.request_alg for r in recorded] + [r.response_alg for r in recorded]
    unknown = [f for f in forms if f is not None and f != item_key.ALG]
    if unknown:
        raise ReplayRefused(
            f"a digest form of the trace ({_shown(unknown[0])}) is not known, so "
            "its requests cannot be matched"
        )
    keyed = item_key.ALG in forms
    for r in recorded:
        plain = r.request_alg is None or r.response_alg is None
        if plain and (keyed or r.key_id is not None):
            raise ReplayRefused(f"request {r.number:,}: {DOWNGRADE}")
    if not keyed:
        raise ReplayRefused(
            "the run's digests are plain SHA-256, from a log written before "
            "keyed digests, which kept no replies; it cannot be replayed"
        )
    try:
        key = item_key.load_for_trace(events_path)
    except item_key.ItemKeyUnavailable as exc:
        raise ReplayRefused(
            "the item key the run's digests were made under cannot be used "
            f"({type(exc).__name__}); it is kept in the user state folder of "
            "the machine that recorded the run"
        ) from exc
    ident = item_key.key_id(key)
    for r in recorded:
        if r.key_id != ident:
            raise ReplayRefused(
                f"request {r.number:,}: the item key of this project is not the "
                "one the run used, so its digests cannot be matched"
            )
    return key


def _json_object(data: bytes) -> bool:
    """True for a JSON object with something in it (an empty one records as an error)."""
    try:
        value = json.loads(data)
    except Exception:  # noqa: BLE001 -- the kept reply is hostile input
        # Text that does not parse (or nests too deep) is not a JSON object.
        return False
    return isinstance(value, dict) and bool(value)


def _load_replies(run_hex: str, recorded: list[Recorded], key: bytes) -> None:
    """Each recorded request's kept reply, checked against the trace and the item key."""
    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.model_record import (  # noqa: PLC0415
        ReplyMissing,
        load_reply,
        reply_mac_bytes,
    )

    for r in recorded:
        if r.response_digest is None:
            raise ReplayRefused(f"request {r.number:,} has no recorded reply")
        try:
            record = load_reply(run_hex, r.event_hex)
        except ReplyMissing as exc:
            raise ReplayRefused(
                f"request {r.number:,}: no reply was kept. A run keeps its replies "
                "when it keeps its request bodies (--keep-prompts, or "
                "trace.keep_prompts in ract.yaml)"
            ) from exc
        except Exception as exc:  # noqa: BLE001 -- the kept reply is hostile input
            said = str(exc) if type(exc) is ValueError else type(exc).__name__
            raise ReplayRefused(
                f"request {r.number:,}: the kept reply is refused ({_shown(said)})"
            ) from exc
        mac = reply_mac_bytes(
            run_id=run_hex,
            event_id=r.event_hex,
            status=record["status"],
            failure=record["failure"],
            retry_after=record["retry_after"],
            omitted=record["omitted"],
            response_digest=r.response_digest,
        )
        if not item_key.matches(key, mac, record["mac"]):
            raise ReplayRefused(
                f"request {r.number:,}: the kept reply's place, status, failure "
                "or text does not match the trace under the run's item key, so "
                "it is not the recorded reply"
            )
        if record["omitted"] is not None:
            raise ReplayRefused(
                f"request {r.number:,}: its reply was over the body store's 1 MiB "
                "cap, so its text was not kept"
            )
        data = str(record["body"]).encode("utf-8")
        if not item_key.matches(key, data, r.response_digest):
            why = " (it was masked when kept)" if record["redacted"] is True else ""
            raise ReplayRefused(
                f"request {r.number:,}: the kept reply does not match the reply "
                f"digest in the trace{why}, so it is not the recorded reply"
            )
        r.status = record["status"]
        r.failure = record["failure"]
        r.retry_after = record["retry_after"]
        r.reply = data
        if r.failure is not None and not _failure_class(r.failure):
            raise ReplayRefused(
                f"request {r.number:,} ended without a reply in a way the replay "
                "cannot reproduce"
            )
        if r.status is None and r.failure is None:
            raise ReplayRefused(
                f"request {r.number:,} ended without a reply and without a "
                "recorded cause, which the replay cannot reproduce"
            )
        if _failed(r) and r.finish != "error":
            raise ReplayRefused(_DISAGREES.format(number=r.number))


_DISAGREES = (
    "request {number:,}: the kept reply's status does not agree with the "
    "finish reason the trace recorded for it"
)


def _failed(r: Recorded) -> bool:
    """A reply recorded as failed: an exception, no reply, or a status of 400 or more."""
    return r.failure is not None or r.status is None or r.status >= 400


def _check_reverse(calls: list[Call]) -> None:
    """A whole, readable reply recorded as an error, for a request that is not a stream.

    A reply that came whole but is not a JSON object with something in it
    is recorded as an error too (nothing in it could be read), so only that
    may differ. A stream is not checked: a caller that stops reading at its
    first error chunk records the reply as an error whatever its status.
    """
    for call in calls:
        if call.stream:
            continue
        for r in call.requests:
            if not _failed(r) and r.finish == "error" and _json_object(r.reply):
                raise ReplayRefused(_DISAGREES.format(number=r.number))


def _failure_class(name: str) -> Any:
    """The HTTP client error a recorded failure names, or None."""
    import httpx  # noqa: PLC0415

    found = getattr(httpx, name, None)
    if isinstance(found, type) and issubclass(found, httpx.RequestError):
        return found
    return None


def _number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _calls(run_hex: str, recorded: list[Recorded], key: bytes) -> list[Call]:
    """The recorded requests grouped into calls, each with its kept request body read."""
    from ract.providers import reasoning  # noqa: PLC0415
    from ract.trace import item_key  # noqa: PLC0415
    from ract.trace.model_record import BodyMissing, load_body  # noqa: PLC0415

    starts = {r.number for r in _call_starts(recorded)}
    calls: list[Call] = []
    for r in recorded:
        if r.number not in starts:
            calls[-1].requests.append(r)
            continue
        if not r.body_kept:
            why = (
                "its body was over the body store's 1 MiB cap, so it was not kept"
                if r.body_reason == "over_cap"
                else "its body was not kept"
            )
            raise ReplayRefused(
                f"request {r.number:,}: {why}, so it cannot be built again"
            )
        try:
            record = load_body(run_hex, r.body_ref)
            data = str(record["body"]).encode("utf-8")
            body = json.loads(data)
        except BodyMissing as exc:
            raise ReplayRefused(
                f"request {r.number:,}: no kept body file is in this machine's "
                "body store"
            ) from exc
        except Exception as exc:  # noqa: BLE001 -- a kept body is hostile input
            said = str(exc) if type(exc) is ValueError else type(exc).__name__
            raise ReplayRefused(
                f"request {r.number:,}: the kept body is refused ({_shown(said)})"
            ) from exc
        if record.get("redacted") is True:
            raise ReplayRefused(
                f"request {r.number:,}: its body was masked when kept, so it is "
                "not what was sent"
            )
        if not item_key.matches(key, data, r.request_digest):
            raise ReplayRefused(
                f"request {r.number:,}: the kept body does not match the request "
                "digest in the trace"
            )
        call = Call(requests=[r])
        messages = body.get("messages") if isinstance(body, dict) else None
        if not isinstance(messages, list) or not all(
            isinstance(m, dict) and isinstance(m.get("role"), str) for m in messages
        ):
            raise ReplayRefused(
                f"request {r.number:,}: the kept body holds no list of messages"
            )
        call.messages = messages
        temperature = body.get("temperature", 0.3)
        tokens = body.get("max_tokens")
        stream = body.get("stream", False)
        effort = reasoning.normalise(body.get(reasoning.FIELD, "off"))
        kinds_hold = _number(temperature) and (tokens is None or type(tokens) is int)
        if not kinds_hold or not isinstance(stream, bool) or effort is None:
            raise ReplayRefused(
                f"request {r.number:,}: the kept body's temperature, output cap, "
                "stream setting or reasoning effort is not of its kind"
            )
        call.temperature, call.max_tokens, call.stream = temperature, tokens, stream
        call.effort = effort
        calls.append(call)
    return calls


# ---------------------------------------------------------------------------
# The replay client: it answers from the recording and connects nowhere
# ---------------------------------------------------------------------------


class _BrokenStream:
    """A recorded reply that broke after some bytes: those bytes, then the error."""

    def __init__(self, body: bytes, error: Exception) -> None:
        self._body = body
        self._error = error

    def __iter__(self) -> Iterator[bytes]:
        if self._body:
            yield self._body
        raise self._error

    def close(self) -> None:
        """Nothing to close: the bytes are in memory."""


def _stream_class() -> type:
    import httpx  # noqa: PLC0415

    class Stream(httpx.SyncByteStream):
        def __init__(self, inner: _BrokenStream) -> None:
            self._inner = inner

        def __iter__(self) -> Iterator[bytes]:
            return iter(self._inner)

        def close(self) -> None:
            self._inner.close()

    return Stream


class ReplayClient:
    """Stands where a provider's HTTP client stands, and has no network code.

    Every request it is handed is digested once and matched against the
    recording; a match is answered with the recorded reply, and the first
    request with no match is a divergence. It is never closed, so a
    provider never makes a client of its own in its place.
    """

    is_closed = False

    def __init__(self, recorded: list[Recorded], key: bytes) -> None:
        self._recorded = recorded
        self._key = key
        self.sent = 0
        self.divergence: int | None = None

    def _recorded_reply(self, url: str, content: Any) -> Any:
        import httpx  # noqa: PLC0415

        from ract.trace import item_key  # noqa: PLC0415

        if self.divergence is not None:
            raise ReplayDivergence("the replay has already diverged")
        self.sent += 1
        data = bytes(content) if isinstance(content, (bytes, bytearray)) else b""
        digest = item_key.digest(self._key, data)
        request = httpx.Request("POST", url, content=data)
        for r in self._recorded:
            if r.answered or r.request_digest != digest:
                continue
            r.answered = True
            error_class = _failure_class(r.failure) if r.failure else None
            if r.status is None and error_class is not None:
                raise error_class("the recorded request had no reply", request=request)
            status = r.status if r.status is not None else 200
            # The wait the recorded reply asked for, served as it was asked.
            headers = {}
            if r.retry_after is not None:
                headers["Retry-After"] = repr(r.retry_after)
            if error_class is not None:
                broken = _BrokenStream(
                    r.reply, error_class("the recorded reply broke", request=request)
                )
                return httpx.Response(
                    status,
                    headers=headers,
                    stream=_stream_class()(broken),
                    request=request,
                )
            return httpx.Response(
                status, headers=headers, content=r.reply, request=request
            )
        self.divergence = self.sent
        raise ReplayDivergence(f"request {self.sent} is not in the recording")

    def post(self, url: str, *, content: Any = None, **_: Any) -> Any:
        return self._recorded_reply(url, content)

    @contextmanager
    def stream(
        self, method: str, url: str, *, content: Any = None, **_: Any
    ) -> Iterator[Any]:
        del method
        yield self._recorded_reply(url, content)

    def get(self, url: str, **_: Any) -> Any:
        raise ReplayDivergence("the replay answers model requests only")

    def close(self) -> None:
        """Never closed: a closed client would be replaced by a real one."""


# ---------------------------------------------------------------------------
# The replay
# ---------------------------------------------------------------------------


def _project_root() -> Path:
    here = Path.cwd().resolve()
    for folder in (here, *here.parents):
        if (folder / "ract.yaml").is_file():
            return folder
    raise ReplayRefused(
        "no ract.yaml here or above; the replay builds each request with the "
        "providers of the project's current ract.yaml"
    )


def _adapters(
    config_path: Path, calls: list[Call]
) -> tuple[dict[str, Any], dict[str, str]]:
    """The current config's chat-completions provider slots, and each slot that failed."""
    from ract.harness import _load_config  # noqa: PLC0415
    from ract.providers.openai_provider import OpenAICompatibleProvider  # noqa: PLC0415
    from ract.providers.router import ProviderRouter  # noqa: PLC0415

    loaded = _load_config(config_path)
    if not loaded.is_ok():
        raise ReplayRefused("ract.yaml is not read, so no provider can be built")
    config = loaded.unwrap()
    providers = config.get("providers", {}) if isinstance(config, dict) else None
    if not isinstance(providers, dict):
        raise ReplayRefused(
            "providers in ract.yaml is not a mapping of provider slots, so no "
            "provider can be built"
        )
    found: dict[str, Any] = {}
    failed: dict[str, str] = {}
    for slot, settings in providers.items():
        name = _shown(slot)
        if not isinstance(settings, dict):
            failed[name] = "its settings are not a mapping"
            continue
        try:
            rooted = ProviderRouter({slot: settings}).get_adapter(slot)
        except Exception as exc:  # noqa: BLE001 -- the config is repository input
            failed[name] = f"it could not be built ({type(exc).__name__})"
            continue
        adapter = rooted.value if rooted.is_ok() else None
        if adapter is None:
            failed[name] = "it could not be built from its settings"
        elif isinstance(adapter, OpenAICompatibleProvider):
            found[name] = adapter
    for call in calls:
        first = call.requests[0]
        for slot, adapter in found.items():
            if (
                type(adapter).__name__ == first.adapter
                and adapter.name == first.provider
                and adapter.model == first.model
            ):
                call.slot = slot
                break
    return found, failed


def _no_wait(adapter: Any) -> None:
    """The adapter's retries, as configured, with no wait between them.

    A recorded ``Retry-After`` still decides as it did: a wait at or under
    the cap is a retry now, one over it stops the retries (None).
    """
    from ract.retry_policy import MAX_RETRY_AFTER_S, RetryConfig, RetryPolicy  # noqa: PLC0415

    class NoWait(RetryPolicy):
        def wait_before(self, attempt: int, retry_after: float | None) -> float | None:
            del attempt
            if retry_after is not None and retry_after > MAX_RETRY_AFTER_S:
                return None
            return 0.0

    adapter._retry_policy = NoWait(
        RetryConfig(
            max_retries=adapter.max_retries,
            base_delay=0.0,
            max_delay=0.0,
            jitter=False,
            backoff=1.0,
        )
    )


def _status_note(call: Call) -> str:
    answered = [r for r in call.requests if r.answered]
    if not answered:
        return ""
    status = answered[-1].status
    word = f"status {status}" if status is not None else "no reply"
    return f"; the recorded reply before it had {word}"


def _divergence(
    kind: str, request: int, step: int | None, detail: str
) -> dict[str, Any]:
    return {"kind": kind, "request": request, "step": step, "detail": detail}


def _run_call(call: Call, adapter: Any) -> bool:
    """Ask one call of the current provider code; True when the call ends in an error.

    A call is asked with the output cap its recorded body had: none when the
    body had none, the recorded number when it had one (a run recorded before
    hosted adapters dropped their default cap, with the literal 1024, is still
    asked with 1024). The adapter's cap setting is set to that for this call
    and put back after it. A cap the provider block sets is the current code's
    own choice and is kept, so a replay shows it as the divergence it is.
    """
    if getattr(adapter, "_max_tokens_configured", True) is not False:
        return _ask(call, adapter)
    kept = (adapter._max_tokens_configured, adapter._max_tokens_override)
    adapter._max_tokens_configured = True
    adapter._max_tokens_override = call.max_tokens
    try:
        return _ask(call, adapter)
    finally:
        adapter._max_tokens_configured, adapter._max_tokens_override = kept


def _ask(call: Call, adapter: Any) -> bool:
    """One request of a call, as the harness makes it."""
    from ract.providers import reasoning  # noqa: PLC0415

    # The adapter ignores this number while its cap setting is "none".
    tokens = 512 if call.max_tokens is None else call.max_tokens
    reasoning.set_session_effort(call.effort)
    if call.stream:
        # As the harness reads a stream (executor.steps._stream_completion):
        # it stops at the first chunk that is an error, which closes the stream.
        chunks = adapter.complete_stream(
            call.messages, max_tokens=tokens, temperature=call.temperature
        )
        try:
            for chunk in chunks:
                if not chunk.is_ok():
                    return True
            return False
        finally:
            chunks.close()
    result = adapter.complete(
        call.messages, max_tokens=tokens, temperature=call.temperature
    )
    return not result.is_ok()


def _read_differently(call: Call, responses: list[Any], call_error: bool) -> str:
    """Why the current code read the call's replies differently, or ""."""
    if len(responses) == len(call.requests):
        for r, event in zip(call.requests, responses):
            payload = event.payload if isinstance(event.payload, dict) else {}
            if payload.get("finish_reason") != r.finish:
                return (
                    f"the reply to request {r.number:,} is recorded with another "
                    "finish reason"
                )
            if payload.get("usage") != r.usage:
                return (
                    f"the reply to request {r.number:,} is recorded with other "
                    "token counts"
                )
    if not call.stream:
        recorded_error = call.requests[-1].finish == "error"
        if call_error and not recorded_error:
            return (
                "the current code's call ends in an error where the recorded "
                "call did not"
            )
        if recorded_error and not call_error:
            return (
                "the current code's call ends without an error where the "
                "recorded call ended in one"
            )
    return ""


def _run_calls(
    calls: list[Call],
    adapters: dict[str, Any],
    client: ReplayClient,
    writer: Any,
) -> dict[str, Any] | None:
    """Each call asked of the current provider code; the first divergence, or None."""
    from ract.providers import reasoning  # noqa: PLC0415

    for adapter in adapters.values():
        # Before any request: the replay client is the only client it has.
        adapter._client = client
        _no_wait(adapter)
    before = reasoning.session_effort()
    try:
        for call in calls:
            first = call.requests[0]
            events = getattr(getattr(writer, "chain", None), "events", [])
            start = len(events)
            call_error = False
            if call.slot is not None:
                try:
                    call_error = _run_call(call, adapters[call.slot])
                except ReplayDivergence:
                    # The client has the request's number; nothing was sent.
                    call_error = True
                except Exception as exc:  # noqa: BLE001 -- what the code did, in words
                    print(
                        f"[ract] request {first.number:,}: the provider code "
                        f"raised {type(exc).__name__}",
                        file=sys.stderr,
                    )
                    call_error = True
            if client.divergence is not None:
                return _divergence(
                    "not_in_recording",
                    client.divergence,
                    first.step,
                    f"request {client.divergence:,} that the current code built "
                    "is not in the recording",
                )
            missing = [r for r in call.requests if not r.answered]
            if missing:
                detail = (
                    f"recorded request {missing[0].number:,} was not asked by the "
                    f"current code{_status_note(call)}"
                )
                if call.slot is None:
                    detail += (
                        "; no provider slot in ract.yaml matches the recorded "
                        "provider, adapter and model"
                    )
                return _divergence(
                    "not_asked", missing[0].number, missing[0].step, detail
                )
            responses = [e for e in events[start:] if e.kind == "model.response"]
            why = _read_differently(call, responses, call_error)
            if why:
                return _divergence(
                    "read_differently", call.requests[-1].number, first.step, why
                )
    finally:
        reasoning.set_session_effort(before)
    return None


def _all(calls: list[Call]) -> Iterator[Recorded]:
    for call in calls:
        yield from call.requests


def replay(events_path: Path, label: str, given: str | None = None) -> Outcome:
    """Replay a recorded run; :class:`ReplayRefused` when it cannot be replayed."""
    from ract import egress_ledger  # noqa: PLC0415
    from ract.trace import run_trace, sink  # noqa: PLC0415

    # Nothing leaves the machine from here on, whatever else this process does.
    egress_ledger.set_no_network()
    run_hex, recorded = _read_recording(events_path)
    if not recorded:
        raise ReplayRefused(
            "the run made no model request, so there is nothing to replay"
        )
    _check_kinds(recorded)
    key = _key_for(recorded, events_path)
    _load_replies(run_hex, recorded, key)
    calls = _calls(run_hex, recorded, key)
    _check_reverse(calls)
    root = _project_root()
    adapters, failed = _adapters(root / "ract.yaml", calls)
    unmatched = [call.requests[0] for call in calls if call.slot is None]
    if unmatched and failed:
        slot, why = next(iter(failed.items()))
        raise ReplayRefused(
            f"request {unmatched[0].number:,} matches no provider slot of "
            f"ract.yaml, and the slot {slot} cannot be built: {why}"
        )
    if sink.has_writer():
        raise ReplayRefused("a run trace is already open in this process")
    replay_run = uuid.uuid4().hex
    client = ReplayClient(recorded, key)
    divergence: dict[str, Any] | None = None
    notes: list[str] = []
    started = time.monotonic_ns()
    try:
        # The replay's own trace keeps its bodies and replies, like any eval run.
        with run_trace.run_trace(root, replay_run, keep_prompts=True) as writer:
            sink.emit("run.started", {"reason": "replay", "run_id": run_hex})
            divergence = _run_calls(calls, adapters, client, writer)
            if getattr(writer, "failure", None) is None:
                # A trace that failed takes no more events; its close says so.
                sink.emit(
                    "run.completed",
                    {
                        "reason": END_DIVERGENCE if divergence else END_NO_DIVERGENCE,
                        "run_id": run_hex,
                        "final_decision": (
                            "divergence" if divergence else "no divergence"
                        ),
                        "duration_ns": time.monotonic_ns() - started,
                        "event_count": len(getattr(writer.chain, "events", [])) + 1,
                    },
                )
    except run_trace.TraceUnavailable as exc:
        if divergence is None:
            raise ReplayRefused(
                f"the replay's trace could not be written ({type(exc).__name__})"
            ) from exc
        notes.append("the replay's trace also failed, so it ends without its end event")
    finally:
        for adapter in adapters.values():
            adapter._client = None
    return Outcome(
        label=_shown(label),
        given=given or "",
        recorded=len(recorded),
        replayed=sum(1 for r in _all(calls) if r.answered),
        replay_run=replay_run,
        divergence=divergence,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def replay_document(outcome: Outcome) -> dict[str, Any]:
    """The ``--json`` document."""
    return {
        "schema": REPLAY_SCHEMA,
        "run": outcome.label,
        "replay_run": outcome.replay_run,
        "requests_recorded": outcome.recorded,
        "requests_replayed": outcome.replayed,
        "divergence": outcome.divergence,
        "notes": list(outcome.notes),
        "compare": outcome.compare,
        "covers": COVERS,
        "keeps": KEEPS_A_COPY,
        "exit": outcome.exit,
    }


def render_replay(outcome: Outcome, width: int) -> list[str]:
    """The replay screen at *width* (80, 60 or 40), as lines."""
    from ract.trace.compare import _fold  # noqa: PLC0415

    more = "  "
    lines = _fold(f"eval replay: {outcome.label}", width, "", more)
    lines.append("")
    lines += _fold(
        f"replayed: {outcome.replayed:,} of {outcome.recorded:,} recorded "
        "requests, answered from the recording",
        width,
        "",
        more,
    )
    if outcome.divergence is not None:
        found = outcome.divergence
        where = f"step {found['step']}" if found.get("step") is not None else "no step"
        lines += _fold(
            f"divergence ({found['kind']}): request {found['request']:,} "
            f"({where}). {found['detail']}. {NOT_ASKED_AGAIN}",
            width,
            "",
            more,
        )
    for note in outcome.notes:
        lines += _fold(f"note: {note}", width, "", more)
    lines += _fold(f"the replay's trace: {outcome.replay_run}", width, "", more)
    lines += _fold(KEEPS_A_COPY, width, "", more)
    lines += _fold(f"compare the two: {outcome.compare}", width, "", more)
    lines.append("")
    lines += _fold(f"what it covers: {COVERS}", width, "", more)
    lines.append("")
    if outcome.divergence is None:
        lines.append("result: no divergence (exit 0)")
    else:
        lines.append("result: divergence (exit 1)")
    return lines


def run_replay(
    run: str,
    *,
    runs_root: Path = Path("evals/runs"),
    json_output: bool = False,
    columns: int | None = None,
    out: Any = None,
    err: Any = None,
) -> int:
    """``ract eval replay``: exit 0, 1 on a divergence, 2 when the run cannot be replayed."""
    from ract.trace.compare import CompareRefused, _locate, compare_layout  # noqa: PLC0415
    from ract.trace.shown import MachineJSONRefused, machine_json  # noqa: PLC0415

    stream = out if out is not None else sys.stdout
    errors = err if err is not None else sys.stderr
    if not run.strip():
        print("[ract] a run id or path is needed", file=errors)
        return 2
    try:
        path, label = _locate(run, runs_root)
        outcome = replay(path, label, run)
    except (CompareRefused, ReplayRefused) as exc:
        from ract.trace.compare import _fold  # noqa: PLC0415

        for line in _fold(f"[ract] {exc}", compare_layout(columns), "", "  "):
            print(line, file=errors)
        return 2
    document = replay_document(outcome)
    if json_output:
        try:
            print(machine_json(document), file=stream)
        except MachineJSONRefused as exc:
            print(f"[ract] {exc}", file=errors)
            return 2
        return outcome.exit
    for line in render_replay(outcome, compare_layout(columns)):
        print(line, file=stream)
    return outcome.exit


__all__ = [
    "COVERS",
    "DOWNGRADE",
    "KEEPS_A_COPY",
    "REPLAY_SCHEMA",
    "Outcome",
    "ReplayClient",
    "ReplayDivergence",
    "ReplayRefused",
    "render_replay",
    "replay",
    "replay_document",
    "run_replay",
]
