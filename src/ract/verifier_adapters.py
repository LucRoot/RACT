"""Verifier adapters: an outside checking tool run as a ship gate, described by data (v0.7 WP7, V7-26).

An adapter is a definition, never code. The schema is closed: ``name``, ``kind``, ``source``
(informational, never fetched), ``license`` (the license id as the definition declares it; a label RACT does not check), ``version_probe``
(an argv), ``run`` (an argv template whose placeholders are ``{project}``, the project root, and
``{empty_file}``, an empty file RACT writes outside the project for that run), ``offline_run`` (the
argv that keeps the tool off the network, for an adapter whose network need is ``optional``),
``network`` (``none``, ``optional`` or ``required``), ``offline_data`` (where the tool keeps its
local database, and how old it may be), ``output`` (``json``) and ``map``: a table from places in
the tool's JSON to the fields of a finding (``ract.finding/1``), with a severity table.

The tool's output is hostile evidence: it is capped in bytes, parsed in a bounded child process,
refused past a nesting depth and a node count, and every string from it is cleaned before a finding
or a screen holds it. Nothing in it is evaluated. Severity is the adapter table's level; a label
the table does not know is graded at the definition's ``fail_at``
level, with a note.

Built-in definitions ship as package data in ``ract/verifier_definitions``; this build ships the
contract-test fixture and two definitions for third-party tools. A definition in a repository
(``.ract/verifiers/*.yaml``) is a trust item of kind ``adapter``, hashed byte for byte: it is
used only once the repository is trusted.
An adapter runs only when its tool is on ``PATH`` (a tool that is missing is ``not_run``); RACT
never installs a tool and never downloads a database. An adapter that needs the network runs only
with ``--allow-network <adapter>``, and ``--no-network`` wins over that flag.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ract.ship_finding import SEVERITIES, Finding

# ------------------------------------------------------------------ limits

MAX_DEFINITION_BYTES = 16 * 1024
MAX_OUTPUT_BYTES = 1024 * 1024
MAX_DEPTH = 32
MAX_NODES = 200_000
MAX_FINDINGS = 1000
MAX_TEXT = 200
VERSION_SECONDS = 20.0
RUN_SECONDS = 300.0
_MAX_ARGV = 32
_MAX_ARG_CHARS = 256
_MAX_POINTER_SEGMENTS = 16
_MAX_SEVERITY_LABELS = 64
_MAX_SNAPSHOT_ENTRIES = 1000

REPOSITORY_FOLDER = (".ract", "verifiers")
PLACEHOLDER = "{project}"
# An empty file RACT writes in a new folder outside the project just before the tool starts and
# removes once it has exited: a definition can point a tool's own config option at it, so the
# tool never reads a config file the repository planted.
EMPTY_FILE = "{empty_file}"
PLACEHOLDERS: tuple[str, ...] = (PLACEHOLDER, EMPTY_FILE)
KINDS: tuple[str, ...] = ("dependency", "package", "workflow", "secrets", "other")
NETWORK_NEEDS: tuple[str, ...] = ("none", "optional", "required")
OUTPUT_FORMATS: tuple[str, ...] = ("json",)

_TOP_REQUIRED = frozenset(
    {
        "name",
        "kind",
        "source",
        "license",
        "version_probe",
        "run",
        "network",
        "output",
        "map",
    }
)
_TOP_KEYS = _TOP_REQUIRED | {"offline_run", "offline_data"}
_OFFLINE_KEYS = frozenset({"path", "max_age_days"})
_MAP_REQUIRED = frozenset({"findings", "id", "severity", "severities"})
_MAP_KEYS = _MAP_REQUIRED | {
    "category",
    "file",
    "line",
    "remediation",
    "fail_at",
    "incomplete",
}
_FIELD_KEYS = ("id", "severity", "category", "file", "line", "remediation")

_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_TOOL = re.compile(r"^[A-Za-z0-9_+][A-Za-z0-9._+-]{0,63}$")
_LICENSE = re.compile(r"^[A-Za-z0-9.+() -]{1,64}$")
_SEGMENT = re.compile(r"^(?:[A-Za-z0-9_.@$-]{1,64}|\*)$")
# Variables an offline_data path may start with; nothing else is expanded.
_PATH_VARIABLES = (
    "HOME",
    "USERPROFILE",
    "LOCALAPPDATA",
    "APPDATA",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
)
# Windows runs a batch file through the command shell, which reads its arguments again.
_REFUSED_SUFFIXES = (".bat", ".cmd")
# A tool that runs whatever its arguments say is not a checking tool: an adapter naming
# one could run any code. Matched without case, with or without .exe and a version.
INTERPRETERS = frozenset(
    "python python3 py pythonw node deno bun ruby perl php lua sh bash zsh dash fish "
    "cmd powershell pwsh wscript cscript mshta env sudo".split()
)
# Windows device names: a path holding one opens a device, not a file.
_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"COM{n}" for n in range(10)]
    + [f"LPT{n}" for n in range(10)]
    # Windows also opens the ports for the superscript digits one to three.
    + [f"{port}{digit}" for port in ("COM", "LPT") for digit in "\u00b9\u00b2\u00b3"]
)
# What the doctor and the trust prompt say about a repository adapter.
NOT_PROBED = "not probed: a repository adapter runs only with --allow-commands"
# The trust prompt indents an item's extra lines by six columns; 34 more fit 40.
_TRUST_LINE = 34


class AdapterError(ValueError):
    """A definition was refused. The message names the key or the rule, in plain words."""


# ------------------------------------------------------------------ the schema


@dataclass(frozen=True)
class Pointer:
    """A place in the tool's JSON: ``/a/0/b``; ``*`` walks a list; each ``^`` starts one list up."""

    text: str
    up: int
    segments: tuple[str, ...]

    def resolve(self, item: Any, ancestors: tuple[Any, ...]) -> Any:
        """The value at this place, or None when the path is not there."""
        if self.up:
            if self.up > len(ancestors):
                return None
            node = ancestors[-self.up]
        else:
            node = item
        for segment in self.segments:
            if isinstance(node, dict):
                node = node.get(segment)
            elif isinstance(node, list) and segment.isdigit():
                index = int(segment)
                node = node[index] if index < len(node) else None
            else:
                return None
            if node is None:
                return None
        return node


@dataclass(frozen=True)
class FieldMap:
    findings: Pointer
    fields: Mapping[str, Pointer]
    # Keyed by the label in lower case: labels are matched without case.
    severities: Mapping[str, str]
    fail_at: str
    # Where the tool lists what it could not read (from the output's top). A non-empty list,
    # or anything there that is not a list, or nothing there, keeps the gate from a pass.
    incomplete: Pointer | None = None

    def grade(self, label: str) -> tuple[str, bool]:
        """The level for *label*, and whether the label was unknown.

        An unknown label is graded at ``fail_at``: a label the table does not
        know never lowers a finding below the level that fails the gate.
        """
        level = self.severities.get(label.casefold())
        if level is None:
            return self.fail_at, True
        return level, False


