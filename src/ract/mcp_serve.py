"""``ract mcp serve`` and ``ract mcp config``: a read-only evidence server.

LR:: An editor's agent can ask what RACT already recorded for this project:
whether a run's trace still verifies, what a run did, and whether the newest
ship report still holds. The server speaks the MCP revision in
``mcp_adapter.PROTOCOL_VERSION`` over stdio, one JSON-RPC message per line,
and, for a client that opens with ``initialize``, the earlier revision in
``LEGACY_VERSION`` for the rest of the process.

The caller is untrusted. Every message is read with a size cap, its nesting
is bounded by one linear pass before it is parsed, its id must be a string
or a safe integer, and a batch, a duplicate key or a number that is not
finite is refused. Each tool takes arguments checked against its own strict
schema; a run id is a plain name, never a path, and is looked up only in the
user state folder, where no link or junction is followed. Every string and
key in an answer is escaped by the trace printer and capped, every list is
capped with the rest counted, and a whole reply over the client's 8 MiB cap
is replaced by an error. Tool calls are rate limited, and so are the lines
written to stderr.

No tool writes a file, starts a process or opens a socket; the tests run
every tool under an audit hook to hold that. The server never sends a
request of its own and never asks the caller for input.
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import IO, Any

from ract.mcp_adapter import MAX_REPLY_BYTES, PROTOCOL_VERSION
from ract.trace.shown import shown_line

# The earlier revision a client may open with ``initialize``.
LEGACY_VERSION = "2025-11-25"
# The largest request line read; a longer one is refused and skipped.
MAX_REQUEST_BYTES = 1024 * 1024
# The deepest nesting of arrays and objects a request may have.
MAX_DEPTH = 64
# The longest string id accepted, and the integer range the spec allows.
MAX_ID_CHARS = 256
_SAFE_INT = 2**53 - 1
# The cap on any one string, any one key and any one list in an answer.
TEXT_LIMIT = 300
KEY_LIMIT = 60
MAX_ROWS = 200
# At most RATE_CALLS tool calls in any RATE_SECONDS.
RATE_CALLS = 30
RATE_SECONDS = 10.0
# Lines of one kind written to stderr before the rest are only counted.
LOG_LINES = 20
# How long a client may keep the tool list (it never changes in a process).
TOOLS_TTL_MS = 3_600_000

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNSUPPORTED_VERSION = -32022

_META_VERSION = "io.modelcontextprotocol/protocolVersion"
_META_CAPS = "io.modelcontextprotocol/clientCapabilities"
_META_SERVER = "io.modelcontextprotocol/serverInfo"

_RUN_ID = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
_RUN_ID_RE = re.compile(_RUN_ID)
# The characters the nesting pass looks at; every other one is skipped.
_SPECIAL = re.compile(r'[\\"\[\]{}]')

_RUN_ARGS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "run_id": {
            "type": "string",
            "description": (
                "The run's id as RACT printed it: letters, digits, dot, "
                "dash and underscore, at most 128. Never a path."
            ),
            "pattern": _RUN_ID,
            "maxLength": 128,
        }
    },
    "required": ["run_id"],
    "additionalProperties": False,
}
_NO_ARGS: dict[str, Any] = {"type": "object", "additionalProperties": False}

TOOLS: tuple[dict[str, Any], ...] = (
    {
        "name": "ract_ship_status",
        "title": "Ship report status",
        "description": (
            "The newest ship report of this project: whether its digest "
            "still holds, the commit it was made for, and each gate's "
            "result. It does not compare the commit with HEAD and does "
            "not check an approval; `ract ship verify` does both."
        ),
        "inputSchema": _NO_ARGS,
    },
    {
        "name": "ract_trace_inspect",
        "title": "Run timeline",
        "description": (
            "The timeline of one run of this project from its trace: its "
            "steps, model requests with token counts, gate decisions and "
            "why it stopped. Text from the trace is escaped and capped."
        ),
        "inputSchema": _RUN_ARGS,
    },
    {
        "name": "ract_trace_verify",
        "title": "Run trace check",
        "description": (
            "Check one run's trace from its first event: VALID, TORN_TAIL "
            "(a cut last line), TAMPERED or INVALID, with the count of "
            "events whose hash chain checks out."
        ),
        "inputSchema": _RUN_ARGS,
    },
)
_TOOL_NAMES = tuple(tool["name"] for tool in TOOLS)

_MEANING = {
    "VALID": "every event's hash chain checks out",
    "TORN_TAIL": "the chain checks out up to a cut last line",
    "TAMPERED": "an event does not match the hash chain",
    "INVALID": "the trace could not be read",
}


class _Refused(Exception):
    """A JSON-RPC error to send: the code, the message and optional data."""

    def __init__(
        self, code: int, message: str, id_: Any = None, data: Any = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.id = id_
        self.data = data


class _ToolError(Exception):
    """A tool execution error: sent as a result with ``isError`` true."""


def _show(text: Any, limit: int = TEXT_LIMIT) -> str:
    """Any text for the caller: escaped, one line, capped."""
    return shown_line(str(text), limit=limit)


def _clean(value: Any, depth: int = 0) -> Any:
    """A copy of *value*: strings and keys escaped and capped, lists capped."""
    if depth > 16:
        return "(nested too deep)"
    if isinstance(value, str):
        return _show(value)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value if abs(value) <= _SAFE_INT else 0
    if isinstance(value, float):
        return value if math.isfinite(value) and abs(value) < 1e300 else 0
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_ROWS:
                out["(left out)"] = f"{len(value) - MAX_ROWS} more keys left out"
                break
            out[_show(key, KEY_LIMIT)] = _clean(item, depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        kept = [_clean(item, depth + 1) for item in value[:MAX_ROWS]]
        if len(value) > MAX_ROWS:
            kept.append(f"({len(value) - MAX_ROWS} more left out)")
        return kept
    return _show(value)


def _scalar(value: Any) -> Any:
    """A plain scalar from a hostile report field; anything else is None."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return None


