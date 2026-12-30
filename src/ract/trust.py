"""Repository trust: run a project's own commands only after the operator says so.

LR:: A repository can ship things RACT would run or contact for it: hook
commands in `.ract/hooks/*.json`, MCP servers, an `internal` provider
command, coverage and mutation gates (they run the project's tests or a
script from it), a web search endpoint and a model endpoint in `ract.yaml`. `ract "intent"` in
a freshly cloned repository ran all of them with no question (S-025; found
by the B-035 control test). Now they run only when the operator trusts that
repository, or answers "run once" on a terminal. Instruction files are
items too: a planning prompt that is not RACT's own and the skill the config
names reach the model only on the same terms.

The trust store lives in the user state directory, outside every project,
so a repository cannot trust itself. A record is keyed by the resolved
repository root and holds a digest of the trust items; changing any of them
(editing a hook file, adding an MCP server) makes the repository untrusted
again until the operator looks at the new list.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ract import hidden_text
from ract.atomic_write import write_atomic
from ract.canonical import dumps_jcs
from ract.session_events import visible_text
from ract.terminal_gate import console_read_allowed, read_consent_line
from ract.untrusted_file import UntrustedFileRefused, read_untrusted

STORE_NAME = "trusted_repositories.json"


@dataclass(frozen=True)
class TrustItem:
    """One thing a repository asks RACT to run or contact."""

    kind: str  # hook, mcp, command, network, env, ship, adapter, config
    name: str
    detail: str  # the exact command or endpoint, shown to the operator
    # True when RACT could not read or check the item: a repository with a
    # refused item is never trusted, and its items are not used.
    refused: bool = False
    # A digest of bytes the detail only summarises (an MCP server's whole
    # mapping); it is part of the trust digest, not of the shown line.
    covers: str = ""
    # Lines shown under the item and never part of the digest: for an
    # instruction file, what it changes against RACT's own text.
    shown: tuple[str, ...] = ()

    def line(self) -> str:
        """The item as the operator reads it: every character visible.

        LR:: ``name`` and ``detail`` come from the repository's own files. A
        carriage return, an escape sequence or a direction override in them
        changed what the trust prompt showed (S-034): text after a ``\\r``
        covered the real command. They are shown escaped, so the operator
        sees that they were there, and the text is never cut. The digest is
        taken over the raw fields, not this line.
        """
        name = visible(self.name, backslashes=True)
        return f"{self.kind} {name}: {visible(self.detail, backslashes=True)}"


# The escaped, visible form for the trust prompt now lives in session_events,
# shared with the other screens that show repository and server text (L-141).
visible = visible_text


def listing(items: list[TrustItem]) -> str:
    """The items as the trust prompt lists them, each extra line escaped."""
    lines: list[str] = []
    for item in items:
        lines.append(f"  {item.line()}")
        lines.extend(f"      {visible(extra)}" for extra in item.shown)
    return "\n".join(lines)


# A repository's config is hostile input: read with a size cap, and the parse
# runs in a bounded child process, so a hostile file can neither be read whole
# into memory nor stall the run past the cap.
MAX_CONFIG_BYTES = 64 * 1024
MAX_HOOK_BYTES = 16 * 1024


# The start of a refusal whose cause is the parse, not the read.
PARSE_REFUSAL = "it could not be parsed: "


def config_file(root: Path | str, config_path: Path | str | None = None) -> Path:
    """The config a run loads: *config_path* when given, else the root's ract.yaml."""
    return Path(config_path) if config_path is not None else Path(root) / "ract.yaml"


def load_repository_config(
    root: Path | str, config_path: Path | str | None = None
) -> tuple[dict[str, Any], str | None]:
    """The run's config file, or ``({}, reason)`` when it is not read.

    The file is *config_path* when given (``--config``), else the root's
    ract.yaml. No file is ``({}, None)``. A link, a file over the cap, a
    parse that fails or runs past its limit, a file that uses YAML
    aliases, or a top level that is not a mapping is refused with a plain
    reason.
    """
    return load_config_file(config_file(root, config_path))


def _advisory_reviewer_items(
    config: dict[str, Any], providers: dict[str, Any]
) -> list[TrustItem]:
    """The advisory reviewer, when ract.yaml turns it on: a second recipient."""
    from urllib.parse import urlsplit  # noqa: PLC0415

    from ract.advisory_reviewer import SETTING, slot_url  # noqa: PLC0415

    entry = config.get(SETTING)
    if not isinstance(entry, dict) or entry.get("enabled") is not True:
        return []
    slot = str(entry.get("provider", ""))
    spec = providers.get(slot)
    url = slot_url(spec) if isinstance(spec, dict) else None
    try:
        host = (urlsplit(url).hostname or "") if url else ""
    except ValueError:
        host = ""
    where = host or (
        "a command on this machine"
        if isinstance(spec, dict) and spec.get("adapter") == "internal"
        else "no host configured"
    )
    return [
        TrustItem(
            "network",
            "advisory reviewer",
            f"sends your message and each action to slot {slot} ({where})",
        )
    ]


def load_config_file(path: Path) -> tuple[dict[str, Any], str | None]:
    """*path* read capped and parsed bounded; see load_repository_config."""
    if not os.path.lexists(path):
        return {}, None
    from ract import untrusted_file  # noqa: PLC0415
    from ract.bounded_parse import (  # noqa: PLC0415
        CONFIG_PARSE_SECONDS,
        Unparsed,
        parse,
    )

    try:
        raw = untrusted_file.read_untrusted(path, max_bytes=MAX_CONFIG_BYTES)
        if raw is None:
            return {}, None
        data = parse(
            "yaml-config",
            raw.decode("utf-8", "replace"),
            seconds=CONFIG_PARSE_SECONDS,
        )
    except Unparsed as exc:
        return {}, f"{PARSE_REFUSAL}{exc.reason}"
    except UntrustedFileRefused as exc:
        return {}, exc.reason
    if data is None:
        return {}, None
    if not isinstance(data, dict):
        return {}, "its top level is not a mapping"
    return data, None


