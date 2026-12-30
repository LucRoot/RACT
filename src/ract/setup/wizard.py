"""`ract setup`: from an empty directory to a working ract.yaml (B-015).

LR:: A first-time user had to know a preset name, a local URL, an
environment variable and a model size before RACT would run. Setup checks
the machine, offers a model server that is already running, and otherwise
asks local or cloud: for local it recommends a model for the memory the
user gives it and prints how to start one (it never downloads); for cloud
it names the environment variable for the key and checks only that it is
set. It writes ract.yaml atomically, never over an existing one, then runs
one tiny completion to prove the config works.

No key is read, written or printed by setup: the config holds ``${NAME}``
and the provider reads the value when it sends a request, as on any run.
"""

from __future__ import annotations

import difflib
import os
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ract import config_errors
from ract.atomic_write import write_atomic
from ract.git_run import run_git
from ract import egress_scan, redaction
from ract.console_interrupt import read_line
from ract.provider_presets import (
    PRESETS,
    PresetOverrideError,
    get_preset,
    list_presets,
    preset_url_overrides,
)
from ract.setup import host_probe, local_probe, tiers
from ract.tui import terminal_width
from ract.config_errors import load_yaml
from ract.config_errors import yaml_problem

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_INTERRUPTED = 5
EXIT_PROVIDER = 6

CONFIG_NAME = "ract.yaml"
DRAFT_NAME = "ract.yaml.draft"

DEFAULT_ANSWERS = """\
# Answers for `ract setup --answers FILE`. Every field is optional.
provider: local          # local or cloud
local:
  url: null              # null: use the first server that answers on a default port
  model: null            # null: the first model the server reports
cloud:
  preset: openai         # one of: {cloud}
  model: null            # null: the preset's default model
check: true              # run one tiny completion with the written config
git_init: false          # run `git init` when this directory is not a repository
reconfigure: false       # write ract.yaml.draft next to an existing ract.yaml
"""

_ENV_VARS = {
    # PRESETS itself: this runs at import, before a malformed override can be refused.
    name: str(PRESETS[name]["providers"][name].get("api_key", ""))[2:-1]
    for name in list_presets()
    if name != "local"
}


class SetupError(Exception):
    """A setup that cannot continue; ``code`` is the process exit code."""

    def __init__(self, message: str, code: int = EXIT_USAGE) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Answers:
    provider: str = "local"
    local_url: str | None = None
    local_model: str | None = None
    cloud_preset: str = "openai"
    cloud_model: str | None = None
    check: bool = True
    git_init: bool = False
    reconfigure: bool = False
    add_provider: bool = False

    @classmethod
    def from_yaml(cls, text: str) -> Answers:
        try:
            data = load_yaml(text) or {}
        except yaml.YAMLError as exc:
            raise SetupError(
                f"the answers file could not be read: {yaml_problem(exc)}"
            ) from None
        if not isinstance(data, dict):
            raise SetupError("the answers file must be a YAML mapping")
        local = data.get("local") or {}
        cloud = data.get("cloud") or {}
        answers = cls(
            provider=str(data.get("provider", "local")),
            local_url=local.get("url"),
            local_model=local.get("model"),
            cloud_preset=str(cloud.get("preset", "openai")),
            cloud_model=cloud.get("model"),
            check=bool(data.get("check", True)),
            git_init=bool(data.get("git_init", False)),
            reconfigure=bool(data.get("reconfigure", False)),
        )
        if answers.provider not in {"local", "cloud"}:
            raise SetupError(
                f"provider must be local or cloud, not {answers.provider!r}"
            )
        if answers.provider == "cloud" and answers.cloud_preset not in _ENV_VARS:
            raise SetupError(
                f"unknown cloud preset {answers.cloud_preset!r}; one of: "
                + ", ".join(sorted(_ENV_VARS))
            )
        return answers


def print_defaults() -> str:
    return DEFAULT_ANSWERS.format(cloud=", ".join(sorted(_ENV_VARS)))


@dataclass
class Health:
    ok: bool
    seconds: float
    detail: str
    # The tool-calling probe after a successful check: "yes" (the model
    # called the tool), "no" (it answered without one), "unknown" (it was
    # tried and could not run) or "" (not tried).
    tools: str = ""


# --------------------------------------------------------------- config


def build_config(
    directory: Path, answers: Answers, server: local_probe.Server | None
) -> dict[str, Any]:
    if answers.provider == "cloud":
        config = get_preset(answers.cloud_preset)
        if answers.cloud_model:
            config["providers"][answers.cloud_preset]["model"] = answers.cloud_model
    else:
        config = get_preset("local")
        settings = config["providers"]["local"]
        if server is not None:
            settings["url"] = server.url
            # A model the server does not list (a recommendation made before
            # the server was found) would fail every request.
            chosen = answers.local_model
            if chosen is None or (server.models and chosen not in server.models):
                chosen = server.models[0] if server.models else "local-model"
            settings["model"] = chosen
        else:
            if answers.local_url:
                settings["url"] = answers.local_url
            if answers.local_model:
                settings["model"] = answers.local_model
    config["project"] = {"name": directory.resolve().name or "my-ract-project"}
    return config


def _atomic_write(path: Path, text: str) -> None:
    """Written whole through a fresh temporary file, then one rename (B-224)."""
    write_atomic(path, text.encode("utf-8"))


def write_config(
    directory: Path, config: dict[str, Any], *, reconfigure: bool
) -> tuple[Path, str]:
    """Write the config. Returns the path written and a diff (reconfigure only)."""
    text = yaml.safe_dump(config, sort_keys=False)
    target = directory / CONFIG_NAME
    if target.exists():
        if not reconfigure:
            raise SetupError(
                f"{CONFIG_NAME} already exists here; nothing was changed. To use it "
                "as it is, just run ract. Started over halfway? Delete "
                f"{CONFIG_NAME} and run ract setup again. To change one answer "
                "keeping this file: ract setup --reconfigure (writes a draft to "
                "compare). To check this file: ract doctor --check-providers"
            )
        draft = directory / DRAFT_NAME
        _atomic_write(draft, text)
        from ract.redaction import redact

        # B-202: the existing file can hold a literal key; the diff shows
        # ${VAR} references as they are and masks a literal value.
        diff = redact(
            "".join(
                difflib.unified_diff(
                    target.read_text(encoding="utf-8").splitlines(keepends=True),
                    text.splitlines(keepends=True),
                    fromfile=CONFIG_NAME,
                    tofile=DRAFT_NAME,
                )
            )
        )
        return draft, diff
    _atomic_write(target, text)
    from ract.harness import _default_manager_prompt_path

    prompt = directory / str(config.get("prompts_dir", "prompts")) / "manager.txt"
    if not prompt.exists():
        prompt.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(
            prompt, _default_manager_prompt_path().read_text(encoding="utf-8")
        )
    return target, ""