def _too_deep(text: str) -> bool:
    """True when JSON *text* nests deeper than :data:`MAX_DEPTH`.

    One pass over the brackets, quotes and backslashes: inside a string a
    backslash escapes the next character, and the pass stops as soon as the
    nesting passes the limit. Its time is linear in the length of *text*.
    """
    level = 0
    in_string = False
    escaped_at = -2
    for mark in _SPECIAL.finditer(text):
        char = mark.group()
        where = mark.start()
        if in_string:
            if where == escaped_at + 1:
                escaped_at = -2
            elif char == "\\":
                escaped_at = where
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            level += 1
            if level > MAX_DEPTH:
                return True
        elif char in "]}":
            level -= 1
    return False


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is given twice")
        out[key] = value
    return out


def _not_finite(name: str) -> Any:
    raise ValueError(f"{name} is not a number JSON allows")


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("a number is too large to be finite")
    return value


def _loads(text: str) -> Any:
    """Strict JSON: no duplicate keys, no NaN, no number that is not finite."""
    return json.loads(
        text,
        object_pairs_hook=_no_duplicates,
        parse_constant=_not_finite,
        parse_float=_finite,
    )


def _valid_id(value: Any) -> bool:
    if isinstance(value, str):
        return len(value) <= MAX_ID_CHARS
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and abs(value) <= _SAFE_INT
    )


def _check_arguments(schema: dict[str, Any], arguments: dict[str, Any]) -> None:
    """Hold *arguments* to the tool's strict schema; :class:`_ToolError` if not."""
    properties: dict[str, Any] = schema.get("properties", {})
    extra = sorted(set(arguments) - set(properties))
    if extra:
        names = ", ".join(_show(name, 40) for name in extra[:5])
        raise _ToolError(f"this tool takes no argument named {names}")
    for name in schema.get("required", []):
        if name not in arguments:
            raise _ToolError(f"the argument {name} is required")
    for name, rule in properties.items():
        if name not in arguments:
            continue
        value = arguments[name]
        if not isinstance(value, str):
            raise _ToolError(f"the argument {name} must be a string")
        if len(value) > rule["maxLength"] or not re.fullmatch(rule["pattern"], value):
            raise _ToolError(
                f"the argument {name} must be a plain run id (letters, digits, "
                "dot, dash, underscore; at most 128; not a path)"
            )


def _is_link(path: Path) -> bool:
    from ract.workspace_path import _is_link_or_junction  # noqa: PLC0415

    return _is_link_or_junction(path)


