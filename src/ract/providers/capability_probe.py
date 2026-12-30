"""What one provider can do, measured with a few tiny requests (B-056).

``ract doctor --check-providers`` calls :func:`probe_provider` once per
configured provider. Each finding is a fact from a request RACT made, or
"unknown" with the reason. A gap carries a next step in plain words.

The probe uses the provider object the way the session does: the same
client, the same header builder and the same outbound secret scan. It sends
at most four requests per provider (chat, streaming, tool calling, a models
listing) and never retries. Reasoning text is read from the chat reply, so it
costs no request of its own. The key never leaves the provider's own headers,
and any copy of it that a server echoes back is replaced before the report.
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx
else:
    from ract.lazy_import import lazy_module

    httpx = lazy_module("httpx")  # B-087b: imported at first use, not at start

from ract import egress_ledger, egress_scan, redaction
from ract.providers.model_reply import alias_finish, judge_chat_reply
from ract.providers.openai_provider import (
    SCHEME_REFUSED,
    OpenAICompatibleProvider,
    address_problem,
    shown_url,
)
from ract.providers.router import ProviderRouter
from ract.retry_policy import RetryConfig, RetryPolicy
from ract.trust import repository_named_host

PROBE_TIMEOUT_S = 15.0
# Each doctor probe request waits the provider's timeout from ract.yaml (see
# probe_wait), so a slow server's next step says to raise it. PROBE_TIMEOUT_S
# is the wait only for an adapter that has no usable timeout of its own.
# Setup's one tool request waits SETUP_TOOL_PROBE_TIMEOUT_S, whatever timeout
# is set to: a slow local model that thinks first needs time for up to
# TOOL_PROBE_MAX_TOKENS tokens before setup has a timeout to go by.
SETUP_TOOL_PROBE_TIMEOUT_S = 120.0


def probe_wait(adapter: Any) -> float:
    """The seconds a doctor probe request waits: the provider's timeout.

    PROBE_TIMEOUT_S when the adapter has none, or one that is not a positive
    finite number.
    """
    value = getattr(adapter, "timeout", None)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return PROBE_TIMEOUT_S
    wait = float(value)
    return wait if math.isfinite(wait) and wait > 0 else PROBE_TIMEOUT_S


def slow_chat_next_step(wait: float) -> str:
    """The next step when the chat probe got no answer in *wait* seconds."""
    return (
        f"this check waits timeout from ract.yaml ({wait:g} s); raise timeout "
        "for a slow model, or check that the server is not busy"
    )


def busy_route_detail(wait: float) -> str:
    """What a chat or tool probe says when nothing came back in *wait* seconds."""
    return f"did not answer within {wait:g} s; the route may be busy, run doctor again"


def no_connection_detail(wait: float) -> str:
    """The wait ended before a connection was made: not a busy route."""
    return (
        f"could not connect within {wait:g} s; check that the server is "
        "running and the url is right"
    )


def _connected_timeout(exc: Exception) -> bool:
    """A timeout after the connection was made (the server is there, slow)."""
    return isinstance(exc, (httpx.ReadTimeout, httpx.WriteTimeout))


def slow_tools_next_step(timeout: float, *, from_yaml: bool = False) -> str:
    """The next step when the tool probe got no answer in *timeout* seconds.

    *from_yaml* is True when the wait was the provider's timeout (doctor),
    False when it was a fixed wait of its own (setup).
    """
    if from_yaml:
        return (
            f"this check waits timeout from ract.yaml ({timeout:g} s); raise "
            "timeout for a server slower than that to start a tool call"
        )
    return (
        f"this check waits {timeout:g} s, whatever timeout is set to; "
        "a server slower than that to start a tool call shows unknown here"
    )


CHAT_PROMPT = "reply with the word ok"
TOOL_PROMPT = "call the echo tool with text hi"
# Room for a model that thinks first and then emits the call.
TOOL_PROBE_MAX_TOKENS = 256
ECHO_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "echo",
        "description": "Return the text it is given.",
        "parameters": {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        },
    },
}
# Keys a server may use for a model's context length in its /models listing.
CONTEXT_KEYS = ("context_length", "max_context_length", "max_model_len", "n_ctx_train")
TOOLS_FALLBACK = "RACT will use its text fallback, which works for small steps."
CONTEXT_NEXT_STEP = (
    "Set context_budget_tokens in ract.yaml to the size the server runs with."
)
NOT_TRIED = "not tried"
# A probe's output limit is a few tokens: a reply cut by it, or an empty one, says
# nothing about what the server can do, so the finding is "unknown".
CUT_NEXT_STEP = (
    "the small output limit of this check cut the reply, as a model that thinks "
    "first can; this is not a missing feature, so check it in a real run"
)


EMPTY_NEXT_STEP = (
    "the server answered with no text; check that the model name is right and "
    "that it is a chat model"
)
REASONING_NEXT_STEP = (
    "the model answered with reasoning only; give the check more room or try "
    "again, or check it in a real run"
)


class _VoidReply(Exception):
    """A reply with no usable text, cut or reasoning only: nothing is known."""

    def __init__(self, detail: str, verdict: str = "cut") -> None:
        super().__init__(detail)
        self.verdict = verdict


class _EmptyReply(Exception):
    """A reply that was not cut and has no text and no reasoning text."""


def _finish(reply: dict[str, Any]) -> str:
    """The finish reason of a probe reply's first choice, or ""."""
    choice = reply["choices"][0]
    return alias_finish(
        choice.get("finish_reason") if isinstance(choice, dict) else None
    )