# The verdicts that show a server speaking the chat format that answered
# something, even if cut by the check's 8 tokens (a model that thinks first).
_SPEAKS_CHAT = ("answered", "answered_cut", "cut", "reasoning_only")


TOOL_CHECK_WAIT_LINE = "Checking whether the model can call tools (up to 2 minutes)."


def health_check(
    config_path: Path,
    probe_tools: bool = False,
    announce: Callable[[str], object] | None = None,
) -> Health:
    """One tiny completion with the provider the config names.

    With ``probe_tools`` (first setup only), a reply that shows the server
    speaks the chat format (answered, cut, or reasoning only) is followed by
    one tool-calling request with its own token limit; see ``Health.tools``.
    """
    from ract.providers.local_http_provider import LocalHttpProvider
    from ract.providers.model_reply import judge_chat_reply
    from ract.providers.openai_provider import OpenAICompatibleProvider

    try:
        config = load_yaml(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise SetupError(
            f"{config_path.name} could not be read: {yaml_problem(exc)}"
        ) from None
    name = config["manager_provider"]
    settings = dict(config["providers"][name])
    settings.setdefault("max_retries", 1)
    adapter = settings.get("adapter")
    provider = (
        LocalHttpProvider(settings)
        if adapter == "local_http"
        else OpenAICompatibleProvider(settings)
    )
    started = time.perf_counter()
    tools = ""
    try:
        result = provider.complete(
            [{"role": "user", "content": "Reply with the single word: ready"}],
            max_tokens=8,
            temperature=0.0,
        )
        seconds = time.perf_counter() - started
        judged = judge_chat_reply(result.unwrap()) if result.is_ok() else None
        if probe_tools and judged is not None and judged.verdict in _SPEAKS_CHAT:
            if announce is not None:
                announce(TOOL_CHECK_WAIT_LINE)
            tools = _tool_check(name, provider, str(settings.get("model", "")))
    finally:
        provider.close()
    if result.is_ok():
        if judged is not None and judged.verdict in ("not_chat", "empty"):
            step = (
                "; check that the model name is right and that it is a chat model"
                if judged.verdict == "empty"
                else ""
            )
            return Health(False, seconds, judged.detail + step)
        # FT-19: every unsure shape reads "the model replied, but ..." and says
        # what the reply was, so the branches read the same (test_chat_reply_shapes).
        if judged is not None and judged.verdict == "reasoning_only":
            seen = "its reply had reasoning text only and no answer"
            return Health(True, seconds, f"the model replied, but {seen}", tools)
        if judged is not None and judged.verdict == "answered_cut":
            seen = "the reply was cut at this check's 8 token limit"
            return Health(True, seconds, f"the model replied, but {seen}", tools)
        if judged is not None and judged.verdict != "answered":
            # Cut by the check's 8 tokens, as a model that thinks first can be.
            seen = judged.detail or "the reply hit this check's 8 token limit"
            return Health(True, seconds, f"the model replied, but {seen}", tools)
        return Health(True, seconds, "the model answered", tools)
    return Health(False, seconds, result.error or "the request failed")


STEP_TOOLS_ON = (
    "The model can call tools, so the step agent loop is on (agent.step_tools: true)."
)
STEP_TOOLS_OFF = (
    "The model did not call a tool, so the step agent loop is off; turn it on "
    f"with agent.step_tools: true in {CONFIG_NAME}."
)
STEP_TOOLS_UNKNOWN = (
    "The step agent loop is off because the tool check could not run; turn it "
    f"on with agent.step_tools: true in {CONFIG_NAME}."
)


def _step_tools_unknown(reason: str) -> str:
    return STEP_TOOLS_UNKNOWN.replace("could not run;", f"could not run ({reason});", 1)


def _set_step_tools(path: Path, tools: str, io: Io, reason: str = "") -> None:
    """Turn the step agent loop on when the probe saw a tool call; say which.

    Always one line: on, off because the model did not call the tool, or off
    because the tool check could not run (*reason* says why, in a few words).
    """
    if tools == "yes":
        if _write_step_tools(path):
            io.say(STEP_TOOLS_ON)
        else:
            io.say(_step_tools_unknown("ract.yaml could not be changed"))
    elif tools == "no":
        io.say(STEP_TOOLS_OFF)
    elif tools == "unknown":
        io.say(_step_tools_unknown("the check got no clear answer"))
    else:
        io.say(_step_tools_unknown(reason or "no tool check was made"))


def _write_step_tools(path: Path) -> bool:
    """Set agent.step_tools in the file, checked and written whole; else nothing."""
    try:
        config = load_yaml(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict):
            return False
        agent = config.get("agent")
        if agent is None:
            agent = {}
        if not isinstance(agent, dict):
            return False
        config["agent"] = {**agent, "step_tools": True}
        text = yaml.safe_dump(config, sort_keys=False)
        again = load_yaml(text)
        if (
            not isinstance(again, dict)
            or again.get("agent", {}).get("step_tools") is not True
        ):
            return False
        _atomic_write(path, text)
    except OSError as exc:
        # The file's path and the class of the failure; no text from the file.
        print(
            f"[setup] could not set agent.step_tools: {path}: "
            f"not readable ({type(exc).__name__})",
            flush=True,
        )
        return False
    except (yaml.YAMLError, ValueError) as exc:
        print(
            f"[setup] could not set agent.step_tools: {yaml_problem(exc)}", flush=True
        )
        return False
    return True


def _health(io: Io, path: Path, *, probe_tools: bool) -> Health:
    """The health check; the tool probe rides along only for the real check."""
    if probe_tools and io.health is health_check:
        return health_check(path, probe_tools=True, announce=io.say)
    return io.health(path)


def _tool_check(name: str, provider: Any, model: str) -> str:
    """The one tool-calling probe request: "yes", "no", or "" when it could not run."""
    from ract.providers import capability_probe
    from ract.providers.capability_probe import probe_tool_calling

    finding = probe_tool_calling(
        name,
        provider,
        model=model,
        timeout=capability_probe.SETUP_TOOL_PROBE_TIMEOUT_S,
    )
    if finding.status == "works":
        return "yes"
    return "no" if finding.status == "not supported" else "unknown"


def _void_reply(raw: Any) -> bool:
    """True when a health-check reply was cut at the limit or holds no answer.

    The one rule is ``judge_chat_reply``, which the doctor's chat check uses too.
    """
    from ract.providers.model_reply import judge_chat_reply  # noqa: PLC0415

    return judge_chat_reply(raw).verdict not in ("answered", "not_chat")


def _say_failed(io: Io, health: Health, model: str) -> None:
    """The failed health check in words; a model the provider lacks is named."""
    from ract.session_turn import hint_for
    from ract.setup import model_check

    detail = redaction.redact(health.detail)  # B-165: a server may echo the key
    if model_check.is_unknown_model(detail, model):
        io.say(f"  failed: {model_check.unknown_model_message(model)}")
        io.say(f"  hint: {model_check.NEXT_STEP}")
        return
    io.say(f"  failed: {detail}")
    io.say(f"  hint: {hint_for(detail)}")


def _offer_listed_model(
    path: Path, settings: dict[str, Any], interactive: bool, io: Io
) -> None:
    """Ask the provider's model list once; offer the nearest id if ours is absent.

    Only a person at a terminal can confirm a change (not a run a session
    drives). Otherwise the suggestion is printed and ract.yaml stays as
    written. Ids from the provider are shown escaped and never written
    unless they are plain text.
    """
    from ract import terminal_gate
    from ract.session_events import safe_text
    from ract.setup import model_check

    model = str(settings.get("model", ""))
    ids = model_check.list_ids(settings)
    if not ids or model in ids:
        return
    shown = safe_text(redaction.redact(model))
    io.say(f"  note: the provider's list does not include `{shown}`.")
    nearest = model_check.nearest_id(model, ids)
    if nearest is None:
        io.say("  Nothing in that list is close to it.")
        io.say(f"  To pick one: {model_check.NEXT_STEP}")
        return
    suggestion = safe_text(nearest)
    if interactive and terminal_gate.person_at_terminal():
        try:
            reply = io.ask(f"Use `{suggestion}` in {CONFIG_NAME} instead? [y/N] ")
        except EOFError:
            reply = ""
        if _yes(reply, False) and _rewrite_model(path, model, nearest):
            io.say(f"  changed model to `{suggestion}` in {CONFIG_NAME}.")
        else:
            io.say(f"  {CONFIG_NAME} keeps `{shown}`.")
        return
    io.say(f"  nearest listed id: `{suggestion}`. {CONFIG_NAME} keeps `{shown}`.")
    io.say(f"  To use it: {model_check.NEXT_STEP}")


def _rewrite_model(path: Path, old: str, new: str) -> bool:
    """Replace the one ``model:`` line holding *old*; every other byte stays.

    Returns False, writing nothing, unless exactly one line matches and the
    result still reads as the same config with only that value changed. The
    file's own line ends and a comment after the value are kept; a value with
    a YAML anchor or alias is left alone.
    """
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"[setup] model line not changed: {type(exc).__name__}", flush=True)
        return False
    pattern = re.compile(
        r"(?m)^([ \t]+model:[ \t]+)([^\s#][^#\r\n]*?)([ \t]*(?:#[^\r\n]*)?\r?)$"
    )
    hits = [m for m in pattern.finditer(text) if _scalar(m.group(2)) == old]
    if len(hits) != 1:
        return False
    hit = hits[0]
    if hit.group(2).startswith(("&", "*", "!")):
        return False
    value = yaml.safe_dump(new, width=10_000).splitlines()[0]
    changed = text[: hit.start(2)] + value + text[hit.end(2) :]
    try:
        before = load_yaml(text)
        after = load_yaml(changed)
        provider = before["manager_provider"]
        before["providers"][provider]["model"] = new
    except (yaml.YAMLError, KeyError, TypeError) as exc:
        print(f"[setup] model line not changed: {type(exc).__name__}", flush=True)
        return False
    if after != before:
        return False
    try:
        _atomic_write(path, changed)
    except OSError as exc:
        print(f"[setup] model line not changed: {type(exc).__name__}", flush=True)
        return False
    return True


