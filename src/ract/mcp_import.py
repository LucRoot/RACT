"""``ract mcp import --from <file>``: an editor's MCP servers into ract.yaml.

LR:: An operator who already lists MCP servers for an editor should not
copy them into ract.yaml by hand, and RACT must not take them on faith.
This reads one named file, in the formats ``ract mcp config`` prints
(``mcpServers`` in ``.mcp.json`` and ``.cursor/mcp.json``, ``servers`` in
``.vscode/mcp.json``), maps each entry to the ``mcp_servers`` schema and
checks it with ``check_mcp_server``. It never looks for files itself.

The named file is hostile input. It is read capped by ``read_untrusted``
(a link is refused, and a file inside the project whose real place is
outside it is refused), it must be UTF-8 JSON, and it is parsed in the
bounded child, which refuses a name given twice. An entry is refused,
with a plain reason, when it has a key RACT does not read, a type other
than stdio or sse, a control or invisible character, a ``${...}`` RACT
would not expand, an sse address that is not http or https with a host,
or a value that looks like a secret by its name or by the shared secret
patterns of ``ract.redaction`` (it cannot catch every secret). A
value that is exactly ``${NAME}`` for its own env name becomes a name the
server receives from the operator's environment once it is declared.

The diff is printed first. Nothing is written without a person at a
terminal: headless, the import stops with the reason. A server that
would replace one already in ract.yaml is replaced only when the
operator types its name. Editor files carry no RACT ``permissions``, and
a server without them is not started; a minimal declaration is written
only when the operator says yes. ract.yaml is edited as text: the new
lines go into the ``mcp_servers`` section (or a new one at the end), and
every other byte stays. When the edit cannot be made that way, or the
result does not parse back to exactly the intended config, nothing is
written. A written server changes the repository's trust digest, so it
is untrusted, with the rest of the repository, until ``ract trust``.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Callable

from ract import hidden_text
from ract.atomic_write import write_atomic
from ract.bounded_parse import Unparsed, parse
from ract.extension_manifest import (
    _SERVER_NAME,
    check_mcp_server,
    env_name_refusal,
)
from ract.redaction import _REFERENCE_SUFFIXES, redact, redact_report
from ract.session_events import visible_text as visible
from ract.untrusted_file import UntrustedFileRefused, read_untrusted

# An editor's MCP file is a few hundred bytes; ract.yaml has the same cap.
MAX_IMPORT_BYTES = 64 * 1024
MAX_IMPORT_SERVERS = 32

# The top-level key that holds the servers, and the files that use it.
FORMATS: dict[str, str] = {
    "mcpServers": ".mcp.json or .cursor/mcp.json",
    "servers": ".vscode/mcp.json",
}
# Top-level keys of those files that the import does not need and says so.
_KNOWN_TOP = frozenset({"inputs"})

# The entry keys RACT reads; any other key refuses the entry.
_ENTRY_KEYS = frozenset(
    {"type", "command", "args", "env", "cwd", "url", "headers", "timeout"}
)
# Keys RACT writes unquoted: the schema's own words.
_PLAIN_KEYS = frozenset(
    {
        "transport",
        "command",
        "args",
        "env",
        "cwd",
        "url",
        "headers",
        "timeout",
        "permissions",
        "executes",
        "network",
    }
)
_REFERENCE = re.compile(r"^\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}$")
_HEAD = re.compile(r"^mcp_servers[ \t]*:(?P<rest>[^\r\n]*)(?P<end>\r?\n)?\Z")
_EMPTY_VALUE = re.compile(r"^[ \t]*(?P<token>\{\}|null|~)[ \t]*(?:#.*)?$")
_KEY_LINE = re.compile(
    r"^(?:\"(?P<dq>(?:[^\"\\]|\\.)*)\"|'(?P<sq>(?:[^']|'')*)'|(?P<plain>[A-Za-z0-9_.-]+))"
    r"[ \t]*:(?:[ \t]|\r?\n|$)"
)
_INDENT_STEP = 2

Ask = Callable[[str], str]


class ImportRefused(Exception):
    """Nothing is imported; ``reason`` says why in plain words."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Entry:
    """One server of the editor file and what the import makes of it."""

    name: str
    mapping: dict[str, Any] | None = None  # None: refused
    reason: str = ""
    env_names: tuple[str, ...] = ()
    declaration: dict[str, Any] = field(default_factory=dict)
    replaces: bool = False