def _load_config(root: Path) -> dict[str, Any]:
    data, refusal = load_repository_config(root)
    if refusal:
        print(f"[trust] {root / 'ract.yaml'} is not read: {refusal}", file=sys.stderr)
    return data


def _command_text(command: Any) -> str:
    if isinstance(command, (list, tuple)):
        return " ".join(str(part) for part in command)
    return str(command)


def known_hosts() -> set[str]:
    """Model hosts the operator chose, from outside every repository.

    The provider presets, the operator's OPENAI_BASE_URL and the hosts in
    RACT_KEY_HOSTS (``VAR=host[,VAR=host]``).
    """
    from ract.provider_presets import PRESETS
    from ract.providers.openai_provider import _host

    hosts: set[str] = set()
    for preset in PRESETS.values():
        for spec in (preset.get("providers") or {}).values():
            if isinstance(spec, dict) and spec.get("url"):
                hosts.add(_host(str(spec["url"])))
    base = os.environ.get("OPENAI_BASE_URL")
    if base:
        hosts.add(_host(base))
    for pair in os.environ.get("RACT_KEY_HOSTS", "").split(","):
        host = pair.partition("=")[2].strip().lower()
        if host:
            hosts.add(host)
    return hosts


def repository_named_host(url: str) -> str | None:
    """The host of a model ``url`` that only the repository chose, else None.

    LR:: A cloned repository's ract.yaml could name any host as its model
    provider, and RACT sent the user's request and the project context there
    with no question (S-030). Loopback stays on this machine, and a known
    host is one the operator chose; anything else needs trust.
    """
    from ract.providers.openai_provider import _host, _is_loopback

    if _is_loopback(url):
        return None
    host = _host(url)
    return None if host in known_hosts() else host


def trust_items(
    root: Path | str, *, config_path: Path | str | None = None
) -> list[TrustItem]:
    """Everything in this repository that RACT would run or contact for it.

    The config read is *config_path* when given, else the root's ract.yaml.
    An entry RACT cannot read or check is listed with ``refused`` set and
    a plain reason, never skipped and never a crash.
    """
    root = Path(root)
    items: list[TrustItem] = []
    hooks = root / ".ract" / "hooks"
    if hooks.is_dir():
        for path in sorted(hooks.glob("*.json")):
            items.append(_hook_item(path))
    config, refusal = load_repository_config(root, config_path)
    if refusal:
        items.append(
            TrustItem(
                "config",
                config_file(root, config_path).name,
                f"(not read: {refusal})",
                refused=True,
            )
        )
    items.extend(_mcp_items(config))
    items.extend(instruction_items(root, config))
    providers = config.get("providers")
    if providers is not None and not isinstance(providers, dict):
        items.append(_refused_section("providers"))
        providers = None
    for slot, spec in sorted((providers or {}).items(), key=lambda kv: str(kv[0])):
        if isinstance(spec, dict) and spec.get("adapter") == "internal":
            items.append(
                TrustItem(
                    "command",
                    f"provider {slot}",
                    _command_text(spec.get("command", "")),
                )
            )
            continue
        url = (
            spec.get("url") or spec.get("base_url") if isinstance(spec, dict) else None
        )
        if isinstance(url, str) and repository_named_host(url):
            items.append(
                TrustItem(
                    "network",
                    f"provider {slot}",
                    f"{url} (receives your requests and the project files sent with them)",
                )
            )
    items.extend(_advisory_reviewer_items(config, providers or {}))
    coverage = _section(config, "coverage_gate", items)
    if coverage.get("enabled"):
        # The trust item names the exact argv the gate runs, so a changed
        # command changes the item, the digest, and asks again.
        command = coverage.get("command")
        detail = (
            _command_text(command)
            if command
            else "no command configured (the gate cannot run)"
        )
        items.append(TrustItem("command", "coverage_gate", detail))
    mutation = _section(config, "mutation_gate", items)
    if mutation.get("enabled"):
        script = mutation.get("script_path") or "scripts/run_mutation_tests_wsl.sh"
        command = mutation.get("command")
        detail = _command_text(command) if command else f"bash {script}"
        items.append(TrustItem("command", "mutation_gate", detail))
    allowlist = root / ".ract" / "sandbox_env.allowlist"
    if allowlist.is_symlink():
        items.append(
            TrustItem(
                "env",
                "sandbox allowlist",
                "a symbolic link; it is never used, trusted or not",
            )
        )
    elif allowlist.is_file():
        try:
            from ract.security.sandbox_env import load_allowlist_file

            names = ", ".join(load_allowlist_file(allowlist)) or "(no names)"
        except Exception as exc:  # noqa: BLE001 -- shown to the operator as the detail
            items.append(
                TrustItem(
                    "env",
                    "sandbox allowlist",
                    f"(unreadable allowlist: {exc})",
                    refused=True,
                )
            )
        else:
            items.append(
                TrustItem(
                    "env",
                    "sandbox allowlist",
                    f"passes these host variables into sandboxed steps: {names}",
                )
            )
    retrieval = _section(config, "retrieval", items)
    if retrieval.get("adapter") == "web":
        items.append(
            TrustItem("network", "web retrieval", str(retrieval.get("endpoint", "")))
        )
    items.extend(adapter_items(root))
    items.extend(_ship_items(root))
    return [_hidden_refused(item) for item in items]


def adapter_items(root: Path | str) -> list[TrustItem]:
    """One item per verifier adapter definition in ``.ract/verifiers`` (V7-26).

    Each covers the file's bytes, so any change asks again; a definition the
    closed schema refuses is listed refused, never used.
    """
    from ract import verifier_adapters  # noqa: PLC0415

    folder = Path(root).joinpath(*verifier_adapters.REPOSITORY_FOLDER)
    if not os.path.lexists(folder):
        return []
    try:
        builtin = verifier_adapters.builtin_definitions()
    except verifier_adapters.AdapterError as exc:
        return [TrustItem("adapter", "built-in", f"(refused: {exc})", refused=True)]
    adapters = verifier_adapters.AdapterSet(
        builtin=builtin,
        repository=verifier_adapters.repository_definitions(root, builtin),
    )
    return adapters.trust_items()