class EvidenceServer:
    """Answers one MCP request line at a time for the project at *root*."""

    def __init__(
        self,
        root: Path | str,
        *,
        clock: Callable[[], float] = time.monotonic,
        err: IO[str] | None = None,
    ) -> None:
        from ract import __version__  # noqa: PLC0415

        self.root = Path(root)
        self._clock = clock
        self._err = err
        self._calls: deque[float] = deque()
        self._logged: dict[str, int] = {}
        self._legacy = False
        self._server_info = {"name": "ract", "version": __version__}

    # ------------------------------------------------------------- logging

    def log(self, kind: str, text: str) -> None:
        """One stderr line; past :data:`LOG_LINES` of a kind, only a count."""
        count = self._logged.get(kind, 0) + 1
        self._logged[kind] = count
        stream = self._err if self._err is not None else sys.stderr
        if count <= LOG_LINES:
            print(f"[ract mcp serve] {text}", file=stream)
        elif count == LOG_LINES + 1:
            print(
                f"[ract mcp serve] more lines of kind {kind} are counted, not shown",
                file=stream,
            )

    def log_totals(self) -> None:
        """At the end: how many lines of each kind were only counted."""
        stream = self._err if self._err is not None else sys.stderr
        for kind, count in sorted(self._logged.items()):
            if count > LOG_LINES:
                print(
                    f"[ract mcp serve] {count} lines of kind {kind} in all",
                    file=stream,
                )

    # ------------------------------------------------------------ framing

    def handle_line(self, line: bytes) -> bytes | None:
        """The reply line (with its newline) for one request line, or None."""
        try:
            message = self._parse(line)
            reply = self._dispatch(message)
        except _Refused as exc:
            return self._encode_error(exc)
        except Exception as exc:  # noqa: BLE001 -- never crash on a request
            self.log("failed", f"request failed: {type(exc).__name__}")
            return self._encode_error(_Refused(INTERNAL_ERROR, "the request failed"))
        if reply is None:
            return None
        data = self._encode(reply)
        if len(data) > MAX_REPLY_BYTES:
            return self._encode_error(
                _Refused(
                    INTERNAL_ERROR,
                    f"the answer is over {MAX_REPLY_BYTES} bytes and is not sent",
                    reply.get("id"),
                )
            )
        return data

    def oversized(self) -> bytes:
        """The reply to a request line over :data:`MAX_REQUEST_BYTES`."""
        return self._encode_error(
            _Refused(
                INVALID_REQUEST,
                f"the message is over {MAX_REQUEST_BYTES} bytes and is not read",
            )
        )

    @staticmethod
    def _encode(reply: dict[str, Any]) -> bytes:
        return (
            json.dumps(reply, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
            + "\n"
        ).encode("ascii")

    def _encode_error(self, exc: _Refused) -> bytes:
        error: dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.data is not None:
            error["data"] = exc.data
        return self._encode({"jsonrpc": "2.0", "id": exc.id, "error": error})

    @staticmethod
    def _parse(line: bytes) -> Any:
        try:
            text = line.decode("utf-8")
        except UnicodeDecodeError:
            raise _Refused(PARSE_ERROR, "the message is not UTF-8") from None
        if _too_deep(text):
            raise _Refused(
                INVALID_REQUEST, f"the message nests deeper than {MAX_DEPTH} levels"
            )
        try:
            return _loads(text)
        except (ValueError, RecursionError) as exc:
            raise _Refused(
                PARSE_ERROR, f"the message is not JSON: {_show(exc, 80)}"
            ) from None

    # ------------------------------------------------------------ requests

    def _dispatch(self, message: Any) -> dict[str, Any] | None:
        if isinstance(message, list):
            raise _Refused(
                INVALID_REQUEST, "a batch is not accepted; send one message per line"
            )
        if not isinstance(message, dict):
            raise _Refused(INVALID_REQUEST, "a message is a JSON object")
        if "method" not in message:
            # A response from the client: the server sent no request, so it is
            # dropped, whatever its id.
            self.log("response", "a response from the client was dropped")
            return None
        method = message["method"]
        if "id" not in message:
            if method != "notifications/initialized":
                self.log(
                    "notification",
                    f"a notification was not acted on: {_show(method, 60)}",
                )
            return None
        id_ = message["id"]
        if not _valid_id(id_):
            raise _Refused(
                INVALID_REQUEST,
                "the id must be a string of at most 256 characters or a safe integer",
            )
        if message.get("jsonrpc") != "2.0":
            raise _Refused(
                INVALID_REQUEST, 'the message must have "jsonrpc": "2.0"', id_
            )
        if not isinstance(method, str):
            raise _Refused(INVALID_REQUEST, "the method must be a string", id_)
        params = message.get("params", {})
        if not isinstance(params, dict):
            raise _Refused(INVALID_PARAMS, "params must be an object", id_)
        meta = params.get("_meta")
        modern = isinstance(meta, dict) and _META_VERSION in meta
        if method == "initialize":
            return self._initialize(params, id_)
        if method == "ping" and not modern:
            # The earlier revision's ping; this revision removed it.
            self._only(params, set(), id_)
            return {"jsonrpc": "2.0", "id": id_, "result": {}}
        handlers = {
            "server/discover": self._discover,
            "tools/list": self._tools_list,
            "tools/call": self._tools_call,
        }
        handler = handlers.get(method)
        if handler is None:
            raise _Refused(
                METHOD_NOT_FOUND, f"unknown method: {_show(method, 60)}", id_
            )
        if modern or not self._legacy or method == "server/discover":
            self._check_meta(params, id_)
            result = handler(params, id_, legacy=False)
            result["resultType"] = "complete"
            result["_meta"] = {_META_SERVER: self._server_info}
        else:
            result = handler(params, id_, legacy=True)
        return {"jsonrpc": "2.0", "id": id_, "result": result}

    def _initialize(self, params: dict[str, Any], id_: Any) -> dict[str, Any]:
        """The earlier revision's handshake, for this process only."""
        self._only(params, {"protocolVersion", "capabilities", "clientInfo"}, id_)
        version = params.get("protocolVersion")
        if not isinstance(version, str):
            raise _Refused(INVALID_PARAMS, "initialize needs protocolVersion", id_)
        if not isinstance(params.get("capabilities"), dict):
            raise _Refused(INVALID_PARAMS, "initialize needs capabilities", id_)
        if "clientInfo" in params and not isinstance(params["clientInfo"], dict):
            raise _Refused(INVALID_PARAMS, "clientInfo must be an object", id_)
        if version != LEGACY_VERSION:
            raise _Refused(
                UNSUPPORTED_VERSION,
                "Unsupported protocol version",
                id_,
                {
                    "supported": [PROTOCOL_VERSION, LEGACY_VERSION],
                    "requested": _show(version, 40),
                },
            )
        if self._legacy:
            raise _Refused(INVALID_REQUEST, "this process is already initialized", id_)
        self._legacy = True
        return {
            "jsonrpc": "2.0",
            "id": id_,
            "result": {
                "protocolVersion": LEGACY_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": dict(self._server_info),
            },
        }

    @staticmethod
    def _check_meta(params: dict[str, Any], id_: Any) -> None:
        meta = params.get("_meta")
        if not isinstance(meta, dict):
            raise _Refused(INVALID_PARAMS, "params._meta is required", id_)
        version = meta.get(_META_VERSION)
        if not isinstance(version, str):
            raise _Refused(INVALID_PARAMS, f"_meta needs {_META_VERSION}", id_)
        if not isinstance(meta.get(_META_CAPS), dict):
            raise _Refused(INVALID_PARAMS, f"_meta needs {_META_CAPS}", id_)
        if version != PROTOCOL_VERSION:
            raise _Refused(
                UNSUPPORTED_VERSION,
                "Unsupported protocol version",
                id_,
                {"supported": [PROTOCOL_VERSION], "requested": _show(version, 40)},
            )

    @staticmethod
    def _only(params: dict[str, Any], allowed: set[str], id_: Any) -> None:
        extra = sorted(set(params) - allowed - {"_meta"})
        if extra:
            names = ", ".join(_show(name, 40) for name in extra[:5])
            raise _Refused(INVALID_PARAMS, f"unexpected params: {names}", id_)

    def _discover(
        self, params: dict[str, Any], id_: Any, *, legacy: bool
    ) -> dict[str, Any]:
        self._only(params, set(), id_)
        return {
            "supportedVersions": [PROTOCOL_VERSION],
            "capabilities": {"tools": {}},
            "instructions": (
                "Read-only evidence RACT recorded for one project: run "
                "traces and the newest ship report. Nothing here changes "
                "anything."
            ),
            "ttlMs": TOOLS_TTL_MS,
            "cacheScope": "private",
        }

    def _tools_list(
        self, params: dict[str, Any], id_: Any, *, legacy: bool
    ) -> dict[str, Any]:
        self._only(params, {"cursor"}, id_)
        if "cursor" in params:
            raise _Refused(INVALID_PARAMS, "this server gave no cursor", id_)
        listed: dict[str, Any] = {"tools": [dict(tool) for tool in TOOLS]}
        if not legacy:
            listed["ttlMs"] = TOOLS_TTL_MS
            listed["cacheScope"] = "private"
        return listed

    def _tools_call(
        self, params: dict[str, Any], id_: Any, *, legacy: bool
    ) -> dict[str, Any]:
        self._only(params, {"name", "arguments"}, id_)
        name = params.get("name")
        if not isinstance(name, str) or name not in _TOOL_NAMES:
            raise _Refused(INVALID_PARAMS, f"Unknown tool: {_show(name, 60)}", id_)
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict):
            raise _Refused(INVALID_PARAMS, "arguments must be an object", id_)
        tool = TOOLS[_TOOL_NAMES.index(name)]
        try:
            self._rate_limit()
            _check_arguments(tool["inputSchema"], arguments)
            document = self._run_tool(name, arguments)
        except _ToolError as exc:
            return {
                "content": [{"type": "text", "text": _show(exc, 500)}],
                "isError": True,
            }
        clean = _clean(document)
        text = json.dumps(clean, ensure_ascii=True, allow_nan=False)
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": clean,
            "isError": False,
        }

    def _rate_limit(self) -> None:
        now = self._clock()
        while self._calls and now - self._calls[0] >= RATE_SECONDS:
            self._calls.popleft()
        if len(self._calls) >= RATE_CALLS:
            raise _ToolError(
                f"too many tool calls: at most {RATE_CALLS} in "
                f"{RATE_SECONDS:g} seconds; wait and ask again"
            )
        self._calls.append(now)

    # --------------------------------------------------------------- tools

    def _run_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "ract_ship_status":
            return self._ship_status()
        run_id = arguments["run_id"]
        if not _RUN_ID_RE.fullmatch(run_id):  # held by the schema check too
            raise _ToolError("the argument run_id must be a plain run id")
        path = self._trace(run_id)
        if name == "ract_trace_verify":
            return self._trace_verify(run_id, path)
        return self._trace_inspect(run_id, path)

    def _trace(self, run_id: str) -> Path:
        """The run's trace in the user state folder; never a path the caller gives.

        The file, its run folder, the repository folder and the runs folder
        must not be links or junctions, and the file must be under the trace
        cap. Each refusal says which of these it was.
        """
        from ract.trace import run_trace  # noqa: PLC0415

        path = run_trace.trace_path(self.root, run_trace.trace_id_for(run_id))
        not_read = f"the trace of run {run_id} is not read"
        try:
            if any(_is_link(p) for p in (path, *list(path.parents)[:3])):
                raise _ToolError(
                    f"{not_read}: it is reached through a link or junction"
                )
            if not os.path.lexists(path):
                raise _ToolError(f"no trace for run {run_id} in this project")
            if not path.is_file():
                raise _ToolError(f"{not_read}: it is not a file")
            if path.stat().st_size > run_trace.TRACE_MAX_BYTES:
                raise _ToolError(f"{not_read}: it is over the size cap")
        except OSError as exc:
            raise _ToolError(f"{not_read} ({type(exc).__name__})") from None
        return path

    @staticmethod
    def _trace_verify(run_id: str, path: Path) -> dict[str, Any]:
        from ract.trace.verify import cold_verify  # noqa: PLC0415

        result = cold_verify(path)
        details = result.tamper_details or None
        return {
            "run_id": run_id,
            "status": result.status,
            "meaning": _MEANING.get(result.status, ""),
            "events_verified": result.events_verified,
            "events_torn": result.events_torn,
            "events_tampered": result.events_tampered,
            "verified_offset": result.verified_offset,
            "tampered_at": (
                {
                    "event_index": _scalar(details.get("event_index")),
                    "kind": _scalar(details.get("kind")),
                }
                if details
                else None
            ),
        }

    @staticmethod
    def _trace_inspect(run_id: str, path: Path) -> dict[str, Any]:
        from ract.trace.inspect import InspectRefused, load_run  # noqa: PLC0415

        try:
            view = load_run(path, run_id)
        except InspectRefused:
            raise _ToolError(f"the trace of run {run_id} could not be read") from None

        def tokens(index: int, field: str) -> int:
            return sum(getattr(r, field) for r in view.step_requests(index))

        return {
            "run_id": run_id,
            "steps": [
                {
                    "index": s.index,
                    "kind": s.kind,
                    "result": s.word,
                    "verdict": s.verdict,
                    "requests": len(view.step_requests(s.index)),
                    "tokens_in": tokens(s.index, "tokens_in"),
                    "tokens_out": tokens(s.index, "tokens_out"),
                }
                for s in view.steps[:MAX_ROWS]
            ],
            "requests": [
                {
                    "position": r.position,
                    "step": r.step_index,
                    "purpose": r.purpose,
                    "attempt": r.attempt,
                    "request_digest": r.request_digest,
                    "tokens_in": r.tokens_in,
                    "tokens_out": r.tokens_out,
                }
                for r in view.requests[:MAX_ROWS]
            ],
            "gate_decisions": [
                {
                    "step": g.step_index,
                    "tool": g.tool,
                    "target": g.target,
                    "tier": g.tier,
                    "decision": g.decision,
                }
                for g in view.gates[:MAX_ROWS]
            ],
            "halt": {
                "cause": view.halt_cause,
                "detail": view.halt_detail,
                "exit": view.halt_exit,
            },
            "notes": view.notes[:MAX_ROWS],
            "omitted": {
                "steps": max(0, len(view.steps) - MAX_ROWS),
                "requests": max(0, len(view.requests) - MAX_ROWS),
                "gate_decisions": max(0, len(view.gates) - MAX_ROWS),
            },
        }

    def _newest_report(self) -> dict[str, Any]:
        """The newest ship report, read as hostile input; :class:`_ToolError` if not."""
        from ract import ship_report  # noqa: PLC0415
        from ract.core.keys import _default_state_dir  # noqa: PLC0415
        from ract.untrusted_file import (  # noqa: PLC0415
            UntrustedFileRefused,
            read_untrusted,
        )

        missing = "no ship report for this project; `ract ship report` writes one"
        unread = "the newest ship report is not read"
        folder = ship_report._state_folder(_default_state_dir(), self.root)
        try:
            if _is_link(folder) or _is_link(folder.parent):
                raise _ToolError(
                    f"{unread}: its folder is reached through a link or junction"
                )
            if not folder.is_dir():
                raise _ToolError(missing)
            reports = sorted(folder.glob("report-*.json"))
            if not reports:
                raise _ToolError(missing)
            raw = read_untrusted(
                reports[-1], root=folder, max_bytes=ship_report._REPORT_MAX_BYTES
            )
        except UntrustedFileRefused as exc:
            raise _ToolError(f"{unread}: it {_show(exc.reason, 80)}") from None
        except OSError as exc:
            raise _ToolError(f"{unread} ({type(exc).__name__})") from None
        if raw is None:
            raise _ToolError(missing)
        try:
            body = _loads(raw.decode("utf-8", "replace"))
        except (ValueError, RecursionError):
            raise _ToolError(f"{unread}: it is not JSON") from None
        if (
            not isinstance(body, dict)
            or body.get("schema") != ship_report.REPORT_SCHEMA
        ):
            raise _ToolError(f"{unread}: it is not a ship report")
        return body

    def _ship_status(self) -> dict[str, Any]:
        from ract import ship_report  # noqa: PLC0415

        body = self._newest_report()
        recorded = body.get("report_digest")
        holds = (
            isinstance(recorded, str)
            and bool(recorded)
            and (ship_report._safe_digest(body) == recorded)
        )
        gates_raw = body.get("gates")
        gates = (
            [g for g in gates_raw if isinstance(g, dict)]
            if isinstance(gates_raw, list)
            else []
        )
        blocking = [
            _scalar(g.get("id"))
            for g in gates
            if g.get("blocking") is True and g.get("word") != "pass"
        ]
        return {
            "report_digest": recorded if isinstance(recorded, str) else "",
            "digest": "holds" if holds else "changed",
            "commit": body.get("commit") if isinstance(body.get("commit"), str) else "",
            "commit_note": (
                "not compared with HEAD here (that needs git); "
                "`ract ship verify` compares it"
            ),
            "dirty": body.get("dirty") is True,
            "time": body.get("time") if isinstance(body.get("time"), str) else "",
            "offline": body.get("offline") is True,
            "gates": [
                {
                    "id": _scalar(g.get("id")),
                    "phase": _scalar(g.get("phase")),
                    "blocking": g.get("blocking") is True,
                    "word": _scalar(g.get("word")),
                    "note": _scalar(g.get("note")),
                    "findings": (
                        len(g["findings"]) if isinstance(g.get("findings"), list) else 0
                    ),
                }
                for g in gates[:MAX_ROWS]
            ],
            "blocking_not_passed": blocking[:MAX_ROWS],
            "approval": "not checked here; `ract ship verify --require-approval` does",
            "omitted": {"gates": max(0, len(gates) - MAX_ROWS)},
        }