# ---------------------------------------------------------------- reading


def _inside(path: Path, folder: Path) -> bool:
    """True when *path* is reached through *folder*, by name or by real place.

    Each folder above *path* is compared with *folder* both as written and
    as its real place, so a project reached through a link or junction is
    still the project, and ``read_untrusted`` then refuses a file whose
    real place is outside it.
    """
    as_written = os.path.normcase(os.path.abspath(folder))
    real = os.path.normcase(os.path.realpath(folder))
    here = Path(os.path.abspath(path))
    for above in (here, *here.parents):
        if os.path.normcase(str(above)) == as_written:
            return True
        if os.path.normcase(os.path.realpath(above)) == real:
            return True
    return False


def read_editor_file(
    path: Path, project: Path
) -> tuple[str, list[tuple[Any, Any]], list[str]]:
    """``(key, entries, ignored top-level keys)`` of one editor MCP file.

    Raises ImportRefused for a file that is missing, a link, larger than
    the cap, not UTF-8, not plain JSON, gives a name twice, or does not
    hold exactly one of the two server keys as an object.
    """
    shown = visible(path.name)
    root = project if _inside(path, project) else None
    try:
        raw = read_untrusted(path, root=root, max_bytes=MAX_IMPORT_BYTES)
    except UntrustedFileRefused as exc:
        raise ImportRefused(f"{shown} is not read: it {exc.reason}") from None
    if raw is None:
        raise ImportRefused(f"{shown} is not read: it does not exist")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportRefused(f"{shown} is not read: it is not UTF-8 text") from None
    text = text.removeprefix("﻿")
    try:
        data = parse("json-definition", text)
    except Unparsed as exc:
        if exc.reason.endswith("appears twice"):
            raise ImportRefused(
                f"{shown} is not read: a server or field name in it appears "
                f"twice ({visible(exc.reason)})"
            ) from None
        raise ImportRefused(
            f"{shown} is not read: it is not plain JSON (comments and trailing "
            f"commas are not read): {visible(exc.reason)}"
        ) from None
    if not isinstance(data, dict):
        raise ImportRefused(f"{shown} is not read: its top level is not an object")
    keys = [key for key in FORMATS if key in data]
    if len(keys) != 1:
        raise ImportRefused(
            f"{shown} is not imported: it must hold exactly one of mcpServers "
            "or servers"
        )
    key = keys[0]
    section = data[key]
    if not isinstance(section, dict):
        raise ImportRefused(f"{shown} is not imported: its {key} is not an object")
    if len(section) > MAX_IMPORT_SERVERS:
        raise ImportRefused(
            f"{shown} is not imported: it lists more than {MAX_IMPORT_SERVERS} servers"
        )
    ignored = sorted(
        visible(str(k)[:64]) for k in data if k != key and k not in _KNOWN_TOP
    )
    return key, list(section.items()), ignored


# ---------------------------------------------------------------- mapping


def _strings(value: Any, where: str) -> list[tuple[str, str]]:
    """Every string in *value* (keys too), with the field it sits in."""
    found: list[tuple[str, str]] = []
    if isinstance(value, str):
        found.append((where, value))
    elif isinstance(value, dict):
        for key, item in value.items():
            if isinstance(key, str):
                found.append((where, key))
            found.extend(_strings(item, where))
    elif isinstance(value, list):
        for item in value:
            found.extend(_strings(item, where))
    return found


def _hidden(text: str) -> bool:
    return next(hidden_text.scan(text, tabs=False), None) is not None


# The name rule. A name is split into word segments (on punctuation and
# case changes), and it names a credential when a segment is, or ends in,
# one of these words, singular or plural: "PGPASSWORD", "X-API-KEY",
# "authToken". A name whose last segment says it holds a reference, not
# the value ("SESSION_DIR", "GIT_AUTHOR_NAME", "--key-file"), does not.
_SECRET_WORDS = (
    "pass",
    "passwd",
    "password",
    "passphrase",
    "passcode",
    "pwd",
    "secret",
    "token",
    "key",
    "auth",
    "cookie",
    "credential",
    "session",
)
_REFERENCE_LAST = frozenset(
    {"name", "file", "path", "dir", "parallelism", *_REFERENCE_SUFFIXES}
)
_SEGMENT = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
# Headers whose value is a credential whatever it looks like.
_CREDENTIAL_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
_HEADER_OPTIONS = frozenset({"header", "h"})
# ``user:password@`` anywhere in a word, with or without a scheme.
_USERINFO = re.compile(r"[^\s/:@]+:[^\s/@]+@")
_SHORT_OPTION = re.compile(r"^-[A-Za-z]$")
# "-p" takes a password ("mysql -p x"), unless its value is a port.
_PORTS = re.compile(r"^\d+(:\d+)*$")
# name=value inside a value: a connection string, an options string.
_PAIR = re.compile(r"(?<![\w.-])([A-Za-z][\w.-]*)[ \t]*=[ \t]*([^;&\s,'\"]+)")


