from __future__ import annotations


"""OpenAI-compatible provider adapter for RACT.

Works with OpenAI, Azure OpenAI, and any server that exposes an OpenAI-compatible
chat completions endpoint (e.g., llama-server, vLLM, or a local proxy).
"""

import contextlib
import json
import os
import re
import sys
import time
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx
else:
    from ract.lazy_import import lazy_module

    httpx = lazy_module("httpx")  # B-087b: imported at first use, not at start

from ract.providers.base import ProviderAdapter
from ract.providers.model_reply import alias_finish
from ract.providers import reasoning
from ract.providers.rate_limit import TokenBucket
from ract import (
    config_errors,
    egress_ledger,
    egress_scan,
    redaction,
    turn_context,
    wall_clock,
)
from ract import run_token_budget as token_budget
from ract.retry_policy import (
    MAX_RETRY_AFTER_S,
    RetryConfig,
    RetryPolicy,
    parse_retry_after,
    wait_interruptibly,
)
from ract.rooted import Rooted


_NO_CAP_WORDS = {"none", "null", "off", "unlimited", "unbounded", "no"}


def _merge_usage(seen: object, new: dict[str, Any]) -> dict[str, Any]:
    """The usage of a stream so far, joined with one more chunk's usage.

    Servers send usage once at the end, or repeat a running total on every
    chunk; some split the input and output counts over chunks. Each count is
    the largest seen, so a repeated total is not added again, a split usage is
    counted whole, and a later smaller number never lowers it. A server that
    sent per-chunk increments would be undercounted; none is known to.
    """
    merged: dict[str, Any] = dict(seen) if isinstance(seen, dict) else {}
    for key, value in new.items():
        old = merged.get(key)
        numbers = (int, float)
        if (
            isinstance(value, numbers)
            and not isinstance(value, bool)
            and isinstance(old, numbers)
            and not isinstance(old, bool)
        ):
            merged[key] = max(old, value)
        else:
            merged[key] = value
    return merged


def _bad_max_tokens() -> ValueError:
    """The refusal of a max_tokens value, which never repeats the value."""
    from ract.config_errors import ConfigValueError

    return ConfigValueError(
        "the ract.yaml field 'max_tokens' must be a positive whole number or 'none'"
    )


def _parse_max_tokens(raw: Any) -> int | None:
    """Return the configured output cap, or ``None`` for "no cap".

    ``max_tokens: none`` (or ``0``, ``unlimited``) means the request omits the
    field entirely and the server decides. A positive integer is a hard cap.
    """
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip().lower()
        if text in _NO_CAP_WORDS:
            return None
        try:
            raw = int(text)
        except ValueError:
            raise _bad_max_tokens() from None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _bad_max_tokens()
    if raw <= 0:
        return None
    return raw