def _read_line(inp: IO[bytes]) -> bytes | None:
    """One request line, b"" for an over-long one (skipped), None at the end."""
    line = inp.readline(MAX_REQUEST_BYTES + 1)
    if not line:
        return None
    if len(line) > MAX_REQUEST_BYTES and not line.endswith(b"\n"):
        while True:
            rest = inp.readline(64 * 1024)
            if not rest or rest.endswith(b"\n"):
                break
        return b""
    return line


def serve(root: Path | str, inp: IO[bytes], out: IO[bytes], err: IO[str]) -> int:
    """Answer requests from *inp* on *out* until *inp* ends; 0 then."""
    server = EvidenceServer(root, err=err)
    try:
        while True:
            line = _read_line(inp)
            if line is None:
                return 0
            if line == b"":
                reply: bytes | None = server.oversized()
            elif not line.strip():
                server.log("empty", "an empty line was skipped")
                continue
            else:
                reply = server.handle_line(line.rstrip(b"\r\n"))
            if reply is not None:
                out.write(reply)
                out.flush()
    finally:
        server.log_totals()


def serve_stdio(root: Path) -> int:
    """``ract mcp serve``: stdout carries only replies; anything else goes to stderr."""
    proto_out = sys.stdout.buffer
    proto_in = sys.stdin.buffer
    saved = sys.stdout
    sys.stdout = sys.stderr
    try:
        return serve(root, proto_in, proto_out, sys.stderr)
    except KeyboardInterrupt:
        return 130
    finally:
        sys.stdout = saved