def secret_name(name: str) -> bool:
    """True when *name* names a credential by the name rule above."""
    segments = [part.lower() for part in _SEGMENT.findall(name)]
    if not segments or segments[-1] in _REFERENCE_LAST:
        return False
    return any(
        segment.endswith(word) or segment.endswith(word + "s")
        for segment in segments
        for word in _SECRET_WORDS
    )


def _pattern_names(*texts: str) -> set[str]:
    """The secret patterns of ``ract.redaction`` that match any of *texts*."""
    names: set[str] = set()
    for text in texts:
        names.update(redact_report(text)[1])
    return names


def _literal(value: Any) -> bool:
    return isinstance(value, str) and value != "" and "${" not in value


def _pair_refused(text: str) -> bool:
    """True when *text* holds ``name=value`` whose name is a credential."""
    return any(
        secret_name(name) and not value.startswith("$")
        for name, value in _PAIR.findall(text)
    )


def _is_value(word: str) -> bool:
    """True when *word*, after an option, is that option's value."""
    return not word.startswith("--") and not _SHORT_OPTION.match(word)


def _header_refused(header: str) -> bool:
    name = header.partition(":")[0].strip()
    return (
        name.lower() in _CREDENTIAL_HEADERS or not name.isascii() or secret_name(name)
    )


def _arg_refusal(words: list[str]) -> str | None:
    """Why the args hold a secret (no value in the words), or None."""
    for n, word in enumerate(words):
        following = words[n + 1] if n + 1 < len(words) else None
        if _USERINFO.search(word):
            return "a user and password before an @"
        if _pair_refused(word):
            return "a name=value pair by its name"
        short = word.startswith("-") and not word.startswith("--")
        if short and len(word) > 2:
            # A joined short option: "-pSECRET", "-HAuthorization: ...".
            flag, rest = word[1], word[2:]
            if flag == "p" and not _PORTS.match(rest):
                return "the value of the option -p"
            if flag == "H" and _header_refused(rest):
                return "a credential header"
        elif word.startswith("-") and len(word) > 1:
            option, equals, given = word.lstrip("-").partition("=")
            value = given if equals else None
            if value is None and following is not None and _is_value(following):
                value = following
            if value is not None and value != "":
                if secret_name(option):
                    return f"the value of the option {visible(word.partition('=')[0])}"
                if short and option == "p" and not _PORTS.match(value):
                    return "the value of the option -p"
                if option.lower() in _HEADER_OPTIONS and _header_refused(value):
                    return "a credential header"
        joined = [word] if following is None else [word, word + following]
        names = _pattern_names(*joined)
        if names:
            return ", ".join(sorted(names))
    return None


def _secret_advice(field_name: str, key: str | None) -> str:
    if field_name == "env" and key:
        return (
            f"Replace the value with ${{{key}}} in the file and import again; "
            f"RACT then passes {key} from your environment once it is declared"
        )
    if field_name == "headers":
        return (
            "RACT does not fill a header from your environment, so remove the "
            "header from the file, import again and add it by hand"
        )
    return (
        "RACT cannot take this value from your environment; remove it from "
        "the file and import again"
    )


def _refusal(field_name: str, why: str, key: str | None = None) -> str:
    where = f"{field_name} {visible(key[:64])}" if key else field_name
    return (
        f"it holds a value that looks like a secret in its {where} ({why}); "
        f"the value is not shown. {_secret_advice(field_name, key)}"
    )