def _scalar(raw: str) -> object:
    try:
        return load_yaml(raw)
    except yaml.YAMLError as exc:
        print(f"[setup] model value not read: {type(exc).__name__}", flush=True)
        return None


def _is_git_repository(directory: Path) -> bool | None:
    """True or False; None when git could not be started at all."""
    try:
        out = run_git(
            "rev-parse",
            "--is-inside-work-tree",
            cwd=directory,
            capture_output=True,
            text=True,
        )
    except OSError:
        return None  # the caller says so once, in plain words
    return out.returncode == 0 and out.stdout.strip() == "true"


# --------------------------------------------------------------- the flow


def ask_after_dropping_typed_ahead(prompt: str) -> str:
    """One answer typed after *prompt* was shown: keys typed before it are dropped.

    Setup asks questions that grant something (run the project's tests, write
    and sign a policy, write ract.yaml), so a key already waiting, such as the
    rest of a paste, must never answer one the person has not seen.
    """
    from ract.hook_system import _drop_typed_ahead

    _drop_typed_ahead()
    return read_line(prompt)


@dataclass
class Io:
    """How setup talks to the user; replaced in tests."""

    ask: Callable[[str], str] = ask_after_dropping_typed_ahead
    say: Callable[[str], object] = print
    detect: Callable[[tuple[str, ...]], list[local_probe.Server]] = local_probe.detect
    probe: Callable[[], host_probe.HostProfile] = host_probe.probe_host
    health: Callable[[Path], Health] = health_check
    environ: Any = field(default_factory=lambda: os.environ)
    # B-163: the columns setup's lines must fit (the terminal's, 40 to 80).
    width: Callable[[], int] = terminal_width


