from __future__ import annotations


"""Model Context Protocol (MCP) adapter skeleton for RACT.

MCP lets RACT call external tools such as file-system servers, database
connectors, browsers, and documentation indexes. This module provides the
interface and a stdio-based client. Full SSE support and tool discovery are
left as extensions.
"""

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import httpx
else:
    from ract.lazy_import import lazy_module

    httpx = lazy_module("httpx")  # B-087b: imported at first use, not at start

from ract import egress_ledger, egress_scan, redaction
from ract.rooted import Rooted


_CREDENTIAL_NAME = (
    "key",
    "token",
    "secret",
    "password",
    "passwd",
    "auth",
    "credential",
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


@dataclass(frozen=True)
class McpToolResult:
    """Result of calling an MCP tool."""

    tool: str
    content: list[dict[str, Any]]
    is_error: bool = False


# V7-R02: an MCP server's answer is hostile input. One larger than this, or one
# that is not a JSON-RPC object with an object result, is a failure of the
# server, and a failure denies the call.
MAX_MCP_REPLY_CHARS = 4 * 1024 * 1024
# What is kept of a stdio server's stderr; past it the server is stopped too.
MAX_MCP_STDERR_BYTES = 64 * 1024
# A stdio server gets this long per call before its whole process tree is stopped.
MCP_STDIO_TIMEOUT_SECONDS = 60.0


class _ServerOverCap(Exception):
    """A stdio server printed past its cap and was stopped."""


def _run_server(
    argv: list[str],
    *,
    input: str,
    env: dict[str, str],
    cwd: Path | None,
    timeout: float,
) -> subprocess.CompletedProcess[str]:
    """Run one stdio server call, bounded in time and size (V7-R02).

    The server is started as a process group (a job on Windows), its output
    is read with a cap and it is stopped, with every process it started, when
    it ends, times out (``TimeoutExpired``), is interrupted with its turn or
    prints past the cap (``_ServerOverCap``).
    """
    from ract.hook_system import _run_bounded  # noqa: PLC0415

    returncode, stdout, stderr, over = _run_bounded(
        argv,
        env,
        stdin_bytes=input.encode("utf-8"),
        timeout=timeout,
        out_limit=MAX_MCP_REPLY_CHARS,
        err_limit=MAX_MCP_STDERR_BYTES,
        cwd=cwd,
    )
    if over:
        raise _ServerOverCap(over)
    return subprocess.CompletedProcess(argv, returncode, stdout, stderr)


def _rpc_failure(where: str, assumption: str, error: str) -> Rooted[dict[str, Any]]:
    return Rooted(
        value=None,
        assumption=assumption,
        confidence=0.0,
        provenance=[where],
        error=error,
    )


def _checked_reply(message: Any, where: str, request_id: Any) -> Rooted[dict[str, Any]]:
    """One JSON-RPC answer, checked: an object for this request, with an error message or an object result."""
    if not isinstance(message, dict):
        return _rpc_failure(
            where,
            "MCP server returns valid JSON-RPC.",
            "the MCP server's answer is not a JSON-RPC object",
        )
    answered = message.get("id")
    if type(answered) is not type(request_id) or answered != request_id:
        return _rpc_failure(
            where,
            "MCP server answers the request it was sent.",
            "the MCP server's answer is for another request id",
        )
    if "error" in message:
        error = message["error"]
        text = error.get("message") if isinstance(error, dict) else None
        return _rpc_failure(
            where,
            "MCP method succeeds.",
            redaction.redact(text[:500])
            if isinstance(text, str) and text
            else "unknown MCP error",
        )
    result = message.get("result", {})
    if not isinstance(result, dict):
        return _rpc_failure(
            where,
            "MCP server returns valid JSON-RPC.",
            "the MCP server's result is not an object",
        )
    return Rooted(
        value=result,
        assumption="MCP method succeeds.",
        confidence=1.0,
        provenance=[where],
    )


def _tool_result(name: str, result: Rooted[dict[str, Any]]) -> Rooted[McpToolResult]:
    """A tools/call answer as a tool result, or a failure when its content is malformed."""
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
    if not isinstance(content, list) or not all(isinstance(c, dict) for c in content):
        return Rooted(
            value=None,
            assumption="MCP tool call returns content.",
            confidence=0.0,
            provenance=[*result.provenance, "mcp_adapter.call_tool"],
            error="the MCP server's content is not a list of objects",
        )
    return Rooted(
        value=McpToolResult(
            tool=name, content=content, is_error=bool(data.get("isError"))
        ),
        assumption="MCP tool call returns content.",
        confidence=1.0,
        provenance=[*result.provenance, "mcp_adapter.call_tool"],
    )


class McpAdapter:
    """Base class for MCP server adapters."""

    def list_tools(self) -> Rooted[list[dict[str, Any]]]:
        """Return the list of tools exposed by the server."""
        raise NotImplementedError

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Rooted[McpToolResult]:
        """Call a named tool with the given arguments."""
        raise NotImplementedError

    @staticmethod
    def _scanned(params: dict[str, Any], destination: str) -> dict[str, Any]:
        """Redact secret-shaped values from request params before they leave.

        LR:: Tool arguments are written by the model and can hold file
        contents; they went to the MCP server unscanned (B-044, the same
        rule as S-022 for provider payloads).
        """
        cleaned, redacted = egress_scan.scan_payload(params)
        egress_scan.notify(redacted, destination)
        return dict(cleaned)


class StdioMcpClient(McpAdapter):
    """Connect to an MCP server over stdio and issue JSON-RPC requests.

    The server gets exactly *env* as its whole environment. Without one it
    gets only the minimal base (``MINIMAL_CHILD_ENV``), never a copy of
    the operator's environment.
    """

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
        self._request_id = 0

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    def _rpc(
        self, method: str, params: dict[str, Any] | None = None
    ) -> Rooted[dict[str, Any]]:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
        }
        if params is not None:
            payload["params"] = self._scanned(params, f"MCP server {self.command!r}")
        from ract.hook_system import HookInterrupted  # noqa: PLC0415

        try:
            proc = _run_server(
                [self.command, *self.args],
                input=json.dumps(payload) + "\n",
                env=self.env,
                cwd=self.cwd,
                timeout=self.timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return _rpc_failure(
                "mcp_adapter.stdio",
                "MCP server process answers in time.",
                f"the MCP server timed out after {self.timeout_seconds:g}s and was stopped",
            )
        except _ServerOverCap as over:
            stream = over.args[0] if over.args else "out"
            return _rpc_failure(
                "mcp_adapter.stdio",
                "MCP server returns valid JSON-RPC.",
                (
                    f"the MCP server printed more than {MAX_MCP_STDERR_BYTES} bytes "
                    "of errors, so it was stopped"
                )
                if stream == "err"
                else (
                    f"the MCP server's output is larger than {MAX_MCP_REPLY_CHARS} bytes, "
                    "so it was stopped"
                ),
            )
        except HookInterrupted:
            return _rpc_failure(
                "mcp_adapter.stdio",
                "MCP server process answers in time.",
                "the MCP server was stopped because the turn was interrupted",
            )
        except (OSError, ValueError) as exc:
            return Rooted(
                value=None,
                assumption="MCP server process is reachable.",
                confidence=0.0,
                provenance=["mcp_adapter.stdio"],
                error=str(exc),
            )
        if proc.returncode != 0:
            return Rooted(
                value=None,
                assumption="MCP server process exits cleanly.",
                confidence=0.0,
                provenance=["mcp_adapter.stdio"],
                # B-202: a server's stderr can print its own credentials.
                error=redaction.redact(proc.stderr.strip())
                or f"exit code {proc.returncode}",
            )
        if len(proc.stdout) > MAX_MCP_REPLY_CHARS:
            return _rpc_failure(
                "mcp_adapter.stdio",
                "MCP server returns valid JSON-RPC.",
                f"the MCP server's answer is larger than {MAX_MCP_REPLY_CHARS} characters",
            )
        try:
            response = json.loads(proc.stdout.strip().splitlines()[-1])
        except (ValueError, RecursionError, IndexError) as exc:
            return _rpc_failure(
                "mcp_adapter.stdio",
                "MCP server returns valid JSON-RPC.",
                f"Failed to parse MCP response: {type(exc).__name__}",
            )
        return _checked_reply(response, "mcp_adapter.stdio", payload["id"])

    def list_tools(self) -> Rooted[list[dict[str, Any]]]:
        result = self._rpc("tools/list")
        if not result.is_ok():
            return Rooted(
                value=None,
                assumption=result.assumption,
                confidence=result.confidence,
                provenance=result.provenance,
                error=result.error,
            )
        tools = result.unwrap().get("tools", [])
        return Rooted(
            value=tools,
            assumption="MCP server exposes a tools/list method.",
            confidence=1.0,
            provenance=[*result.provenance, "mcp_adapter.list_tools"],
        )

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Rooted[McpToolResult]:
        return _tool_result(
            name, self._rpc("tools/call", {"name": name, "arguments": arguments})
        )


def _bounded_lines(chunks: Any) -> Any:
    """Text lines of a byte stream, reading at most the reply cap; None once past it."""
    received = 0
    buffer = bytearray()
    for chunk in chunks:
        received += len(chunk)
        if received > MAX_MCP_REPLY_CHARS:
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


class SseMcpClient(McpAdapter):
    """Connect to an MCP server over Server-Sent Events.

    This implementation targets the simple SSE variant where JSON-RPC requests
    are POSTed to a single URL and responses arrive as `data:` lines on the
    same stream. It does not yet implement the full MCP session-handshake
    pattern (GET /sse + POST /message); that is queued for a future pass.
    """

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
        self._request_id = 0
        self._client: httpx.Client | None = None

    def _next_id(self) -> int:
        self._request_id += 1
        return self._request_id

    @property
    def client(self) -> httpx.Client:
        if self._client is None or self._client.is_closed:
            self._client = egress_ledger.client("mcp", timeout=self.timeout)
        return self._client

    def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            self._client.close()

    def _rpc(
        self, method: str, params: dict[str, Any] | None = None
    ) -> Rooted[dict[str, Any]]:
        payload = {
            "jsonrpc": "2.0",
            "id": self._next_id(),
            "method": method,
        }
        if params is not None:
            payload["params"] = self._scanned(params, f"MCP server {self.url!r}")
        request_headers = {"Content-Type": "application/json", **self.headers}
        try:
            with self.client.stream(
                "POST",
                self.url,
                headers=request_headers,
                json=payload,
            ) as response:
                response.raise_for_status()
                last_result: dict[str, Any] | None = None
                for line in _bounded_lines(response.iter_bytes()):
                    if line is None:
                        return _rpc_failure(
                            "mcp_adapter.sse",
                            "MCP SSE stream returned a result.",
                            "the MCP server's answer is larger than "
                            f"{MAX_MCP_REPLY_CHARS} characters, so it was not read on",
                        )
                    line = line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if line.startswith("data: "):
                        data_str = line[len("data: ") :]
                        try:
                            message = json.loads(data_str)
                        except (ValueError, RecursionError):
                            continue
                        if not isinstance(message, dict):
                            continue
                        if "error" in message or "result" in message:
                            checked = _checked_reply(
                                message, "mcp_adapter.sse", payload["id"]
                            )
                            if not checked.is_ok():
                                return checked
                            last_result = checked.unwrap()
                if last_result is None:
                    return _rpc_failure(
                        "mcp_adapter.sse",
                        "MCP SSE stream returned a result.",
                        "the MCP server's stream ended without a result",
                    )
                return Rooted(
                    value=last_result,
                    assumption="MCP SSE stream returned a result.",
                    confidence=1.0,
                    provenance=["mcp_adapter.sse"],
                )
        except (httpx.HTTPError, OSError) as exc:
            return Rooted(
                value=None,
                assumption="MCP SSE endpoint is reachable.",
                confidence=0.0,
                provenance=["mcp_adapter.sse"],
                # B-202: an httpx error names the URL, user name and token included.
                error=redaction.redact(str(exc)),
            )

    def list_tools(self) -> Rooted[list[dict[str, Any]]]:
        result = self._rpc("tools/list")
        if not result.is_ok():
            return Rooted(
                value=None,
                assumption=result.assumption,
                confidence=result.confidence,
                provenance=result.provenance,
                error=result.error,
            )
        tools = result.unwrap().get("tools", [])
        return Rooted(
            value=tools,
            assumption="MCP server exposes a tools/list method over SSE.",
            confidence=1.0,
            provenance=[*result.provenance, "mcp_adapter.list_tools"],
        )

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Rooted[McpToolResult]:
        return _tool_result(
            name, self._rpc("tools/call", {"name": name, "arguments": arguments})
        )


class McpToolRegistry:
    """Collect and dispatch calls across configured MCP servers.

    The registry loads adapters from the ``mcp_servers`` section of
    ``ract.yaml``. Each server exposes tools; the registry routes a
    ``tool_call`` step to the right server by matching the tool name prefix.

    LR:: Tool names are qualified as ``server_name/tool_name`` so plans are
    explicit about which server owns the call. The registry is intentionally
    small: it lists, calls, and records errors. Complex tool orchestration
    belongs in the loop controller, not here.
    """

    def __init__(self) -> None:
        self._servers: dict[str, McpAdapter] = {}
        # Servers that are not started, by name, with the reason in words.
        self.refused: dict[str, str] = {}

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
        """Register an MCP server adapter under *name*."""
        self._servers[name] = adapter

    def has_servers(self) -> bool:
        """Return True if at least one MCP server is registered."""
        return bool(self._servers)

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> "McpToolRegistry":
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

    def list_all_tools(self) -> Rooted[list[dict[str, Any]]]:
        """Return a unified list of tools from all servers, prefixed by server."""
        unified: list[dict[str, Any]] = []
        for server_name, adapter in self._servers.items():
            tools_rooted = adapter.list_tools()
            if not tools_rooted.is_ok():
                continue
            for tool in tools_rooted.unwrap():
                tool = dict(tool)
                tool_name = tool.get("name", "")
                tool["name"] = f"{server_name}/{tool_name}"
                unified.append(tool)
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
        # V7-R02: a server that crashes, times out, cannot be reached or gives
        # a malformed or oversized answer denies the call, and the denial is
        # recorded. A tool that answers with isError is not a failure of the
        # server: the model sees that answer.
        try:
            result: Any = adapter.call_tool(tool_name, arguments)
        except Exception as exc:  # noqa: BLE001 -- an adapter that raises is a failure
            result = _rpc_failure(
                "mcp_tool_registry.call_tool",
                f"MCP server '{server_name}' answers the call.",
                f"the MCP server's client failed ({type(exc).__name__})",
            )
        if not isinstance(result, Rooted):
            result = _rpc_failure(
                "mcp_tool_registry.call_tool",
                f"MCP server '{server_name}' answers the call.",
                "the MCP server's client gave no result",
            )
        elif result.is_ok() and not isinstance(result.value, McpToolResult):
            result = _rpc_failure(
                "mcp_tool_registry.call_tool",
                f"MCP server '{server_name}' answers the call.",
                "the MCP server's client gave a result that is not a tool result",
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


# RACT v0.6.0 - Interactive Session