def _secret_refusal(raw: dict[str, Any]) -> str | None:
    """Why *raw* holds a value that looks like a secret, by name or by pattern.

    It cannot catch every secret: a value with no telling name or shape
    passes.
    """
    for field_name in ("env", "headers"):
        mapping = raw.get(field_name)
        if not isinstance(mapping, dict):
            continue
        for key, item in mapping.items():
            if not isinstance(key, str) or not isinstance(item, str):
                continue
            if field_name == "headers":
                if not key.isascii():
                    return _refusal(field_name, "a header name that is not ASCII", key)
                if key.strip().lower() in _CREDENTIAL_HEADERS:
                    return _refusal(field_name, "a credential header", key)
            if _literal(item) and secret_name(key):
                return _refusal(field_name, "by its name", key)
            if _pair_refused(item):
                return _refusal(field_name, "a name=value pair by its name", key)
            names = _pattern_names(
                item, f'{key}="{item}"', f"{key}={item}", f"{key}: {item}"
            )
            if names:
                return _refusal(field_name, ", ".join(sorted(names)), key)
    args = raw.get("args")
    if isinstance(args, list):
        why = _arg_refusal([a for a in args if isinstance(a, str)])
        if why:
            return _refusal("args", why)
    url = raw.get("url")
    if isinstance(url, str):
        from urllib.parse import urlsplit  # noqa: PLC0415

        try:
            parts = urlsplit(url)
            userinfo = parts.username is not None or parts.password is not None
            query = bool(parts.query)
            fragment = bool(parts.fragment) or "#" in url
        except ValueError:
            userinfo = query = fragment = False
        if userinfo or "@" in url.partition("?")[0].partition("#")[0]:
            return _refusal("url", "a user part")
        if query:
            return _refusal("url", "a query string")
        if fragment:
            return _refusal("url", "a fragment")
    for field_name in ("command", "cwd", "url"):
        value = raw.get(field_name)
        if isinstance(value, str):
            names = _pattern_names(value)
            if names:
                return _refusal(field_name, ", ".join(sorted(names)))
            if field_name != "url" and _pair_refused(value):
                return _refusal(field_name, "a name=value pair by its name")
    return None


def _host(url: str) -> str | None:
    from urllib.parse import urlsplit  # noqa: PLC0415

    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _address_refusal(url: Any) -> str | None:
    """Why an sse address is refused: only http or https with a host."""
    from urllib.parse import urlsplit  # noqa: PLC0415

    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        host = parts.hostname if parts else None
    except ValueError:
        parts, host = None, None
    if parts is None or parts.scheme.lower() not in ("http", "https") or not host:
        return "its address is not an http or https address with a host"
    return None


def map_entry(name: Any, raw: Any) -> Entry:
    """One editor entry as an ``mcp_servers`` mapping, or refused with the reason."""
    shown = visible(str(name)[:64])
    if not isinstance(name, str) or not _SERVER_NAME.match(name):
        return Entry(
            shown,
            reason="the server name is not a plain name (letters, digits, "
            "dot, dash and underscore, up to 64)",
        )
    if not isinstance(raw, dict):
        return Entry(name, reason="the entry is not an object")
    unknown = sorted(visible(str(k)[:64]) for k in set(raw) - _ENTRY_KEYS)
    if unknown:
        return Entry(
            name, reason=f"it has keys RACT does not read: {', '.join(unknown)}"
        )
    for _where, text in _strings(raw, "entry"):
        if _hidden(text):
            return Entry(name, reason="it has a control or invisible character")
    kind = raw.get("type")
    if kind is None:
        if "url" in raw:
            return Entry(
                name,
                reason="it has an address but no type; RACT takes an address "
                "only as type sse, so set that if the server speaks sse",
            )
        kind = "stdio"
    if kind not in ("stdio", "sse"):
        return Entry(
            name,
            reason=f"its type {visible(str(kind)[:32])} is not stdio or sse, "
            "the two RACT starts",
        )
    refusal = _secret_refusal(raw)
    if refusal is None and kind == "sse":
        refusal = _address_refusal(raw.get("url"))
    if refusal:
        return Entry(name, reason=refusal)

    env_names: list[str] = []
    env: Any = raw.get("env")
    if isinstance(env, dict):
        literal: dict[str, Any] = {}
        for key, value in env.items():
            match = _REFERENCE.match(value) if isinstance(value, str) else None
            if match and match.group(1) == key:
                why = env_name_refusal(key)
                if why:
                    return Entry(name, reason=f"its env is refused: {why}")
                env_names.append(key)
                continue
            if isinstance(value, str) and "${" in value:
                return Entry(
                    name,
                    reason=f"its env {visible(str(key)[:64])} uses ${{...}}, "
                    "which RACT does not expand",
                )
            literal[key] = value
        env = literal
    for field_name in ("command", "args", "cwd", "url", "headers"):
        for _where, text in _strings(raw.get(field_name), field_name):
            if "${" in text:
                return Entry(
                    name,
                    reason=f"its {field_name} uses ${{...}}, which RACT does "
                    "not expand",
                )

    mapping: dict[str, Any] = {"transport": kind}
    order: tuple[str, ...] = ()
    if kind == "stdio":
        order = ("command", "args", "env", "cwd")
    order += ("url", "headers", "timeout")
    for key in order:
        value = env if key == "env" else raw.get(key)
        if key not in raw or value in ({}, []):
            continue
        mapping[key] = value
    spec, why = check_mcp_server(mapping)
    if why or spec is None:
        return Entry(name, reason=why or "the entry is refused")

    declaration: dict[str, Any] = {}
    if kind == "stdio":
        declaration["executes"] = True
        if env_names:
            declaration["env"] = list(env_names)
    else:
        host = _host(str(mapping["url"]))
        if host:
            declaration["network"] = [host]
    _spec, why = check_mcp_server({**mapping, "permissions": declaration})
    if why:
        return Entry(name, reason=f"a minimal declaration is refused: {why}")
    return Entry(
        name, mapping=mapping, env_names=tuple(env_names), declaration=declaration
    )