# Files setup itself creates, which say nothing about the user's project.
_SETUP_FILES = {CONFIG_NAME, DRAFT_NAME, "prompts", ".git", ".ract"}


def _first_request(directory: Path) -> str:
    """One first request that fits this directory (G-058, golden J1)."""
    try:
        own = [p for p in directory.iterdir() if p.name not in _SETUP_FILES]
    except OSError:
        own = []
    if own:
        return "explain what this project does and how it is laid out"
    return "create hello.py that prints a greeting, with a test for it"


def _extra(answers: Answers) -> tuple[str, ...]:
    return (answers.local_url,) if answers.local_url else ()


def _yes(reply: str, default: bool) -> bool:
    reply = reply.strip().lower()
    return default if not reply else reply in {"y", "yes"}


def _choose_server(
    io: Io, servers: list[local_probe.Server], answers: Answers, interactive: bool
) -> local_probe.Server | None:
    if not servers:
        io.say("  nothing answered")
        return None
    for server in servers:
        if server.models:
            io.say(
                f"  {server.url} answers ({server.label}); models: {', '.join(server.models[:5])}"
            )
        else:
            io.say(
                f"  {server.url} answers ({server.label}) but lists no model yet; "
                "load one in it, then run setup again"
            )
    # A server with no model cannot answer a request (S3 walkthrough).
    servers = [s for s in servers if s.models]
    if not servers:
        return None
    if answers.local_url:
        return next(
            (s for s in servers if s.url == answers.local_url.rstrip("/")), None
        )
    server = servers[0]
    if interactive:
        if not _yes(io.ask(f"Use the server at {server.url}? [Y/n] "), True):
            return None
        if len(server.models) > 1:
            listing = "\n".join(f"  {n}) {m}" for n, m in enumerate(server.models, 1))
            io.say(f"It reports {len(server.models)} models:\n{listing}")
            pick = io.ask("Which one? [1] ").strip() or "1"
            if pick.isdigit() and 1 <= int(pick) <= len(server.models):
                answers.local_model = server.models[int(pick) - 1]
    return server


ADDRESS_QUESTION = (
    "Address of your model server (for example http://127.0.0.1:8080/v1), "
    "or Enter to skip: "
)


def _ask_address(
    io: Io, answers: Answers, interactive: bool
) -> local_probe.Server | None:
    """Setup case 2 (B-160a): nothing answered on the default ports; ask once.

    A typed address is probed (the server's model list); one that does not
    answer is said and dropped, so no config names an address that is not
    there. The address is written to ract.yaml as an address, never as a secret.
    """
    typed = io.ask(ADDRESS_QUESTION).strip().rstrip("/")
    if not typed:
        return None
    if not typed.startswith(("http://", "https://")):
        io.say(f"  {typed} is not an address (it starts with http:// or https://)")
        return None
    from urllib.parse import urlsplit

    parts = urlsplit(typed)
    from ract.providers.openai_provider import QUERY_REFUSED, address_problem

    if address_problem(typed) == QUERY_REFUSED:
        # B-200: a key in the query is a secret in the config too.
        io.say(
            # B-168: short sentences, and "key" for "token" (docs/ux/jargon.txt).
            "  that address has a key in it. Setup saves addresses only. Type it "
            "again without the key, and keep the key in an environment variable."
        )
        return None
    if parts.username is not None or parts.password is not None:
        # G-261: the address is written to ract.yaml; a user name or password
        # in it would be a secret in the config. It is not echoed either.
        io.say(
            "  that address has a user name or password in it. Type it without them. "
            "Put any key in an environment variable."
        )
        return None
    found = [s for s in io.detect((typed,)) if s.url.rstrip("/") == typed]
    if not found:
        io.say(f"  nothing answered at {typed}")
        return None
    answers.local_url = typed
    server = _choose_server(io, found, answers, interactive)
    if server is None:
        answers.local_url = None
    return server


def _local_guidance(io: Io, profile: host_probe.HostProfile, answers: Answers) -> None:
    gb = host_probe.GB
    total = None if profile.total_ram_bytes is None else profile.total_ram_bytes / gb
    available = (
        None
        if profile.available_ram_bytes is None
        else profile.available_ram_bytes / gb
    )
    suggested = tiers.default_dedicated_gb(total)
    if total is not None and available is not None:
        io.say(f"  this machine has {total:.0f} GB, {available:.1f} GB free right now")
    prompt = (
        f"How many GB of memory should the model use? [{suggested:g}] "
        if suggested is not None
        else "How many GB of memory should the model use? (memory size unknown) "
    )
    reply = io.ask(prompt).strip()
    try:
        dedicated = float(reply) if reply else suggested
    except ValueError:
        dedicated = suggested
    advice = tiers.recommend(dedicated)
    io.say(
        f"Suggested model: {advice.tier.display} (about {advice.tier.weights_gb:g} GB): {advice.reason}."
    )
    io.say(f"  {advice.tier.note}")
    if available is not None and available < advice.tier.weights_gb:
        io.say(
            f"  only {available:.1f} GB is free right now; close other programs "
            "before loading it"
        )
    io.say("Start it with one of these (setup does not download anything):")
    for line in tiers.install_steps(advice.tier):
        io.say(f"  {line}")
    io.say(f"The guidance was last checked {advice.reviewed}. The sizes are rough.")
    if answers.local_model is None and advice.tier.ollama:
        # Used when the user writes the config before starting a server.
        answers.local_model = advice.tier.ollama