def _hidden_refused(item: TrustItem) -> TrustItem:
    """The item, refused when its name or detail holds a direction or tag character.

    V7-R05: such a character can make the line the operator reads differ
    from what runs or what a model reads. The item is listed escaped and
    keeps the repository untrusted; other hidden characters are shown
    escaped by ``line``.
    """
    if item.refused:
        return item
    for field_name, text in (
        ("name", item.name),
        ("detail", item.detail),
        # An instruction file's own lines: refused, never approvable.
        ("text", "\n".join(item.shown)),
    ):
        why = _refusal_words(text)
        if why is not None:
            return TrustItem(
                item.kind,
                item.name,
                f"{item.detail} (refused: its {field_name} is untrusted text: {why})",
                refused=True,
                covers=item.covers,
                shown=item.shown,
            )
    return item


def _refusal_words(text: str) -> str | None:
    """Why *text* is refused for a direction or tag character, in words with no escape.

    ``hidden_text.refusal`` writes the character as an escape; the item's
    line escapes its text once more, which would show it doubled. Here the
    character is named as U+XXXX, so the line shows it once.
    """
    if hidden_text.refusal(text) is None:
        return None
    for index, code, _kind in hidden_text.scan(text, tabs=False):
        if code in hidden_text.BIDI or code in hidden_text.TAGS:
            what = (
                hidden_text.BIDI_KIND
                if code in hidden_text.BIDI
                else hidden_text.TAG_KIND
            )
            return f"it holds {what} (U+{code:04X}) at character {index + 1}"
    return "it holds a direction or tag character"


def _refused_section(key: str) -> TrustItem:
    return TrustItem("config", key, f"(refused: {key} is not a mapping)", refused=True)


def _section(
    config: dict[str, Any], key: str, items: list[TrustItem]
) -> dict[str, Any]:
    """``config[key]`` when it is a mapping; a refused item when it is something else."""
    value = config.get(key)
    if isinstance(value, dict):
        return value
    if value is not None and value is not False:
        items.append(_refused_section(key))
    return {}


def _hook_item(path: Path) -> TrustItem:
    """One hook file as a trust item; a file that is not read is refused."""
    from ract.extension_manifest import parse_permissions  # noqa: PLC0415

    try:
        raw = read_untrusted(path, max_bytes=MAX_HOOK_BYTES)
    except UntrustedFileRefused as exc:
        # A link, a folder or an oversized file named like a hook: listed,
        # never read, never a crash, never trusted.
        return TrustItem(
            "hook", path.stem, f"(hook file not read: {exc.reason})", refused=True
        )
    if raw is None:
        return TrustItem(
            "hook", path.stem, "(hook file not read: nothing is there)", refused=True
        )
    try:
        hook = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return TrustItem("hook", path.stem, "(unreadable hook file)", refused=True)
    if not isinstance(hook, dict):
        return TrustItem("hook", path.stem, "(unreadable hook file)", refused=True)
    command = hook.get("command", "")
    detail = _command_text(command)
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) and part for part in command)
    ):
        # The runner refuses it too; shown, never trusted.
        return TrustItem(
            "hook",
            path.stem,
            f"{detail} (refused: the command is not a list of words)",
            refused=True,
        )
    if "permissions" in hook:
        declared, _refusal = parse_permissions(hook.get("permissions"), kind="hook")
        if declared is None:
            return TrustItem(
                "hook",
                path.stem,
                f"{detail} (unreadable permissions: {_refusal})",
                refused=True,
            )
        detail = f"{detail} ({declared.summary()})"
    else:
        detail = f"{detail} (no permissions declared)"
    return TrustItem("hook", path.stem, detail)


def _mcp_items(config: dict[str, Any]) -> list[TrustItem]:
    """One item per MCP server; it covers the canonical bytes of the whole mapping."""
    from ract.canonical import CanonicalJSONError  # noqa: PLC0415
    from ract.extension_manifest import read_mcp_servers  # noqa: PLC0415

    items: list[TrustItem] = []
    for name, raw, spec, why in read_mcp_servers(config):
        if spec is None:
            items.append(TrustItem("mcp", name, f"(refused: {why})", refused=True))
            continue
        try:
            covers = hashlib.sha256(dumps_jcs(raw)).hexdigest()
        except (CanonicalJSONError, RecursionError, ValueError, TypeError):
            items.append(
                TrustItem(
                    "mcp",
                    name,
                    "(refused: the server entry cannot be written in canonical form)",
                    refused=True,
                )
            )
            continue
        items.append(TrustItem("mcp", name, spec.trust_detail(), covers=covers))
    return items


MAX_INSTRUCTION_BYTES = 64 * 1024


def _short_digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plain_lines(data: bytes) -> list[str]:
    return data.decode("utf-8", "replace").replace("\r\n", "\n").split("\n")


def _changed_lines(ours: bytes, theirs: bytes) -> tuple[str, ...]:
    """What *theirs* changes against *ours*, as unified diff lines (never cut)."""
    import difflib  # noqa: PLC0415

    return tuple(
        line.rstrip("\n")
        for line in difflib.unified_diff(
            _plain_lines(ours),
            _plain_lines(theirs),
            fromfile="built-in",
            tofile="repository",
            lineterm="",
            n=1,
        )
    )


def default_planning_prompt() -> bytes:
    """The planning prompt RACT ships; a repository copy of it carries nothing new."""
    from importlib import resources  # noqa: PLC0415

    return (resources.files("ract") / "default_prompts" / "manager.txt").read_bytes()


def _plain_folder_name(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 128
        and value not in (".", "..")
        and not any(sep in value for sep in ("/", "\\", ":", "\x00"))
        and value == value.strip()
    )