@dataclass(frozen=True)
class Finding:
    """One line of the report: a label, what was seen, and a next step if any."""

    label: str
    status: str
    detail: str = ""
    next_step: str = ""
    # The number behind a known context window, else None.
    number: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "status": self.status,
            "detail": self.detail,
            "next_step": self.next_step,
            "number": self.number,
        }


@dataclass
class ProviderProbe:
    """The findings for one configured provider."""

    name: str
    url: str
    model: str
    findings: list[Finding] = field(default_factory=list)
    # False when the adapter is not an HTTP chat endpoint: nothing to probe.
    probed: bool = True
    # True when only this repository's ract.yaml chose the host (S-030).
    repo_named: bool = False

    @property
    def chat_works(self) -> bool:
        return any(f.label == "chat" and f.status == "works" for f in self.findings)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.name,
            "url": self.url,
            "model": self.model,
            "probed": self.probed,
            "repo_named": self.repo_named,
            "chat_works": self.chat_works,
            "findings": [f.to_dict() for f in self.findings],
        }


def not_tried(
    name: str, url: str, model: str, reason: str, *, probed: bool = True
) -> ProviderProbe:
    """A provider that was not contacted, with the reason and the next step."""
    probe = ProviderProbe(name=name, url=url, model=model, probed=probed)
    probe.findings.append(Finding("chat", "not tried", reason))
    for label in ("streaming", "tool calling", "reasoning text", "context window"):
        probe.findings.append(Finding(label, NOT_TRIED))
    return probe


def probe_tool_calling(
    name: str, adapter: Any, *, model: str, timeout: float | None = None
) -> Finding:
    """The tool-calling probe alone: one request, no retry (setup uses it).

    Waits *timeout* seconds (the provider's timeout, see :func:`probe_wait`,
    when None).
    Recorded in the egress ledger with the purpose "probe", like the full probe.
    """
    with egress_ledger.purpose("probe"):
        scrub = _Scrubber(getattr(adapter, "api_key", ""))
        return _probe_tools(adapter, name, model, scrub, timeout)