# ---------------------------------------------------------------- ract.yaml


def read_config(config: Path) -> tuple[bytes, str, dict[str, Any]]:
    """ract.yaml's bytes, text and data, or ImportRefused when it is not edited."""
    from ract.trust import MAX_CONFIG_BYTES  # noqa: PLC0415

    shown = visible(config.name)
    try:
        raw = read_untrusted(config, max_bytes=MAX_CONFIG_BYTES)
    except UntrustedFileRefused as exc:
        raise ImportRefused(f"{shown} is not edited: it {exc.reason}") from None
    if raw is None:
        raise ImportRefused(f"{shown} is not edited: it does not exist")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ImportRefused(f"{shown} is not edited: it is not UTF-8 text") from None
    try:
        data = parse("yaml-definition", text)
    except Unparsed as exc:
        raise ImportRefused(f"{shown} is not edited: {visible(exc.reason)}") from None
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ImportRefused(f"{shown} is not edited: its top level is not a mapping")
    section = data.get("mcp_servers")
    if section is not None and not isinstance(section, dict):
        raise ImportRefused(f"{shown} is not edited: mcp_servers is not a mapping")
    return raw, text, data


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return json.dumps(value)
    return json.dumps(str(value), ensure_ascii=False)


def _key(key: str, plain: bool) -> str:
    return key if plain and key in _PLAIN_KEYS else json.dumps(key, ensure_ascii=False)


def _mapping_lines(
    value: dict[str, Any], level: int, nl: str, plain: bool
) -> list[str]:
    pad = " " * level
    lines: list[str] = []
    for key, item in value.items():
        shown = _key(key, plain)
        if isinstance(item, dict):
            if not item:
                lines.append(f"{pad}{shown}: {{}}{nl}")
                continue
            lines.append(f"{pad}{shown}:{nl}")
            # The keys of env and headers are names from the file: quoted.
            inner_plain = key not in ("env", "headers")
            lines += _mapping_lines(item, level + _INDENT_STEP, nl, inner_plain)
        elif isinstance(item, list):
            if not item:
                lines.append(f"{pad}{shown}: []{nl}")
                continue
            lines.append(f"{pad}{shown}:{nl}")
            inner = " " * (level + _INDENT_STEP)
            lines += [f"{inner}- {_scalar(word)}{nl}" for word in item]
        else:
            lines.append(f"{pad}{shown}: {_scalar(item)}{nl}")
    return lines


def render(
    name: str, mapping: dict[str, Any], indent: int, nl: str = "\n"
) -> list[str]:
    """The lines of one ``mcp_servers`` entry at *indent*; every name is quoted."""
    head = f"{' ' * indent}{json.dumps(name, ensure_ascii=False)}:{nl}"
    return [head, *_mapping_lines(mapping, indent + _INDENT_STEP, nl, True)]


def _split_lines(text: str) -> list[str]:
    return re.findall(r"[^\n]*\n|[^\n]+\Z", text)