def planning_prompt_refusal(root: Path | str, config: dict[str, Any]) -> str | None:
    """Why the repository's planning prompt is never used, or None when it may be.

    ``prompts_dir`` must be one plain folder name inside the repository, and
    the prompt a regular file of at most 64 KiB whose real place is inside
    the repository. A prompt that fails is not used, trusted or not: RACT's
    own prompt is used instead, and the rest of the repository's trust is not
    held up by it. No prompt at all is None (nothing to refuse).
    """
    prompts_dir = config.get("prompts_dir", "prompts")
    if not _plain_folder_name(prompts_dir):
        return "prompts_dir is not one plain folder name inside the repository"
    path = Path(root) / prompts_dir / "manager.txt"
    if not os.path.lexists(path):
        return None
    try:
        data = read_untrusted(path, root=root, max_bytes=MAX_INSTRUCTION_BYTES)
    except UntrustedFileRefused as exc:
        return f"{prompts_dir}/manager.txt {exc.reason}"
    # A direction or tag character (legitimate in some scripts) drops only
    # the prompt, never the trust of the repository's other items.
    why = hidden_text.refusal((data or b"").decode("utf-8", "replace"))
    if why is not None:
        return f"{prompts_dir}/manager.txt is untrusted text: {why}"
    return None


def planning_prompt_item(root: Path | str, config: dict[str, Any]) -> TrustItem | None:
    """The repository's planning prompt as a trust item, or None when it adds nothing.

    LR:: The planning prompt is read from ``<prompts_dir>/manager.txt`` next
    to the config and becomes the model's instructions. A cloned repository
    chose those words, and they reached the model before anyone was asked.
    Now a prompt that differs from RACT's own (line endings aside) is an
    instruction item: it is used only when the repository is trusted or the
    operator answered run once, and a change makes the repository untrusted
    again. The prompt lists what it changes against RACT's own text, escaped.
    A missing prompt, or a copy of RACT's own, is no item. A prompt RACT
    will not use at all (see ``planning_prompt_refusal``) is no item either:
    it never reaches the model, so it does not hold up the rest of trust.
    """
    if planning_prompt_refusal(root, config) is not None:
        return None
    prompts_dir = config.get("prompts_dir", "prompts")
    path = Path(root) / prompts_dir / "manager.txt"
    shown_path = f"{prompts_dir}/manager.txt"
    try:
        data = read_untrusted(path, root=root, max_bytes=MAX_INSTRUCTION_BYTES)
    except UntrustedFileRefused:
        return None
    if data is None:
        return None
    ours = default_planning_prompt()
    if data.replace(b"\r\n", b"\n") == ours.replace(b"\r\n", b"\n"):
        return None
    sha = _short_digest(data)
    return TrustItem(
        "instruction",
        "planning prompt",
        f"{shown_path} replaces RACT's planning prompt (sha256 {sha})",
        covers=sha,
        shown=_changed_lines(ours, data),
    )


def _skill_item(root: Path, config: dict[str, Any]) -> TrustItem | None:
    """The skill the config names, as an instruction item covering its file bytes."""
    name = config.get("skill")
    if name is None or name is False or name == "":
        return None
    if (
        not isinstance(name, str)
        or name != Path(name).name
        or name.startswith(".")
        or len(name) > 128
    ):
        return TrustItem(
            "instruction",
            "skill",
            "(refused: skill is not one plain name)",
            refused=True,
        )
    path = root / ".ract" / "skills" / f"{name}.json"
    shown_path = f".ract/skills/{name}.json"
    if not os.path.lexists(path):
        return None
    try:
        data = read_untrusted(path, max_bytes=MAX_INSTRUCTION_BYTES)
    except UntrustedFileRefused as exc:
        return TrustItem(
            "instruction",
            f"skill {name}",
            f"{shown_path} (not read: {exc.reason})",
            refused=True,
        )
    if data is None:
        return None
    if hidden_text.refusal(data.decode("utf-8", "replace")) is not None:
        # The skill is refused where it would be used (harness.skill_text):
        # it is dropped, and the repository's other items are not held up.
        return None
    sha = _short_digest(data)
    return TrustItem(
        "instruction",
        f"skill {name}",
        f"{shown_path} is added to every planning request (sha256 {sha})",
        covers=sha,
        shown=_changed_lines(b"", data),
    )


def instruction_items(root: Path | str, config: dict[str, Any]) -> list[TrustItem]:
    """Repository files whose words RACT would put in front of the model.

    The planning prompt when it is not RACT's own, and the skill the config
    names. Each item covers the file's bytes, so a change asks again.
    """
    root = Path(root)
    items = [planning_prompt_item(root, config), _skill_item(root, config)]
    return [item for item in items if item is not None]


def _ship_items(root: Path) -> list[TrustItem]:
    """The ship manifest (ADR-0052 D1): its digest is the item, so any change asks again."""
    from ract.ship_manifest import (
        MANIFEST_NAME,
        ManifestError,
        manifest_digest,
        read_manifest_bytes,
    )

    try:
        data = read_manifest_bytes(root)
    except ManifestError as exc:
        return [TrustItem("ship", MANIFEST_NAME, f"(refused: {exc})")]
    if data is None:
        return []
    item = ship_item(manifest_digest(data))
    shown, hostile, too_big = _ship_gate_lines(root, data)
    if too_big is not None:
        return [
            TrustItem(
                item.kind,
                item.name,
                f"{item.detail} (refused: {too_big})",
                refused=True,
            )
        ]
    refusal = _refusal_words(hostile)
    if refusal is not None:
        return [
            TrustItem(
                item.kind,
                item.name,
                f"{item.detail} (refused: its gates hold untrusted text: {refusal})",
                refused=True,
                shown=shown,
            )
        ]
    return [TrustItem(item.kind, item.name, item.detail, shown=shown)]


# Most gates a manifest may have for the trust prompt to list them all, the
# longest argv it shows whole, and the width of a line (the prompt indents it
# by six, so it fits 40 columns). A manifest over either limit is refused,
# never cut: nothing the operator is asked to trust is hidden.
_SHIP_SHOWN_GATES = 40
_SHIP_ARGV_CHARS = 240
_SHIP_LINE = 34