@dataclass(frozen=True)
class Adapter:
    name: str
    kind: str
    source: str
    license: str
    version_probe: tuple[str, ...]
    run: tuple[str, ...]
    offline_run: tuple[str, ...]
    network: str
    offline_path: str | None
    offline_max_days: int | None
    field_map: FieldMap
    origin: str
    digest: str

    @property
    def tool(self) -> str:
        return self.run[0]

    def summary(self) -> str:
        """The trust item's own line: the network need and the license."""
        return f"(network {self.network}; license {self.license})"

    def trust_lines(self) -> tuple[str, ...]:
        """Everything the adapter runs or looks at, for the trust prompt, 34 columns wide.

        Every argv (run, version_probe, offline_run), the local database path
        and its age limit, and the level that fails the gate. The lines are
        shown escaped by the trust prompt; the item's digest covers the file's
        bytes, so these lines cannot differ from what runs.
        """
        from ract.ship_cli import _wrap

        parts = [
            ("run", " ".join(self.run)),
            ("version_probe", " ".join(self.version_probe)),
        ]
        if self.offline_run:
            parts.append(("offline_run", " ".join(self.offline_run)))
        if self.offline_path is not None:
            parts.append(
                (
                    "offline_data",
                    f"{self.offline_path} (at most {self.offline_max_days} days old)",
                )
            )
        parts.append(("fail_at", self.field_map.fail_at))
        parts.append(
            (
                "note:",
                "a command the repository chose; it runs only with --allow-commands",
            )
        )
        lines: list[str] = []
        for label, text in parts:
            lines.extend(_wrap(f"{label} {text}", _TRUST_LINE))
        return tuple(lines)


def _plain(value: Any, where: str, *, cap: int = _MAX_ARG_CHARS) -> str:
    """A definition string: no control, direction, tag or other hidden character."""
    from ract import hidden_text

    if not isinstance(value, str) or not value:
        raise AdapterError(f"{where} must be a non-empty string")
    if len(value) > cap:
        raise AdapterError(f"{where} is longer than {cap} characters")
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in value):
        raise AdapterError(f"{where} holds a control character")
    if hidden_text.first_hidden(value) is not None:
        raise AdapterError(f"{where} holds a hidden character")
    return value


def _closed(
    mapping: dict[Any, Any], keys: frozenset[str], required: frozenset[str], where: str
) -> None:
    unknown = sorted(str(k) for k in mapping if k not in keys)
    if unknown:
        raise AdapterError(f"{where}: unknown key {', '.join(unknown)}")
    missing = sorted(k for k in required if k not in mapping)
    if missing:
        raise AdapterError(f"{where}: missing key {', '.join(missing)}")


def _argv(value: Any, where: str, *, placeholder: bool) -> tuple[str, ...]:
    if isinstance(value, str):
        raise AdapterError(f"{where} must be an argv list of words, never a string")
    if not isinstance(value, list) or not value or len(value) > _MAX_ARGV:
        raise AdapterError(f"{where} must be a list of 1 to {_MAX_ARGV} words")
    words = tuple(_plain(part, f"{where} word {n}") for n, part in enumerate(value, 1))
    if not _TOOL.fullmatch(words[0]):
        raise AdapterError(
            f"{where}: the first word must be a tool name found on PATH, never a path"
        )
    if is_interpreter(words[0]):
        raise AdapterError(
            f"{where}: {words[0]} is an interpreter or shell, which runs whatever its "
            "arguments say; an adapter names the checking tool itself"
        )
    for word in words:
        rest = word
        if placeholder:
            for name in PLACEHOLDERS:
                rest = rest.replace(name, "")
        if "{" in rest or "}" in rest:
            allowed = (
                f"the placeholders are {' and '.join(PLACEHOLDERS)}"
                if placeholder
                else ""
            )
            raise AdapterError(
                f"{where}: braces are not allowed"
                + (f" ({allowed})" if allowed else "")
            )
    return words


def is_interpreter(tool: str) -> bool:
    """True for an interpreter or shell name, any case, with or without .exe or a version."""
    name = tool.casefold()
    if name.endswith(".exe"):
        name = name[:-4]
    return name in INTERPRETERS or re.sub(r"[0-9.]+$", "", name) in INTERPRETERS


def _pointer(value: Any, where: str, *, wildcards: bool) -> Pointer:
    text = _plain(value, where, cap=_MAX_ARG_CHARS)
    up = len(text) - len(text.lstrip("^"))
    if up and wildcards:
        raise AdapterError(f"{where}: the findings place cannot start with ^")
    rest = text[up:]
    if rest == "":
        return Pointer(text, up, ())
    if not rest.startswith("/"):
        raise AdapterError(f"{where} must start with / (for example /results)")
    segments = tuple(rest[1:].split("/"))
    if len(segments) > _MAX_POINTER_SEGMENTS:
        raise AdapterError(f"{where} has more than {_MAX_POINTER_SEGMENTS} parts")
    for segment in segments:
        if not _SEGMENT.fullmatch(segment):
            raise AdapterError(f"{where}: the part {segment!r} is not a plain name")
        if segment == "*" and not wildcards:
            raise AdapterError(f"{where}: * is allowed only in the findings place")
    return Pointer(text, up, segments)


def _field_map(raw: Any) -> FieldMap:
    if not isinstance(raw, dict):
        raise AdapterError("map must be a mapping")
    _closed(raw, _MAP_KEYS, _MAP_REQUIRED, "map")
    findings = _pointer(raw["findings"], "map.findings", wildcards=True)
    fields_: dict[str, Pointer] = {}
    for key in _FIELD_KEYS:
        if key in raw:
            fields_[key] = _pointer(raw[key], f"map.{key}", wildcards=False)
    table = raw["severities"]
    if not isinstance(table, dict) or not table:
        raise AdapterError("map.severities must be a non-empty mapping")
    if len(table) > _MAX_SEVERITY_LABELS:
        raise AdapterError(
            f"map.severities has more than {_MAX_SEVERITY_LABELS} labels"
        )
    severities: dict[str, str] = {}
    for label, level in table.items():
        label_text = _plain(str(label), "map.severities label", cap=64)
        if level not in SEVERITIES:
            raise AdapterError(
                f"map.severities maps {label_text!r} to {level!r}; "
                f"a level is one of {', '.join(SEVERITIES)}"
            )
        key = label_text.casefold()
        if severities.get(key, level) != level:
            raise AdapterError(
                f"map.severities gives {label_text!r} two levels "
                "(labels are matched without case)"
            )
        severities[key] = level
    fail_at = raw.get("fail_at", "medium")
    if fail_at not in SEVERITIES:
        raise AdapterError(f"map.fail_at must be one of {', '.join(SEVERITIES)}")
    incomplete: Pointer | None = None
    if "incomplete" in raw:
        incomplete = _pointer(raw["incomplete"], "map.incomplete", wildcards=False)
        if incomplete.up:
            raise AdapterError(
                "map.incomplete is read from the output's top; ^ is not allowed"
            )
    return FieldMap(findings, fields_, severities, fail_at, incomplete)