def _key_lines(variable: str, environ: Any, platform: str | None = None) -> list[str]:
    """FT-02: the command that sets the key in this machine's shell.

    A placeholder ("your key"), never a value: the environment is read for the
    shell's kind only. Every Windows process inherits PSModulePath, so it says
    nothing about the shell; on Windows only SHELL or MSYSTEM (Git Bash) picks
    one, and otherwise both the PowerShell and the cmd forms are shown. Each
    command is alone on its own indented line so it can be copied at any width.
    """
    name = platform if platform is not None else os.name
    unix_shell = str(environ.get("SHELL") or "")
    if name == "nt" and not (unix_shell or environ.get("MSYSTEM")):
        return [
            "  To set the key for this window only:",
            "  PowerShell:",
            f"    $env:{variable} = 'your key'",
            "  cmd:",
            f"    set {variable}=your key",
            "  cmd takes no quotes and no trailing spaces after the key.",
            "  To keep it for new terminals:",
            f'    setx {variable} "your key"',
            "  setx stores the key as plain text in your user settings, where any",
            "  program you run can read it. A secret manager, or a profile file",
            "  only you can read, is safer.",
        ]
    shell = unix_shell.replace("\\", "/").rsplit("/", 1)[-1].lower()
    if shell.endswith(".exe"):
        shell = shell[:-4]
    if shell == "fish":
        command, profile = f"set -x {variable} 'your key'", "~/.config/fish/config.fish"
    elif shell in ("csh", "tcsh"):
        command, profile = f"setenv {variable} 'your key'", "~/.cshrc"
    else:
        command = f"export {variable}='your key'"
        profile = "~/.zshrc" if shell == "zsh" else "~/.bashrc"
    return [
        "  To set the key for this window only:",
        f"    {command}",
        f"  To keep it, put that line in {profile}, and make that file",
        "  readable only by you.",
    ]


def _key_note(name: str) -> str:
    """``(key in VAR)``, or ``(no key needed)`` for a preset that reads no key (B-160e)."""
    variable = _ENV_VARS[name]
    return f"(key in {variable})" if variable else "(no key needed)"


def _cloud(io: Io, answers: Answers, interactive: bool) -> None:
    names = sorted(_ENV_VARS)
    if interactive:
        listing = "\n".join(
            f"  {n}) {name}  {_key_note(name)}" for n, name in enumerate(names, 1)
        )
        io.say(f"Cloud providers:\n{listing}")
        pick = io.ask("Which one? [1] ").strip() or "1"
        if pick.isdigit() and 1 <= int(pick) <= len(names):
            answers.cloud_preset = names[int(pick) - 1]
    variable = _ENV_VARS[answers.cloud_preset]
    # B-160b: the address the preset uses and the variable it reads, one line each.
    spec = get_preset(answers.cloud_preset)["providers"][answers.cloud_preset]
    io.say(f"  address: {spec.get('url', '')}")
    if not variable:
        io.say("  key variable: none (no key needed)")
        return
    io.say(f"  key variable: {variable}")
    # Presence only: the value is never read here.
    if variable in io.environ:
        io.say(f"  {variable} is set; ract.yaml will refer to it as ${{{variable}}}.")
    else:
        io.say(
            f"  {variable} is not set. ract.yaml will refer to it as ${{{variable}}}; set it "
            "in your shell before running RACT. Setup never reads or stores the key."
        )
        for line in _key_lines(variable, io.environ):
            io.say(line)


@dataclass
class _Chosen:
    server: local_probe.Server | None


def _choose_provider(io: Io, answers: Answers, interactive: bool) -> _Chosen | int:
    """The machine, then the provider questions; an exit code when setup stops."""
    io.say("Machine:")
    profile = io.probe()
    for line in host_probe.describe(profile):
        io.say(f"  {line}")
    io.say(
        "  network: not tested. Setup talks only to this machine's usual server "
        "addresses and to the provider you pick."
    )
    server: local_probe.Server | None = None
    if answers.provider == "local":
        io.say("Looking for a model server on this machine (default ports only):")
        detected = io.detect(_extra(answers))
        server = _choose_server(io, detected, answers, interactive)
        if server is None and interactive and not detected:
            server = _ask_address(io, answers, interactive)
        if server is None and interactive:
            choice = io.ask(
                "No server chosen. Use a local model or a cloud provider? [L/c] "
            )
            answers.provider = (
                "cloud" if choice.strip().lower().startswith("c") else "local"
            )
            if answers.provider == "local":
                _local_guidance(io, profile, answers)
                again = io.ask(
                    "Start the server, then press Enter to look again. Or type skip "
                    "for Ollama's address: "
                )
                if again.strip().lower() != "skip":
                    server = _choose_server(
                        io, io.detect(_extra(answers)), answers, interactive
                    )
                    if server is None:
                        # B-160a: a look that still finds nothing writes no config
                        # that would fail its own check; skip is the explicit way.
                        io.say(
                            "Still nothing to use; no config written. Run ract setup "
                            "again once the server is up, or type skip at that "
                            "question to write a config for Ollama's default address."
                        )
                        return EXIT_PROVIDER
        elif server is None:
            io.say(
                "  none found; writing a config for "
                + (answers.local_url or "Ollama's default address")
            )
    if answers.provider == "cloud":
        _cloud(io, answers, interactive)
    return _Chosen(server)


def wrap_line(line: str, width: int) -> list[str]:
    """One printed line as lines of at most ``width`` columns (B-163).

    A continuation keeps the line's own indent plus two spaces, so a wrapped
    item still reads as one item.
    """
    from ract.cell_wrap import wrap_cells

    from rich.cells import cell_len

    out: list[str] = []
    for part in line.split("\n"):
        if cell_len(part) <= width:
            out.append(part)  # a line that fits is printed exactly as written
            continue
        lead = part[: len(part) - len(part.lstrip(" "))]
        wrapped = wrap_cells(
            part.strip(), width, initial_indent=lead, subsequent_indent=lead + "  "
        )
        out.extend(wrapped or [""])
    return out


def _wrapping(io: Io) -> Io:
    """``io`` whose ``say`` wraps each line to ``io.width()``; ``say_raw`` does not.

    LR:: Setup printed its lines whole, so at 60 columns five of them ran to
    64 to 124 characters (the walk, G-260). A diff keeps its lines as they
    are (``say_raw``): wrapped, it would no longer be a diff.
    """
    from dataclasses import replace

    raw = io.say
    raw_ask = io.ask

    def say(line: object) -> object:
        width = io.width()
        for part in wrap_line(str(line), width):
            raw(part)
        return None

    def ask(prompt: str) -> str:
        # B-164: a question wraps too; its last line stays the prompt, with the
        # space it ended with, and the lines before it are printed first.
        parts = wrap_line(prompt, io.width())
        for part in parts[:-1]:
            raw(part)
        last = parts[-1] if parts else ""
        if prompt.endswith(" ") and not last.endswith(" "):
            last += " "
        return raw_ask(last)

    wrapped = replace(io, say=say, ask=ask)
    object.__setattr__(wrapped, "say_raw", raw)
    return wrapped