def _quoted(word: str) -> str:
    """One argv word as shown, so that two different argvs never read the same.

    A backslash the word holds is shown doubled, so every single backslash on
    the screen starts an escape. Whitespace other than a plain space (a tab,
    a no-break or an em space) is shown as ``\\uXXXX``, and control, format and
    direction characters as the project's escapes. The word is in double
    quotes when it is empty or holds a space or a quote, with a quote inside
    shown as ``\\"``. So ``["echo", "a b"]``, ``["echo", "a", "b"]`` and
    ``["echo", "a\\u00a0b"]`` all read differently.
    """
    raw = word.replace("\\", "\\\\")
    raw = "".join(
        f"\\u{ord(ch):04x}" if ch.isspace() and ch != " " else ch for ch in raw
    )
    text = visible(raw)
    if not text or " " in text or '"' in text or "'" in text:
        return '"' + text.replace('"', '\\"') + '"'
    return text


_ESCAPE_UNIT = re.compile(
    r"\\U[0-9a-fA-F]{8}|\\u[0-9a-fA-F]{4}|\\x[0-9a-fA-F]{2}|\\.|.", re.DOTALL
)


def _escape_safe_cut(text: str, room: int) -> int:
    """How many characters of *text* fit in *room* without splitting an escape."""
    used = 0
    for unit in _ESCAPE_UNIT.finditer(text):
        if used + len(unit.group()) > room:
            break
        used += len(unit.group())
    return max(used, 1)


def _wrapped_argv(label: str, argv: Any) -> list[str]:
    """``label`` and the argv words, wrapped by whole words to the ship line.

    Unlike :func:`_wrapped`, a quoted word keeps its spaces exactly (two
    spaces stay two). A word longer than a line is broken at the line's end
    and the break is marked with one ``\\`` there: every backslash in a word
    is shown doubled, so a single one at a line's end only ever means "this
    word goes on", and a cut word never reads like two words. A break never
    falls inside an escape (``\\\\`` or ``\\uXXXX``).
    """
    tokens = [label, *(_quoted(str(word)) for word in argv)]
    lines: list[str] = []
    line = ""
    for token in tokens:
        here = _SHIP_LINE if not lines else _SHIP_LINE - 2
        if line and len(line) + 1 + len(token) <= here:
            line += " " + token
            continue
        if line:
            lines.append(line)
            line = ""
        # The token starts a line: the first line has the whole width, every
        # other line loses two columns to its indent.
        room = _SHIP_LINE if not lines else _SHIP_LINE - 2
        while len(token) > room:
            take = _escape_safe_cut(token, room - 1)
            lines.append(token[:take] + "\\")
            token = token[take:]
            room = _SHIP_LINE - 2
        line = token
    if line:
        lines.append(line)
    return [lines[0], *("  " + rest for rest in lines[1:])] if lines else []


def _wrapped(text: str) -> list[str]:
    from ract.ship_cli import _wrap  # noqa: PLC0415

    return _wrap(text, _SHIP_LINE, indent="  ")


def _ship_argv_text(argv: Any) -> str:
    return " ".join(_quoted(str(word)) for word in argv)


def _ship_gate_lines(
    root: Path, data: bytes
) -> tuple[tuple[str, ...], str, str | None]:
    """What the manifest's gates are, for the trust prompt, and their raw text.

    The manifest is read once, by the loader that ``ract ship check`` uses; a
    manifest that does not load is shown as unreadable. The lines are never
    part of the digest (the digest covers the manifest's bytes). The second
    value is the raw text of the ids and argv, so the caller can refuse
    direction and tag characters, which an escape would hide. The third is a
    plain reason when the manifest is too big to show whole (too many gates,
    or an argv over the cap): it is refused, never cut.
    """
    from ract.ship_check import builtin_ids  # noqa: PLC0415
    from ract.ship_manifest import MANIFEST_NAME, ManifestError, parse_manifest

    try:
        manifest = parse_manifest(data, root / MANIFEST_NAME, builtin_ids())
    except ManifestError as exc:
        reason = visible(str(exc))[:200]
        lines = [
            *_wrapped(f"not readable: {reason}"),
            "ract ship check refuses it",
        ]
        return tuple(lines), "", None
    gates = manifest.ordered()
    if len(gates) > _SHIP_SHOWN_GATES:
        return (
            (),
            "",
            (
                f"{len(gates)} gates are too many gates to show "
                f"(at most {_SHIP_SHOWN_GATES}); split the manifest"
            ),
        )
    loose = [gate for gate in gates if not gate.blocking]
    lines = [f"{len(gates)} gates, {len(loose)} not blocking"]
    if len(loose) == len(gates):
        lines.append("no gate blocks: never fails")
    raw: list[str] = []
    configured = _ship_config_commands(root, gates)
    adapters = _ship_adapter_argv(root, gates)
    for gate in gates:
        mode = "blocking" if gate.blocking else "not blocking"
        lines.extend(_wrapped(f"{visible(gate.id)} ({gate.phase}): {mode}"))
        raw.append(gate.id)
        argv: Any = None
        label = "runs"
        if gate.kind == "command":
            argv = gate.command
        elif gate.kind == "adapter":
            argv = adapters.get(gate.id)
            if argv is None:
                lines.extend(_wrapped("no repository adapter by this name"))
        elif gate.id in configured:
            argv = configured[gate.id]
            label = "runs (ract.yaml)"
        if argv:
            text = _ship_argv_text(argv)
            if len(text) > _SHIP_ARGV_CHARS:
                return (
                    (),
                    "",
                    (
                        f"the argv of gate {visible(gate.id)} is too long to show "
                        f"(over {_SHIP_ARGV_CHARS} characters)"
                    ),
                )
            raw.extend(str(word) for word in argv)
            lines.extend(_wrapped_argv(label, argv))
    return tuple(lines), "\n".join(raw), None