def parse_definition(data: bytes, origin: str, *, packaged: bool = False) -> Adapter:
    """One adapter definition, checked against the closed schema; AdapterError when refused.

    The bytes are capped before anything is parsed. A repository's definition is parsed in a
    bounded child process (the loader the repository config uses); a definition shipped in
    the package (*packaged*, covered by the source digest) is parsed in this process.
    """
    from ract.bounded_parse import Unparsed, parse

    if len(data) > MAX_DEFINITION_BYTES:
        raise AdapterError(f"the definition is over {MAX_DEFINITION_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AdapterError("the definition is not UTF-8") from None
    try:
        if packaged:
            import yaml

            from ract.bounded_parse import unique_key_loader

            raw = yaml.load(text, Loader=unique_key_loader())  # noqa: S506 -- a SafeLoader subclass
        else:
            raw = parse("yaml-definition", text)
    except Unparsed as exc:
        raise AdapterError(
            f"the definition is not readable YAML: {exc.reason}"
        ) from None
    except Exception as exc:  # noqa: BLE001 -- a packaged file that is not YAML is refused in words
        from ract.bounded_parse import DuplicateKey

        why = str(exc) if isinstance(exc, DuplicateKey) else type(exc).__name__
        raise AdapterError(f"the definition is not readable YAML: {why}") from None
    if not isinstance(raw, dict):
        raise AdapterError("the definition must be one YAML mapping")
    _closed(raw, _TOP_KEYS, _TOP_REQUIRED, "the definition")
    name = raw["name"]
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise AdapterError(
            "name must be 1 to 48 lower-case letters, digits or dashes, "
            "starting with a letter or digit"
        )
    kind = raw["kind"]
    if kind not in KINDS:
        raise AdapterError(f"kind must be one of {', '.join(KINDS)}")
    source = _plain(raw["source"], "source", cap=300)
    license_id = _plain(raw["license"], "license", cap=64)
    if not _LICENSE.fullmatch(license_id):
        raise AdapterError("license must be a license id (letters, digits, . + - ( ))")
    network = raw["network"]
    if network not in NETWORK_NEEDS:
        raise AdapterError(f"network must be one of {', '.join(NETWORK_NEEDS)}")
    if raw["output"] not in OUTPUT_FORMATS:
        raise AdapterError(f"output must be one of {', '.join(OUTPUT_FORMATS)}")
    probe = _argv(raw["version_probe"], "version_probe", placeholder=False)
    run = _argv(raw["run"], "run", placeholder=True)
    offline_run: tuple[str, ...] = ()
    if "offline_run" in raw:
        if network != "optional":
            raise AdapterError(
                "offline_run is for an adapter whose network need is optional"
            )
        offline_run = _argv(raw["offline_run"], "offline_run", placeholder=True)
    elif network == "optional":
        raise AdapterError(
            "an adapter whose network need is optional needs offline_run "
            "(the argv that keeps the tool off the network)"
        )
    tools = {probe[0], run[0], *(offline_run[:1])}
    if len(tools) != 1:
        raise AdapterError("version_probe, run and offline_run must name the same tool")
    offline_path: str | None = None
    offline_days: int | None = None
    if "offline_data" in raw:
        offline = raw["offline_data"]
        if not isinstance(offline, dict):
            raise AdapterError("offline_data must be a mapping")
        _closed(offline, _OFFLINE_KEYS, _OFFLINE_KEYS, "offline_data")
        offline_path = _plain(offline["path"], "offline_data.path")
        path_refusal = offline_path_refusal(offline_path)
        if path_refusal is not None:
            raise AdapterError(f"offline_data.path {path_refusal}")
        days = offline["max_age_days"]
        if isinstance(days, bool) or not isinstance(days, int) or not 1 <= days <= 3650:
            raise AdapterError(
                "offline_data.max_age_days must be a whole number of days, 1 to 3650"
            )
        offline_days = days
    return Adapter(
        name=name,
        kind=kind,
        source=source,
        license=license_id,
        version_probe=probe,
        run=run,
        offline_run=offline_run,
        network=network,
        offline_path=offline_path,
        offline_max_days=offline_days,
        field_map=_field_map(raw["map"]),
        origin=origin,
        digest=hashlib.sha256(data).hexdigest(),
    )


# ------------------------------------------------------------------ the loader


@dataclass(frozen=True)
class RepositoryDefinition:
    """One ``.ract/verifiers/*.yaml`` file: its bytes' digest, and the adapter or the refusal."""

    path: str
    digest: str
    adapter: Adapter | None
    refusal: str | None


@dataclass
class AdapterSet:
    """The adapters a check may run: the built-in ones and those of one repository."""

    builtin: dict[str, Adapter] = field(default_factory=dict)
    repository: list[RepositoryDefinition] = field(default_factory=list)

    def lookup(self, name: str) -> tuple[Adapter | None, str]:
        """The adapter named *name*, or None and why not."""
        if name in self.builtin:
            return self.builtin[name], ""
        for definition in self.repository:
            if definition.adapter is not None and definition.adapter.name == name:
                return definition.adapter, ""
        return None, f"no adapter is named {name!r} (built-in or in .ract/verifiers)"

    def all(self) -> list[Adapter]:
        found = list(self.builtin.values())
        found.extend(d.adapter for d in self.repository if d.adapter is not None)
        return found

    def trust_items(self) -> list[Any]:
        """One trust item of kind ``adapter`` per repository definition, covering its bytes."""
        from ract.trust import TrustItem

        items = []
        for definition in self.repository:
            if definition.adapter is None:
                items.append(
                    TrustItem(
                        "adapter",
                        definition.path,
                        f"(refused: {definition.refusal})",
                        refused=True,
                        covers=definition.digest,
                    )
                )
                continue
            items.append(
                TrustItem(
                    "adapter",
                    definition.adapter.name,
                    f"{definition.path} {definition.adapter.summary()}",
                    covers=definition.digest,
                    shown=definition.adapter.trust_lines(),
                )
            )
        return items


def builtin_definitions() -> dict[str, Adapter]:
    """The definitions shipped as package data (``ract/verifier_definitions/*.yaml``).

    Read once per process: the package does not change while it runs.
    """
    if not _BUILTIN:
        _BUILTIN.append(_read_builtin())
    return dict(_BUILTIN[0])


_BUILTIN: list[dict[str, Adapter]] = []


def _read_builtin() -> dict[str, Adapter]:
    from importlib import resources

    found: dict[str, Adapter] = {}
    folder = resources.files("ract") / "verifier_definitions"
    entries = sorted(
        (e for e in folder.iterdir() if e.name.endswith(".yaml")), key=lambda e: e.name
    )
    for entry in entries:
        adapter = parse_definition(
            entry.read_bytes(), f"built-in {entry.name}", packaged=True
        )
        if adapter.name in found:
            raise AdapterError(f"two built-in definitions are named {adapter.name!r}")
        found[adapter.name] = adapter
    return found


def repository_definitions(
    root: Path | str, builtin_names: Iterable[str] = ()
) -> list[RepositoryDefinition]:
    """Every ``.ract/verifiers/*.yaml`` of the repository, each read once, capped, as untrusted."""
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted

    root = Path(root)
    folder = root.joinpath(*REPOSITORY_FOLDER)
    if folder.is_symlink():
        return [
            RepositoryDefinition(
                "/".join(REPOSITORY_FOLDER),
                "",
                None,
                "the folder is a link; it is never read",
            )
        ]
    if not folder.is_dir():
        return []
    taken = set(builtin_names)
    found: list[RepositoryDefinition] = []
    for path in sorted(folder.glob("*.yaml")):
        shown = "/".join((*REPOSITORY_FOLDER, path.name))
        try:
            data = read_untrusted(path, root=root, max_bytes=MAX_DEFINITION_BYTES)
        except UntrustedFileRefused as exc:
            found.append(
                RepositoryDefinition(shown, "", None, f"not read: {exc.reason}")
            )
            continue
        if data is None:
            continue
        digest = hashlib.sha256(data).hexdigest()
        try:
            adapter = parse_definition(data, shown)
        except AdapterError as exc:
            found.append(RepositoryDefinition(shown, digest, None, str(exc)))
            continue
        if adapter.name in taken:
            found.append(
                RepositoryDefinition(
                    shown,
                    digest,
                    None,
                    f"another definition is already named {adapter.name!r}",
                )
            )
            continue
        taken.add(adapter.name)
        found.append(RepositoryDefinition(shown, digest, adapter, None))
    return found


def load_adapters(root: Path | str | None = None) -> AdapterSet:
    """The built-in adapters, and those of *root*'s repository when it is given.

    The caller decides trust: a repository's definitions are used only after its trust items
    (``AdapterSet.trust_items``) are allowed.
    """
    builtin = builtin_definitions()
    repository = repository_definitions(root, builtin) if root is not None else []
    return AdapterSet(builtin=builtin, repository=repository)


# ------------------------------------------------------------------ the output


def _shown(value: Any, cap: int = MAX_TEXT) -> str:
    """A string from the tool, as a finding or a screen holds it: cleaned, one line, capped."""
    from ract.session_events import safe_text

    text = safe_text(str(value)).replace("\n", " ").replace("\t", " ").strip()
    return text if len(text) <= cap else text[:cap] + "... (cut)"


def check_shape(data: Any) -> str | None:
    """Why parsed output is refused (too deep, too many nodes), or None. Walked without recursion."""
    stack: list[tuple[Any, int]] = [(data, 1)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            return f"the output holds more than {MAX_NODES} values"
        if depth > MAX_DEPTH:
            return f"the output is nested deeper than {MAX_DEPTH} levels"
        if isinstance(node, dict):
            stack.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list):
            stack.extend((v, depth + 1) for v in node)
    return None


class MissingPlace(ValueError):
    """The findings place is not in the output, or is not a list there."""


def _items(data: Any, pointer: Pointer) -> list[tuple[Any, tuple[Any, ...]]]:
    """Every value at the findings place, each with the list elements it was reached through.

    The place must be there and be a list at every point it reaches: a tool that printed
    an error object, ``{}`` or ``null`` instead of its report has not reported zero
    findings, so MissingPlace is raised and the gate is not_run.
    """
    current: list[tuple[Any, tuple[Any, ...]]] = [(data, ())]
    for segment in pointer.segments:
        following: list[tuple[Any, tuple[Any, ...]]] = []
        for node, ancestors in current:
            if segment == "*":
                if not isinstance(node, list):
                    raise MissingPlace(segment)
                following.extend((child, (*ancestors, child)) for child in node)
            elif isinstance(node, dict) and segment in node:
                following.append((node[segment], ancestors))
            elif (
                isinstance(node, list)
                and segment.isdigit()
                and int(segment) < len(node)
            ):
                following.append((node[int(segment)], ancestors))
            else:
                raise MissingPlace(segment)
        current = following
    items: list[tuple[Any, tuple[Any, ...]]] = []
    for node, ancestors in current:
        if not isinstance(node, list):
            raise MissingPlace("")
        items.extend((child, ancestors) for child in node)
    return items


@dataclass
class Parsed:
    findings: list[Finding]
    notes: list[str]
    beyond_cap: int = 0
    # Every finding graded, the kept ones and those past the cap: level -> count.
    counts: dict[str, int] = field(default_factory=dict)


def project_relative(value: Any) -> str | None:
    """*value* as a path inside the project, or None when it is not one.

    An absolute path, a drive, a share or device path, a ``..`` part or a colon
    (a Windows stream) is not a project path: the finding keeps no file then.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace(chr(92), "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text):
        return None
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." or ":" in part for part in parts):
        return None
    return "/".join(parts)


def _label(value: Any) -> str:
    if value is None:
        return "(none)"
    if isinstance(value, (dict, list)):
        return "(not a label)"
    return str(value)[:64]


def findings_from_output(
    adapter: Adapter,
    data: Any,
    *,
    tool_version: str,
    network_used: bool,
) -> Parsed:
    """The tool's parsed JSON as findings, through the adapter's field map and severity table.

    Nothing is evaluated. Every string is cleaned and capped. A finding's evidence is the
    file and line when the tool gave both, else the digest of the item: never the value.
    """
    from ract.canonical import dumps_jcs

    fmap = adapter.field_map
    parsed = Parsed([], [])
    unknown: list[str] = []
    seen_ids: set[str] = set()
    for number, (item, ancestors) in enumerate(_items(data, fmap.findings), start=1):

        def value(key: str, item: Any = item, ancestors: tuple = ancestors) -> Any:
            pointer = fmap.fields.get(key)
            return None if pointer is None else pointer.resolve(item, ancestors)

        label = _label(value("severity"))
        severity, is_unknown = fmap.grade(label)
        parsed.counts[severity] = parsed.counts.get(severity, 0) + 1
        if is_unknown:
            unknown.append(_shown(label, 64))
        if len(parsed.findings) >= MAX_FINDINGS:
            # Graded and counted above, so a critical past the cap still fails the gate.
            parsed.beyond_cap += 1
            continue
        raw_id = value("id")
        ident = _shown(raw_id, 120) if raw_id not in (None, "") else f"item-{number}"
        finding_id = f"{adapter.name}:{ident}"
        if finding_id in seen_ids:
            finding_id = f"{finding_id}#{number}"
        seen_ids.add(finding_id)
        relative = project_relative(value("file"))
        file_text = _shown(relative, 300) if relative is not None else None
        line_value = value("line")
        line = (
            line_value
            if isinstance(line_value, int)
            and not isinstance(line_value, bool)
            and 0 < line_value < 10**9
            else None
        )
        if file_text and line is not None:
            evidence = f"path:{file_text}:{line}"
        else:
            try:
                encoded = dumps_jcs(item)
            except Exception as exc:  # noqa: BLE001 -- an item that has no canonical form is digested by repr
                print(
                    f"[adapter] item {number} has no canonical form: {type(exc).__name__}",
                    file=sys.stderr,
                )
                encoded = repr(item).encode("utf-8", "replace")
            evidence = "sha256:" + hashlib.sha256(encoded).hexdigest()
        category = value("category")
        remediation = value("remediation")
        advice = (
            _shown(remediation)
            if isinstance(remediation, str) and remediation.strip()
            else f"see the {adapter.name} report"
        )
        if is_unknown:
            advice = (
                f"unknown severity label {_shown(label, 64)!r}, graded at "
                f"{fmap.fail_at}; {advice}"
            )
        parsed.findings.append(
            Finding(
                id=finding_id,
                source=f"adapter:{adapter.name}",
                severity=severity,
                category=_shown(category, 120)
                if isinstance(category, str) and category.strip()
                else adapter.kind,
                file=file_text,
                line=line,
                evidence_ref=evidence,
                remediation=advice,
                confidence="medium",
                tool=adapter.name,
                tool_version=tool_version,
                config_hash=adapter.digest,
                offline=not network_used,
                network_used=network_used,
            )
        )
    if unknown:
        parsed.notes.append(
            f"{len(unknown)} unknown severity labels graded at {fmap.fail_at} "
            f"(first: {unknown[0]!r})"
        )
    if parsed.beyond_cap:
        parsed.notes.append(
            f"{parsed.beyond_cap} findings beyond the {MAX_FINDINGS}-finding cap were "
            "graded but not kept"
        )
    return parsed


# ------------------------------------------------------------------ the tool


def resolve_tool(tool: str, root: Path | str | None = None) -> list[str] | None:
    """The argv prefix that starts *tool* from ``PATH``, or None when it is not there.

    Only absolute ``PATH`` folders are searched, never the current folder and never a
    folder inside the project, so a repository cannot plant the tool it asks for. On
    Windows a batch file is not used: the command shell would read its arguments again.
    """
    suffixes = [""]
    if sys.platform == "win32":
        pathext = os.environ.get("PATHEXT") or ".COM;.EXE"
        suffixes = [
            s.lower()
            for s in pathext.split(os.pathsep)
            if s and s.lower() not in _REFUSED_SUFFIXES
        ]
    project = os.path.normcase(os.path.realpath(root)) if root is not None else None
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isabs(folder):
            continue
        for suffix in suffixes:
            candidate = os.path.join(folder, tool + suffix)
            if not (os.path.isfile(candidate) and os.access(candidate, os.X_OK)):
                continue
            if project is not None and _inside(project, candidate):
                # The real path of the file itself: a PATH folder inside the project,
                # or a folder or file link that leads into it.
                continue
            if os.path.realpath(candidate).lower().endswith(_REFUSED_SUFFIXES):
                continue
            return [candidate]
    return None


def _inside(project: str, path: str) -> bool:
    real = os.path.normcase(os.path.realpath(path))
    try:
        return os.path.commonpath([project, real]) == project
    except ValueError:
        return False  # another drive: outside the project


def _run(root: Path, argv: list[str], *, seconds: float) -> Any:
    from ract.ship_gates_more import run_bounded_bytes

    return run_bounded_bytes(root, argv, seconds=seconds, cap=MAX_OUTPUT_BYTES)


def probe_version(adapter: Adapter, prefix: list[str], root: Path) -> str:
    """The first line the version probe prints, cleaned; ``unknown`` when it says nothing.

    Inside a gate it runs within the gate's deadline: a probe that would outlast it is
    stopped, and the gate ends ``not_run``.
    """
    from ract import ship_check

    from ract.security.command_sandbox import StrictRefused

    ship_check.check_deadline()
    try:
        done = _run(
            root,
            [*prefix, *adapter.version_probe[1:]],
            seconds=ship_check.seconds_left(VERSION_SECONDS),
        )
    except StrictRefused:
        return "unknown (not run under the strict sandbox setting)"
    ship_check.check_deadline()
    text = (done.out or done.err)[:4096].decode("utf-8", "replace").strip()
    first = text.splitlines()[0] if text else ""
    if done.code != 0 or done.timed_out or not first:
        return "unknown"
    return _shown(first, 80)


_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_VARIABLE = re.compile(r"^\$\{([A-Z_]+)\}")


def _local_refusal(path: str, *, posix: bool, windows: bool) -> str | None:
    """Why *path* is not a local absolute path, or None.

    A share (two leading separators, which also covers the long-path and
    device prefixes), a drive with no separator after it, a colon after the
    drive (a stream), a device name such as NUL or COM1, and a relative path are refused: looking
    at any of them can open a network connection or a device.
    """
    if path[:2] in ("//", "\\\\", "/\\", "\\/"):
        return "is a network or device path"
    if windows and _DRIVE.match(path):
        rest = path[3:]
    elif posix and path.startswith("/"):
        rest = path[1:]
    else:
        return "must be a local absolute path"
    for part in re.split(r"[\\/]", rest):
        if ":" in part:
            return "holds a colon after the drive"
        if part.split(".")[0].upper().rstrip() in _DEVICE_NAMES:
            return "names a device"
    return None


def offline_path_refusal(text: str) -> str | None:
    """Why a definition's ``offline_data.path`` is refused, in words, or None.

    It is ``~`` or ``${VAR}`` (one of a short list) followed by a separator and
    a relative rest, or a local absolute path: a drive path or a POSIX path.
    """
    match = _VARIABLE.match(text)
    if match is not None or text == "~" or text[:2] in ("~/", "~\\"):
        if match is not None and match.group(1) not in _PATH_VARIABLES:
            return f"may start only with {', '.join(_PATH_VARIABLES)}"
        rest = text[match.end() :] if match is not None else text[1:]
        if rest and rest[0] not in "/\\":
            return "needs a separator after the variable"
        return _local_refusal("/" + rest.lstrip("/\\"), posix=True, windows=False)
    why = _local_refusal(text, posix=True, windows=True)
    return (
        f"{why} (a share, device or relative path is never looked at)" if why else None
    )


def expand_offline_path(text: str) -> str | None:
    """The snapshot path with ``~`` or one leading ``${VAR}`` expanded, or None.

    None when the text or the expanded path is not a local absolute path on this
    machine: the path is checked before and after expansion, so a home folder on a
    share is refused before anything looks at it.
    """
    if offline_path_refusal(text) is not None:
        return None
    path = text
    match = _VARIABLE.match(path)
    if match:
        base = os.environ.get(match.group(1))
        if not base:
            return None
        path = base + path[match.end() :]
    elif path.startswith("~"):
        home = os.path.expanduser("~")
        if home == "~":
            return None
        path = home + path[1:]
    windows = sys.platform == "win32"
    if _local_refusal(path, posix=not windows, windows=windows) is not None:
        return None
    return path


def snapshot_refusal(adapter: Adapter, *, now: float | None = None) -> str | None:
    """Why the tool's local database cannot be used offline, in words; None when it can.

    The database is only looked at (its time stamps), never read, and never downloaded.
    The path is checked again here (a share or device path is never looked at), and the
    look runs inside the gate's deadline.
    """
    from ract import ship_check

    if adapter.offline_path is None or adapter.offline_max_days is None:
        return None
    where = expand_offline_path(adapter.offline_path)
    shown = _shown(adapter.offline_path, 120)
    if where is None:
        return (
            f"the local database path {shown} is not a local folder on this "
            "machine; a share, device or relative path is never looked at"
        )
    ship_check.check_deadline()
    newest = _newest_time(where, ship_check.seconds_left(30.0))
    ship_check.check_deadline()
    if newest == "late":
        return f"the local database at {shown} could not be looked at in time"
    if newest is None:
        return (
            f"no local database at {shown}; update it with the tool yourself "
            "(RACT never downloads one)"
        )
    assert isinstance(newest, float)
    age_days = ((now if now is not None else time.time()) - newest) / 86400
    if age_days > adapter.offline_max_days:
        return (
            f"the local database at {shown} is {age_days:.0f} days old; the adapter "
            f"allows {adapter.offline_max_days}. Update it with the tool yourself "
            "(RACT never downloads one)"
        )
    return None


def _newest_time(where: str, seconds: float) -> float | str | None:
    """The newest time stamp of *where* and its first entries; None when it is not there.

    Looked at in a worker thread, so a slow disk cannot hold the gate past *seconds*
    (``"late"`` then).
    """
    import threading

    answer: list[float | None] = []

    def look() -> None:
        try:
            newest = os.stat(where).st_mtime
            if os.path.isdir(where):
                with os.scandir(where) as entries:
                    for count, entry in enumerate(entries):
                        if count >= _MAX_SNAPSHOT_ENTRIES:
                            break
                        try:
                            stamp = entry.stat(follow_symlinks=False).st_mtime
                        except OSError as exc:
                            print(
                                f"[adapter] {entry.name}: {type(exc).__name__}",
                                file=sys.stderr,
                            )
                            continue
                        newest = max(newest, stamp)
        except OSError:
            answer.append(None)
            return
        answer.append(newest)

    worker = threading.Thread(target=look, daemon=True)
    worker.start()
    worker.join(timeout=max(seconds, 0.0))
    if worker.is_alive() or not answer:
        return "late"
    return answer[0]


# ------------------------------------------------------------------ the gate


@dataclass(frozen=True)
class NetworkDecision:
    """Whether the adapter may use the network this run, or why it cannot run at all."""

    use_network: bool
    refusal: str | None
    note: str


def network_decision(adapter: Adapter, allow_network: Iterable[str]) -> NetworkDecision:
    """The network rules: required needs ``--allow-network <adapter>``; ``--no-network`` wins."""
    from ract.egress_ledger import network_off

    off = network_off()
    allowed = adapter.name in set(allow_network)
    if adapter.network == "required":
        if off:
            return NetworkDecision(
                False,
                f"the adapter {adapter.name} needs the network and the network is off "
                f"({off}); {off} wins over --allow-network",
                "",
            )
        if not allowed:
            return NetworkDecision(
                False,
                f"the adapter {adapter.name} needs the network; pass "
                f"--allow-network {adapter.name} to let it",
                "",
            )
        return NetworkDecision(
            True, None, f"network used (--allow-network {adapter.name})"
        )
    if adapter.network == "optional" and allowed and not off:
        return NetworkDecision(
            True, None, f"network used (--allow-network {adapter.name})"
        )
    if adapter.network == "optional" and allowed and off:
        return NetworkDecision(
            False,
            None,
            f"network not allowed ({off} wins over --allow-network); offline_run "
            "used (not confined by RACT)",
        )
    if adapter.network == "optional":
        return NetworkDecision(
            False,
            None,
            "network not allowed; offline_run used (not confined by RACT)",
        )
    return NetworkDecision(False, None, "network declared none (not confined by RACT)")


def _outcome(word: str, findings: tuple = (), note: str = "", network: str = "") -> Any:
    from ract.ship_check import GateOutcome

    return GateOutcome(word, findings, note, network)


def _record_network_use(adapter: Adapter, code: int, started: float) -> None:
    """One egress ledger line for a run that was allowed the network. Never content."""
    from datetime import datetime, timezone

    from ract import egress_ledger

    egress_ledger.write(
        {
            "t": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "pid": os.getpid(),
            "purpose": f"verifier {adapter.name}",
            "kind": "verifier",
            "host": "(the tool's own connections; not seen by RACT)",
            "port": None,
            "bytes_out": None,
            "status": code,
            "ms": int((time.monotonic() - started) * 1000),
            "bytes_in": None,
            "tokens_in": None,
            "tokens_out": None,
        }
    )


_EMPTY_NAME = "empty"
_PLACEHOLDER_PATTERN = re.compile("|".join(re.escape(name) for name in PLACEHOLDERS))


def _fill(word: str, values: Mapping[str, str]) -> str:
    """*word* with each placeholder replaced in one pass, so a value is never read again."""
    return _PLACEHOLDER_PATTERN.sub(lambda match: values[match.group(0)], word)


def _make_empty_file(root: Path) -> tuple[str | None, str]:
    """A new folder outside the project holding one empty file; or None and why not."""
    import tempfile

    why = "RACT could not write the empty file the adapter's argv names"
    try:
        folder = tempfile.mkdtemp(prefix="ract-adapter-")
    except OSError as exc:
        print(f"[adapter] empty file folder: {type(exc).__name__}", file=sys.stderr)
        return None, why
    if _inside(os.path.normcase(os.path.realpath(root)), folder):
        _remove_empty_file(folder)
        return None, f"{why} outside the project (the temporary folder is inside it)"
    try:
        with open(os.path.join(folder, _EMPTY_NAME), "xb"):
            pass
    except OSError as exc:
        print(f"[adapter] empty file: {type(exc).__name__}", file=sys.stderr)
        _remove_empty_file(folder)
        return None, why
    return folder, ""


def _remove_empty_file(folder: str) -> None:
    """Remove the one folder RACT made for the empty file, with anything left in it.

    ``shutil.rmtree`` does not follow a link inside the folder, so only the folder's own
    entries go.
    """
    import shutil

    try:
        shutil.rmtree(folder)
    except FileNotFoundError:
        return
    except OSError as exc:
        print(
            f"[adapter] could not remove {folder}: {type(exc).__name__}",
            file=sys.stderr,
        )


def _incomplete_note(adapter: Adapter, data: Any) -> str:
    """Why the tool's own report says it did not read everything, or "" when it read all."""
    pointer = adapter.field_map.incomplete
    if pointer is None:
        return ""
    value = pointer.resolve(data, ())
    if value is None:
        return f"the incomplete place {pointer.text} is missing (not every file may be read)"
    if not isinstance(value, list):
        return f"the incomplete place {pointer.text} is not a list (not every file may be read)"
    if value:
        return f"{len(value)} items the tool could not read ({pointer.text})"
    return ""


def run_adapter_gate(
    root: Path,
    name: str,
    adapters: AdapterSet,
    allow_network: Iterable[str] = (),
) -> Any:
    """Run one adapter as a ship gate; its word, findings, note and network use.

    Every way it can stop short of reading the tool's output is ``not_run``, never pass:
    no such adapter, the network refused, the tool not on PATH, an old or missing local
    database, a time-out, output over the cap or past the depth cap. A tool that exits
    non-zero with no parsable output fails with one finding naming the exit code and the
    digest of what it printed.
    """
    from ract import bounded_parse, ship_check
    from ract.bounded_parse import Unparsed

    root = Path(root)
    ship_check.check_deadline()
    # V7-R08: an adapter runs a tool from PATH in the project, unsandboxed.
    from ract.security.command_sandbox import strict_refusal

    strict_why, _hint = strict_refusal(unconfined="a ship adapter gate")
    if strict_why:
        return _outcome("not_run", note=strict_why)
    adapter, why = adapters.lookup(name)
    if adapter is None:
        return _outcome("not_run", note=why)
    if name not in adapters.builtin:
        # A repository's definition names the tool and its arguments, and its
        # own network claim is outside input: it starts only as a command gate
        # does, with --allow-commands for this check and never while the
        # network is off, before the network decision and the version probe.
        refused = ship_check.repository_command_refusal(name)
        if refused:
            return _outcome("not_run", note=refused)
    decision = network_decision(adapter, allow_network)
    if decision.refusal is not None:
        return _outcome("not_run", note=decision.refusal, network="refused")
    prefix = resolve_tool(adapter.tool, root)
    if prefix is None:
        return _outcome(
            "not_run",
            note=f"the tool {adapter.tool} is not on PATH; RACT never installs a tool",
        )
    if not decision.use_network:
        stale = snapshot_refusal(adapter)
        if stale is not None:
            return _outcome("not_run", note=stale)
    version = probe_version(adapter, prefix, root)
    template = (
        adapter.run
        if decision.use_network or not adapter.offline_run
        else adapter.offline_run
    )
    ship_check.check_deadline()
    values = {PLACEHOLDER: str(root)}
    empty_folder: str | None = None
    if any(EMPTY_FILE in word for word in template[1:]):
        empty_folder, refusal = _make_empty_file(root)
        if empty_folder is None:
            return _outcome("not_run", note=refusal)
        values[EMPTY_FILE] = os.path.join(empty_folder, _EMPTY_NAME)
    argv = [*prefix, *(_fill(word, values) for word in template[1:])]
    started = time.monotonic()
    try:
        done = _run(root, argv, seconds=ship_check.seconds_left(RUN_SECONDS))
    finally:
        if empty_folder is not None:
            _remove_empty_file(empty_folder)
    code, out, err = done.code, done.out, done.err
    network = "used" if decision.use_network else "none"
    if decision.use_network:
        _record_network_use(adapter, code, started)
    tail = f"{adapter.name} {version}; {decision.note}"
    # RACT's own flags, never the exit code: a tool may exit 124 or 126 itself.
    if done.timed_out:
        return _outcome(
            "not_run", note=f"the tool ran out of time; {tail}", network=network
        )
    if done.not_started:
        return _outcome(
            "not_run", note=f"the tool could not be started; {tail}", network=network
        )
    if len(out) > MAX_OUTPUT_BYTES:
        return _outcome(
            "not_run",
            note=f"the output passed the {MAX_OUTPUT_BYTES}-byte cap and was not parsed; {tail}",
            network=network,
        )
    data: Any = None
    unparsed = ""
    try:
        data = bounded_parse.parse(
            "json",
            out.decode("utf-8", "replace"),
            seconds=ship_check.seconds_left(bounded_parse.PARSE_SECONDS),
        )
    except Unparsed as exc:
        unparsed = _shown(exc.reason, 120)
    if not unparsed:
        shape = check_shape(data)
        if shape is not None:
            return _outcome("not_run", note=f"{shape}; {tail}", network=network)
    if unparsed:
        if code != 0:
            digest = hashlib.sha256(out + b"\0" + err).hexdigest()
            finding = Finding(
                id=f"{adapter.name}:exit:{code}",
                source=f"adapter:{adapter.name}",
                severity="high",
                category="tool exited",
                file=None,
                line=None,
                evidence_ref=f"sha256:{digest}",
                remediation=f"run {adapter.tool} yourself to see why it exited {code}",
                confidence="high",
                tool=adapter.name,
                tool_version=version,
                config_hash=adapter.digest,
                offline=not decision.use_network,
                network_used=decision.use_network,
            )
            return _outcome(
                "fail",
                (finding,),
                f"tool exited {code} with no parsable output (sha256 {digest[:16]}); {tail}",
                network,
            )
        return _outcome(
            "not_run",
            note=f"the output could not be parsed ({unparsed}); {tail}",
            network=network,
        )
    exited = f"the tool exited {code}; " if code != 0 else ""
    try:
        parsed = findings_from_output(
            adapter, data, tool_version=version, network_used=decision.use_network
        )
    except MissingPlace:
        return _outcome(
            "not_run",
            note=(
                f"{exited}the findings place {adapter.field_map.findings.text} is "
                f"missing from the output or is not a list; {tail}"
            ),
            network=network,
        )
    total = sum(parsed.counts.values())
    if code != 0 and not total:
        return _outcome(
            "not_run",
            note=f"the tool exited {code} and its output named no findings; {tail}",
            network=network,
        )
    order = {level: n for n, level in enumerate(SEVERITIES)}
    bar = order[adapter.field_map.fail_at]
    over = sum(n for level, n in parsed.counts.items() if order[level] >= bar)
    by_level = ", ".join(
        f"{parsed.counts[level]} {level}"
        for level in reversed(SEVERITIES)
        if parsed.counts.get(level)
    )
    counts = f"{total} findings" + (f" ({by_level})" if by_level else "")
    counts += f", {over} at {adapter.field_map.fail_at} or above"
    notes = "; ".join(parsed.notes)
    incomplete = _incomplete_note(adapter, data)
    note = "; ".join(
        part for part in (exited.rstrip("; "), counts, notes, incomplete, tail) if part
    )
    if over:
        return _outcome("fail", tuple(parsed.findings), note, network)
    if parsed.beyond_cap or code != 0 or incomplete:
        # A non-zero exit is never a pass, whatever the tool printed, and neither is a
        # report that says the tool did not read everything.
        return _outcome("warn", tuple(parsed.findings), note, network)
    return _outcome("pass", tuple(parsed.findings), note, network)


# ------------------------------------------------------------------ doctor


def doctor_report(
    root: Path | str, *, allow_commands: bool = False
) -> list[dict[str, Any]]:
    """``ract doctor --adapters`` for *root*: the definitions are read once, trust is
    decided on those bytes, and only those bytes are probed."""
    from ract import trust

    adapters = load_adapters(root)
    trusted = trust.adapter_set_trusted(root, adapters)
    return doctor_rows(
        root, trusted=trusted, adapters=adapters, allow_commands=allow_commands
    )


def doctor_rows(
    root: Path | str,
    *,
    trusted: bool,
    adapters: AdapterSet | None = None,
    allow_commands: bool = False,
) -> list[dict[str, Any]]:
    """``ract doctor --adapters``: name, found or not, version, network need and license.

    A built-in adapter's version is probed. A repository definition's tool is started
    only when the repository is trusted and *allow_commands* is given (it is a command
    the repository chose); otherwise its row says it was not probed.
    *adapters* is the set trust was decided on; without it the definitions are read here.
    """
    from ract.egress_ledger import network_off

    root = Path(root)
    if adapters is None:
        adapters = load_adapters(root)
    rows: list[dict[str, Any]] = []
    entries: list[tuple[Adapter | None, str, bool, str | None, bool]] = [
        (a, a.origin, True, None, False) for a in adapters.builtin.values()
    ]
    # A repository's tool starts as its gate would: trusted, with exactly
    # --allow-commands, and never while the network is off.
    off_because = network_off()
    entries.extend(
        (
            d.adapter,
            d.path,
            trusted and allow_commands is True and not off_because,
            d.refusal,
            True,
        )
        for d in adapters.repository
    )
    for adapter, origin, may_probe, refusal, from_repository in entries:
        if adapter is None:
            rows.append(
                {
                    "name": None,
                    "origin": origin,
                    "found": False,
                    "path": None,
                    "version": None,
                    "network": None,
                    "license": None,
                    "note": f"refused: {refusal}",
                }
            )
            continue
        prefix = resolve_tool(adapter.tool, root)
        version: str | None = None
        note = ""
        if prefix is not None and may_probe:
            version = probe_version(adapter, prefix, root)
        elif from_repository and not trusted:
            note = "the repository is not trusted, so the tool was not started"
        elif from_repository and off_because and allow_commands is True:
            note = (
                f"not probed: the network is off ({off_because}), so a repository "
                "adapter's tool is not started"
            )
        elif from_repository:
            note = NOT_PROBED
        rows.append(
            {
                "name": adapter.name,
                "origin": origin,
                "found": prefix is not None,
                "path": prefix[-1] if prefix else None,
                "version": version,
                "network": adapter.network,
                "license": adapter.license,
                "note": note,
            }
        )
    return rows


def doctor_lines(rows: list[dict[str, Any]], width: int) -> list[str]:
    """The rows as screen lines no wider than *width*."""
    from ract.ship_cli import _wrap

    lines: list[str] = []
    if not rows:
        return ["no verifier adapters are defined"]
    for row in rows:
        name = _shown(row["name"] or "(refused)", 48)
        found = "found" if row["found"] else "not found"
        head = f"{name}: {found}"
        lines.extend(_wrap(head, width))
        details = [f"from {_shown(row['origin'], 120)}"]
        if row["name"] is not None:
            details.append(f"version {_shown(row['version'] or 'not probed', 80)}")
            details.append(f"network {row['network']}")
            details.append(f"license {_shown(row['license'], 64)} (as declared)")
        if row["note"]:
            details.append(_shown(row["note"], 300))
        for detail in details:
            lines.extend(f"  {line}" for line in _wrap(detail, width - 2))
    lines.extend(
        _wrap(
            "RACT never installs a tool or downloads its database; a third-party "
            "tool keeps its own license terms",
            width,
        )
    )
    return lines


__all__ = [
    "Adapter",
    "AdapterError",
    "AdapterSet",
    "FieldMap",
    "KINDS",
    "MAX_DEPTH",
    "MAX_OUTPUT_BYTES",
    "NETWORK_NEEDS",
    "Pointer",
    "RepositoryDefinition",
    "builtin_definitions",
    "check_shape",
    "doctor_lines",
    "doctor_report",
    "doctor_rows",
    "is_interpreter",
    "offline_path_refusal",
    "project_relative",
    "findings_from_output",
    "load_adapters",
    "network_decision",
    "parse_definition",
    "probe_version",
    "repository_definitions",
    "resolve_tool",
    "run_adapter_gate",
    "snapshot_refusal",
]