# ------------------------------------------------------------ config export

# For each target: the project file the editor reads and the key that holds
# its servers, as each editor's own documentation gives them.
TARGETS: dict[str, tuple[str, str]] = {
    "claude": (".mcp.json", "mcpServers"),
    "cursor": (".cursor/mcp.json", "mcpServers"),
    "vscode": (".vscode/mcp.json", "servers"),
}


def _launcher() -> tuple[str, list[str]]:
    """The absolute command that starts this RACT, and its leading arguments."""
    folder = Path(sys.executable).resolve().parent
    for name in ("ract.exe", "ract"):
        script = folder / name
        if script.is_file():
            return str(script), []
    # Isolated mode: the project folder cannot supply a module named ract.
    return str(Path(sys.executable).resolve()), ["-I", "-m", "ract.cli"]


def config_block(target: str, config_path: Path) -> tuple[str, dict[str, Any]]:
    """(project file, document) that starts ``ract mcp serve`` for *target*.

    The block names the absolute project config and carries no environment.
    """
    file_name, key = TARGETS[target]
    command, lead = _launcher()
    entry = {
        "type": "stdio",
        "command": command,
        "args": [*lead, "mcp", "serve", "--config", str(config_path.resolve())],
    }
    return file_name, {key: {"ract": entry}}


__all__ = [
    "KEY_LIMIT",
    "LEGACY_VERSION",
    "LOG_LINES",
    "MAX_DEPTH",
    "MAX_REQUEST_BYTES",
    "MAX_ROWS",
    "RATE_CALLS",
    "RATE_SECONDS",
    "TARGETS",
    "TEXT_LIMIT",
    "TOOLS",
    "EvidenceServer",
    "config_block",
    "serve",
    "serve_stdio",
]