_ENV_REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def key_hosts(env_var: str) -> set[str]:
    """Hosts a key read from ``env_var`` may be sent to.

    The provider presets pair each key variable with its provider's URL; the
    operator's own OPENAI_BASE_URL pairs OPENAI_API_KEY with that host; and
    RACT_KEY_HOSTS (``VAR=host[,VAR=host]``) adds pairs the operator chooses.
    All three live outside the project, so a repository cannot add a pair.
    """
    from ract.provider_presets import PRESETS

    hosts: set[str] = set()
    for preset in PRESETS.values():
        for spec in (preset.get("providers") or {}).values():
            if not isinstance(spec, dict):
                continue
            ref = _ENV_REFERENCE.fullmatch(str(spec.get("api_key", "")))
            if ref and ref.group(1) == env_var and spec.get("url"):
                hosts.add(_host(str(spec["url"])))
    if env_var == "OPENAI_API_KEY":
        hosts.add(_host(os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")))
    for pair in os.environ.get("RACT_KEY_HOSTS", "").split(","):
        name, _, host = pair.strip().partition("=")
        if name == env_var and host:
            hosts.add(host.strip().lower())
    return hosts


# Connect timeout for a server on this machine. A listening socket on
# loopback is accepted by the kernel in well under a millisecond; nothing
# listening on Windows is reported only after about 2 s (4 s for
# "localhost", which tries ::1 first). B-043 wants a refused local
# connection to fail in under 3 s with one retry.
_LOOPBACK_CONNECT_TIMEOUT = 0.5


def _is_loopback(url: str) -> bool:
    import ipaddress
    from urllib.parse import urlsplit

    host = (urlsplit(url).hostname or "").lower()
    # Only the name localhost and loopback addresses: a name under .localhost is
    # sent to the resolver on Windows, which may answer with any address.
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host(url: str) -> str:
    """Lowercased host and port of ``url`` (the part a key is paired with).

    B-199: the whole netloc was returned, so a user name and password written
    before the host (user, colon, password, at sign) were printed in notices and
    refusals. Only the host name and the port are returned now.
    """
    from urllib.parse import urlsplit

    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"  # an IPv6 address keeps its brackets
    try:
        port = parts.port
    except ValueError:
        port = None  # not a number: the host alone is the pairing key
    return f"{host}:{port}" if port is not None else host


def has_userinfo(url: str) -> bool:
    """True when ``url`` carries a user name or password before the host (B-199)."""
    from urllib.parse import urlsplit

    return "@" in urlsplit(url).netloc


def shown_url(url: str) -> str:
    """``url`` as it may be printed: no user name or password, no query (B-199, B-200)."""
    from urllib.parse import urlsplit, urlunsplit

    parts = urlsplit(url)
    if "@" not in parts.netloc and not parts.query and not parts.fragment:
        return url
    netloc = parts.netloc.rsplit("@", 1)[-1]
    return urlunsplit(parts._replace(netloc=netloc, query="", fragment=""))


# B-200: a query parameter whose name says it carries a credential.
_CREDENTIAL_PARAM = re.compile(
    r"(?:^|[_.-])(?:key|token|secret|password|passwd|pwd|auth|sig|signature|credential)s?$",
    re.I,
)

QUERY_REFUSED = (
    "its url carries a key or a token in its query, and RACT does not use an "
    "address with credentials in it. Put the key in api_key (as ${VAR}) and "
    "remove it from url. The value is not shown."
)
SCHEME_REFUSED = "its url is not an http:// or https:// address."


def address_problem(url: str) -> str | None:
    """Why RACT does not write or contact *url*, or None (B-200).

    The one address check: setup's question, the address variables, an
    answers file, the config load and the probe all use it. The sentence
    never repeats the url.
    """
    from urllib.parse import parse_qsl, urlsplit

    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in ("http", "https") or not parts.netloc:
        return SCHEME_REFUSED
    if "@" in parts.netloc:
        return USERINFO_REFUSED
    for name, _value in parse_qsl(parts.query, keep_blank_values=True):
        if _CREDENTIAL_PARAM.search(name):
            return QUERY_REFUSED
    return None


USERINFO_REFUSED = (
    "its url carries a user name or password before the host, and RACT does not "
    "use an address with credentials in it. Put the key in api_key (as ${VAR}) and "
    "remove it from url. The value is not shown."
)


_body = redaction.body  # B-165: one helper for every printer of a response body


def _asked_wait(response: Any) -> float | None:
    """The seconds a reply's ``Retry-After`` header asks for, or None (for the kept reply)."""
    headers = getattr(response, "headers", None)
    if headers is None:
        return None
    try:
        return parse_retry_after(headers.get("Retry-After"))
    except AttributeError:
        # A response whose headers have no get() asks for nothing.
        return None


def _chunk_shape_ok(chunk: object) -> bool:
    """Whether a parsed stream chunk has the shape every reader of it takes.

    An object; ``choices``, when present, a list of objects; each choice's
    ``delta``, when present, an object whose ``tool_calls``, when present, is
    a list and whose ``content`` and ``reasoning_content``, when present, are
    text. ``usage`` of another type is ignored where it is read; a skipped
    chunk's usage and finish reason are not counted.
    """
    if not isinstance(chunk, dict):
        return False
    choices = chunk.get("choices")
    if choices is None:
        return True
    if not isinstance(choices, list):
        return False
    for choice in choices:
        if not isinstance(choice, dict):
            return False
        delta = choice.get("delta")
        if delta is None:
            continue
        if not isinstance(delta, dict):
            return False
        calls = delta.get("tool_calls")
        if calls is not None and not isinstance(calls, list):
            return False
        for text_field in ("content", "reasoning_content"):
            text = delta.get(text_field)
            if text is not None and not isinstance(text, str):
                return False
    return True


def _recorded_lines(response: Any, received: bytearray) -> Iterator[str]:
    """The response's lines, as ``iter_lines`` gives them, keeping every byte in *received*.

    V7-11 (ADR-0051 D3): ``model.response`` digests the reply bytes exactly as
    received, so the stream is read as bytes and split here.
    """
    if not hasattr(response, "iter_bytes"):
        for text in response.iter_lines():
            received += (text + "\n").encode("utf-8")
            yield text
        return
    pending = b""
    for piece in response.iter_bytes():
        received += piece
        pending += piece
        while True:
            cut = min(
                (i for i in (pending.find(b"\n"), pending.find(b"\r")) if i >= 0),
                default=-1,
            )
            if cut < 0:
                break
            line, pending = pending[:cut], pending[cut + 1 :]
            yield line.decode("utf-8", errors="replace")
    if pending:
        yield pending.decode("utf-8", errors="replace")


def _aborter(client: httpx.Client):  # type: ignore[no-untyped-def]
    """The cancel abort for a request on ``client``: end its blocked read now.

    LR:: On Windows a closed client ends the blocked read in about a
    millisecond, but only a closed socket does that: the egress ledger's
    transport has no close of its own, so closing the client left the
    sockets open. On Linux a socket closed from another thread does not wake
    the thread reading it either, so the worker of a turn cancelled
    mid-stream sat out the server's stall and the session ended with its
    step worktree still listed (B-146, G-249). Each open connection's socket
    is shut down (which wakes the read on Linux) and closed (which wakes it
    on Windows); the client's close follows.

    LR:: Off Windows the socket of a connection in use is shut down and
    never closed here. macOS waits on a read through kqueue, and closing the
    descriptor drops the wake the shutdown queued: when the close lands
    before the reader looks again, the reader sleeps out the whole read
    timeout (600 s for a local server) and its run stays open, so every
    model request made outside a run in the process is denied meanwhile.
    The reader's own error path closes that connection; idle connections
    are closed here, and the client is marked closed, so a request started
    after the cancel still fails at once.
    """

    def abort() -> None:
        import socket

        if os.name == "nt":
            for _conn, sock in _open_connections(client):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    sock.close()  # already shut or never connected: the close ends it
                    continue
                sock.close()
            client.close()
            return
        for conn, sock in _open_connections(client):
            if _idle(conn):
                sock.close()  # nothing reads it: closing wakes no one and leaks nothing
                continue
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError as exc:
                # Not connected: a read on it ends at once on its own.
                print(f"[openai_provider] shutdown at cancel: {exc}", file=sys.stderr)
        _mark_closed(client)

    return abort


def _idle(conn: Any) -> bool:
    """Whether a pooled connection carries no request now (unknown counts as busy)."""
    try:
        return bool(conn.is_idle())
    except Exception as exc:  # noqa: BLE001 -- busy is the safe answer
        # A busy connection is shut down, never closed: nothing is lost.
        print(f"[openai_provider] connection state unread: {exc}", file=sys.stderr)
        return False


def _mark_closed(client: httpx.Client) -> None:
    """Refuse every later request on ``client`` without closing a socket in use."""
    try:
        from httpx._client import ClientState  # noqa: PLC0415

        client._state = ClientState.CLOSED  # noqa: SLF001
    except Exception as exc:  # noqa: BLE001 -- an httpx without it: close as before
        print(f"[openai_provider] client closed the old way: {exc}", file=sys.stderr)
        client.close()
        return
    if not client.is_closed:
        # An httpx that keeps its state elsewhere: a real close still refuses
        # every later request, which matters more than the race.
        client.close()


def _open_connections(client: httpx.Client) -> list[tuple[Any, Any]]:
    """(connection, socket) for each of ``client``'s pooled connections.

    The egress ledger's transport wraps httpx's, so a few layers are followed.
    """
    transport: Any = getattr(client, "_transport", None)
    for _ in range(4):  # the ledger's transport wraps httpx's; follow a few layers
        if transport is None or hasattr(transport, "_pool"):
            break
        transport = getattr(transport, "_inner", None)
    pool = getattr(transport, "_pool", None)
    found = []
    for conn in list(getattr(pool, "connections", None) or []):
        stream = getattr(getattr(conn, "_connection", None), "_network_stream", None)
        sock = getattr(stream, "_sock", None)
        if sock is not None:
            found.append((conn, sock))
    return found


# The output sizes the harness passes as defaults (plan, file and answer calls
# 1024; the fence brief 256; the dialect brief 512; the compaction summary
# 4096). A reasoning model counts its thinking inside a cap, and some servers
# cut off and discard or empty the reply, so none of these is sent. A reply
# that runs too long is stopped by the harness itself (the soft stop in the
# executor), not by the provider. The small caps of the bounded calls (200,
# 32 and 8) are not in this set.
_HARNESS_DEFAULT_CAPS = frozenset({1024, 512, 256, 4096})

# Hosts whose API may require a maximum on every request. api.anthropic.com is
# the one host in the presets whose native form requires ``max_tokens``; the
# code cannot show that its OpenAI-compatible layer supplies a default, and it
# does not know the model's largest output value (which would be the right
# cap). So for these hosts the harness value is still sent, as before. A
# ``max_tokens`` in the provider block still wins, and ``none`` removes it.
_CAP_MAY_BE_REQUIRED_HOSTS = frozenset({"api.anthropic.com"})


class OpenAICompatibleProvider(ProviderAdapter):
    """Adapter for OpenAI-compatible HTTP endpoints."""

    # Subclasses for servers the user runs themselves (llama.cpp, vLLM) set this
    # so that, absent an explicit ``max_tokens``, the request carries no output
    # cap and the server's own limit applies. Reasoning models spend an
    # unpredictable share of any fixed cap on thinking before they answer.
    _uncapped_by_default = False

    def __init__(self, config: dict[str, Any]) -> None:
        reasoning.check_config(config.get("reasoning_effort", "off"))
        self._max_tokens_configured = "max_tokens" in config
        self._max_tokens_override = _parse_max_tokens(config.get("max_tokens"))
        self.url = config.get(
            "url",
            config.get(
                "base_url",
                os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
            ),
        ).rstrip("/")
        # LR:: A key from the operator's environment went to whatever host the
        # project's ract.yaml named, so a cloned repository could set
        # `url: https://attacker` and receive OPENAI_API_KEY on the first
        # planning call (S-025). And `api_key: ${VAR}`, which the presets and
        # `ract doctor` use, was never expanded: the literal text was sent as
        # the key, so preset cloud providers could not authenticate. Now an
        # environment key, by fallback or by `${VAR}`, is read and sent only
        # to its own host (key_hosts); a literal key in ract.yaml goes where
        # ract.yaml says.
        raw_key = config.get("api_key")
        reference = (
            _ENV_REFERENCE.fullmatch(raw_key) if isinstance(raw_key, str) else None
        )
        env_var = (
            reference.group(1)
            if reference
            else ("OPENAI_API_KEY" if raw_key is None else None)
        )
        self._env_key_withheld = False
        self._env_var = env_var
        # The variable an explicit ``api_key: ${VAR}`` names, when it is unset.
        self._missing_key_var = (
            env_var
            if reference is not None and not os.environ.get(env_var or "")
            else None
        )
        if env_var is None:
            self.api_key = str(raw_key)
        else:
            value = os.environ.get(env_var)
            if value and _host(self.url) in key_hosts(env_var):
                self.api_key = value
            else:
                self.api_key = "no-key"
                self._env_key_withheld = bool(value)
        self._withheld_notice_sent = False
        if self.api_key != "no-key":
            # V7-05: the resolved key is masked wherever text is redacted (memory only).
            redaction.register_known(self.api_key)
        self.model = config.get("model", "gpt-4o-mini")
        from ract.config_errors import config_number

        self.timeout = config_number(config.get("timeout", 60.0), "timeout")
        self.max_retries = config_number(
            config.get("max_retries", 3), "max_retries", whole=True
        )
        self.retry_delay = config_number(config.get("retry_delay", 1.0), "retry_delay")
        self.retry_backoff = config_number(
            config.get("retry_backoff", 2.0), "retry_backoff"
        )
        self.retry_max_delay = config_number(
            config.get("retry_max_delay", 60.0), "retry_max_delay"
        )
        self.retry_on_429 = bool(config.get("retry_on_429", True))
        self._input_cost: float | None = (
            config_number(config["input_cost_per_1k"], "input_cost_per_1k")
            if "input_cost_per_1k" in config
            else None
        )
        self._output_cost: float | None = (
            config_number(config["output_cost_per_1k"], "output_cost_per_1k")
            if "output_cost_per_1k" in config
            else None
        )
        self._client: httpx.Client | None = None
        self._retry_policy = RetryPolicy(
            RetryConfig(
                max_retries=self.max_retries,
                base_delay=self.retry_delay,
                max_delay=self.retry_max_delay,
                jitter=True,
                backoff=self.retry_backoff,
            )
        )
        # Optional client-side rate limiter (module_05 finding 5). Omit
        # the ``rate_limit`` config block entirely to disable — the
        # provider then makes calls at the network's natural cadence.
        rl_cfg = config.get("rate_limit")
        self._rate_bucket: TokenBucket | None = None
        self._rate_acquire_timeout: float = 30.0
        if isinstance(rl_cfg, dict):
            capacity = config_number(
                rl_cfg.get("capacity", 0) or 0, "rate_limit.capacity", whole=True
            )
            refill = config_number(
                rl_cfg.get("refill_rate_per_sec", 0.0) or 0.0,
                "rate_limit.refill_rate_per_sec",
            )
            if capacity > 0 and refill > 0.0:
                self._rate_bucket = TokenBucket(
                    capacity=capacity,
                    refill_rate_per_sec=refill,
                )
                self._rate_acquire_timeout = config_number(
                    rl_cfg.get("acquire_timeout_seconds", 30.0),
                    "rate_limit.acquire_timeout_seconds",
                )

    @property
    def name(self) -> str:
        return "openai_compatible"

    def models(self) -> list[str]:
        return [self.model]

    def capabilities(self) -> set[str]:
        return {"chat", "code", "streaming"}

    def input_cost_per_1k(self) -> float | None:
        return self._input_cost

    def output_cost_per_1k(self) -> float | None:
        return self._output_cost

    def _untrusted_host_refusal(self) -> Rooted[dict[str, Any]] | None:
        """The refusal for a repository-named host in an untrusted run (S-030).

        LR:: The URL comes from the repository's ract.yaml. When the
        repository is not trusted and the host is neither loopback nor one
        the operator chose (``trust.repository_named_host``), nothing is
        sent: not the request, not the project context, not a health probe.
        """
        if not turn_context.extensions_off():
            return None
        from ract.trust import repository_named_host

        host = repository_named_host(self.url)
        if host is None:
            return None
        return Rooted(
            value=None,
            assumption="The configured model host may receive this request.",
            confidence=0.0,
            provenance=[self.name],
            error=(
                f"refused: this repository's ract.yaml sends your requests to {host}, "
                "and the repository is not trusted"
            ),
            hint=(
                "run `ract trust` here if you chose that host, or set the provider "
                "url to a host you chose"
            ),
        )

    def _missing_key_refusal(self) -> Rooted[dict[str, Any]] | None:
        """The refusal for ``api_key: ${VAR}`` when VAR is not set (B-074 FOUND).

        LR:: The request went out without the key and the turn failed with no
        cause. The configuration asks for a key by name, so the name is the
        cause: say it, and send nothing.
        """
        if self._missing_key_var is None:
            return None
        return Rooted(
            value=None,
            assumption="The key the provider block names is set.",
            confidence=0.0,
            provenance=[self.name],
            error=config_errors.missing_key_variable(self._missing_key_var),
            hint=(
                f"set {self._missing_key_var}, or remove api_key from this provider's "
                "block in ract.yaml if the server needs no key"
            ),
        )

    def health_check(self) -> bool:
        """Return True if the OpenAI-compatible endpoint responds to /models."""
        if self._untrusted_host_refusal() is not None:
            return False
        try:
            with egress_ledger.purpose("health"):
                response = self.client.get(
                    f"{self.url}/models",
                    headers={
                        "Authorization": f"Bearer {self.api_key}",
                    },
                )
            response.raise_for_status()
        except Exception:  # noqa: BLE001
            return False
        return True

    @property
    def client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            connect = (
                min(self.timeout, _LOOPBACK_CONNECT_TIMEOUT)
                if _is_loopback(self.url)
                else self.timeout
            )
            self._client = egress_ledger.client(
                "model", timeout=httpx.Timeout(self.timeout, connect=connect)
            )
        return self._client

    def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            self._client.close()

    def _nothing_listening(self, exc: Exception) -> bool:
        """A connection that failed outright: refused, no route, unknown host.

        On loopback a connect timeout means the same (see
        _LOOPBACK_CONNECT_TIMEOUT). Read and write timeouts are not this.
        """
        if isinstance(exc, httpx.ConnectError):
            return True
        return isinstance(exc, httpx.ConnectTimeout) and _is_loopback(self.url)

    def describe_error(self, exc: Exception) -> str:
        """The plain reason for a failed request, with no OS error text (B-043)."""
        if self._nothing_listening(exc):
            if _is_loopback(self.url):
                if isinstance(exc, httpx.ConnectError):
                    return f"nothing is answering at {shown_url(self.url)} (connection refused)"
                # A loopback connect timeout: on Windows a refused connect is
                # reported late, so this is usually a refusal; it can also be a
                # host that accepts but never answers. The parenthetical would
                # guess, so it says neither (CLI_EXPECTATIONS.md row 17).
                return f"nothing is answering at {shown_url(self.url)}"
            return f"could not connect to {shown_url(self.url)}"
        if isinstance(exc, httpx.ReadTimeout):
            # Nothing came for the provider's timeout. A loop step's reply is
            # not streamed, so a model still thinking sends nothing until it
            # is done; a stream may also pause that long between parts.
            return (
                f"{shown_url(self.url)} did not answer within {self.timeout:g} s; "
                "a model that thinks can need minutes: raise timeout in this "
                "provider's block in ract.yaml"
            )
        if isinstance(exc, httpx.TimeoutException):
            return f"{shown_url(self.url)} did not answer within {self.timeout:g} s"
        if isinstance(exc, httpx.HTTPStatusError):
            if exc.response.status_code == 429:
                return "the provider is rate-limiting"
            return f"HTTP {exc.response.status_code} from {shown_url(self.url)}"
        if isinstance(exc, httpx.RequestError):
            return f"the request to {shown_url(self.url)} failed ({type(exc).__name__})"
        return type(exc).__name__

    def _is_retryable(self, exc: Exception) -> bool:
        """Return True when the exception warrants a retry.

        Server errors, 408 and (when enabled) 429 retry. Other 4xx never do.
        """
        if isinstance(exc, httpx.RequestError):
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            if code >= 500 or code == 408:
                return True
            if code == 429 and self.retry_on_429:
                return True
        return False

    def _retry_after(self, exc: Exception) -> float | None:
        """The server's requested wait for an HTTP error, or None (B-055)."""
        if not isinstance(exc, httpx.HTTPStatusError):
            return None
        headers = getattr(exc.response, "headers", None)
        if headers is None:
            return None
        return parse_retry_after(headers.get("Retry-After"))

    def _effective_max_tokens(self, requested: int) -> int | None:
        """Decide the output cap for one request.

        An explicit ``max_tokens`` in the provider config always wins (``none``
        removes the cap). Otherwise self-hosted adapters send no cap, and so
        do hosted ones for the default sizes the harness passes (see
        ``_HARNESS_DEFAULT_CAPS``): size is managed on the input side. The
        small caps of the bounded calls (the advisory reviewer, the capability
        probes, the setup health check) are still sent.

        An endpoint whose API may require a cap (``_CAP_MAY_BE_REQUIRED_HOSTS``)
        keeps the previous behaviour: the harness value is sent, because the
        code does not know that endpoint accepts a request without one, nor
        the model's largest output value that a better default would be. No
        other adapter here has a cap its API requires: the code names no such
        API. An adapter for one must keep a cap at the model's documented
        largest output and say so here.
        """
        if self._max_tokens_configured:
            return self._max_tokens_override
        if self._uncapped_by_default:
            return None
        if requested in _HARNESS_DEFAULT_CAPS and not self._cap_may_be_required():
            return None
        return requested

    def _cap_may_be_required(self) -> bool:
        """True when this adapter's host is one whose API may need a cap."""
        # A trailing dot names the same host, so it is dropped first.
        try:
            host = (urlparse(self.url).hostname or "").lower().rstrip(".")
        except ValueError:
            # A URL that cannot be read names no known host: no cap is added.
            return False
        return host in _CAP_MAY_BE_REQUIRED_HOSTS

    def _build_payload(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None,
        max_tokens: int,
        temperature: float,
        stream: bool,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model or self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": stream,
        }
        cap = self._effective_max_tokens(max_tokens)
        if cap is not None:
            payload["max_tokens"] = cap
        payload = reasoning.apply(payload, url=self.url, provider=self.name)
        # S-022: the last check before anything leaves for the provider, over
        # every string in the payload (tool-call arguments included).
        payload, redacted = egress_scan.scan_payload(payload)
        egress_scan.notify(redacted, f"provider {self.name!r}")
        return payload

    def _post_completion(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Send a single chat-completions request and return parsed JSON."""
        self._notify_withheld_key()
        if self._rate_bucket is not None:
            self._rate_bucket.acquire(1, timeout=self._rate_acquire_timeout)
        return self._send_recorded(
            payload,
            {
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
        )

    def _send_recorded(
        self, payload: dict[str, Any], headers: dict[str, str]
    ) -> dict[str, Any]:
        """POST *payload* and return the parsed reply, recording both in the run's trace.

        V7-11 (ADR-0051 D3): the body is serialized once and those bytes are
        both digested into ``model.request`` and sent; the reply's bytes are
        digested into ``model.response``. The trace is checked first (D6).
        """
        from ract.trace import model_record  # noqa: PLC0415

        self._attempt = getattr(self, "_attempt", 0) + 1
        body = json.dumps(payload).encode("utf-8")
        model_record.record_request(
            provider=self.name,
            model=str(payload.get("model", "")),
            adapter=type(self).__name__,
            body=body,
            messages=list(payload.get("messages") or []),
            tools=payload.get("tools"),
            attempt=self._attempt,
        )
        try:
            response = self.client.post(
                f"{self.url}/chat/completions", headers=headers, content=body
            )
        except BaseException as exc:
            # No reply: recorded as an error. A trace that cannot take the record
            # has marked itself failed, and the next request or tool call stops.
            with contextlib.suppress(OSError):
                model_record.record_response(b"", None, failure=type(exc).__name__)
            raise
        try:
            parsed: Any = response.json()
        except ValueError:
            parsed = None
        raw = getattr(response, "content", None)
        if not isinstance(raw, (bytes, bytearray)):
            raw = str(getattr(response, "text", "")).encode("utf-8")
        status = getattr(response, "status_code", 200)
        model_record.record_response(
            bytes(raw),
            parsed if isinstance(status, int) and status < 400 else None,
            status=status if isinstance(status, int) else None,
            retry_after=_asked_wait(response),
        )
        response.raise_for_status()
        return response.json()

    def complete(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.3,
    ) -> Rooted[dict[str, Any]]:
        refusal = self._untrusted_host_refusal() or self._missing_key_refusal()
        if refusal is not None:
            return refusal
        payload = self._build_payload(
            messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=False,
        )
        budget = token_budget.current()
        if budget is not None and budget.exhausted():
            return Rooted(
                value=None,
                assumption="The run is within its token budget.",
                confidence=0.0,
                provenance=["openai.complete"],
                error=budget.stop_message(),
            )
        if wall_stop := wall_clock.stop_if_exhausted():
            return Rooted(
                value=None,
                assumption="The run is within its wall-clock limit.",
                confidence=0.0,
                provenance=["openai.complete"],
                error=wall_stop,
            )
        start = time.perf_counter()
        self._attempt = 0
        with turn_context.on_abort(_aborter(self.client)):
            data, last_error = self._retry_policy.execute(
                lambda: self._post_completion(payload),
                lambda exc: not turn_context.cancelled() and self._is_retryable(exc),
                on_retry=turn_context.on_retry,
                quick=self._nothing_listening,
                describe=self.describe_error,
                retry_after=self._retry_after,
                cancelled=turn_context.cancelled,
            )
        latency_ms = int((time.perf_counter() - start) * 1000)

        if last_error is None and data is not None:
            token_budget.record(data.get("usage"), self.name)

        if last_error is not None:
            from ract.trace.model_record import RequestRefused  # noqa: PLC0415

            if isinstance(last_error, RequestRefused):
                # V7-11, V7-R22: refused before anything was sent (a request
                # that cannot be recorded, or one a model hook denied).
                return Rooted(
                    value=None,
                    assumption="The request can be recorded and its hooks allow it.",
                    confidence=0.0,
                    provenance=["openai.complete"],
                    error=str(last_error),
                )
            if isinstance(last_error, egress_ledger.NetworkRefused):
                # V7-06: the offline switch refused it before any connection.
                return Rooted(
                    value=None,
                    assumption="The run may reach the provider's host.",
                    confidence=0.0,
                    provenance=["openai.complete"],
                    error=str(last_error),
                )
            if isinstance(last_error, httpx.HTTPStatusError):
                status = last_error.response.status_code
                where = f" from {self.url}" if status == 429 else ""
                asked = self._retry_after(last_error)
                too_long = ""
                if asked is not None and asked > MAX_RETRY_AFTER_S:
                    too_long = f"; the provider asked to wait {asked:g} s; stopping"
                return Rooted(
                    value=None,
                    assumption="The OpenAI-compatible endpoint accepts the request and returns valid JSON.",
                    confidence=0.0,
                    provenance=["openai.complete"],
                    error=f"HTTP {status}{where}: {_body(last_error.response.text)}{too_long}",
                )
            if isinstance(last_error, httpx.RequestError):
                return Rooted(
                    value=None,
                    assumption="The OpenAI-compatible endpoint is reachable.",
                    confidence=0.0,
                    provenance=["openai.complete"],
                    error=f"Request failed: {self.describe_error(last_error)}.",
                )
            return Rooted(
                value=None,
                assumption="The provider completed without an unhandled exception.",
                confidence=0.0,
                provenance=["openai.complete"],
                error=f"Unexpected error after {self.max_retries} attempts: "
                f"{redaction.redact(str(last_error))}",
            )

        assert data is not None
        data["_ract_latency_ms"] = latency_ms
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return Rooted(
                value=None,
                assumption="The response contains at least one choice.",
                confidence=0.0,
                provenance=["openai.complete"],
                error="Response missing choices array.",
            )

        return Rooted(
            value=data,
            assumption="The provider returned a valid chat completion response.",
            confidence=1.0,
            provenance=["openai.complete"],
        )

    def _notify_withheld_key(self) -> None:
        """Say once that the environment key was not sent to this host."""
        if not self._env_key_withheld or self._withheld_notice_sent:
            return
        self._withheld_notice_sent = True
        text = (
            f"{self._env_var} was not sent to {_host(self.url)}: a key from your "
            "environment goes only to its own provider's host. To use this host, "
            f"name it in RACT_KEY_HOSTS ({self._env_var}={_host(self.url)})"
            + (
                ", or set OPENAI_BASE_URL to it"
                if self._env_var == "OPENAI_API_KEY"
                else ""
            )
            + "."
        )
        if turn_context.has_reporter():
            turn_context.report("notice", {"level": "warning", "text": text})
        else:
            # B-164: wrapped to the terminal (outside a session, for example the
            # setup health check); a session's renderer wraps the notice itself.
            from ract.cell_wrap import wrap_cells
            from ract.tui import terminal_width

            lines = wrap_cells(
                f"note: {text}", terminal_width(), subsequent_indent="  "
            )
            print("\n".join(lines), file=sys.stderr, flush=True)

    def _stream_headers(self) -> dict[str, str]:
        """Return headers used for streaming chat-completions requests.

        Subclasses may override this to omit authentication for local servers.
        """
        self._notify_withheld_key()
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def complete_stream(
        self,
        messages: list[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int = 512,
        temperature: float = 0.3,
    ) -> Iterator[Rooted[dict[str, Any]]]:
        """Stream a chat completion and yield Rooted chunks.

        Each yielded value is a single server-sent event chunk.  The caller is
        responsible for accumulating ``choices[0].delta.content`` values.
        """
        refusal = self._untrusted_host_refusal() or self._missing_key_refusal()
        if refusal is not None:
            yield refusal
            return
        budget = token_budget.current()
        if budget is not None and budget.exhausted():
            yield Rooted(
                value=None,
                assumption="The run is within its token budget.",
                confidence=0.0,
                provenance=["openai.complete_stream"],
                error=budget.stop_message(),
            )
            return
        if wall_stop := wall_clock.stop_if_exhausted():
            yield Rooted(
                value=None,
                assumption="The run is within its wall-clock limit.",
                confidence=0.0,
                provenance=["openai.complete_stream"],
                error=wall_stop,
            )
            return
        payload = self._build_payload(
            messages,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            stream=True,
        )
        from ract.trace import model_record  # noqa: PLC0415

        # V7-11 (ADR-0051 D3): the body is serialized once, recorded, and sent as
        # those bytes; the reply's bytes as received are digested at the end.
        body = json.dumps(payload).encode("utf-8")
        attempt = 0
        while True:
            # A retry is only safe before the first chunk: after text has
            # reached the user, a second attempt would repeat it (B-055).
            streamed = False
            try:
                model_record.record_request(
                    provider=self.name,
                    model=str(payload.get("model", "")),
                    adapter=type(self).__name__,
                    body=body,
                    messages=list(payload.get("messages") or []),
                    tools=payload.get("tools"),
                    attempt=attempt + 1,
                )
            except model_record.RequestRefused as exc:
                # The request cannot be recorded (V7-11): refuse in
                # words, never a traceback. The trace failure is
                # already recorded on the writer.
                yield Rooted(
                    value=None,
                    assumption="The request can be recorded in the run's trace.",
                    confidence=0.0,
                    provenance=["openai.complete_stream"],
                    error=str(exc),
                )
                return
            received = bytearray()
            finish: object = None
            usage: object = None
            responded = False
            # What a kept reply of a broken attempt says: its status, its error.
            seen_status: int | None = None
            failure: str | None = None
            try:
                with (
                    turn_context.on_abort(_aborter(self.client)),
                    self.client.stream(
                        "POST",
                        f"{self.url}/chat/completions",
                        headers=self._stream_headers(),
                        content=body,
                    ) as response,
                ):
                    code = getattr(response, "status_code", None)
                    seen_status = code if type(code) is int else None
                    if response.is_error:
                        # Read the error body while the stream is open, so the
                        # failure can quote it (an unread body raises on .text).
                        response.read()
                        model_record.record_response(
                            response.content,
                            None,
                            status=seen_status,
                            retry_after=_asked_wait(response),
                        )
                        responded = True
                    response.raise_for_status()
                    for line in _recorded_lines(response, received):
                        line = line.strip()
                        if not line or line.startswith(":"):
                            continue
                        if line == "data: [DONE]":
                            break
                        if line.startswith("data: "):
                            data_str = line[len("data: ") :]
                            try:
                                chunk = json.loads(data_str)
                            except Exception:
                                # A chunk the server sent that does not
                                # parse (a bad shape, a deep nest) is
                                # skipped, never a traceback (V7-11).
                                continue
                            if not _chunk_shape_ok(chunk):
                                # A chunk that parses but has a shape the
                                # readers of a stream do not take (not an
                                # object; choices, a choice, its delta or
                                # its tool calls of the wrong type) is
                                # skipped too, never passed on.
                                continue
                            streamed = True
                            chunk_usage = chunk.get("usage")
                            if not isinstance(chunk_usage, dict):
                                chunk_usage = None
                            if chunk_usage:
                                usage = _merge_usage(usage, chunk_usage)
                            choices = chunk.get("choices")
                            for choice in choices if isinstance(choices, list) else []:
                                if (
                                    isinstance(choice, dict)
                                    and choice.get("finish_reason")
                                    and alias_finish(finish) != "length"
                                ):
                                    # A cut-off finish word is sticky across chunks.
                                    finish = choice["finish_reason"]
                            yield Rooted(
                                value=chunk,
                                assumption="The provider returned a valid streaming chunk.",
                                confidence=1.0,
                                provenance=["openai.complete_stream"],
                            )
                        else:
                            # Unknown line format; surface it once rather than crashing.
                            yield Rooted(
                                value=None,
                                assumption="The provider returned a valid streaming chunk.",
                                confidence=0.0,
                                provenance=["openai.complete_stream"],
                                error=f"Unexpected SSE line: {_body(line)}",
                            )
                reply: dict[str, Any] = {"choices": [{"finish_reason": finish}]}
                if usage is not None:
                    reply["usage"] = usage
                model_record.record_response(bytes(received), reply, status=seen_status)
                responded = True
                return
            except egress_ledger.NetworkRefused as refused:
                # V7-06: refused before any connection; no retry.
                yield Rooted(
                    value=None,
                    assumption="The run may reach the provider's host.",
                    confidence=0.0,
                    provenance=["openai.complete_stream"],
                    error=str(refused),
                )
                return
            except (httpx.HTTPStatusError, httpx.RequestError) as exc:
                if isinstance(exc, httpx.RequestError):
                    failure = type(exc).__name__
                wait = None
                if (
                    not streamed
                    and attempt < self.max_retries
                    and not turn_context.cancelled()
                    and not self._nothing_listening(exc)
                    and self._is_retryable(exc)
                ):
                    attempt += 1
                    wait = self._retry_policy.wait_before(
                        attempt, self._retry_after(exc)
                    )
                if wait is None:
                    yield self._stream_failure(exc)
                    return
                turn_context.on_retry(
                    attempt, self.max_retries, self.describe_error(exc), wait
                )
                wait_interruptibly(wait, turn_context.cancelled)
                if turn_context.cancelled():
                    yield self._stream_failure(exc)
                    return
            finally:
                # The last usage seen, once, however the stream ends (done, cut,
                # abandoned or broken): a spend control must not undercount, and
                # a server that repeats a running total on every chunk is not
                # counted again.
                if usage is not None:
                    token_budget.record(usage, self.name)
                # A broken stream, a failed attempt or a caller that stops reading
                # still leaves a reply in the trace, recorded as an error.
                if not responded:
                    with contextlib.suppress(OSError):
                        model_record.record_response(
                            bytes(received), None, status=seen_status, failure=failure
                        )

    def _stream_failure(self, exc: Exception) -> Rooted[dict[str, Any]]:
        """The Rooted error that ends a failed stream."""
        if isinstance(exc, httpx.HTTPStatusError):
            return Rooted(
                value=None,
                assumption="The OpenAI-compatible endpoint accepts the streaming request.",
                confidence=0.0,
                provenance=["openai.complete_stream"],
                error=f"HTTP {exc.response.status_code}: {_body(exc.response.text)}",
            )
        return Rooted(
            value=None,
            assumption="The OpenAI-compatible endpoint is reachable.",
            confidence=0.0,
            provenance=["openai.complete_stream"],
            error=f"Request failed: {self.describe_error(exc)}.",
        )


# RACT v0.7.2 - Evidence and Replay