def _say_raw(io: Io, text: str) -> None:
    getattr(io, "say_raw", io.say)(text)


def run(
    directory: Path,
    *,
    answers: Answers | None = None,
    interactive: bool,
    io: Io | None = None,
    opens_session: bool = False,
) -> int:
    """Run setup in ``directory``. Returns the process exit code."""
    io = _wrapping(io or Io())
    answers = answers or Answers()
    try:
        # G-265: refused before any probe or request.
        preset_url_overrides()
    except PresetOverrideError as exc:
        io.say(f"error: {exc}. Nothing was sent and nothing was written.")
        return EXIT_USAGE
    try:
        return _run(directory, answers, interactive, io, opens_session)
    except KeyboardInterrupt:
        io.say("\nsetup stopped; nothing was written.")
        return EXIT_INTERRUPTED
    except EOFError:
        io.say(
            "\nSetup needs an answer, but the input ended. Nothing was written. "
            "hint: ract setup --answers FILE, or ract setup --yolo"
        )
        return EXIT_USAGE
    except SetupError as exc:
        io.say(f"error: {exc}")
        return exc.code


def _run(
    directory: Path,
    answers: Answers,
    interactive: bool,
    io: Io,
    opens_session: bool = False,
) -> int:
    if answers.add_provider:
        return _add_provider(directory, answers, interactive, io)
    if (directory / CONFIG_NAME).exists() and not answers.reconfigure:
        raise SetupError(
            f"{CONFIG_NAME} already exists here; nothing was changed. To use it "
            "as it is, just run ract. Started over halfway? Delete "
            f"{CONFIG_NAME} and run ract setup again. To change one answer "
            "keeping this file: ract setup --reconfigure (writes a draft to "
            "compare). To check this file: ract doctor --check-providers"
        )
    chosen = _choose_provider(io, answers, interactive)
    if isinstance(chosen, int):
        return chosen
    server = chosen.server
    config = build_config(directory, answers, server)
    path, diff = write_config(directory, config, reconfigure=answers.reconfigure)
    if diff or path.name == DRAFT_NAME:
        io.say(f"Wrote {path.name}. Differences from {CONFIG_NAME}:")
        _say_raw(io, diff or "  (none)")
        io.say(
            f"Review it, then replace {CONFIG_NAME} with it to use it, or delete it."
        )
        return EXIT_OK
    io.say(f"Wrote {CONFIG_NAME} and prompts/manager.txt.")

    code = EXIT_OK
    settings = config["providers"][config["manager_provider"]]
    key_missing = (
        answers.provider == "cloud"
        and _ENV_VARS[answers.cloud_preset] not in io.environ
    )
    tools = ""
    why = "no tool check was made"
    if not answers.check:
        io.say("Skipped the health check (check: false).")
        why = "the health check was skipped"
    elif key_missing:
        io.say(
            "Skipped the health check: the key variable is not set yet. Then run: ract doctor --check-providers"
        )
        why = "the key variable is not set"
    else:
        io.say(f"Checking {settings['url']} with one tiny request:")
        health = _health(io, path, probe_tools=True)
        if health.ok:
            io.say(f"  ok: {health.detail} in {health.seconds:.1f} s")
            tools = health.tools
        else:
            _say_failed(io, health, str(settings.get("model", "")))
            code = EXIT_PROVIDER
            why = "the model did not answer"
        if answers.provider == "cloud":
            _offer_listed_model(path, settings, interactive, io)
    _set_step_tools(path, tools, io, why)

    in_repository = _is_git_repository(directory)
    if in_repository is None:
        io.say("git could not be run here, so setup skips the git steps")
    elif not in_repository:
        io.say(
            "This directory is not a git repository. RACT records each step on its own "
            "branch, so it works best in one. Command: git init"
        )
        run_init = answers.git_init or (
            interactive and _yes(io.ask("Run git init here now? [y/N] "), False)
        )
        if run_init:
            run_git("init", "-q", cwd=directory, check=False)
            io.say("  ran: git init")

    # Operator order 2026-11-03 A1: at the end, in an interactive terminal
    # only, offer the guided grant so RACT can run the project's tests.
    if interactive:
        code = _offer_test_grant(directory, io, code)
    else:
        _say_grant_line(directory, io)

    if opens_session:
        io.say(f"Opening the session. Try: {_first_request(directory)}")
    else:
        io.say(f"Next: run `ract` to open a session here, or try: {_ask_form()}")
    return code


def _stdin_is_terminal() -> bool:
    """True when stdin is a terminal. No stdin, or one that cannot say, is not."""
    stream = sys.stdin
    if stream is None:
        return False
    try:
        return bool(stream.isatty())
    except (ValueError, OSError):
        return False


def _ask_form() -> str:
    """The ask command the Next line suggests (FT-21).

    With no terminal on stdin, ``ract -p`` would read it, so the suggestion
    carries --no-stdin. At a terminal the plain form is right.
    """
    question = '"what does this project do?"'
    if _stdin_is_terminal():
        return f"ract -p --ask {question}"
    return f"ract -p --no-stdin --ask {question}"


def _say_grant_line(directory: Path, io: Any) -> None:
    """FT-05: a headless setup never asks for the test grant, so it says how to give it.

    Nothing is printed when a grant already holds or when no test runner is found
    (there is nothing to grant). With no grant file it names the guided grant; a
    grant that exists but does not hold, or cannot be read, names the doctor.
    """
    from ract.policy.grant import load_grant
    from ract.policy.guided import detect_runner

    if detect_runner(directory) is None:
        return
    try:
        grant = load_grant(directory)
    except Exception as exc:  # noqa: BLE001 - an unreadable grant file: say so
        print(f"[setup] the grant was not read: {exc}", flush=True)
        io.say("The grant file cannot be read. To see why, run: ract doctor --tier3")
        return
    if getattr(grant, "holds", False):
        return
    if getattr(grant, "status", "none") != "none":
        io.say("A test grant exists here but does not hold. To see why, run:")
        io.say("  ract doctor --tier3")
        return
    io.say("To let RACT run your tests (so a fix can be checked), run:")
    io.say("  ract policy init --guided   (asks you, at this terminal, once)")


