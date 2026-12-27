from __future__ import annotations


"""Model Context Protocol (MCP) client for RACT.

MCP lets RACT call external tools such as file-system servers, database
connectors, browsers, and documentation indexes. This module holds the stdio
and HTTP clients and the registry that lists and calls their tools.

LR:: What RACT speaks, refuses and leaves out against the MCP specification
revision it was checked against (``PROTOCOL_VERSION``) is written down in
docs/MCP_CONFORMANCE.md. In short: every request carries the per-request
metadata the specification requires and declares no client capability, so a
server has no grounds to ask RACT for input; a reply is read with a size cap
and must be the response to the request sent; a server's request for input
(a form, an address to open, a model completion, the root folders) is
refused, never answered; RACT fetches no address but the configured one and
follows no redirect; and a server's tool annotations are never read.
"""

import base64
import itertools
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx

    from ract.mcp_tool_pins import ToolPins
else:
    from ract.lazy_import import lazy_module

    httpx = lazy_module("httpx")  # B-087b: imported at first use, not at start

from ract import egress_ledger, egress_scan, redaction
from ract.rooted import Rooted


# The MCP specification revision this client was checked against.
PROTOCOL_VERSION = "2026-07-28"
# A reply larger than this is refused, not parsed (outside replies are hostile).
MAX_REPLY_BYTES = 8 * 1024 * 1024
# How much of a server's own error message is kept.
MAX_SERVER_MESSAGE_CHARS = 500
# V7-R02: what is kept of a stdio server's stderr; past it the server is stopped.
MAX_MCP_STDERR_BYTES = 64 * 1024
# A stdio server gets this long per call before its whole process tree is stopped.
MCP_STDIO_TIMEOUT_SECONDS = 60.0


class _ServerOverCap(Exception):
    """A stdio server printed past a cap and was stopped; args[0] names the stream."""