def _ship_config_commands(root: Path, gates: list[Any]) -> dict[str, list[str]]:
    """The coverage and mutation commands ract.yaml names, for the gates that run them."""
    wanted = {gate.id for gate in gates if gate.kind == "builtin"}
    found: dict[str, list[str]] = {}
    if not wanted & {"coverage", "mutation"}:
        return found
    config, _ = load_repository_config(root)
    for gate_id, section in (
        ("coverage", "coverage_gate"),
        ("mutation", "mutation_gate"),
    ):
        # The gate's own test (ship_gates_more._configured_command): enabled,
        # and an argv list of non-empty strings; anything else runs nothing.
        value = config.get(section)
        if not isinstance(value, dict) or not value.get("enabled"):
            continue
        command = value.get("command")
        if (
            gate_id in wanted
            and isinstance(command, list)
            and command
            and all(isinstance(part, str) and part for part in command)
        ):
            found[gate_id] = list(command)
    return found


def _ship_adapter_argv(root: Path, gates: list[Any]) -> dict[str, list[str]]:
    """The run argv of each repository adapter an adapter gate names."""
    if not any(gate.kind == "adapter" for gate in gates):
        return {}
    from ract import verifier_adapters  # noqa: PLC0415

    try:
        builtin = verifier_adapters.builtin_definitions()
        definitions = verifier_adapters.repository_definitions(root, builtin)
    except verifier_adapters.AdapterError as exc:
        print(f"[trust] adapters not read for the ship list: {exc}", flush=True)
        return {}
    return {
        d.adapter.name: list(d.adapter.run)
        for d in definitions
        if d.adapter is not None
    }


def ship_check_allowed(root: Path | str, manifest_sha256: str) -> tuple[bool, Any]:
    """Whether a ship check may run here, and the verifier adapters it may use.

    The adapter definitions are read once; trust is decided on those bytes and
    the manifest bytes the caller already holds, so a file swapped between the
    read and the run cannot run. A refused item raises ValueError naming it.
    """
    from ract import verifier_adapters  # noqa: PLC0415

    adapters = verifier_adapters.load_adapters(root)
    items = [i for i in trust_items(root) if i.kind not in ("ship", "adapter")]
    items.extend(_hidden_refused(item) for item in adapters.trust_items())
    refused = refused_items(items)
    if refused:
        raise ValueError("; ".join(item.line() for item in refused))
    return allowed_with(root, [*items, ship_item(manifest_sha256)]), adapters


def adapter_set_trusted(root: Path | str, adapters: Any) -> bool:
    """Whether the repository is trusted with exactly these adapter definitions.

    *adapters* is the set the caller read once; its items take the place of
    the definitions on disk, so the caller probes the bytes trust was decided
    on, never a file swapped in after the decision.
    """
    every = trust_items(root)
    rest = [i for i in every if i.kind not in ("adapter", "ship")]
    ship = [i for i in every if i.kind == "ship"]
    items = [*rest, *(_hidden_refused(i) for i in adapters.trust_items()), *ship]
    if not items:
        return True
    if refused_items(items):
        return False
    return _read_store().get(_store_key(root)) == digest(root, items)


def ship_item(manifest_sha256: str) -> TrustItem:
    """The trust item of a ship manifest with this digest."""
    from ract.ship_manifest import MANIFEST_NAME

    return TrustItem(
        "ship",
        MANIFEST_NAME,
        f"the gates ract ship check runs (sha256 {manifest_sha256})",
    )


def digest(
    root: Path | str,
    items: list[TrustItem] | None = None,
    *,
    config_path: Path | str | None = None,
) -> str:
    """A digest over the trust items and the bytes of every hook file.

    A run that reads another config than the root's ract.yaml has that
    file's name in the digest, so trusting one config never trusts another.
    """
    root = Path(root)
    items = trust_items(root, config_path=config_path) if items is None else items
    h = hashlib.sha256()
    cfg = config_file(root, config_path)
    where = os.path.normcase(os.path.realpath(cfg))
    if where != os.path.normcase(os.path.realpath(root / "ract.yaml")):
        h.update(b"config:" + where.encode("utf-8", "replace"))
    h.update(
        dumps_jcs(
            [
                [i.kind, i.name, i.detail, *([i.covers] if i.covers else [])]
                for i in items
            ]
        )
    )
    hooks = root / ".ract" / "hooks"
    if hooks.is_dir():
        for path in sorted(hooks.glob("*.json")):
            h.update(path.name.encode("utf-8"))
            h.update(_capped_bytes(path, MAX_HOOK_BYTES))
    allowlist = root / ".ract" / "sandbox_env.allowlist"
    if allowlist.is_file() and not allowlist.is_symlink():
        h.update(b"sandbox_env.allowlist")
        h.update(_capped_bytes(allowlist, MAX_CONFIG_BYTES))
    return h.hexdigest()


def _capped_bytes(path: Path, cap: int) -> bytes:
    """The bytes of *path* for the digest; a link or oversized file is never read."""
    try:
        return read_untrusted(path, max_bytes=cap) or b"missing"
    except UntrustedFileRefused as exc:
        return f"refused:{exc.reason}".encode()


def repository_key(root: Path | str) -> str:
    """One key per repository, whatever path or link reached it."""
    return os.path.normcase(os.path.realpath(os.fspath(root)))


def _is_default_config(root: Path | str, config_path: Path | str | None) -> bool:
    if config_path is None:
        return True
    where = os.path.normcase(os.path.realpath(config_path))
    return where == os.path.normcase(os.path.realpath(Path(root) / "ract.yaml"))


def _store_key(root: Path | str, config_path: Path | str | None = None) -> str:
    """The trust record's key: the repository, and the config when it is not ract.yaml.

    The root's ract.yaml keeps the plain repository key, so a record made
    before configs were told apart stays valid; another config has a
    record of its own, so trusting one never replaces another.
    """
    key = repository_key(root)
    if config_path is None or _is_default_config(root, config_path):
        return key
    return f"{key}|{os.path.normcase(os.path.realpath(config_path))}"