def _offer_test_grant(directory: Path, io: Any, code: int) -> int:
    "The closing offer: let RACT run your tests (the guided grant, reused)."
    # Interactive terminals only; headless runs, CI and pipes never see the
    # question. A yes runs the same guided flow as `ract policy init
    # --guided` (no second signing path); an explicit no prints one line on
    # how to do it later.
    from ract.policy.grant import load_grant

    try:
        grant = load_grant(directory)
    except Exception:  # noqa: BLE001 - a broken grant file skips the offer
        return code
    if getattr(grant, "holds", False):
        return code

    from ract.policy.guided import detect_runner

    if detect_runner(directory) is None:
        io.say("")
        io.say("no test runner found here, so there is nothing to grant yet.")
        return code

    io.say("")
    io.say(
        "One more thing. RACT can run your tests when you ask, for example "
        "with /test in a session or when the model needs them. It would run "
        "one command, the test runner this setup found."
    )
    io.say(
        "The network stays off where this machine can enforce it. Each run "
        "has a time limit. You can take it back any time: ract policy revoke."
    )

    def ask(question: str) -> "str | None":
        # The wizard's own ask: same wrapping and EOF behavior as every
        # other setup question.
        return io.ask(question)

    def show(line: str) -> None:
        io.say(line)

    answer = ask("Let RACT run your tests when you ask? [Y/n] ")
    if answer is not None and answer.strip().lower() not in ("", "y", "yes"):
        io.say("okay. To do it later: ract policy init --guided")
        return code

    from ract.policy.guided import guided_init
    from ract.policy.operator_key import read_passphrase

    # The post-A beginner walk (BEGINNER_WALK_AGENT_2026-11-03.md, F-3): the
    # file preview alone read as "it could do ANYTHING on my computer" and
    # the walk declined out of fear. Plain sentences first, in A's grammar,
    # each inside the readability grade.
    io.say(
        "What this is: permission for RACT to run your one test command "
        "when you ask, for example with /test."
    )
    io.say(
        "It asks you before every run and never runs anything else. You "
        "can take it back any time: ract policy revoke."
    )
    io.say(
        "Signing one grant now. The passphrase protects your operator key; "
        "you type it here and it never appears in any log or file."
    )
    result = guided_init(
        directory,
        ask=ask,
        show=show,
        read_passphrase=read_passphrase,
        width=io.width(),
    )
    if result == 0:
        io.say("done: RACT can run your tests when you ask.")
    elif result == 2:
        io.say("no test runner found here, so there is nothing to grant yet.")
    return code


def _with_provider_block(text: str, name: str, entry: dict[str, Any]) -> str | None:
    """``text`` with one provider block added at the end of ``providers:``.

    Every other line, comments included, is kept as it was (G-261). None when
    the file has no block-style top-level ``providers:`` to extend.
    """
    lines = text.splitlines(keepends=True)
    start = next(
        (i for i, line in enumerate(lines) if line.rstrip() == "providers:"), None
    )
    if start is None:
        return None
    indent, end = None, len(lines)
    for i in range(start + 1, len(lines)):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            continue
        width = len(lines[i]) - len(lines[i].lstrip(" "))
        if width == 0:
            end = i
            break
        if indent is None:
            indent = width
    while end > start + 1 and not lines[end - 1].strip():
        end -= 1  # the new block goes before the blank lines that close the section
    pad = " " * (indent or 2)
    block = yaml.safe_dump({name: entry}, sort_keys=False, indent=len(pad))
    added = "".join(
        pad + line if line.strip() else line for line in block.splitlines(True)
    )
    if end and not lines[end - 1].endswith("\n"):
        lines[end - 1] += "\n"
    return "".join(lines[:end]) + added + "".join(lines[end:])


def _add_provider(directory: Path, answers: Answers, interactive: bool, io: Io) -> int:
    """Setup case 4 (B-160c): one more provider in an existing ract.yaml.

    The same questions and the same health check as a first setup; the
    difference is shown before anything is written, the manager provider is
    left as it is, and an existing provider of the same name is never replaced
    (the new one gets a numbered name).
    """
    import tempfile

    target = directory / CONFIG_NAME
    if not target.exists():
        raise SetupError(
            f"{CONFIG_NAME} does not exist here; nothing to add to. Run: ract setup"
        )
    before = target.read_text(encoding="utf-8")
    try:
        existing = load_yaml(before) or {}
    except yaml.YAMLError as exc:
        raise SetupError(
            f"{CONFIG_NAME} could not be read: {yaml_problem(exc)}"
        ) from None
    if not isinstance(existing, dict) or not isinstance(
        existing.get("providers"), dict
    ):
        raise SetupError(f"{CONFIG_NAME} has no providers mapping; nothing was changed")
    chosen = _choose_provider(io, answers, interactive)
    if isinstance(chosen, int):
        return chosen
    fresh = build_config(directory, answers, chosen.server)
    name = str(fresh["manager_provider"])
    entry = fresh["providers"][name]
    final, n = name, 2
    while final in existing["providers"]:
        final, n = f"{name}_{n}", n + 1
    after = _with_provider_block(before, final, entry)
    expected = {**existing["providers"], final: entry}
    if after is None or (load_yaml(after) or {}).get("providers") != expected:
        # A providers mapping this text edit cannot extend (flow style, odd
        # indentation): the whole file is rewritten, and the user is told.
        merged = dict(existing)
        merged["providers"] = expected
        after = yaml.safe_dump(merged, sort_keys=False)
        io.say(f"  {CONFIG_NAME} is rewritten whole, so comments in it are not kept.")
    io.say(f"Adds the provider '{final}' to {CONFIG_NAME}:")
    from ract.redaction import redact

    _say_raw(
        io,
        # B-202: a literal key already in the file is masked in the diff.
        redact(
            "".join(
                difflib.unified_diff(
                    before.splitlines(keepends=True),
                    after.splitlines(keepends=True),
                    fromfile=CONFIG_NAME,
                    tofile=f"{CONFIG_NAME} (with {final})",
                )
            )
        ),
    )
    if interactive and not _yes(io.ask(f"Write it to {CONFIG_NAME}? [y/N] "), False):
        io.say("Nothing was changed.")
        return EXIT_OK
    _atomic_write(target, after)
    io.say(
        f"Wrote {CONFIG_NAME}; the manager provider stays "
        f"'{existing.get('manager_provider')}'."
    )
    variable = (
        _ENV_VARS.get(answers.cloud_preset, "") if answers.provider == "cloud" else ""
    )
    if not answers.check:
        io.say("Skipped the health check (check: false).")
        return EXIT_OK
    if variable and variable not in io.environ:
        io.say(
            "Skipped the health check: the key variable is not set yet. Then run: "
            "ract doctor --check-providers"
        )
        for line in _key_lines(variable, io.environ):
            io.say(line)
        return EXIT_OK
    io.say(f"Checking {entry.get('url', '')} with one tiny request:")
    with tempfile.TemporaryDirectory() as scratch:
        probe_path = Path(scratch) / CONFIG_NAME
        probe_path.write_text(
            yaml.safe_dump({"manager_provider": final, "providers": {final: entry}}),
            encoding="utf-8",
        )
        health = io.health(probe_path)
    if health.ok:
        io.say(f"  ok: {health.detail} in {health.seconds:.1f} s")
        io.say(
            "No tool check was made for it, so the step agent loop setting "
            f"in {CONFIG_NAME} is unchanged."
        )
        io.say("Both are listed by: ract doctor --check-providers")
        return EXIT_OK
    _say_failed(io, health, str(entry.get("model", "")))
    return EXIT_PROVIDER