def probe_provider(name: str, adapter: Any, *, url: str, model: str) -> ProviderProbe:
    """Send the probe requests to one OpenAI-compatible provider.

    Every request is recorded in the egress ledger with the purpose "probe".
    A host the repository names is sent nothing while the repository is not
    trusted, as for every other request the adapter makes.
    """
    refusal = adapter._untrusted_host_refusal()
    if refusal is not None:
        return not_tried(name, url, model, f"{refusal.error}; {refusal.hint}")
    with egress_ledger.purpose("probe"):
        return _run_probes(name, adapter, url=url, model=model)


def _run_probes(name: str, adapter: Any, *, url: str, model: str) -> ProviderProbe:
    probe = ProviderProbe(name=name, url=url, model=model)
    scrub = _Scrubber(getattr(adapter, "api_key", ""))
    wait = probe_wait(adapter)

    started = time.perf_counter()
    try:
        reply = _post(adapter, name, _chat_payload(model, CHAT_PROMPT, 8), wait)
        judged = judge_chat_reply(reply)
        if judged.verdict == "not_chat":
            raise ValueError(judged.detail)
        if judged.verdict == "empty":
            raise _EmptyReply(judged.detail)
        if judged.verdict not in ("answered", "answered_cut"):
            raise _VoidReply(judged.detail, judged.verdict)
        chat_ms = int((time.perf_counter() - started) * 1000)
        probe.findings.append(Finding("chat", "works", f"{chat_ms / 1000:.1f} s"))
    except _EmptyReply as exc:
        # Not cut, no text and no reasoning: a real failure, not an unknown.
        probe.findings.append(Finding("chat", "failed", str(exc), EMPTY_NEXT_STEP))
        for label in ("streaming", "tool calling", "reasoning text", "context window"):
            probe.findings.append(Finding(label, NOT_TRIED))
        return probe
    except _VoidReply as exc:
        # The server answered, but the check's 8 tokens ran out first or the
        # reply held no answer: the chat is unknown, not failed, and the other
        # checks still run.
        step = REASONING_NEXT_STEP if exc.verdict == "reasoning_only" else CUT_NEXT_STEP
        probe.findings.append(Finding("chat", "unknown", str(exc), step))
    except Exception as exc:  # noqa: BLE001 - every failure becomes a finding
        # No answer in time says nothing about the route: it may be busy, as a
        # cloud route can be right after setup passed it. Unknown, not failed.
        timed_out = _connected_timeout(exc)
        if timed_out:
            detail = busy_route_detail(wait)
        elif isinstance(exc, httpx.TimeoutException):
            detail = no_connection_detail(wait)
        else:
            detail = _explain(exc, adapter, scrub, wait)
        probe.findings.append(
            Finding(
                "chat",
                "unknown" if timed_out else "failed",
                detail,
                _chat_next_step(exc, wait),
            )
        )
        for label in ("streaming", "tool calling", "reasoning text", "context window"):
            probe.findings.append(Finding(label, NOT_TRIED))
        return probe

    probe.findings.append(_probe_streaming(adapter, name, model, scrub))
    probe.findings.append(_probe_tools(adapter, name, model, scrub))
    probe.findings.append(_reasoning_finding(_message(reply)))
    probe.findings.append(_probe_context(adapter, model, scrub))
    return probe


class _Scrubber:
    """Masks the provider's key in any text the report shows, then cuts it.

    B-198: the body was cut and then masked, so a key across the cut passed
    half shown. The provider's own key is replaced first (any length), then
    ``redaction.body`` masks the registered keys, their encoded forms and the
    key shapes in the whole text, and only then cuts it.
    """

    def __init__(self, key: object) -> None:
        self._key = key if isinstance(key, str) and len(key) >= 4 else ""

    def __call__(self, text: str, limit: int | None = None) -> str:
        if self._key and self._key in text:
            text = text.replace(self._key, "********")
        return redaction.body(text, limit)


def _chat_payload(model: str, prompt: str, max_tokens: int) -> dict[str, Any]:
    return {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": max_tokens,
        "temperature": 0,
        "stream": False,
    }


