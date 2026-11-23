"""Verifier adapters: an outside checking tool run as a ship gate, described by data (v0.7 WP7, V7-26).

An adapter is a definition, never code. The schema is closed: ``name``, ``kind``, ``source``
(informational, never fetched), ``license`` (the license the operator confirmed), ``version_probe``
(an argv), ``run`` (an argv template whose one placeholder is ``{project}``), ``offline_run`` (the
argv that keeps the tool off the network, for an adapter whose network need is ``optional``),
``network`` (``none``, ``optional`` or ``required``), ``offline_data`` (where the tool keeps its
local database, and how old it may be), ``output`` (``json``) and ``map``: a table from places in
the tool's JSON to the fields of a finding (``ract.finding/1``), with a severity table.

The tool's output is hostile evidence: it is capped in bytes, parsed in a bounded child process,
refused past a nesting depth and a node count, and every string from it is cleaned before a finding
or a screen holds it. Nothing in it is evaluated. Severity is the adapter table's level; a label
the table does not know is ``medium`` with a note.

Built-in definitions ship as package data in ``ract/verifier_definitions``; this build ships only
the contract-test fixture. A definition in a repository (``.ract/verifiers/*.yaml``) is a trust
item of kind ``adapter``, hashed byte for byte: it is used only once the repository is trusted.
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

from ract.ship_finding import SEVERITIES, Finding, severity_from_table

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
_MAP_KEYS = _MAP_REQUIRED | {"category", "file", "line", "remediation", "fail_at"}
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
    severities: Mapping[str, str]
    fail_at: str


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
        """One line for the trust prompt: the argv, the network need and the license."""
        argv = " ".join(self.run)
        return f"runs {argv} (network {self.network}; license {self.license})"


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
    for word in words:
        rest = word.replace(PLACEHOLDER, "") if placeholder else word
        if "{" in rest or "}" in rest:
            allowed = f"the one placeholder is {PLACEHOLDER}" if placeholder else ""
            raise AdapterError(
                f"{where}: braces are not allowed"
                + (f" ({allowed})" if allowed else "")
            )
    return words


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
        severities[label_text] = level
    fail_at = raw.get("fail_at", "medium")
    if fail_at not in SEVERITIES:
        raise AdapterError(f"map.fail_at must be one of {', '.join(SEVERITIES)}")
    return FieldMap(findings, fields_, severities, fail_at)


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

            raw = yaml.safe_load(text)
        else:
            raw = parse("yaml-config", text)
    except Unparsed as exc:
        raise AdapterError(
            f"the definition is not readable YAML: {exc.reason}"
        ) from None
    except Exception as exc:  # noqa: BLE001 -- a packaged file that is not YAML is refused in words
        raise AdapterError(
            f"the definition is not readable YAML: {type(exc).__name__}"
        ) from None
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


def _items(data: Any, pointer: Pointer) -> list[tuple[Any, tuple[Any, ...]]]:
    """Every value at the findings place, each with the list elements it was reached through."""
    current: list[tuple[Any, tuple[Any, ...]]] = [(data, ())]
    for segment in pointer.segments:
        following: list[tuple[Any, tuple[Any, ...]]] = []
        for node, ancestors in current:
            if segment == "*":
                if isinstance(node, list):
                    following.extend((child, (*ancestors, child)) for child in node)
            elif isinstance(node, dict):
                if segment in node:
                    following.append((node[segment], ancestors))
            elif isinstance(node, list) and segment.isdigit():
                index = int(segment)
                if index < len(node):
                    following.append((node[index], ancestors))
        current = following
    items: list[tuple[Any, tuple[Any, ...]]] = []
    for node, ancestors in current:
        if isinstance(node, list):
            items.extend((child, ancestors) for child in node)
        elif node is not None:
            items.append((node, ancestors))
    return items


@dataclass
class Parsed:
    findings: list[Finding]
    notes: list[str]
    beyond_cap: int = 0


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
        if len(parsed.findings) >= MAX_FINDINGS:
            parsed.beyond_cap += 1
            continue

        def value(key: str, item: Any = item, ancestors: tuple = ancestors) -> Any:
            pointer = fmap.fields.get(key)
            return None if pointer is None else pointer.resolve(item, ancestors)

        label = _label(value("severity"))
        severity, note = severity_from_table(fmap.severities, label)
        if note is not None:
            unknown.append(_shown(label, 64))
        raw_id = value("id")
        ident = _shown(raw_id, 120) if raw_id not in (None, "") else f"item-{number}"
        finding_id = f"{adapter.name}:{ident}"
        if finding_id in seen_ids:
            finding_id = f"{finding_id}#{number}"
        seen_ids.add(finding_id)
        file_value = value("file")
        file_text = (
            _shown(file_value, 300)
            if isinstance(file_value, str) and file_value.strip()
            else None
        )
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
                remediation=_shown(remediation)
                if isinstance(remediation, str) and remediation.strip()
                else f"see the {adapter.name} report",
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
            f"{len(unknown)} unknown severity labels mapped to medium "
            f"(first: {unknown[0]!r})"
        )
    if parsed.beyond_cap:
        parsed.notes.append(
            f"{parsed.beyond_cap} findings beyond the {MAX_FINDINGS}-finding cap were not kept"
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
        real = os.path.normcase(os.path.realpath(folder))
        if project is not None:
            try:
                if os.path.commonpath([project, real]) == project:
                    continue
            except ValueError:
                pass  # another drive: outside the project
        for suffix in suffixes:
            candidate = os.path.join(folder, tool + suffix)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return [candidate]
    return None


def _run(root: Path, argv: list[str], *, seconds: float) -> tuple[int, bytes, bytes]:
    from ract.ship_gates_more import run_bounded_bytes

    return run_bounded_bytes(root, argv, seconds=seconds, cap=MAX_OUTPUT_BYTES)


def probe_version(adapter: Adapter, prefix: list[str], root: Path) -> str:
    """The first line the version probe prints, cleaned; ``unknown`` when it says nothing."""
    code, out, err = _run(
        root, [*prefix, *adapter.version_probe[1:]], seconds=VERSION_SECONDS
    )
    text = (out or err)[:4096].decode("utf-8", "replace").strip()
    first = text.splitlines()[0] if text else ""
    if code != 0 or not first:
        return "unknown"
    return _shown(first, 80)


def expand_offline_path(text: str) -> str | None:
    """The snapshot path with ``~`` or one leading ``${VAR}`` expanded; None when it is not absolute."""
    path = text
    match = re.match(r"^\$\{([A-Z_]+)\}", path)
    if match:
        if match.group(1) not in _PATH_VARIABLES:
            return None
        base = os.environ.get(match.group(1))
        if not base:
            return None
        path = base + path[match.end() :]
    elif path.startswith("~"):
        path = os.path.expanduser(path)
    return path if os.path.isabs(path) else None


def snapshot_refusal(adapter: Adapter, *, now: float | None = None) -> str | None:
    """Why the tool's local database cannot be used offline, in words; None when it can.

    The database is only looked at (its time stamps), never read, and never downloaded.
    """
    if adapter.offline_path is None or adapter.offline_max_days is None:
        return None
    where = expand_offline_path(adapter.offline_path)
    shown = _shown(adapter.offline_path, 120)
    if where is None:
        return f"the local database path {shown} does not name a folder on this machine"
    try:
        newest = os.stat(where).st_mtime
        if os.path.isdir(where):
            with os.scandir(where) as entries:
                for count, entry in enumerate(entries):
                    if count >= _MAX_SNAPSHOT_ENTRIES:
                        break
                    try:
                        newest = max(newest, entry.stat(follow_symlinks=False).st_mtime)
                    except OSError as exc:
                        print(
                            f"[adapter] {entry.name}: {type(exc).__name__}",
                            file=sys.stderr,
                        )
    except OSError:
        return (
            f"no local database at {shown}; update it with the tool yourself "
            "(RACT never downloads one)"
        )
    age_days = ((now if now is not None else time.time()) - newest) / 86400
    if age_days > adapter.offline_max_days:
        return (
            f"the local database at {shown} is {age_days:.0f} days old; the adapter "
            f"allows {adapter.offline_max_days}. Update it with the tool yourself "
            "(RACT never downloads one)"
        )
    return None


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
        return NetworkDecision(False, None, f"offline: {off} wins over --allow-network")
    return NetworkDecision(False, None, "offline")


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
    adapter, why = adapters.lookup(name)
    if adapter is None:
        return _outcome("not_run", note=why)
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
    argv = [*prefix, *(w.replace(PLACEHOLDER, str(root)) for w in template[1:])]
    ship_check.check_deadline()
    started = time.monotonic()
    code, out, err = _run(root, argv, seconds=ship_check.seconds_left(RUN_SECONDS))
    network = "used" if decision.use_network else "none"
    if decision.use_network:
        _record_network_use(adapter, code, started)
    tail = f"{adapter.name} {version}; {decision.note}"
    if code == 124:
        return _outcome(
            "not_run", note=f"the tool ran out of time; {tail}", network=network
        )
    if code == 126:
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
    parsed = findings_from_output(
        adapter, data, tool_version=version, network_used=decision.use_network
    )
    if code != 0 and not parsed.findings:
        return _outcome(
            "not_run",
            note=f"the tool exited {code} and its output named no findings; {tail}",
            network=network,
        )
    order = {level: n for n, level in enumerate(SEVERITIES)}
    bar = order[adapter.field_map.fail_at]
    over = [f for f in parsed.findings if order[f.severity] >= bar]
    notes = "; ".join(parsed.notes)
    counts = f"{len(parsed.findings)} findings, {len(over)} at {adapter.field_map.fail_at} or above"
    note = "; ".join(part for part in (counts, notes, tail) if part)
    if over:
        return _outcome("fail", tuple(parsed.findings), note, network)
    if parsed.beyond_cap:
        return _outcome("warn", tuple(parsed.findings), note, network)
    return _outcome("pass", tuple(parsed.findings), note, network)


# ------------------------------------------------------------------ doctor


def doctor_rows(root: Path | str, *, trusted: bool) -> list[dict[str, Any]]:
    """``ract doctor --adapters``: name, found or not, version, network need and license.

    The version is probed only for a built-in adapter or, when the repository is trusted,
    for one of its definitions; an untrusted definition's tool is never started.
    """
    root = Path(root)
    adapters = load_adapters(root)
    rows: list[dict[str, Any]] = []
    entries: list[tuple[Adapter | None, str, bool, str | None]] = [
        (a, a.origin, True, None) for a in adapters.builtin.values()
    ]
    entries.extend((d.adapter, d.path, trusted, d.refusal) for d in adapters.repository)
    for adapter, origin, may_probe, refusal in entries:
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
        elif prefix is not None:
            note = "the repository is not trusted, so the tool was not started"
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
    "doctor_rows",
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