def _content(line: str) -> bool:
    body = line.strip()
    return bool(body) and not body.startswith("#")


def _key_of(line: str, indent: int) -> str | None:
    match = _KEY_LINE.match(line[indent:])
    if match is None:
        return None
    if match.group("dq") is not None:
        try:
            return str(json.loads(f'"{match.group("dq")}"'))
        except ValueError:
            return None
    if match.group("sq") is not None:
        return match.group("sq").replace("''", "'")
    return match.group("plain")


@dataclass
class _Section:
    """Where the ``mcp_servers`` section sits in the text."""

    header: int | None  # line index of ``mcp_servers:``; None when absent
    indent: int = _INDENT_STEP
    insert_at: int = 0
    spans: dict[str, tuple[int, int]] = field(default_factory=dict)
    empty_token: str | None = None  # ``{}``, ``null`` or ``~`` to remove


def locate(lines: list[str], data: dict[str, Any]) -> _Section:
    """Find the section and each server's lines, or ImportRefused."""
    reformat = ImportRefused(
        "the mcp_servers section is not in a form RACT can add to without "
        "reformatting ract.yaml, so nothing is written; add the block by hand"
    )
    heads = [n for n, line in enumerate(lines) if _HEAD.match(line)]
    if "mcp_servers" not in data:
        if heads:
            raise reformat
        return _Section(header=None, insert_at=len(lines))
    if len(heads) != 1:
        raise reformat
    header = heads[0]
    head = _HEAD.match(lines[header])
    assert head is not None
    rest = head.group("rest")
    section = _Section(header=header, insert_at=header + 1)
    empty = _EMPTY_VALUE.match(rest)
    if empty:
        section.empty_token = empty.group("token")
        if data["mcp_servers"]:
            raise reformat
        return section
    if rest.strip() and not rest.strip().startswith("#"):
        raise reformat
    end = header + 1
    while end < len(lines):
        line = lines[end]
        if line.strip() == "" or line[0] in " \t#":
            end += 1
            continue
        break
    body = [
        n for n in range(header + 1, end) if lines[n][0] == " " and _content(lines[n])
    ]
    if any(lines[n][0] == "\t" and _content(lines[n]) for n in range(header + 1, end)):
        raise reformat
    if not body:
        if data["mcp_servers"]:
            raise reformat
        return section
    first = lines[body[0]]
    indent = len(first) - len(first.lstrip(" "))
    if first[indent] == "\t" or first[indent:].startswith("- "):
        raise reformat
    keys: list[tuple[int, str]] = []
    for n in body:
        line = lines[n]
        depth = len(line) - len(line.lstrip(" "))
        if depth < indent:
            raise reformat
        if depth == indent:
            name = _key_of(line, indent)
            if name is None:
                raise reformat
            keys.append((n, name))
    names = [name for _n, name in keys]
    expected = data["mcp_servers"] or {}
    if len(set(names)) != len(names) or set(names) != {str(k) for k in expected}:
        raise reformat
    if not all(isinstance(k, str) for k in expected):
        raise reformat
    for position, (start, name) in enumerate(keys):
        stop = keys[position + 1][0] if position + 1 < len(keys) else body[-1] + 1
        last = max(n for n in body if start <= n < stop)
        section.spans[name] = (start, last + 1)
    section.indent = indent
    section.insert_at = body[-1] + 1
    return section