def _run_server(
    argv: list[str],
    *,
    input: str,
    env: dict[str, str],
    cwd: Path | None,
    timeout: float,
    on_start: Callable[[], None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one stdio server call, bounded in time and size (V7-R02).

    The server is started as a process group (a job on Windows), its output
    is read with a cap (``MAX_REPLY_BYTES`` of output, ``MAX_MCP_STDERR_BYTES``
    of errors), and it is stopped, with every process it started, when it
    ends, times out (``TimeoutExpired``), is interrupted with its turn
    (``HookInterrupted``) or prints past a cap (``_ServerOverCap``).
    *on_start* is called once the process exists.
    """
    from ract.hook_system import _run_bounded  # noqa: PLC0415

    returncode, stdout, stderr, over = _run_bounded(
        argv,
        env,
        stdin_bytes=input.encode("utf-8"),
        timeout=timeout,
        out_limit=MAX_REPLY_BYTES,
        err_limit=MAX_MCP_STDERR_BYTES,
        cwd=cwd,
        on_start=on_start,
    )
    if over:
        raise _ServerOverCap(over)
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _bounded_lines(chunks: Any) -> Any:
    """Text lines of a byte stream, reading at most ``MAX_REPLY_BYTES``; None once past it."""
    received = 0
    buffer = bytearray()
    for chunk in chunks:
        received += len(chunk)
        if received > MAX_REPLY_BYTES:
            yield None
            return
        buffer += chunk
        while True:
            end = buffer.find(b"\n")
            if end < 0:
                break
            line = bytes(buffer[:end])
            del buffer[: end + 1]
            yield line.decode("utf-8", errors="replace").rstrip("\r")
    if buffer:
        yield bytes(buffer).decode("utf-8", errors="replace")


def _over_cap() -> str:
    return f"the MCP server's reply is over {MAX_REPLY_BYTES} bytes and is not read"


_CREDENTIAL_NAME = (
    "key",
    "token",
    "secret",
    "password",
    "passwd",
    "auth",
    "credential",
    "cookie",
    "session",
)


def _register_credentials(values: Any) -> None:
    """Register the credential-named entries of an MCP server's env or headers (B-202).

    Only names that say they hold a credential: registering every value
    would also mask ordinary long values such as a PATH.
    """
    if not isinstance(values, dict):
        return
    for name, value in values.items():
        if isinstance(value, str) and any(
            w in str(name).lower() for w in _CREDENTIAL_NAME
        ):
            redaction.register_known(value)
            if " " in value:  # "Bearer <token>": the token alone too
                redaction.register_known(value.split(" ", 1)[1])


def _client_version() -> str:
    try:
        from importlib.metadata import version  # noqa: PLC0415

        return version("ract")
    except Exception:  # noqa: BLE001 -- the version is display only
        return "unknown"


def request_meta() -> dict[str, Any]:
    """The per-request metadata every request carries (the specification's ``_meta``).

    The capabilities are empty on purpose: RACT offers no elicitation, no
    model completion and no root list to a server.
    """
    return {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {
            "name": "ract",
            "version": _client_version(),
        },
        "io.modelcontextprotocol/clientCapabilities": {},
    }


def _shown(text: Any, limit: int = MAX_SERVER_MESSAGE_CHARS) -> str:
    """Server text for a message: capped and every control character escaped."""
    from ract.session_events import visible_text  # noqa: PLC0415

    raw = str(text)
    cut = raw[:limit]
    return visible_text(cut) + (" (cut)" if len(raw) > limit else "")


def _failed(error: str, assumption: str, where: str) -> Rooted[Any]:
    return Rooted(
        value=None,
        assumption=assumption,
        confidence=0.0,
        provenance=[where],
        error=error,
    )


# Words in a form field that ask for a secret. The specification forbids a
# server to ask for a password, a key or a token in a form.
_SECRET_FIELD = re.compile(
    r"pass(word|wd|phrase|code)?\b|secret|token|api[ _-]?key|private[ _-]?key|"
    r"credential|\bpin\b",
    re.IGNORECASE,
)


def _secret_fields(schema: Any) -> list[str]:
    """The fields of a requested form that ask for a password or another secret."""
    if not isinstance(schema, dict):
        return []
    props = schema.get("properties")
    if not isinstance(props, dict):
        return []
    found: list[str] = []
    for name, prop in list(props.items())[:64]:
        words = [str(name)]
        if isinstance(prop, dict):
            words += [str(prop.get(k, "")) for k in ("title", "description")]
            if prop.get("format") == "password" or prop.get("writeOnly") is True:
                found.append(str(name))
                continue
        if any(_SECRET_FIELD.search(word) for word in words):
            found.append(str(name))
    return found


def input_request_refusal(result: dict[str, Any]) -> str:
    """Why a server's request for input is refused, in plain words.

    RACT declares no client capability, so a server should never ask; when
    one does, nothing is shown as a form, no address is opened and nothing
    is answered.
    """
    requests = result.get("inputRequests")
    reasons: list[str] = []
    if isinstance(requests, dict):
        for key, req in list(requests.items())[:16]:
            method = req.get("method") if isinstance(req, dict) else None
            params = req.get("params") if isinstance(req, dict) else None
            params = params if isinstance(params, dict) else {}
            if method == "elicitation/create":
                if params.get("mode") == "url":
                    reasons.append(
                        "it asks you to open an address, and RACT opens no "
                        "address a server names"
                    )
                    continue
                secrets = _secret_fields(params.get("requestedSchema"))
                if secrets:
                    reasons.append(
                        "it asks for a password or another secret in a form "
                        f"({', '.join(_shown(s, 64) for s in secrets)}), which "
                        "the MCP specification forbids"
                    )
                else:
                    reasons.append("it asks you to fill in a form")
            elif method == "sampling/createMessage":
                reasons.append("it asks RACT for a model completion")
            elif method == "roots/list":
                reasons.append("it asks for the list of root folders")
            else:
                reasons.append(
                    f"it sends a request RACT does not know ({_shown(key, 64)})"
                )
    if not reasons:
        reasons.append("it asks for more input")
    unique = list(dict.fromkeys(reasons))
    return (
        "the MCP server needs input before it answers: "
        + "; ".join(unique)
        + ". RACT answers no request for input from a server, so the request is refused."
    )


def _same_id(answered: Any, request_id: Any) -> bool:
    """True only for the very id sent: same type and value (1.0 and True are not 1)."""
    return type(answered) is type(request_id) and answered == request_id


def interpret_reply(messages: list[Any], request_id: int) -> tuple[Any, str | None]:
    """The result of request *request_id* among a server's reply messages.

    ``(result, None)`` on success, ``(None, reason)`` otherwise. A
    notification is skipped. A request the server sends to RACT (other than
    ``ping``) ends the call: RACT answers none. A response whose id is not
    exactly the one sent (V7-R02: same type and value, so ``1.0`` and
    ``true`` never match ``1``) ends the call too. A result whose
    ``resultType`` is ``input_required`` is refused with the reason; an
    unknown result type is refused as invalid; no ``resultType`` counts as
    complete.
    """
    result, why, _code = _interpret(messages, request_id)
    return result, why


def _interpret(
    messages: list[Any], request_id: int
) -> tuple[Any, str | None, str | None]:
    """``interpret_reply`` plus RACT's own code for a refusal (``mcp.server.failed``)."""
    for message in messages:
        if not isinstance(message, dict):
            continue
        method = message.get("method")
        if method is not None:
            if "id" in message and method != "ping":
                return (
                    None,
                    (
                        f"the MCP server sent RACT a request ({_shown(method, 64)}); "
                        "RACT answers no request from a server, so the call is refused"
                    ),
                    "server_request",
                )
            continue
        if not _same_id(message.get("id"), request_id):
            if "result" in message or "error" in message:
                return (
                    None,
                    (
                        "the MCP server sent no response to the request: its answer "
                        "is for another request id"
                    ),
                    "other_id",
                )
            continue
        if "error" in message:
            error = message.get("error")
            text = error.get("message") if isinstance(error, dict) else None
            return (
                None,
                _shown(text) if text else "unknown MCP error",
                "error_answer",
            )
        if "result" not in message:
            continue
        result = message.get("result")
        if result is None:
            result = {}
        if not isinstance(result, dict):
            return None, "the MCP server's result is not an object", "not_object"
        kind = result.get("resultType", "complete")
        if kind == "complete":
            return result, None, None
        if kind == "input_required":
            return None, input_request_refusal(result), "input_required"
        return (
            None,
            (
                f"the MCP server's reply has a result type RACT does not know "
                f"({_shown(kind, 64)}), so it is refused"
            ),
            "unknown_result_type",
        )
    return None, "the MCP server sent no response to the request", "no_response"


# ------------------------------------------------------------ the trace record

# What the trace keeps of a server or tool name, before escaping.
_NAME_CAP = 128


# The record of the request in flight on this thread. No digest of the
# request is kept: its fields are mostly known, so a digest would let a
# reader of the trace test guesses at the arguments.
_IN_FLIGHT: ContextVar[dict[str, Any] | None] = ContextVar(
    "ract_mcp_in_flight", default=None
)


class McpRecordFailed(Exception):
    """The trace could not take an MCP event, so the call is denied.

    ``ran`` is True when the request had already reached the server.
    """

    def __init__(self, cause: str) -> None:
        super().__init__(cause)
        self.cause = cause
        self.ran = False

    def said(self, what: str) -> str:
        """The failure in words, for *what* (``call`` or ``listing``)."""
        if self.ran:
            return f"the {what} ran, but recording it failed ({self.cause})"
        return f"the {what} could not be recorded ({self.cause})"


def _emit(kind: Any, payload: dict[str, Any]) -> None:
    """Write one ``mcp.server.*`` event to the run's trace (none outside a run)."""
    from ract.trace import sink  # noqa: PLC0415

    try:
        sink.emit(kind, payload)
    except Exception as exc:
        raise McpRecordFailed(type(exc).__name__) from exc


def _counted(chunks: Any, seen: list[int]) -> Any:
    """The chunks of a byte stream, adding each one's size to ``seen[0]``."""
    for chunk in chunks:
        seen[0] += len(chunk)
        yield chunk


# --------------------------------------------------------------- HTTP headers

_TOKEN = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_SAFE_INT = 2**53 - 1


def header_value(value: str) -> str:
    """A value for an ``Mcp-Name`` or ``Mcp-Param-*`` header, Base64 when it must be."""
    plain = (
        all(ch == "\t" or 0x20 <= ord(ch) <= 0x7E for ch in value)
        and value == value.strip()
        and not (value.startswith("=?base64?") and value.endswith("?="))
    )
    if plain:
        return value
    encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return f"=?base64?{encoded}?="


def _header_params(
    schema: Any,
) -> tuple[list[tuple[tuple[str, ...], str, str]], str | None]:
    """The ``x-mcp-header`` properties of an input schema, or why the tool is refused.

    Each is ``(path, header name, type)``. An annotation off a chain of
    ``properties`` keys, on a type other than string, integer or boolean,
    that is not a header token, or that repeats a name is refused, as the
    specification requires of an HTTP client.
    """
    found: list[tuple[tuple[str, ...], str, str]] = []
    problem: list[str] = []

    def walk(node: Any, reachable: bool, path: tuple[str, ...], depth: int) -> None:
        if depth > 32:
            problem.append("its input schema is nested too deeply")
            return
        if isinstance(node, list):
            for item in node[:256]:
                walk(item, False, path, depth + 1)
            return
        if not isinstance(node, dict):
            return
        if "x-mcp-header" in node:
            name = node.get("x-mcp-header")
            kind = node.get("type")
            if not reachable or not path:
                problem.append("an x-mcp-header is not on a plain property")
            elif not isinstance(name, str) or not _TOKEN.match(name):
                problem.append("an x-mcp-header is not a header name")
            elif kind not in ("string", "integer", "boolean"):
                problem.append(
                    "an x-mcp-header is on a property that is not a string, integer or boolean"
                )
            else:
                found.append((path, name, kind))
        for key, value in list(node.items())[:256]:
            if key == "properties" and reachable and isinstance(value, dict):
                for prop, sub in list(value.items())[:256]:
                    walk(sub, True, (*path, str(prop)), depth + 1)
            elif key != "x-mcp-header":
                walk(value, False, path, depth + 1)

    walk(schema, True, (), 0)
    names = [name.lower() for _p, name, _k in found]
    if len(set(names)) != len(names):
        problem.append("two x-mcp-header names are the same")
    return found, (problem[0] if problem else None)


def param_headers(
    schema: Any, arguments: dict[str, Any]
) -> tuple[dict[str, str], str | None]:
    """The ``Mcp-Param-*`` headers of one call, or why the call is refused."""
    params, problem = _header_params(schema)
    if problem:
        return {}, problem
    headers: dict[str, str] = {}
    for path, name, _kind in params:
        value: Any = arguments
        for part in path:
            value = value.get(part) if isinstance(value, dict) else None
        if value is None:
            continue
        if isinstance(value, bool):
            text = "true" if value else "false"
        elif isinstance(value, int):
            if abs(value) > _SAFE_INT:
                return (
                    {},
                    f"the value for header {name} is outside the safe integer range",
                )
            text = str(value)
        elif isinstance(value, str):
            text = value
        else:
            return (
                {},
                f"the value for header {name} is not a string, integer or boolean",
            )
        headers[f"Mcp-Param-{name}"] = header_value(text)
    return headers, None


# ------------------------------------------------------------- addresses


def address_kind(url: str) -> str | None:
    """What kind of protected address *url* names, or None for an ordinary one.

    Loopback, link-local (cloud metadata included), private and other
    reserved addresses, written in any form ``ipaddress`` reads, IPv4 inside
    IPv6 included, and the metadata host names. A name that only DNS could
    resolve is not looked up here; RACT fetches no address but the
    configured one either way.
    """
    import ipaddress  # noqa: PLC0415
    from urllib.parse import urlsplit  # noqa: PLC0415

    try:
        host = (urlsplit(url).hostname or "").strip("[]").lower()
    except ValueError:
        return "an address that cannot be read"
    if not host:
        return "an address with no host"
    if host in {"localhost", "metadata", "metadata.google.internal"} or host.endswith(
        ".localhost"
    ):
        return "a loopback or metadata address"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_loopback:
        return "a loopback address"
    if ip.is_link_local:
        return "a link-local address (cloud metadata lives there)"
    if ip.is_private:
        return "a private address"
    if ip.is_reserved or ip.is_multicast or ip.is_unspecified:
        return "a reserved address"
    return None


def _not_fetched(url: str) -> str:
    from ract.extension_manifest import shown_url  # noqa: PLC0415

    kind = address_kind(url)
    where = _shown(shown_url(url), 200)
    return f"{where} ({kind})" if kind else where


@dataclass(frozen=True)
class McpToolResult:
    """Result of calling an MCP tool."""

    tool: str
    content: list[dict[str, Any]]
    is_error: bool = False


class McpAdapter:
    """Base class for MCP server adapters."""

    # True for a transport whose tool definitions must pass the HTTP header
    # rules of the specification.
    http = False
    # How the trace names the transport.
    transport = ""
    # The server's name in the config; the registry sets it when it
    # registers the client, and the trace records it.
    server_name = ""

    def list_tools(self) -> Rooted[list[dict[str, Any]]]:
        """Return the list of tools exposed by the server."""
        raise NotImplementedError

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Rooted[McpToolResult]:
        """Call a named tool with the given arguments."""
        raise NotImplementedError

    # -------------------------------------------------- the trace
    #
    # The record of a request lives in a context variable that each
    # list_tools and call_tool sets and resets, so two threads on one
    # client never share it.

    def _recording(self, do: Callable[[], Rooted[Any]]) -> Rooted[Any]:
        """Run one request with its own record and write its outcome.

        A writer that fails while recording raises ``McpRecordFailed``,
        saying whether the request had reached the server. An interrupt
        (any other ``BaseException``) after the request reached the
        server is recorded as failed with ``interrupted``, then raised.
        """
        token = _IN_FLIGHT.set(None)
        try:
            try:
                result = do()
            except McpRecordFailed:
                raise
            except Exception as exc:
                self._raised(exc)
                raise
            except BaseException:
                self._interrupted()
                raise
            return self._recorded(result)
        except McpRecordFailed as exc:
            record = _IN_FLIGHT.get()
            exc.ran = bool(record is not None and record.get("sent"))
            raise
        finally:
            _IN_FLIGHT.reset(token)

    def _open_record(
        self, request_id: int, method: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Start the trace record of one request: names and ids, never its text."""
        params = payload.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        record: dict[str, Any] = {
            "began": time.monotonic(),
            "request_id": request_id,
            "method": method,
            "tool": (
                _shown(name, _NAME_CAP)
                if method == "tools/call" and isinstance(name, str)
                else None
            ),
            "reply_bytes": None,
            "reason": None,
            # True once the request is handed to the server's process or
            # connection.
            "sent": False,
        }
        _IN_FLIGHT.set(record)
        return record

    def _fields(self, record: dict[str, Any]) -> dict[str, Any]:
        return {
            "server": _shown(self.server_name, _NAME_CAP),
            "transport": self.transport,
            "method": record["method"],
            "tool": record["tool"],
            "request_id": record["request_id"],
        }

    def _record_started(self, record: dict[str, Any]) -> None:
        """Say that a server process was started for this request."""
        record["sent"] = True
        _emit("mcp.server.started", self._fields(record))

    @staticmethod
    def _refused(code: str, failed: Rooted[Any]) -> Rooted[Any]:
        """*failed*, with RACT's own *code* for it kept for the trace."""
        record = _IN_FLIGHT.get()
        if record is not None:
            record["reason"] = code
        return failed

    def _recorded(self, result: Rooted[Any]) -> Rooted[Any]:
        """Write the outcome of the request in flight to the trace; return *result*.

        A usable answer is ``mcp.server.call``; anything else is
        ``mcp.server.failed`` with RACT's own reason code, never the
        server's words. Nothing is written when no request was made.
        """
        record = _IN_FLIGHT.get()
        if record is None or record.get("written"):
            return result
        record["written"] = True
        ok = result.is_ok()
        if not ok:
            outcome = "failed"
        elif isinstance(result.value, McpToolResult) and result.value.is_error:
            outcome = "tool_error"
        else:
            outcome = "ok"
        payload = {
            **self._fields(record),
            "reply_bytes": record["reply_bytes"],
            "outcome": outcome,
            "ms": max(0, int((time.monotonic() - record["began"]) * 1000)),
        }
        if not ok:
            # A result that came back but is not a tool list or tool result.
            payload["reason"] = record["reason"] or "malformed_result"
        _emit("mcp.server.call" if ok else "mcp.server.failed", payload)
        return result

    def _raised(self, exc: BaseException) -> None:
        """Record the request in flight as failed because the client raised."""
        record = _IN_FLIGHT.get()
        if record is None:
            return
        refused = isinstance(exc, egress_ledger.NetworkRefused)
        record["reason"] = "refused_no_network" if refused else "client_error"
        self._recorded(
            _failed(type(exc).__name__, "MCP client answers.", "mcp_adapter")
        )

    def _interrupted(self) -> None:
        """Record a request stopped by an interrupt after it was sent."""
        record = _IN_FLIGHT.get()
        if record is None or not record.get("sent"):
            return
        record["reason"] = "interrupted"
        try:
            self._recorded(_failed("interrupted", "MCP client answers.", "mcp_adapter"))
        except McpRecordFailed as exc:
            # The interrupt is what the caller must see; say this once.
            print(
                f"[mcp] the interrupted call was not recorded: {exc.cause}",
                file=sys.stderr,
                flush=True,
            )

    @staticmethod
    def _scanned(params: dict[str, Any], destination: str) -> dict[str, Any]:
        """Redact secret-shaped values from request params before they leave.

        LR:: Tool arguments are written by the model and can hold file
        contents; they went to the MCP server unscanned (B-044, the same
        rule as S-022 for provider payloads). A credential configured for
        any MCP server is a known value and is masked here too, so one
        server's token never reaches another in a tool argument.
        """
        cleaned, redacted = egress_scan.scan_payload(params)
        egress_scan.notify(redacted, destination)
        return dict(cleaned)

    def _params(
        self, params: dict[str, Any] | None, destination: str
    ) -> dict[str, Any]:
        """Scanned params with the per-request metadata the specification requires."""
        out = self._scanned(params, destination) if params else {}
        out["_meta"] = request_meta()
        return out

    @staticmethod
    def _tools_of(
        result: Rooted[dict[str, Any]], where: str
    ) -> Rooted[list[dict[str, Any]]]:
        if not result.is_ok():
            return Rooted(
                value=None,
                assumption=result.assumption,
                confidence=result.confidence,
                provenance=result.provenance,
                error=result.error,
            )
        tools = result.unwrap().get("tools", [])
        if not isinstance(tools, list):
            return _failed(
                "the MCP server's tool list is not a list",
                "MCP server exposes a tools/list method.",
                where,
            )
        return Rooted(
            value=tools,
            assumption="MCP server exposes a tools/list method.",
            confidence=1.0,
            provenance=[*result.provenance, "mcp_adapter.list_tools"],
        )

    @staticmethod
    def _call_result(
        name: str, result: Rooted[dict[str, Any]]
    ) -> Rooted[McpToolResult]:
        if not result.is_ok():
            return Rooted(
                value=None,
                assumption=result.assumption,
                confidence=result.confidence,
                provenance=result.provenance,
                error=result.error,
            )
        data = result.unwrap()
        content = data.get("content", [])
        if not isinstance(content, list):
            return _failed(
                "the MCP server's content is not a list of objects",
                "MCP tool call returns content.",
                "mcp_adapter.call_tool",
            )
        return Rooted(
            value=McpToolResult(
                tool=name,
                content=[item for item in content if isinstance(item, dict)],
                is_error=bool(data.get("isError")),
            ),
            assumption="MCP tool call returns content.",
            confidence=1.0,
            provenance=[*result.provenance, "mcp_adapter.call_tool"],
        )


class StdioMcpClient(McpAdapter):
    """Connect to an MCP server over stdio and issue JSON-RPC requests.

    The server gets exactly *env* as its whole environment. Without one it
    gets only the minimal base (``MINIMAL_CHILD_ENV``), never a copy of
    the operator's environment. Each request runs the server once, which
    the specification's stateless model allows.
    """

    transport = "stdio"

    def __init__(
        self,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
        cwd: Path | str | None = None,
    ) -> None:
        from ract.extension_manifest import (  # noqa: PLC0415
            Permissions,
            cut_env_to_declaration,
        )

        self.command = command
        self.args = args or []
        self.env = (
            env
            if env is not None
            else cut_env_to_declaration(dict(os.environ), Permissions(), {})
        )
        self.cwd = Path(cwd) if cwd else None
        self.timeout_seconds = MCP_STDIO_TIMEOUT_SECONDS
        # One id per request, also when two threads share the client.
        self._ids = itertools.count(1)

    def _next_id(self) -> int:
        return next(self._ids)

    def _rpc(
        self, method: str, params: dict[str, Any] | None = None
    ) -> Rooted[dict[str, Any]]:
        from ract.hook_system import HookInterrupted  # noqa: PLC0415

        request_id = self._next_id()
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": self._params(params, f"MCP server {self.command!r}"),
        }
        record = self._open_record(request_id, method, payload)
        where = "mcp_adapter.stdio"
        try:
            proc = _run_server(
                [self.command, *self.args],
                input=json.dumps(payload) + "\n",
                env=self.env,
                cwd=self.cwd,
                timeout=self.timeout_seconds,
                # Sent only once the process exists: a program that cannot
                # be started, or an interrupt before it is, did not run.
                on_start=lambda: record.__setitem__("sent", True),
            )
        except subprocess.TimeoutExpired:
            self._record_started(record)
            return self._refused(
                "timeout",
                _failed(
                    f"the MCP server timed out after {self.timeout_seconds:g}s and "
                    "was stopped with every process it started",
                    "MCP server process answers in time.",
                    where,
                ),
            )
        except _ServerOverCap as over:
            self._record_started(record)
            stream = over.args[0] if over.args else "out"
            return self._refused(
                "errors_over_cap" if stream == "err" else "output_over_cap",
                _failed(
                    f"the MCP server printed more than {MAX_MCP_STDERR_BYTES} bytes "
                    "of errors, so it was stopped"
                    if stream == "err"
                    else f"the MCP server's output is over {MAX_REPLY_BYTES} bytes "
                    "and is not read; it was stopped",
                    "MCP server returns valid JSON-RPC.",
                    where,
                ),
            )
        except HookInterrupted:
            self._record_started(record)
            return self._refused(
                "interrupted",
                _failed(
                    "the MCP server was stopped because the turn was interrupted",
                    "MCP server process answers in time.",
                    where,
                ),
            )
        except (OSError, ValueError) as exc:
            return self._refused(
                "not_started",
                _failed(str(exc), "MCP server process is reachable.", where),
            )
        self._record_started(record)
        out = proc.stdout or ""
        record["reply_bytes"] = len(out.encode("utf-8", errors="replace"))
        if proc.returncode != 0:
            return self._refused(
                "exit_code",
                _failed(
                    # B-202: a server's stderr can print its own credentials.
                    redaction.redact(_shown((proc.stderr or "").strip()))
                    or f"exit code {proc.returncode}",
                    "MCP server process exits cleanly.",
                    where,
                ),
            )
        if record["reply_bytes"] > MAX_REPLY_BYTES:
            return self._refused(
                "output_over_cap",
                _failed(_over_cap(), "MCP server returns valid JSON-RPC.", where),
            )
        messages: list[Any] = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                messages.append(json.loads(line))
            except (json.JSONDecodeError, RecursionError):
                continue
        if not messages:
            return self._refused(
                "no_message",
                _failed(
                    "Failed to parse MCP response: no JSON-RPC message in the reply",
                    "MCP server returns valid JSON-RPC.",
                    where,
                ),
            )
        result, why, code = _interpret(messages, request_id)
        if why is not None:
            return self._refused(
                code or "no_response",
                _failed(redaction.redact(why), "MCP method succeeds.", where),
            )
        return Rooted(
            value=result,
            assumption="MCP method succeeds.",
            confidence=1.0,
            provenance=[where],
        )

    def list_tools(self) -> Rooted[list[dict[str, Any]]]:
        return self._recording(
            lambda: self._tools_of(self._rpc("tools/list"), "mcp_adapter.stdio")
        )

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Rooted[McpToolResult]:
        return self._recording(
            lambda: self._call_result(
                name, self._rpc("tools/call", {"name": name, "arguments": arguments})
            )
        )


class SseMcpClient(McpAdapter):
    """Connect to an MCP server over HTTP (the specification's Streamable HTTP).

    Each JSON-RPC request is its own POST to the configured address, with
    the metadata headers the specification requires. The reply is one JSON
    object or a stream of ``data:`` events. RACT follows no redirect, keeps
    no cookie a server sets, runs no authorization flow and fetches no
    other address: a redirect or an authorization challenge ends the call.
    """

    http = True
    transport = "http"

    def __init__(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> None:
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout
        # One id per request, also when two threads share the client.
        self._ids = itertools.count(1)
        self._client: httpx.Client | None = None
        # Input schemas from this server's last tool list, for Mcp-Param headers.
        self._schemas: dict[str, Any] = {}

    def _next_id(self) -> int:
        return next(self._ids)

    @property
    def client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = egress_ledger.client(
                "mcp", timeout=self.timeout, follow_redirects=False
            )
        return self._client

    def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            self._client.close()

    def _rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Rooted[dict[str, Any]]:
        request_id = self._next_id()
        sent = self._params(params, f"MCP server {self.url!r}")
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": sent,
        }
        record = self._open_record(request_id, method, payload)
        request_headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            **self.headers,
            "MCP-Protocol-Version": PROTOCOL_VERSION,
            "Mcp-Method": method,
        }
        if method == "tools/call" and isinstance(sent.get("name"), str):
            request_headers["Mcp-Name"] = header_value(sent["name"])
            schema = self._schemas.get(sent["name"])
            if schema is not None:
                arguments = sent.get("arguments")
                extra, problem = param_headers(
                    schema, arguments if isinstance(arguments, dict) else {}
                )
                if problem:
                    return self._refused(
                        "not_sent",
                        _failed(
                            f"the call is not sent: {problem}",
                            "MCP tool arguments fit the tool's header rules.",
                            "mcp_adapter.sse",
                        ),
                    )
                request_headers.update(extra)
        if extra_headers:
            request_headers.update(extra_headers)
        where = "mcp_adapter.sse"
        # Handed to the transport; cleared below when it never left.
        record["sent"] = True
        try:
            with self.client.stream(
                "POST",
                self.url,
                headers=request_headers,
                json=payload,
            ) as response:
                messages, why, code = self._read(response)
        except egress_ledger.NetworkRefused:
            record["sent"] = False
            raise
        except (httpx.HTTPError, OSError) as exc:
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                record["sent"] = False
            status_error = isinstance(exc, httpx.HTTPStatusError)
            return self._refused(
                "http_status" if status_error else "unreachable",
                _failed(
                    # B-202: an httpx error names the URL, user name and token.
                    redaction.redact(str(exc)),
                    "MCP SSE endpoint is reachable.",
                    where,
                ),
            )
        finally:
            # A cookie a server sets is never sent back, to it or to anyone.
            client = self._client
            cookies = getattr(client, "cookies", None)
            if cookies is not None:
                cookies.clear()
        if why is not None:
            return self._refused(
                code or "no_message",
                _failed(redaction.redact(why), "MCP SSE endpoint answers.", where),
            )
        result, why, code = _interpret(messages, request_id)
        if why is not None:
            return self._refused(
                code or "no_response",
                _failed(redaction.redact(why), "MCP method succeeds.", where),
            )
        return Rooted(
            value=result,
            assumption="MCP SSE stream returned a result.",
            confidence=1.0,
            provenance=[where],
        )

    def _read(self, response: Any) -> tuple[list[Any], str | None, str | None]:
        """The JSON-RPC messages of one HTTP reply, capped; or why there are none.

        The third item is RACT's own code for the refusal, for the trace;
        the bytes read are kept as the reply's size.
        """
        seen = [0]
        try:
            return self._read_counted(response, seen)
        finally:
            record = _IN_FLIGHT.get()
            if record is not None:
                record["reply_bytes"] = seen[0]

    def _read_counted(
        self, response: Any, seen: list[int]
    ) -> tuple[list[Any], str | None, str | None]:
        status = getattr(response, "status_code", 200)
        headers = getattr(response, "headers", None) or {}
        if 300 <= status < 400:
            location = str(headers.get("location", ""))
            return (
                [],
                (
                    f"the MCP server answered with a redirect to "
                    f"{_not_fetched(location) if location else 'no address'}; "
                    "RACT follows no redirect"
                ),
                "redirect",
            )
        if status == 401:
            return (
                [],
                (
                    "the MCP server asks for authorization (HTTP 401); RACT does "
                    "not run the MCP authorization flow and fetches no metadata "
                    "address a server names"
                ),
                "authorization",
            )
        content_type = str(headers.get("content-type", "")).lower()
        if status >= 400 and "json" not in content_type:
            response.raise_for_status()
            return [], f"the MCP server answered HTTP {status}", "http_status"
        messages: list[Any] = []
        if "application/json" in content_type:
            chunks: list[str] = []
            for line in _bounded_lines(_counted(response.iter_bytes(), seen)):
                if line is None:
                    return [], _over_cap(), "output_over_cap"
                chunks.append(line)
            try:
                messages.append(json.loads("\n".join(chunks)))
            except (json.JSONDecodeError, RecursionError):
                return [], "the MCP server's reply is not JSON", "no_message"
        else:
            if hasattr(response, "raise_for_status"):
                response.raise_for_status()
            for line in _bounded_lines(_counted(response.iter_bytes(), seen)):
                if line is None:
                    return [], _over_cap(), "output_over_cap"
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                try:
                    messages.append(json.loads(line[len("data:") :].strip()))
                except (json.JSONDecodeError, RecursionError):
                    continue
        if status >= 400 and not messages:
            return [], f"the MCP server answered HTTP {status}", "http_status"
        return messages, None, None

    def list_tools(self) -> Rooted[list[dict[str, Any]]]:
        return self._recording(self._list_and_keep_schemas)

    def _list_and_keep_schemas(self) -> Rooted[list[dict[str, Any]]]:
        listed = self._tools_of(self._rpc("tools/list"), "mcp_adapter.sse")
        if listed.is_ok():
            self._schemas = {
                tool["name"]: tool.get("inputSchema")
                for tool in listed.unwrap()
                if isinstance(tool, dict) and isinstance(tool.get("name"), str)
            }
        return listed

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Rooted[McpToolResult]:
        return self._recording(
            lambda: self._call_result(
                name, self._rpc("tools/call", {"name": name, "arguments": arguments})
            )
        )


def _offered(tool: dict[str, Any]) -> dict[str, Any]:
    """The fields of a tool that RACT passes on: never annotations, which are not trusted."""
    return {k: tool[k] for k in ("name", "description", "inputSchema") if k in tool}


# The deepest nesting of a tool's inputSchema that is read; deeper is refused.
_SCHEMA_DEPTH = 32


def _schema_for_model(value: Any, depth: int = 0) -> Any:
    """A tool's inputSchema with every string checked; HiddenTextRefused or ValueError."""
    from ract import hidden_text  # noqa: PLC0415

    if depth > _SCHEMA_DEPTH:
        raise ValueError(f"its inputSchema nests more than {_SCHEMA_DEPTH} levels")
    if isinstance(value, str):
        return hidden_text.for_model(value, "a string in its inputSchema")
    if isinstance(value, list):
        return [_schema_for_model(item, depth + 1) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            if hidden_text.first_hidden(str(key)) is not None:
                raise ValueError(
                    f"a key in its inputSchema, {hidden_text.escape(str(key))}, "
                    "holds a hidden character"
                )
            out[key] = _schema_for_model(item, depth + 1)
        return out
    return value


def _offered_tool(server_name: str, tool: Any) -> dict[str, Any] | None:
    """One listed tool as a model is offered it, or None when it is refused.

    V7-R05: the server's name (from the repository's config), a tool's name,
    description and inputSchema are text that reaches a model and the
    ``ract mcp`` list. A server or tool name with any hidden character, a
    description that is not a string, or a description or schema string
    with a direction or tag character refuses the tool (said once on
    stderr, escaped); other hidden characters are escaped, so the model
    reads what a screen shows.
    """
    from ract import hidden_text  # noqa: PLC0415

    where = f"MCP tool {hidden_text.escape(server_name)}"
    if not isinstance(tool, dict):
        print(
            f"[mcp] {where}: a listed tool is not a mapping; not offered",
            file=sys.stderr,
        )
        return None
    tool = dict(tool)
    tool_name = str(tool.get("name", ""))
    why = None
    if hidden_text.first_hidden(server_name) is not None:
        why = "the server's name holds a hidden character"
    elif hidden_text.first_hidden(tool_name) is not None:
        why = f"its name {hidden_text.escape(tool_name)} holds a hidden character"
    description = tool.get("description")
    if why is None and description is not None and not isinstance(description, str):
        why = "its description is not text"
    if why is None:
        try:
            if isinstance(description, str):
                tool["description"] = hidden_text.for_model(
                    description, "its description"
                )
            if "inputSchema" in tool:
                tool["inputSchema"] = _schema_for_model(tool["inputSchema"])
        except (hidden_text.HiddenTextRefused, ValueError) as exc:
            why = str(exc)
    if why is not None:
        print(
            f"[mcp] {where}/{hidden_text.escape(tool_name)} is not offered: {why}",
            file=sys.stderr,
            flush=True,
        )
        return None
    tool["name"] = f"{server_name}/{tool_name}"
    return tool


class McpToolRegistry:
    """Collect and dispatch calls across configured MCP servers.

    The registry loads adapters from the ``mcp_servers`` section of
    ``ract.yaml``. Each server exposes tools; the registry routes a
    ``tool_call`` step to the right server by matching the tool name prefix.

    LR:: Tool names are qualified as ``server_name/tool_name`` so plans are
    explicit about which server owns the call. The registry is intentionally
    small: it lists, calls, and records errors. Complex tool orchestration
    belongs in the loop controller, not here. With ``pins`` (every run and
    ``ract mcp`` passes them), a tool is offered and callable only while its
    definition is the one the operator approved (``mcp_tool_pins``).
    """

    def __init__(self) -> None:
        self._servers: dict[str, McpAdapter] = {}
        # Servers that are not started, by name, with the reason in words.
        self.refused: dict[str, str] = {}
        self.pins: ToolPins | None = None
        # The tools each listed server may offer and call, by name.
        self._offered: dict[str, dict[str, dict[str, Any]]] = {}

    def refuse(self, name: str, reason: str) -> None:
        """Record that server *name* is not started, and say so on stderr."""
        from ract.session_events import visible_text  # noqa: PLC0415

        self.refused[name] = reason
        print(
            f"[mcp] server {visible_text(name)} is not started: {visible_text(reason)}",
            file=sys.stderr,
            flush=True,
        )

    def register(self, name: str, adapter: McpAdapter) -> None:
        """Register an MCP server adapter under *name*.

        The client then records its requests in the trace under that name.
        """
        if isinstance(adapter, McpAdapter):
            adapter.server_name = name
        self._servers[name] = adapter

    def has_servers(self) -> bool:
        """Return True if at least one MCP server is registered."""
        return bool(self._servers)

    @classmethod
    def from_config(
        cls, config: dict[str, Any], *, pins: ToolPins | None = None
    ) -> "McpToolRegistry":
        """Build a registry from the ``mcp_servers`` section of a config dict.

        Every entry is checked field by field (``check_mcp_server``). An
        entry that fails, or that declares no ``permissions``, is not
        started: it is recorded in ``refused`` and said on stderr, and a
        call to one of its tools returns that reason. A stdio server is
        started with the cut environment: the minimal base, its declared
        names and its own ``env``, nothing else of the operator's.
        """
        from ract.extension_manifest import (  # noqa: PLC0415
            read_mcp_servers,
            server_environment,
        )

        registry = cls()
        registry.pins = pins
        for name, _raw, spec, why in read_mcp_servers(config):
            if spec is None:
                registry.refuse(name, why or "the server entry is not readable")
                continue
            if spec.permissions is None:
                registry.refuse(
                    name,
                    "it declares no permissions; an MCP server must declare "
                    "what it needs before it starts",
                )
                continue
            # B-202: a credential configured for a server is masked wherever
            # it would be printed, as a provider's key is.
            _register_credentials(dict(spec.env))
            _register_credentials(dict(spec.headers))
            if spec.transport == "stdio":
                registry.register(
                    name,
                    StdioMcpClient(
                        command=spec.command,
                        args=list(spec.args),
                        env=server_environment(spec),
                        cwd=spec.cwd,
                    ),
                )
            else:
                registry.register(
                    name,
                    SseMcpClient(
                        url=spec.url,
                        headers=dict(spec.headers),
                        timeout=spec.timeout if spec.timeout is not None else 60.0,
                    ),
                )
        return registry

    def _admit(
        self, server_name: str, adapter: McpAdapter, tools: list[Any]
    ) -> list[dict[str, Any]]:
        """The listed tools this server may offer: checked, header rules, pins."""
        from ract.session_events import visible_text  # noqa: PLC0415

        admitted: list[dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue
            if getattr(adapter, "http", False):
                _params, problem = _header_params(tool.get("inputSchema"))
                if problem:
                    print(
                        f"[mcp] server {visible_text(server_name)}: tool "
                        f"{visible_text(str(tool.get('name', '')))} is not offered: "
                        f"{problem}",
                        file=sys.stderr,
                        flush=True,
                    )
                    continue
            admitted.append(tool)
        if self.pins is not None:
            admitted = self.pins.check(server_name, admitted)
        # Each approved tool in the form a model is offered it; a tool whose
        # text the hidden-character rules refuse is neither offered nor
        # callable (hidden_text, via _offered_tool).
        offered: dict[str, dict[str, Any]] = {}
        for tool in admitted:
            name = tool.get("name")
            if not isinstance(name, str):
                continue
            shown = _offered_tool(server_name, _offered(tool))
            if shown is not None:
                offered[name] = shown
        self._offered[server_name] = offered
        return list(offered.values())

    def list_all_tools(self) -> Rooted[list[dict[str, Any]]]:
        """Return a unified list of tools from all servers, prefixed by server."""
        unified: list[dict[str, Any]] = []
        for server_name, adapter in self._servers.items():
            try:
                tools_rooted = adapter.list_tools()
            except McpRecordFailed as exc:
                # The trace could not take the listing: that server's
                # tools are left out, never offered unrecorded.
                from ract.session_events import visible_text  # noqa: PLC0415

                print(
                    f"[mcp] server {visible_text(server_name)}: its tools are "
                    f"left out: {exc.said('listing')}",
                    file=sys.stderr,
                    flush=True,
                )
                continue
            if not tools_rooted.is_ok():
                continue
            unified.extend(
                dict(tool)
                for tool in self._admit(server_name, adapter, tools_rooted.unwrap())
            )
        return Rooted(
            value=unified,
            assumption="At least one configured MCP server is reachable.",
            confidence=1.0 if unified else 0.0,
            provenance=["mcp_tool_registry.list_all_tools"],
        )

    def call_tool(
        self, qualified_name: str, arguments: dict[str, Any]
    ) -> Rooted[McpToolResult]:
        """Call a tool by its qualified ``server_name/tool_name``."""
        if "/" not in qualified_name:
            return Rooted(
                value=None,
                assumption="Tool name is qualified as server_name/tool_name.",
                confidence=0.0,
                provenance=["mcp_tool_registry.call_tool"],
                error=f"Unqualified tool name: {qualified_name}",
            )
        server_name, tool_name = qualified_name.split("/", 1)
        if server_name in self.refused:
            return Rooted(
                value=None,
                assumption=f"MCP server '{server_name}' is started.",
                confidence=0.0,
                provenance=["mcp_tool_registry.call_tool"],
                error=(
                    f"MCP server '{server_name}' is not started: "
                    f"{self.refused[server_name]}"
                ),
            )
        adapter = self._servers.get(server_name)
        if adapter is None:
            return Rooted(
                value=None,
                assumption=f"MCP server '{server_name}' is configured.",
                confidence=0.0,
                provenance=["mcp_tool_registry.call_tool"],
                error=f"No MCP server registered as '{server_name}'",
            )
        from ract import external_content  # noqa: PLC0415

        if self.pins is not None:
            if server_name not in self._offered:
                try:
                    listed = adapter.list_tools()
                except McpRecordFailed as exc:
                    # V7-R09: the server was asked; what comes back is its.
                    external_content.note("mcp server", server_name)
                    from ract.extension_failure import (  # noqa: PLC0415
                        MCP_SERVER,
                        record_denied,
                    )

                    failure = exc.said("listing")
                    record_denied(
                        MCP_SERVER, server_name, failure, f"tool call {tool_name}"
                    )
                    return Rooted(
                        value=None,
                        assumption=f"MCP server '{server_name}' lists its tools.",
                        confidence=0.0,
                        provenance=["mcp_tool_registry.call_tool"],
                        error=(
                            f"MCP server '{server_name}' failed, so the call to "
                            f"{tool_name} was denied: {failure}"
                        ),
                    )
                # V7-R09: the listing's answer (an error included) is external.
                external_content.note("mcp server", server_name)
                if not listed.is_ok():
                    return Rooted(
                        value=None,
                        assumption=f"MCP server '{server_name}' lists its tools.",
                        confidence=0.0,
                        provenance=["mcp_tool_registry.call_tool"],
                        error=listed.error,
                    )
                self._admit(server_name, adapter, listed.unwrap())
            if tool_name not in self._offered.get(server_name, {}):
                return Rooted(
                    value=None,
                    assumption="The MCP tool's definition is the approved one.",
                    confidence=0.0,
                    provenance=["mcp_tool_registry.call_tool"],
                    error=(
                        f"MCP tool '{qualified_name}' is not callable: its "
                        "definition is not one the operator approved (it is "
                        f"new, changed or not listed); run `{self.pins.review_hint}` "
                        "at a terminal to review it"
                    ),
                )
        # V7-R02: a server that crashes, times out, cannot be reached or gives
        # a malformed, oversized or misaddressed answer denies the call, and
        # the denial is recorded. A tool that answers with isError is not a
        # failure of the server: the model sees that answer.
        try:
            result: Any = adapter.call_tool(tool_name, arguments)
        except McpRecordFailed as exc:
            # Fail closed: a call the trace cannot hold is denied, even
            # when the server already did its work.
            result = _failed(
                exc.said("call"),
                f"MCP server '{server_name}' answers the call.",
                "mcp_tool_registry.call_tool",
            )
        except Exception as exc:  # noqa: BLE001 -- an adapter that raises is a failure
            result = _failed(
                f"the MCP server's client failed ({type(exc).__name__})",
                f"MCP server '{server_name}' answers the call.",
                "mcp_tool_registry.call_tool",
            )
        # V7-R09: whatever the server answered (a result, an error, a failure
        # message) is external content; the session holds it from now on.
        external_content.note("mcp server", server_name)
        if not isinstance(result, Rooted):
            result = _failed(
                "the MCP server's client gave no result",
                f"MCP server '{server_name}' answers the call.",
                "mcp_tool_registry.call_tool",
            )
        elif result.is_ok() and not isinstance(result.value, McpToolResult):
            result = _failed(
                "the MCP server's client gave a result that is not a tool result",
                f"MCP server '{server_name}' answers the call.",
                "mcp_tool_registry.call_tool",
            )
        if not result.is_ok():
            from ract.extension_failure import MCP_SERVER, record_denied  # noqa: PLC0415

            failure = str(result.error or "the MCP server failed")
            record_denied(MCP_SERVER, server_name, failure, f"tool call {tool_name}")
            return Rooted(
                value=None,
                assumption=result.assumption,
                confidence=0.0,
                provenance=list(result.provenance),
                error=(
                    f"MCP server '{server_name}' failed, so the call to "
                    f"{tool_name} was denied: {failure}"
                ),
            )
        return result


def health_check(adapter: McpAdapter) -> dict[str, Any]:
    """Return a health summary for an MCP adapter.

    The result reports whether the adapter exposes at least one tool, the
    number of tools discovered, and an optional error message.
    """
    listed = adapter.list_tools()
    if not listed.is_ok():
        return {"ok": False, "tools": 0, "error": listed.error or "tool listing failed"}
    tools = listed.unwrap()
    if tools:
        return {"ok": True, "tools": len(tools), "error": None}
    return {"ok": False, "tools": 0, "error": "no tools configured"}


# RACT v0.7.1 - Evidence and Replay
