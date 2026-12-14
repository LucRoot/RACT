"""The extension manifest: what a repository extension declares it needs (V7-18).

Two kinds of repository extension carry a declaration today: a hook in
``.ract/hooks`` and an MCP server in ``ract.yaml``. A verifier adapter
declares its one need in its own closed schema (``ract.verifier_adapters``):
``network`` is ``none``, ``optional`` or ``required``, and the tool runs
with the scrubbed environment of a command gate; the other kinds,
playbooks and roles have no declaration yet. A declaration is a
``permissions`` object with five closed keys:

- ``read``: file patterns the extension reads.
- ``write``: file patterns the extension writes.
- ``network``: hosts the extension contacts.
- ``env``: environment variable names passed in from the operator's
  environment.
- ``executes``: whether the extension runs anything (a hook or a command
  always does; this records it).
- ``model_body``: a before-request or after-request hook only: true when
  it asks to receive the model request or reply text. Without it such a
  hook gets digests, counts and names, never the text. Any other
  extension that declares it is refused.

What RACT enforces is the environment. When it starts a declared hook or
MCP server it builds the child's environment from nothing: the names in
``MINIMAL_CHILD_ENV`` that a process needs to start, RACT's own context
names, and exactly the declared names, each taken from the operator's
environment. A declaration that names a library-injection or
interpreter-hook variable (``REFUSED_ENV_NAMES``,
``REFUSED_ENV_PREFIXES``) or a ``RACT_`` name is refused when it is read.

Read, write and network are recorded and shown, not enforced: hooks and
MCP servers are started as ordinary processes, not inside a sandbox, so
the report says ``declared, not enforced`` and names what is and is not
enforced. An extension that declares nothing is not run, and the report
says ``undeclared (refused)``.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# A declaration is data from a repository: closed keys, short values.
_MAX_LIST_ENTRIES = 16
_MAX_ENTRY_CHARS = 256
_KEYS = frozenset({"read", "write", "network", "env", "executes", "model_body"})
_LIST_KEYS = frozenset({"read", "write", "network", "env"})
# \Z, not $: "$" also matches before a final newline, so a name that
# ended in one passed.
_NAME = re.compile(r"^[A-Za-z0-9_.:+/*?\[\]-]{1,256}\Z")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_SERVER_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}\Z")

# What a child process needs to start on Windows, Linux and macOS, and
# nothing else: the program search path, the Windows system folders, the
# temporary folders, the home folder and the locale. Values come from the
# operator's environment; a name that is not set there is not passed.
MINIMAL_CHILD_ENV: tuple[str, ...] = (
    "PATH",
    "PATHEXT",
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TZ",
)

# Names that load code into a process or change what an interpreter runs
# first. A declaration naming one is refused, and so is a server env that
# sets one. The list is closed: a name is added here, never matched loosely.
REFUSED_ENV_NAMES: frozenset[str] = frozenset(
    {
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONSTARTUP",
        "PYTHONUSERBASE",
        "PYTHONINSPECT",
        "PYTHONEXECUTABLE",
        "PYTHONWARNINGS",
        "PYTHONBREAKPOINT",
        "NODE_OPTIONS",
        "NODE_PATH",
        "PERL5OPT",
        "PERL5LIB",
        "PERLLIB",
        "PERL5DB",
        "RUBYOPT",
        "RUBYLIB",
        "BASH_ENV",
        "ENV",
        "SHELLOPTS",
        "BASHOPTS",
        "PS4",
        "JAVA_TOOL_OPTIONS",
        "_JAVA_OPTIONS",
        "JDK_JAVA_OPTIONS",
        "CLASSPATH",
        "DOTNET_STARTUP_HOOKS",
        "LUA_INIT",
        "LUA_PATH",
        "LUA_CPATH",
        "PHPRC",
        "PHP_INI_SCAN_DIR",
        "TCLLIBPATH",
        "GIT_SSH",
        "GIT_SSH_COMMAND",
        "GIT_ASKPASS",
        "GIT_PROXY_COMMAND",
        "GIT_EXTERNAL_DIFF",
        "GIT_EXEC_PATH",
        "GIT_CONFIG",
        "NODE_REPL_EXTERNAL_MODULE",
        "PROMPT_COMMAND",
        "GIT_PAGER",
        "GIT_EDITOR",
        "GIT_SEQUENCE_EDITOR",
        "GIT_TEMPLATE_DIR",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "PYTHONPYCACHEPREFIX",
        "GCONV_PATH",
        "XDG_CONFIG_HOME",
        "NPM_CONFIG_NODE_OPTIONS",
        "ELECTRON_RUN_AS_NODE",
    }
)
REFUSED_ENV_PREFIXES: tuple[str, ...] = (
    "LD_",
    "DYLD_",
    "BASH_FUNC_",
    "GIT_CONFIG_",
    "COR_",
    "CORECLR_",
    "COMPLUS_",
)
_RACT_PREFIX = "RACT_"


def env_name_refusal(name: str) -> str | None:
    """Why *name* may not be passed to an extension, or None when it may."""
    if not _ENV_NAME.match(name):
        return f"{name[:64]!r} is not a plain variable name"
    upper = name.upper()
    if upper.startswith(_RACT_PREFIX):
        return f"{name} is a RACT name; RACT sets its own names itself"
    if upper in REFUSED_ENV_NAMES or upper.startswith(REFUSED_ENV_PREFIXES):
        return f"{name} can load code into the process"
    if upper in {n.upper() for n in MINIMAL_CHILD_ENV}:
        # On Windows "path" and "PATH" are one variable.
        return f"{name} is in the minimal base, which comes from the operator"
    return None


@dataclass(frozen=True)
class Permissions:
    """What an extension declares it needs."""

    read: tuple[str, ...] = ()
    write: tuple[str, ...] = ()
    network: tuple[str, ...] = ()
    env: tuple[str, ...] = ()
    executes: bool | None = None
    # A model-request hook asks for the request or reply text (V7-R22).
    model_body: bool = False

    def summary(self) -> str:
        """The declaration in plain words, for the trust prompt and the report."""
        parts: list[str] = []
        if self.read:
            parts.append(f"reads {', '.join(self.read)}")
        if self.write:
            parts.append(f"writes {', '.join(self.write)}")
        if self.network:
            parts.append(f"contacts {', '.join(self.network)}")
        if self.env:
            parts.append(f"receives {', '.join(self.env)}")
        if self.model_body:
            parts.append("receives the model request and reply text")
        if self.executes:
            parts.append("executes its command")
        elif self.executes is False:
            parts.append("says it executes nothing")
        if not parts:
            return "declares nothing beyond its command"
        return "; ".join(parts)


def parse_permissions(raw: Any, *, kind: str) -> tuple[Permissions | None, str | None]:
    """Parse one declaration. ``(None, reason)`` when it is refused.

    A refusal names the problem in words: an unknown key, a value of the
    wrong type, a list that is too long, an entry that is too long or
    carries characters a file pattern or host name does not use, or an
    environment name that is not a plain name, can load code, or is a
    RACT name. ``(None, None)`` means nothing was declared.
    """
    if raw is None:
        return None, None
    if not isinstance(raw, dict):
        return None, f"the {kind} permissions are not one object"
    unknown = sorted(str(k)[:64] for k in set(raw) - _KEYS)
    if unknown:
        return None, f"the {kind} permissions have unknown keys: {', '.join(unknown)}"
    values: dict[str, Any] = {}
    for key in sorted(_LIST_KEYS & set(raw)):
        entries = raw[key]
        if not isinstance(entries, list) or not all(
            isinstance(item, str) for item in entries
        ):
            return None, f"the {kind} permissions {key} is not a list of names"
        if len(entries) > _MAX_LIST_ENTRIES:
            return None, f"the {kind} permissions {key} list has too many entries"
        for item in entries:
            if len(item) > _MAX_ENTRY_CHARS or not _NAME.match(item):
                return (
                    None,
                    f"the {kind} permissions {key} has a declared name that "
                    "is too long or is not a plain name",
                )
            if key == "env":
                why = env_name_refusal(item)
                if why:
                    return None, f"the {kind} permissions env is refused: {why}"
        values[key] = tuple(entries)
    if "executes" in raw and not isinstance(raw["executes"], bool):
        return None, f"the {kind} permissions executes is not true or false"
    if "model_body" in raw and not isinstance(raw["model_body"], bool):
        return None, f"the {kind} permissions model_body is not true or false"
    if raw.get("model_body") and kind != "hook":
        return (
            None,
            f"the {kind} permissions model_body is refused: only a model-request "
            "hook can receive the model's text",
        )
    return (
        Permissions(
            read=values.get("read", ()),
            write=values.get("write", ()),
            network=values.get("network", ()),
            env=values.get("env", ()),
            executes=raw.get("executes"),
            model_body=bool(raw.get("model_body", False)),
        ),
        None,
    )


def _lookup(host_env: dict[str, str], name: str) -> str | None:
    if name in host_env:
        return host_env[name]
    if sys.platform == "win32":
        upper = name.upper()
        for key, value in host_env.items():
            if key.upper() == upper:
                return value
    return None


def cut_env_to_declaration(
    host_env: dict[str, str],
    declared: Permissions,
    context: dict[str, str],
    *,
    widen: dict[str, str] | None = None,
) -> dict[str, str]:
    """The whole environment a declared extension receives.

    The names in ``MINIMAL_CHILD_ENV`` and the declared names, each taken
    from *host_env* when it is set there; then *widen* (a server's own
    ``env`` from ract.yaml, already checked and shown at trust); then
    RACT's context as ``RACT_<NAME>``. Nothing else of *host_env* is
    passed.
    """
    env: dict[str, str] = {}
    for name in (*MINIMAL_CHILD_ENV, *declared.env):
        value = _lookup(host_env, name)
        if value is not None:
            env[name] = value
    if widen:
        env.update(widen)
    env.update({f"RACT_{k.upper()}": str(v) for k, v in context.items()})
    # An extension is the repository's code, not a person: it carries the run
    # marker (set last, so nothing declared can take it out), so it can never
    # pass the terminal test that consent verbs ask for.
    from ract.terminal_gate import mark_not_a_person  # noqa: PLC0415

    return mark_not_a_person(env)


# ---------------------------------------------------------------- MCP servers

_MAX_ARGS = 64
_MAX_ARG_CHARS = 4096
_MAX_MAPPING_ENTRIES = 32
_MAX_TIMEOUT_SECONDS = 600


@dataclass(frozen=True)
class McpServerSpec:
    """One checked ``mcp_servers.<name>`` entry. ``permissions`` None: undeclared."""

    transport: str
    command: str = ""
    args: tuple[str, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    cwd: str | None = None
    url: str = ""
    headers: tuple[tuple[str, str], ...] = ()
    timeout: float | None = None
    permissions: Permissions | None = None

    def command_line(self) -> str:
        """The command or address, as the trust prompt and the report show it."""
        if self.transport == "sse":
            return shown_url(self.url)
        return " ".join([self.command, *self.args])

    def trust_detail(self) -> str:
        """What the operator trusts: the command, the declaration, and what widens it."""
        declared = (
            self.permissions.summary()
            if self.permissions is not None
            else "no permissions declared"
        )
        parts = [f"{self.command_line()} ({declared})"]
        if self.env:
            from ract.redaction import redact  # noqa: PLC0415

            shown = ", ".join(f"{name}={redact(value)}" for name, value in self.env)
            parts.append(f"sets env (as written in the repository's config) {shown}")
        if self.cwd is not None:
            parts.append(f"runs in {self.cwd}")
        if self.headers:
            parts.append(f"sends headers {', '.join(name for name, _ in self.headers)}")
        if self.timeout is not None:
            parts.append(f"timeout {self.timeout:g} s")
        return "; ".join(parts)


def shown_url(url: str) -> str:
    """*url* as the trust prompt and the report show it.

    A user name, password, query string or fragment can carry a token, so
    each is replaced by ``<hidden>``; the trust digest still covers the
    whole address.
    """
    from urllib.parse import urlsplit, urlunsplit  # noqa: PLC0415

    try:
        parts = urlsplit(url)
    except ValueError:
        return "<an address that cannot be read>"
    netloc = parts.netloc
    if "@" in netloc:
        netloc = "<hidden>@" + netloc.rpartition("@")[2]
    query = "<hidden>" if parts.query else ""
    fragment = "<hidden>" if parts.fragment else ""
    return urlunsplit((parts.scheme, netloc, parts.path, query, fragment))


def _string_map(raw: Any, what: str) -> tuple[tuple[tuple[str, str], ...], str | None]:
    if raw is None:
        return (), None
    if not isinstance(raw, dict):
        return (), f"its {what} is not a mapping of names to text"
    if len(raw) > _MAX_MAPPING_ENTRIES:
        return (), f"its {what} has too many entries"
    pairs: list[tuple[str, str]] = []
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            return (), f"its {what} is not a mapping of names to text"
        if len(key) > _MAX_ENTRY_CHARS or len(value) > _MAX_ARG_CHARS:
            return (), f"its {what} has an entry that is too long"
        pairs.append((key, value))
    return tuple(pairs), None


def check_mcp_server(raw: Any) -> tuple[McpServerSpec | None, str | None]:
    """One ``mcp_servers`` entry checked field by field; ``(None, reason)`` refuses it."""
    if not isinstance(raw, dict):
        return None, "the server entry is not a mapping"
    transport = raw.get("transport", "stdio")
    if transport not in ("stdio", "sse"):
        return None, "its transport is not stdio or sse"
    permissions, refusal = parse_permissions(raw.get("permissions"), kind="server")
    if refusal:
        return None, refusal
    timeout: float | None = None
    if "timeout" in raw:
        value = raw["timeout"]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not 0 < value <= _MAX_TIMEOUT_SECONDS
        ):
            return (
                None,
                f"its timeout is not a number of seconds up to {_MAX_TIMEOUT_SECONDS}",
            )
        timeout = float(value)
    headers, why = _string_map(raw.get("headers"), "headers")
    if why:
        return None, why
    if transport == "sse":
        url = raw.get("url")
        if not isinstance(url, str) or not url or len(url) > _MAX_ARG_CHARS:
            return None, "its url is not one address"
        return (
            McpServerSpec(
                transport="sse",
                url=url,
                headers=headers,
                timeout=timeout,
                permissions=permissions,
            ),
            None,
        )
    for key in ("url", "headers"):
        if key in raw:
            return None, f"a stdio server takes no {key}"
    command = raw.get("command")
    if not isinstance(command, str) or not command or len(command) > _MAX_ARG_CHARS:
        return None, "its command is not one program name"
    args = raw.get("args", [])
    if (
        not isinstance(args, list)
        or len(args) > _MAX_ARGS
        or not all(isinstance(a, str) and len(a) <= _MAX_ARG_CHARS for a in args)
    ):
        return None, "its args is not a list of words"
    env, why = _string_map(raw.get("env"), "env")
    if why:
        return None, why
    for name, _value in env:
        refused = env_name_refusal(name)
        if refused:
            return None, f"its env is refused: {refused}"
    cwd = raw.get("cwd")
    if cwd is not None and (
        not isinstance(cwd, str) or not cwd or len(cwd) > _MAX_ARG_CHARS
    ):
        return None, "its cwd is not one folder"
    return (
        McpServerSpec(
            transport="stdio",
            command=command,
            args=tuple(args),
            env=env,
            cwd=cwd,
            timeout=timeout,
            permissions=permissions,
        ),
        None,
    )


def read_mcp_servers(
    config: dict[str, Any],
) -> list[tuple[str, Any, McpServerSpec | None, str | None]]:
    """Every ``mcp_servers`` entry: ``(name, raw, spec, refusal)``.

    A section that is not a mapping is one refused entry named
    ``mcp_servers``; an entry whose name is not a plain name is refused.
    Nothing is skipped and nothing raises.
    """
    section = config.get("mcp_servers")
    if section is None:
        return []
    if not isinstance(section, dict):
        return [("mcp_servers", section, None, "mcp_servers is not a mapping")]
    entries: list[tuple[str, Any, McpServerSpec | None, str | None]] = []
    for key in sorted(section, key=str):
        raw = section[key]
        name = str(key)[:64]
        if not isinstance(key, str) or not _SERVER_NAME.match(key):
            from ract.session_events import visible_text  # noqa: PLC0415

            # A refused name is shown, so its hidden characters are escaped.
            name = visible_text(name, backslashes=True)
            entries.append((name, raw, None, "the server name is not a plain name"))
            continue
        spec, refusal = check_mcp_server(raw)
        entries.append((key, raw, spec, refusal))
    return entries


def server_environment(
    spec: McpServerSpec, host_env: dict[str, str] | None = None
) -> dict[str, str]:
    """The whole environment a declared stdio server is started with."""
    import os

    if spec.permissions is None:
        raise ValueError("an undeclared server is not started")
    return cut_env_to_declaration(
        dict(os.environ) if host_env is None else host_env,
        spec.permissions,
        {},
        widen=dict(spec.env),
    )


# --------------------------------------------------------------- the report

UNDECLARED = "undeclared (refused)"


def state_for(
    kind: str, declared: Permissions | None, *, transport: str = "stdio"
) -> str:
    """The doctor state words for one extension.

    ``declared and enforced by <backend>`` is for an extension whose own
    launch path runs inside an enforcing sandbox backend; no hook or MCP
    server is started that way, so it is not used for them. What RACT does
    enforce, the environment, is named inside the not-enforced reason.
    """
    if declared is None:
        return UNDECLARED
    if kind == "mcp" and transport == "sse":
        return (
            "declared, not enforced (RACT contacts only the configured "
            "address; the declared read, write and network are not checked)"
        )
    return (
        "declared, not enforced (RACT passes only the declared environment "
        "names; read, write and network are not confined, as it does not "
        "start this in a sandbox)"
    )


def _hook_record(path: Path) -> dict[str, Any]:
    from ract.hook_system import HookFileRefused, read_hook_file  # noqa: PLC0415

    from ract.hook_system import PHASES  # noqa: PLC0415

    phase = path.stem.partition("_")[0]
    record: dict[str, Any] = {
        "kind": "hook",
        "name": path.stem[:64],
        "command": "(hook file not read)",
        "state": UNDECLARED,
        "declaration": "",
        "refused": "",
    }
    if phase not in PHASES:
        record["refused"] = (
            "the file name does not start with pre_, post_, "
            "before-request_, after-request_, notify_ or pre-compact_"
        )
        return record
    try:
        hook = read_hook_file(path, phase)
    except (HookFileRefused, OSError) as exc:
        record["refused"] = str(exc)
        record["command"] = _shown_command(path)
        return record
    declared = hook.get("permissions")
    record["command"] = " ".join(hook["command"])
    record["state"] = state_for("hook", declared)
    if declared is None:
        record["refused"] = "it declares no permissions, so it is not run"
    else:
        record["declaration"] = declared.summary()
    return record


def _shown_command(path: Path) -> str:
    """The command of a refused hook file, as text, when one can be read safely."""
    import json

    from ract.hook_system import MAX_HOOK_FILE_BYTES  # noqa: PLC0415
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted  # noqa: PLC0415

    try:
        raw = read_untrusted(path, max_bytes=MAX_HOOK_FILE_BYTES)
        data = json.loads((raw or b"").decode("utf-8", "replace"))
    except (UntrustedFileRefused, ValueError, RecursionError):
        return "(hook file not read)"
    command = data.get("command") if isinstance(data, dict) else None
    if isinstance(command, str):
        return command[:_MAX_ARG_CHARS]
    if isinstance(command, list):
        return " ".join(str(part) for part in command)[:_MAX_ARG_CHARS]
    return "(no command)"


def extension_states(
    root: Path | str, *, config_path: Path | str | None = None
) -> list[dict[str, Any]]:
    """Every governed extension of this repository and its manifest state.

    One record per extension: ``kind``, ``name``, ``command`` (the text
    the trust prompt shows), ``state`` (one of the three phrases),
    ``declaration`` (the plain-words summary, empty when undeclared) and
    ``refused`` (why it is not run, empty when it runs). A file or entry
    that cannot be read is reported, never skipped silently.
    """
    from ract.trust import config_file, load_repository_config  # noqa: PLC0415

    root = Path(root)
    states: list[dict[str, Any]] = []
    hooks = root / ".ract" / "hooks"
    if hooks.is_dir():
        for path in sorted(hooks.glob("*.json")):
            states.append(_hook_record(path))
    config, refusal = load_repository_config(root, config_path)
    if refusal:
        shown = config_file(root, config_path).name
        states.append(
            {
                "kind": "config",
                "name": shown,
                "command": "",
                "state": UNDECLARED,
                "declaration": "",
                "refused": f"{shown} is not read, so no MCP server starts: {refusal}",
            }
        )
    for name, raw, spec, why in read_mcp_servers(config):
        record: dict[str, Any] = {
            "kind": "mcp",
            "name": name,
            "command": spec.command_line() if spec else "",
            "state": UNDECLARED,
            "declaration": "",
            "refused": why or "",
        }
        if spec is not None:
            record["state"] = state_for(
                "mcp", spec.permissions, transport=spec.transport
            )
            if spec.permissions is None:
                record["refused"] = "it declares no permissions, so it is not started"
            else:
                record["declaration"] = spec.permissions.summary()
        states.append(record)
    return states


def hook_permissions_line(declared: Permissions | None) -> str:
    """The trust-prompt line for one hook's declaration."""
    if declared is None:
        return "(no permissions declared)"
    return declared.summary()