def non_loopback_problem(url: str) -> str:
    """Why a local URL from an answers file may not be used without a terminal; else empty.

    Only this machine's own address counts: 127.0.0.0/8, ::1 and ``localhost``.
    An empty URL means the default, which is local.
    """
    import ipaddress
    from urllib.parse import urlparse

    if not url:
        return ""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        host = ""
    if host.lower() == "localhost":
        return ""
    try:
        if ipaddress.ip_address(host).is_loopback:
            return ""
    except ValueError:
        pass
    return (
        "the answers file names a local address that is not a loopback address "
        "(127.0.0.0/8, ::1 or localhost); without a terminal setup only uses "
        "this machine's own address. hint: run ract setup at a terminal, or use "
        "a loopback address"
    )


def main(argv: list[str]) -> int:
    """`ract setup [--answers FILE | --yolo | --print-defaults] [--reconfigure]`."""
    import argparse

    parser = argparse.ArgumentParser(
        prog="ract setup",
        description="Check this machine, choose a model, and write a working ract.yaml.",
        # B-220: the exits were undocumented.
        epilog=(
            "Exit codes: 0 ract.yaml written (or nothing to change); 2 a usage "
            "problem or an answer setup cannot use; 5 interrupted; 6 no model answered "
            "(nothing written when no server was found; ract.yaml written when only "
            "the health check failed)."
        ),
    )
    parser.add_argument(
        "--answers", type=Path, help="answer the questions from a YAML file"
    )
    parser.add_argument(
        "--yolo", action="store_true", help="use every default; no questions"
    )
    parser.add_argument(
        "--print-defaults", action="store_true", help="print an answers template"
    )
    parser.add_argument(
        "--reconfigure",
        action="store_true",
        help=f"write {DRAFT_NAME} and show how it differs from {CONFIG_NAME}",
    )
    parser.add_argument(
        "--add-provider",
        action="store_true",
        help=f"add one more provider to {CONFIG_NAME} (the same questions; a diff first)",
    )
    args = parser.parse_args(argv)
    if args.print_defaults:
        print(print_defaults(), end="")
        return EXIT_OK
    if args.add_provider:
        # Adding a provider changes an existing ract.yaml (where the prompts go),
        # so a person does it at a terminal. A first setup of a folder with no
        # ract.yaml (--answers, --yolo) stays available without one: it never
        # replaces a file, trusts nothing and grants nothing, and --reconfigure
        # only writes a draft beside the config.
        from ract.terminal_gate import refuse_without_terminal

        refused = refuse_without_terminal("adding a provider to ract.yaml")
        if refused is not None:
            return refused
    answers = Answers()
    if args.answers is not None:
        try:
            text = args.answers.read_text(encoding="utf-8")
            # Setup never takes a key (G-056): the file names variables only.
            found = egress_scan.target_holds_secret(text)
            if found:
                raise SetupError(
                    f"it holds a secret-shaped value ({egress_scan.describe(found)}). "
                    "Setup never takes a key: put it in an environment variable and "
                    "leave it out of the answers file"
                )
            answers = Answers.from_yaml(text)
        except (OSError, SetupError, yaml.YAMLError) as exc:
            # Setup's own refusals are RACT's words; a YAML or file error is
            # named by its place and class, never by text from the file.
            reason = (
                str(exc)
                if isinstance(exc, SetupError)
                else config_errors.yaml_problem(exc)
            )
            print(f"error: could not use {args.answers}: {reason}", file=sys.stderr)
            return EXIT_USAGE
        # Without a terminal nobody has looked at the file's address, and setup
        # probes it (and may write it into ract.yaml): only this machine's own.
        from ract.terminal_gate import person_at_terminal

        if not person_at_terminal():
            problem = non_loopback_problem(answers.local_url or "")
            if problem:
                print(f"error: {problem}", file=sys.stderr)
                return EXIT_USAGE
    if args.reconfigure:
        answers.reconfigure = True
    if args.add_provider:
        answers.add_provider = True
    # Both ends: on Windows the null device reports itself as a terminal.
    interactive = (
        args.answers is None
        and not args.yolo
        and sys.stdin.isatty()
        and sys.stdout.isatty()
    )
    if args.answers is None and not args.yolo and not interactive:
        print(
            "error: setup asks questions and there is no terminal. hint: ract setup "
            "--answers FILE (template: ract setup --print-defaults), or ract setup --yolo",
            file=sys.stderr,
        )
        return EXIT_USAGE
    return run(Path.cwd(), answers=answers, interactive=interactive)


__all__ = [
    "Answers",
    "Health",
    "Io",
    "SetupError",
    "build_config",
    "health_check",
    "main",
    "print_defaults",
    "run",
    "write_config",
]