def _post(
    adapter: Any,
    name: str,
    payload: dict[str, Any],
    timeout: float | None = None,
) -> dict[str, Any]:
    """POST one probe request through the provider's client and headers.

    V7-11: the request goes through the one request encoder
    (:func:`ract.trace.model_record.record_request`), so a probe request
    is recorded in a run's trace like any other request when a run
    writer is bound, and dropped when none is (the probe runs outside a
    run, from ``ract doctor``). The body is serialized once and those
    bytes are both digested into the record and sent.
    """
    from ract.trace import model_record  # noqa: PLC0415

    payload, redacted = egress_scan.scan_payload(payload)
    egress_scan.notify(redacted, f"probe {name!r}")
    adapter._notify_withheld_key()
    body = json.dumps(payload).encode("utf-8")
    model_record.record_request(
        provider=adapter.name,
        model=str(payload.get("model", "")),
        adapter=type(adapter).__name__,
        body=body,
        messages=list(payload.get("messages") or []),
        tools=payload.get("tools"),
        purpose="probe",
    )
    response = adapter.client.post(
        f"{adapter.url}/chat/completions",
        headers=adapter._stream_headers(),
        content=body,
        timeout=PROBE_TIMEOUT_S if timeout is None else timeout,
    )
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or not isinstance(data.get("choices"), list):
        raise ValueError("not a chat reply")
    if not data["choices"]:
        raise ValueError("no choices")
    return data


def _message(reply: dict[str, Any]) -> dict[str, Any]:
    choice = reply["choices"][0]
    message = choice.get("message") if isinstance(choice, dict) else None
    return message if isinstance(message, dict) else {}