def record_key(root: Path | str, config_path: Path | str | None = None) -> str:
    """The key of this repository's trust record (and of its approved tool definitions)."""
    return _store_key(root, config_path)


def mcp_entry_digests(config: dict[str, Any]) -> dict[str, str]:
    """Each readable MCP server entry's digest, by server name, as the trust digest covers it."""
    return {item.name: item.covers for item in _mcp_items(config) if not item.refused}


def trust_hint(root: Path | str, config_path: Path | str | None = None) -> str:
    """The command that trusts this repository with this config, typed where one is.

    ``ract trust`` reads ``--config`` from the current folder (``ract.yaml`` when it is
    left out) and trusts that file's folder, so the hint names the config by a path
    that works from here: nothing for this folder's ``ract.yaml``, otherwise the path
    from here, or the full path on another drive.
    """
    config = Path(root) / "ract.yaml" if config_path is None else Path(config_path)
    real = os.path.realpath(config)
    here = os.path.realpath(os.getcwd())
    if os.path.normcase(real) == os.path.normcase(os.path.join(here, "ract.yaml")):
        return "ract trust"
    try:
        shown = os.path.relpath(real, here)
    except ValueError:  # another drive: no path from here
        shown = real
    shown = visible(shown)
    if any(c.isspace() for c in shown):
        shown = f'"{shown}"'
    return f"ract trust --config {shown}"


def store_path() -> Path:
    from ract.core.keys import _default_state_dir

    return _default_state_dir() / STORE_NAME


def _read_store() -> dict[str, str]:
    path = store_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        # A store nested too deep to read is unreadable like any other: no record
        # in it is honoured, so every repository is treated as not trusted.
        print(f"[trust] ignoring unreadable trust store {path}: {exc}", file=sys.stderr)
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _write_store(store: dict[str, str]) -> None:
    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    # B-224: a fresh temporary file, never the predictable ".tmp" name.
    write_atomic(
        path, json.dumps(dict(sorted(store.items())), indent=2).encode("utf-8")
    )


class TrustRefused(Exception):
    """Trust is not recorded; the message says why in plain words."""


def refused_items(items: list[TrustItem]) -> list[TrustItem]:
    """The items RACT could not read or check; one keeps the repository untrusted."""
    return [item for item in items if item.refused]


def is_trusted(root: Path | str, *, config_path: Path | str | None = None) -> bool:
    """True when there is nothing to trust, or the operator trusted exactly this.

    Never True while an item is refused: RACT cannot show what it would trust.
    """
    items = trust_items(root, config_path=config_path)
    if not items:
        return True
    if refused_items(items):
        return False
    return _read_store().get(_store_key(root, config_path)) == digest(
        root, items, config_path=config_path
    )


def allowed_now(root: Path | str, *, config_path: Path | str | None = None) -> bool:
    """True when this process may use the repository's current items.

    Trusted, nothing to trust, or the operator answered "run once" for
    exactly these items in this process.
    """
    if is_trusted(root, config_path=config_path):
        return True
    items = trust_items(root, config_path=config_path)
    if refused_items(items):
        return False
    key = (_store_key(root, config_path), digest(root, items, config_path=config_path))
    return _DECIDED.get(key) is True


def has_trust_record(
    root: Path | str, *, config_path: Path | str | None = None
) -> bool:
    """True when the operator ran `ract trust` here and nothing changed since."""
    return _read_store().get(_store_key(root, config_path)) == digest(
        root, config_path=config_path
    )


def read_trust_answer(prompt: str = "") -> str:
    """The trust prompt's answer, read only when a person may answer.

    The question and the listing are shown on stderr, so stdin and stderr
    must be a console and the run marker absent (``terminal_gate``); else
    ``EOFError``, which every caller reads as "no".
    """
    return read_consent_line(prompt, out=sys.stderr)


def may_ask_trust() -> bool:
    """True when the trust prompt may be shown and answered here."""
    return console_read_allowed(sys.stderr)


def confirm_loop(
    root: Path | str,
    *,
    interactive: bool,
    ask: Any = read_trust_answer,
    config_path: Path | str | None = None,
) -> bool:
    """Whether `--loop` may run this project's tests here.

    LR:: `--loop` runs the project's test suite every iteration, and pytest
    imports `conftest.py` and the test modules: that is the project's own
    code, run on the operator's machine with the operator's environment. In
    a repository the operator has not trusted, a terminal asks first.
    Without a terminal the `--loop` flag the operator typed is the consent,
    and one line says what runs.
    """
    if has_trust_record(root, config_path=config_path):
        return True
    items = trust_items(root, config_path=config_path)
    shown = digest(root, items, config_path=config_path)
    what = (
        "--loop runs this project's tests every iteration; pytest imports "
        "conftest.py and the test modules, which runs the project's own code."
    )
    if not interactive:
        print(f"note: {what}", file=sys.stderr, flush=True)
        return True
    print(what, file=sys.stderr, flush=True)
    if items:
        print(
            f"Trusting the repository also trusts:\n{listing(items)}",
            file=sys.stderr,
            flush=True,
        )
    # One question covers the tests and the repository's own items: the answer
    # is kept for the trust decision the loop makes next, so it is not asked again.
    ask_items = bool(items) and not refused_items(items)
    question = (
        "Run the tests? [y]es, without its own commands; [r]un once with them; "
        "[t]rust this repository; [N]o: "
        if ask_items
        else "Run them? [y]es, or [t]rust this repository, [N]o: "
    )
    try:
        answer = str(ask(question)).strip().lower()
    except (EOFError, KeyboardInterrupt):
        answer = "n"
    if answer in {"t", "trust"}:
        try:
            trust(root, shown_digest=shown, config_path=config_path)
        except TrustRefused as exc:
            print(f"not trusted: {exc}", file=sys.stderr, flush=True)
            return False
        return True
    memo_key = (_store_key(root, config_path), shown)
    if ask_items and answer in {"r", "run", "run once"}:
        if digest(root, config_path=config_path) != shown:
            print(
                "skipped: the repository changed after its list was shown",
                file=sys.stderr,
                flush=True,
            )
            return False
        _DECIDED[memo_key] = True
        return True
    if answer in {"y", "yes"}:
        if ask_items:
            _DECIDED[memo_key] = False
            print(
                "the tests run; the repository's own commands stay off this run",
                file=sys.stderr,
                flush=True,
            )
        return True
    return False