def edited_text(
    text: str, data: dict[str, Any], writes: list[tuple[str, dict[str, Any]]]
) -> str:
    """ract.yaml with *writes* placed in its ``mcp_servers`` section.

    Every other byte stays. Raises ImportRefused when the section cannot
    be found as one plain block, or when the result does not parse back
    to exactly the old config with these servers set.
    """
    from ract.trust import MAX_CONFIG_BYTES  # noqa: PLC0415

    lines = _split_lines(text)
    nl = "\r\n" if "\r\n" in text else "\n"
    section = locate(lines, data)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += nl
    replaced: dict[int, list[str]] = {}
    dropped: set[int] = set()
    added: list[str] = []
    for name, mapping in writes:
        block = render(name, mapping, section.indent, nl)
        if name in section.spans:
            start, stop = section.spans[name]
            replaced[start] = block
            dropped.update(range(start + 1, stop))
        else:
            added += block
    out: list[str] = []
    for n, line in enumerate(lines):
        if n == section.header and section.empty_token is not None:
            line = line.replace(section.empty_token, "", 1)
            line = re.sub(r"[ \t]+(\r?\n)?$", lambda m: m.group(1) or "", line)
            if not line.endswith("\n"):
                line += nl
        if n == section.insert_at:
            out += added
            added = []
        if n in dropped:
            continue
        out += replaced.get(n, [line])
    if section.header is None:
        out.append(f"mcp_servers:{nl}")
    out += added
    result = "".join(out)

    expected = copy.deepcopy(data)
    servers = dict(expected.get("mcp_servers") or {})
    for name, mapping in writes:
        servers[name] = mapping
    expected["mcp_servers"] = servers
    try:
        back = parse("yaml-definition", result)
    except Unparsed:
        back = None
    if back != expected:
        raise ImportRefused(
            "RACT cannot add this without reformatting ract.yaml, so nothing "
            "is written; add the block by hand"
        )
    if len(result.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ImportRefused(
            f"ract.yaml would pass the {MAX_CONFIG_BYTES} bytes RACT reads, so "
            "nothing is written"
        )
    return result


# ---------------------------------------------------------------- the command


def _say(stream: IO[str], text: str, *, indent: str = "", hang: str = "") -> None:
    """*text* wrapped to the terminal (40 to 80 columns)."""
    from ract.tui import terminal_width  # noqa: PLC0415

    wrapped = textwrap.fill(
        text,
        width=terminal_width(),
        initial_indent=indent,
        subsequent_indent=hang or indent,
        break_on_hyphens=False,
    )
    print(wrapped, file=stream, flush=True)


def _answer(ask: Ask, prompt: str) -> str:
    try:
        return str(ask(prompt)).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


_KEY_VALUE = re.compile(
    r"^(?P<head>\s*(?:-\s+)?(?P<q>[\"']?)(?P<key>[^\"'#:\s][^\"'#:]*?)(?P=q)\s*:\s+)"
    r"(?P<value>\S.*)$"
)


def _shown(text: str) -> str:
    """Text from a file as the diff shows it: secrets masked, hidden characters escaped.

    The value of a ``key: value`` line whose key passes the name rule, or
    is a credential header, is masked whatever it looks like; then the
    secret patterns of ``ract.redaction`` run on the whole line.
    """
    match = _KEY_VALUE.match(text)
    if match:
        key = match.group("key").strip()
        if secret_name(key) or key.lower() in _CREDENTIAL_HEADERS:
            text = f"{match.group('head')}[redacted]"
    return visible(redact(text))


def _show_lines(out: IO[str], mark: str, lines: list[str]) -> None:
    for line in lines:
        print(f"{mark} {_shown(line.rstrip(chr(13) + chr(10)))}", file=out)


def run_import(
    config: Path,
    source: Path,
    *,
    interactive: bool,
    ask: Ask | None = None,
    out: IO[str] | None = None,
    err: IO[str] | None = None,
) -> int:
    """Show the diff of *source* against ract.yaml; write it only when confirmed.

    0 when written or when the operator said no; 1 when it is refused,
    headless, or nothing can be imported.
    """
    out = out or sys.stdout
    err = err or sys.stderr
    if ask is None:
        # The default question goes through the shared console gate, so a
        # process that carries the run marker is never read from.
        from ract.terminal_gate import read_consent_line

        ask = read_consent_line
    config = Path(config)
    source = Path(source)
    try:
        key, raw_entries, ignored = read_editor_file(source, config.resolve().parent)
        before, text, data = read_config(config)
    except ImportRefused as exc:
        _say(err, f"[ract] {exc.reason}")
        return 1

    existing = data.get("mcp_servers") or {}
    entries = [map_entry(name, raw) for name, raw in raw_entries]
    for entry in entries:
        entry.replaces = entry.mapping is not None and entry.name in existing
    try:
        lines = _split_lines(text)
        section = locate(lines, data)
    except ImportRefused as exc:
        _say(err, f"[ract] {exc.reason}")
        return 1

    print(
        f"Import from {visible(source.name)} ({key}, the {FORMATS[key]} "
        f"format) into {visible(config.name)}:",
        file=out,
    )
    if ignored:
        _say(out, f"not read: the top-level keys {', '.join(ignored)}", indent="  ")
    for entry in entries:
        if entry.mapping is None:
            _say(
                out,
                f"{visible(entry.name)} is refused: {visible(entry.reason)}",
                indent="! ",
                hang="  ",
            )
            continue
        block = render(entry.name, entry.mapping, section.indent)
        if entry.replaces:
            print(
                f"~ {visible(entry.name)} replaces the server of that name",
                file=out,
            )
            start, stop = section.spans[entry.name]
            _show_lines(out, "-", lines[start:stop])
        else:
            print(f"+ {visible(entry.name)} is new", file=out)
        _show_lines(out, "+", block)
        _say(
            out,
            f"{visible(entry.name)} declares no permissions, so RACT does not start it",
            indent="  ",
        )
        if entry.env_names:
            _say(
                out,
                f"it uses {', '.join(entry.env_names)} from your environment "
                "once declared",
                indent="  ",
            )

    usable = [entry for entry in entries if entry.mapping is not None]
    if not usable:
        _say(err, "[ract] nothing written: no entry can be imported.")
        return 1
    if not interactive:
        _say(
            err,
            f"[ract] nothing written: changing {config.name} needs a person at "
            "a terminal to confirm, and an import is never written headless. "
            "Run it again at a terminal.",
        )
        return 1

    chosen: list[Entry] = []
    for entry in usable:
        if entry.replaces:
            _say(
                err,
                f"Type {entry.name} to replace the server of that name, or "
                "press Enter to keep it.",
            )
            typed = _answer(ask, f"Replace {entry.name}? Type its name: ")
            if typed != entry.name:
                _say(err, f"[ract] kept the existing server {entry.name}.")
                continue
        chosen.append(entry)
    if not chosen:
        _say(err, "[ract] nothing written: nothing is left to import.")
        return 1

    _say(
        err,
        "Without a permissions declaration RACT does not start a server. "
        "A minimal one says only this:",
    )
    for entry in chosen:
        summary = json.dumps(entry.declaration)
        _say(err, f"  {entry.name}: {summary}")
    declare = _answer(ask, "Add it? [y/N]: ").lower() in ("y", "yes")

    writes: list[tuple[str, dict[str, Any]]] = []
    for entry in chosen:
        assert entry.mapping is not None
        mapping = dict(entry.mapping)
        if declare:
            mapping["permissions"] = entry.declaration
        writes.append((entry.name, mapping))
    try:
        result = edited_text(text, data, writes)
    except ImportRefused as exc:
        _say(err, f"[ract] {exc.reason}")
        return 1

    names = ", ".join(name for name, _m in writes)
    # What is confirmed is exactly what is written: the final blocks.
    print(f"To be written to {visible(config.name)}:", file=out)
    if section.header is None:
        _show_lines(out, "+", ["mcp_servers:"])
    for name, mapping in writes:
        _show_lines(out, "+", render(name, mapping, section.indent))
    answer = _answer(ask, f"Write these to {config.name}? [y/N]: ")
    if answer.lower() not in ("y", "yes"):
        _say(err, "[ract] nothing written.")
        return 0
    try:
        now = read_untrusted(config, max_bytes=len(before) + 1)
    except UntrustedFileRefused:
        now = None
    if now != before:
        _say(
            err,
            f"[ract] nothing written: {config.name} changed after the diff was "
            "shown. Run the import again.",
        )
        return 1
    write_atomic(config, result.encode("utf-8"))

    from ract import trust  # noqa: PLC0415

    _loaded, refusal = trust.load_config_file(config)
    if refusal:
        _say(err, f"[ract] wrote {config.name}, but it is not read back: {refusal}")
        return 1
    root = config.resolve().parent
    _say(
        err,
        f"[ract] wrote {names} to {config.name}. They are untrusted, with "
        "the rest of this repository's MCP servers, until you run "
        f"`{trust.trust_hint(root, config)}`. Until then a run at a "
        "terminal asks before it starts them, and a run without one skips "
        "them unless it is given --trust-project.",
    )
    if not declare:
        _say(
            err,
            "They declare no permissions, so RACT does not start them even "
            "then. Add a permissions block to each first.",
        )
    return 0


__all__ = [
    "FORMATS",
    "MAX_IMPORT_BYTES",
    "MAX_IMPORT_SERVERS",
    "Entry",
    "ImportRefused",
    "edited_text",
    "locate",
    "map_entry",
    "read_config",
    "read_editor_file",
    "render",
    "run_import",
]