def _chat_next_step(exc: Exception, wait: float = PROBE_TIMEOUT_S) -> str:
    """The plain next step for a failed chat request."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return "check the key variable named in ract.yaml for this provider"
        if code == 404:
            return "check the url and the model name in ract.yaml"
        if code == 429:
            return (
                "wait a minute, or lower the request rate in the rate_limit block "
                "of ract.yaml"
            )
        return "read the server log for this request"
    if _connected_timeout(exc):
        return slow_chat_next_step(wait)
    if isinstance(exc, httpx.RequestError):
        return "start your model server, or fix the provider url in ract.yaml"
    return "the url in ract.yaml must serve the OpenAI chat format"


def _explain(
    exc: Exception, adapter: Any, scrub: _Scrubber, timeout: float | None = None
) -> str:
    """The plain reason a probe request failed. Never a traceback, never a key."""
    if isinstance(exc, httpx.HTTPStatusError):
        body = scrub(exc.response.text, 120).strip()
        return f"HTTP {exc.response.status_code}" + (f": {body}" if body else "")
    if isinstance(exc, httpx.TimeoutException):
        return f"did not answer within {timeout or PROBE_TIMEOUT_S:g} s"
    if isinstance(exc, httpx.RequestError):
        return scrub(adapter.describe_error(exc))
    if isinstance(exc, (ValueError, KeyError, TypeError, IndexError)):
        return "the server answered but not in the chat format"
    return scrub(type(exc).__name__)


def _probe_streaming(adapter: Any, name: str, model: str, scrub: _Scrubber) -> Finding:
    policy = adapter._retry_policy
    # A probe reports the first failure as it is; it does not retry.
    adapter._retry_policy = RetryPolicy(
        RetryConfig(max_retries=0, base_delay=0.0, max_delay=0.0, jitter=False)
    )
    try:
        deltas = 0
        cut = False
        for item in adapter.complete_stream(
            [{"role": "user", "content": CHAT_PROMPT}], max_tokens=8, temperature=0
        ):
            if not item.is_ok():
                return Finding("streaming", "failed", scrub(str(item.error)))
            choices = (item.unwrap() or {}).get("choices") or [{}]
            if (choices[0].get("delta") or {}).get("content"):
                deltas += 1
            if alias_finish(choices[0].get("finish_reason")) == "length":
                cut = True
        if deltas:
            noun = "text piece" if deltas == 1 else "text pieces"
            return Finding("streaming", "works", f"{deltas} {noun}")
        if cut:
            return Finding(
                "streaming",
                "unknown",
                "the stream was cut off before any text",
                CUT_NEXT_STEP,
            )
        return Finding(
            "streaming",
            "failed",
            "the stream ended without any text",
            "Use a non-streaming setup for this server, or check its stream settings.",
        )
    except Exception as exc:  # noqa: BLE001 - every failure becomes a finding
        # The stream goes through the provider's own client, which waits the
        # provider's timeout: name that wait.
        detail = _explain(exc, adapter, scrub, probe_wait(adapter))
        return Finding("streaming", "failed", detail)
    finally:
        adapter._retry_policy = policy


def _probe_tools(
    adapter: Any,
    name: str,
    model: str,
    scrub: _Scrubber,
    timeout: float | None = None,
) -> Finding:
    from_yaml = timeout is None
    wait = probe_wait(adapter) if timeout is None else timeout
    payload = _chat_payload(model, TOOL_PROMPT, TOOL_PROBE_MAX_TOKENS)
    payload["tools"] = [ECHO_TOOL]
    payload["tool_choice"] = "auto"
    try:
        reply = _post(adapter, name, payload, wait)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 400 and "tool" in exc.response.text.lower():
            return Finding(
                "tool calling",
                "not supported",
                "the server rejects tool requests",
                TOOLS_FALLBACK,
            )
        return Finding("tool calling", "failed", _explain(exc, adapter, scrub, wait))
    except httpx.TimeoutException as exc:
        # No answer is not a refusal: the server may be busy or may not get to the
        # tool request in time. The probe does not know, so it says unknown (B-094).
        return Finding(
            "tool calling",
            "unknown",
            busy_route_detail(wait)
            if _connected_timeout(exc)
            else no_connection_detail(wait),
            slow_tools_next_step(wait, from_yaml=from_yaml),
        )
    except Exception as exc:  # noqa: BLE001 - every failure becomes a finding
        return Finding("tool calling", "failed", _explain(exc, adapter, scrub, wait))

    calls = _message(reply).get("tool_calls")
    content = _message(reply).get("content")
    no_text = not isinstance(content, str) or not content.strip()
    cut = _finish(reply) == "length"
    if (not isinstance(calls, list) or not calls) and (cut or no_text):
        # A reply with no call and no text, or one cut at the check's token limit,
        # is void: it does not show that the server lacks tool calls. A call in
        # the reply counts even when the reply also holds reasoning text.
        return Finding(
            "tool calling",
            "unknown",
            "the reply was cut off or empty, with no tool call",
            CUT_NEXT_STEP,
        )
    if not isinstance(calls, list) or not calls:
        return Finding(
            "tool calling",
            "not supported",
            "the server answered without a tool call",
            TOOLS_FALLBACK,
        )
    function = calls[0].get("function") if isinstance(calls[0], dict) else None
    try:
        arguments = json.loads((function or {}).get("arguments") or "")
    except (TypeError, ValueError):
        arguments = None
    if (function or {}).get("name") == "echo" and isinstance(arguments, dict):
        return Finding("tool calling", "works")
    if cut:
        return Finding(
            "tool calling",
            "unknown",
            "the tool call was cut off before its arguments were complete",
            CUT_NEXT_STEP,
        )
    return Finding(
        "tool calling",
        "not supported",
        "the server returned a tool call with arguments RACT cannot read",
        TOOLS_FALLBACK,
    )


def _reasoning_finding(message: dict[str, Any]) -> Finding:
    for key in ("reasoning_content", "reasoning"):
        value = message.get(key)
        if isinstance(value, str) and value.strip():
            return Finding("reasoning text", "returned")
    return Finding("reasoning text", "not returned")


def read_models_listing(adapter: Any, timeout: float | None = None) -> Any:
    """The decoded answer to ``GET <url>/models``; raises when it fails.

    Shared by the context-window probe, which passes the provider's timeout,
    and the setup check of the model id, which waits PROBE_TIMEOUT_S.
    """
    adapter._notify_withheld_key()
    response = adapter.client.get(
        f"{adapter.url}/models",
        headers=adapter._stream_headers(),
        timeout=PROBE_TIMEOUT_S if timeout is None else timeout,
    )
    response.raise_for_status()
    return response.json()


def _probe_context(adapter: Any, model: str, scrub: _Scrubber) -> Finding:
    wait = probe_wait(adapter)
    try:
        listing = read_models_listing(adapter, wait)
    except Exception as exc:  # noqa: BLE001 - every failure becomes a finding
        return Finding(
            "context window",
            "unknown",
            f"could not read /models: {_explain(exc, adapter, scrub, wait)}",
            CONTEXT_NEXT_STEP,
        )
    entries = listing.get("data") if isinstance(listing, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict) or entry.get("id") != model:
            continue
        for key in CONTEXT_KEYS:
            value = entry.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return Finding(
                    "context window",
                    "known",
                    f"{value} tokens, from the server",
                    number=value,
                )
    return Finding(
        "context window",
        "unknown",
        "the server does not say",
        CONTEXT_NEXT_STEP,
    )


def probe_configured(providers: dict[str, Any]) -> list[ProviderProbe]:
    """Probe every provider in a ``ract.yaml`` ``providers`` block.

    A provider whose key variable is unset is not contacted: the report names
    the variable to set. A provider that is not an HTTP chat adapter is not
    probed either.
    """
    probes: list[ProviderProbe] = []
    names = [n for n, s in providers.items() if isinstance(s, dict)]
    if not names:
        return probes
    router = ProviderRouter({n: providers[n] for n in names})
    for name in names:
        settings = providers[name]
        raw_url = str(settings.get("url") or settings.get("base_url") or "")
        url = shown_url(raw_url)
        model = str(settings.get("model", ""))
        problem = address_problem(raw_url) if raw_url else None
        if problem is not None and problem != SCHEME_REFUSED:
            # B-199, B-200: not contacted, and the report shows the url without
            # its credentials.
            probes.append(not_tried(name, url, model, problem, probed=False))
            continue
        missing = _missing_key_variable(settings)
        if missing:
            probes.append(
                not_tried(
                    name,
                    url,
                    model,
                    f"the key variable {missing} is not set",
                )
            )
            continue
        adapter = router.get_adapter(name)
        if not adapter.is_ok():
            probes.append(not_tried(name, url, model, adapter.error or "no adapter"))
            continue
        provider = adapter.unwrap()
        if not isinstance(provider, OpenAICompatibleProvider):
            probes.append(
                not_tried(
                    name,
                    url,
                    model,
                    "this adapter has no HTTP chat endpoint to probe",
                    probed=False,
                )
            )
            continue
        if not url:
            # Never guess a host: a provider with no url is not contacted.
            probes.append(
                not_tried(
                    name, url, model, "no url is set for this provider in ract.yaml"
                )
            )
            continue
        probes.append(probe_provider(name, provider, url=url, model=model))
    for probe in probes:
        probe.repo_named = (
            bool(probe.url) and repository_named_host(probe.url) is not None
        )
    return probes


def _missing_key_variable(settings: dict[str, Any]) -> str:
    """The ``${VAR}`` name in ``api_key`` when that variable is unset, else ''."""
    key = settings.get("api_key")
    if not isinstance(key, str):
        return ""
    match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", key)
    if match and not os.environ.get(match.group(1)):
        return match.group(1)
    return ""