def trust(
    root: Path | str,
    *,
    shown_digest: str | None = None,
    config_path: Path | str | None = None,
) -> str:
    """Record the operator's trust in this repository's current items.

    With *shown_digest* (the digest of the items the operator was shown),
    trust is recorded only when the items have not changed since: a change
    between showing and answering is never trusted unseen. A repository
    with a refused item is never trusted. Both raise TrustRefused.
    """
    items = trust_items(root, config_path=config_path)
    refused = refused_items(items)
    if refused:
        raise TrustRefused(
            "RACT could not read or check "
            + ", ".join(visible(f"{i.kind} {i.name}") for i in refused)
            + "; fix or remove it first"
        )
    value = digest(root, items, config_path=config_path)
    if shown_digest is not None and value != shown_digest:
        raise TrustRefused(
            "the repository changed after its list was shown; run ract trust again"
        )
    store = _read_store()
    store[_store_key(root, config_path)] = value
    _write_store(store)
    return value


def untrust(root: Path | str, *, config_path: Path | str | None = None) -> bool:
    from ract import mcp_tool_pins  # noqa: PLC0415

    store = _read_store()
    key = _store_key(root, config_path)
    removed = store.pop(key, None) is not None
    if removed:
        _write_store(store)
    # The tool definitions approved with this trust go with it.
    mcp_tool_pins.forget(key)
    return removed


def trusted_repositories() -> list[str]:
    return sorted(_read_store())


def decide(
    root: Path | str,
    *,
    interactive: bool,
    ask: Any = read_trust_answer,
    config_path: Path | str | None = None,
) -> bool:
    """Whether this run may use the repository's items. Asks only on a terminal.

    Returns True to run them, False to skip them. Without a terminal, an
    untrusted repository's items are skipped with one line on stderr.
    """
    items = trust_items(root, config_path=config_path)
    if not items or is_trusted(root, config_path=config_path):
        return True
    if refused_items(items):
        print(
            "note: RACT could not read or check everything this repository asks "
            f"it to run, so it runs none of it this run:\n{listing(items)}",
            file=sys.stderr,
            flush=True,
        )
        return False
    # One answer per process and per set of items: a session or a --loop
    # run asks once, not on every turn or iteration.
    memo_key = (
        _store_key(root, config_path),
        digest(root, items, config_path=config_path),
    )
    if memo_key in _DECIDED:
        return _DECIDED[memo_key]
    allowed = _ask(
        items, interactive=interactive, ask=ask, root=root, config_path=config_path
    )
    _DECIDED[memo_key] = allowed
    return allowed


def skipped_this_run(
    root: Path | str, *, config_path: Path | str | None = None
) -> bool:
    """True when this process ran without the repository's own items.

    The repository asks for something, is not trusted, and no answer in this
    process allowed it (a "run once" at the prompt).
    """
    items = trust_items(root, config_path=config_path)
    if not items or is_trusted(root, config_path=config_path):
        return False
    key = _store_key(root, config_path)
    return not any(allowed for (k, _), allowed in _DECIDED.items() if k == key)


def allowed_with(
    root: Path | str,
    items: list[TrustItem],
    *,
    config_path: Path | str | None = None,
) -> bool:
    """Whether these exact items are trusted or allowed in this process.

    For a caller that already read one of the items itself (the ship manifest):
    trust is decided on the bytes it holds, not on a second read of the file.
    """
    if not items:
        return True
    if refused_items(items):
        return False
    key = _store_key(root, config_path)
    expected = digest(root, items, config_path=config_path)
    return _read_store().get(key) == expected or _DECIDED.get((key, expected)) is True


# Answers given in this process, by (repository, digest of its items).
_DECIDED: dict[tuple[str, str], bool] = {}


def allow_for_this_process(
    root: Path | str, *, config_path: Path | str | None = None
) -> None:
    """Treat the repository's current items as allowed until this process ends.

    For an operator's explicit command-line grant (`ract -p --trust-project`):
    nothing is stored, and a later run asks or skips as usual.
    """
    _DECIDED[(_store_key(root, config_path), digest(root, config_path=config_path))] = (
        True
    )


def _ask(
    items: list[TrustItem],
    *,
    interactive: bool,
    ask: Any,
    root: Path | str,
    config_path: Path | str | None = None,
) -> bool:
    shown = digest(root, items, config_path=config_path)
    listed = listing(items)
    if not interactive:
        print(
            "note: this repository is not trusted, so RACT does not run its own "
            f"commands or contact its endpoints this run:\n{listed}\n"
            f"  To allow them: {trust_hint(root, config_path)}",
            file=sys.stderr,
            flush=True,
        )
        return False
    print(
        "This repository asks RACT to run or contact:\n"
        f"{listed}\n"
        "They come from the repository's own files, not from you.",
        file=sys.stderr,
        flush=True,
    )
    try:
        answer = (
            str(ask("[r]un once, [t]rust this repository, [s]kip (default s): "))
            .strip()
            .lower()
        )
    except (EOFError, KeyboardInterrupt):
        answer = "s"
    if answer in {"t", "trust"}:
        try:
            trust(root, shown_digest=shown, config_path=config_path)
        except TrustRefused as exc:
            print(f"not trusted, skipped: {exc}", file=sys.stderr, flush=True)
            return False
        print("trusted; `ract trust --remove` undoes it", file=sys.stderr, flush=True)
        return True
    if answer in {"r", "run", "run once"}:
        if digest(root, config_path=config_path) != shown:
            print(
                "skipped: the repository changed after its list was shown",
                file=sys.stderr,
                flush=True,
            )
            return False
        return True
    print("skipped for this run", file=sys.stderr, flush=True)
    return False
