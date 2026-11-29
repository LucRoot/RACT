"""Package S: the flags the parser accepts, as a table in docs/FLAGS.md.

Sources, read from the parsers themselves (not from the docs):
- every verb's own ``--help`` (``ract <verb> --help``), and the top-level ``ract --help``;
- the headless parser (``ract -p``, ``ract.headless._parser``);
- the two flags ``main`` strips before parsing (``--plain``, ``--no-color``).

``python tests/docs/flags_table.py --write`` regenerates docs/FLAGS.md. Nothing is edited by hand.
"""

from __future__ import annotations

import contextlib
import io
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OPTION = re.compile(r"^\s{1,}(-[^\s].*?)\s{2,}(\S.*)$")
STRIPPED = {
    "--plain": "plain output: labels, no colour, no boxes",
    "--no-color": "no colour",
}


def _help_text(argv: list[str]) -> str:
    from ract import cli

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            cli.main([*argv, "--help"])
        except SystemExit:
            pass
    return buf.getvalue()


def _options(text: str) -> list[tuple[str, str]]:
    """(flag, first line of help) for each option in an argparse help text.

    An option line starts with two spaces and a dash. Its help follows on the same
    line after a gap of two or more spaces, or on the next indented line when the
    option spec is long.
    """
    rows: list[tuple[str, str]] = []
    in_options = False
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if line.strip() in ("options:", "optional arguments:"):
            in_options = True
            continue
        if line and not line.startswith(" "):
            in_options = False
        if not in_options or not re.match(r"^\s{2}-", line):
            continue
        spec, _, rest = line.strip().partition("  ")
        help_text = rest.strip()
        if (
            not help_text
            and index + 1 < len(lines)
            and lines[index + 1].startswith("      ")
        ):
            help_text = lines[index + 1].strip()
        names = re.findall(r"(--[a-zA-Z][\w-]*)", spec) or re.findall(
            r"(-[a-zA-Z])", spec
        )
        for name in names:
            rows.append((name, help_text))
    return rows


def _subcommands(text: str) -> list[str]:
    """The subcommand names listed under a verb's "positional arguments" section."""
    names: list[str] = []
    in_positional = False
    for line in text.splitlines():
        if line.strip() == "positional arguments:":
            in_positional = True
            continue
        if line and not line.startswith(" "):
            in_positional = False
        if in_positional:
            match = re.match(r"^\s+\{([a-z][\w,-]*)\}", line)
            if match:
                names.extend(part for part in match.group(1).split(",") if part)
    return names


def collect() -> list[tuple[str, str, str]]:
    """(flag, where, help) for every flag the parsers accept, sorted and de-duplicated."""
    from ract import cli, headless

    # Help text wraps at the terminal width; pin it so the table is the same on every run.
    os.environ["COLUMNS"] = "200"
    seen: dict[str, tuple[str, str]] = {}

    def add(where: str, rows: list[tuple[str, str]]) -> None:
        for flag, help_text in rows:
            seen.setdefault(flag, (where, help_text))

    add("ract", _options(_help_text([])))
    for verb in sorted(cli.CLI_VERBS):
        verb_help = _help_text([verb])
        add(f"ract {verb}", _options(verb_help))
        for sub in _subcommands(verb_help):
            add(f"ract {verb} {sub}", _options(_help_text([verb, sub])))
    headless_help = headless._parser().format_help()
    add("ract -p", _options(headless_help))
    for flag, help_text in STRIPPED.items():
        seen.setdefault(flag, ("ract (any command)", help_text))
    return sorted((flag, where, help_text) for flag, (where, help_text) in seen.items())


USER_FILE = "user config.yaml"
PROJECT_FILE = "ract.yaml"
HOOK_FILE = "hook file"

# What each key of a closed block does. The key names come from the code
# (config_keys); this table holds only the words. A key the code accepts with
# no words here fails tests/docs/test_flags_table.py.
KEY_HELP = {
    (
        USER_FILE,
        "operator_key",
    ): "the operator key's public half, pinned by `ract policy keygen`",
    (
        USER_FILE,
        "commands.deny",
    ): "deny rules for every project: at most 256, each a list of plain words",
    (
        USER_FILE,
        "tier3",
    ): "`enabled` (the default) or `disabled`: disabled refuses tier 3 in every project",
    (
        USER_FILE,
        "max_mode",
    ): "`allowlist` (the default) or `ask`: a ceiling on the session mode",
    (
        USER_FILE,
        "release.require_approval",
    ): "`true` or `false` (the default): true makes `ract release` require an approval",
    (
        USER_FILE,
        "sandbox.strict",
    ): (
        "`true` or `false` (the default), written plain: true runs a tier-3 command only "
        "inside an enforcing sandbox whose self-test passed; routes with no sandboxed path "
        "(the loop's test run and its lint and type check, the coverage and mutation gates, "
        "the command and adapter gates of `ract ship`, `ract --self-test`) do not run; and "
        "tool writes to the agent instruction files and the prompts folder are refused"
    ),
    (
        USER_FILE,
        "advisory_reviewer",
    ): "`enabled` (the default) or `disabled`: disabled keeps the advisory reviewer off in every project",
    (
        PROJECT_FILE,
        "advisory_reviewer.enabled",
    ): "`true` turns the advisory reviewer on; `false` or absent (the default): off",
    (
        PROJECT_FILE,
        "advisory_reviewer.provider",
    ): "the provider slot under `providers:` that reviews",
    (
        PROJECT_FILE,
        "advisory_reviewer.local_model",
    ): "`true` lets a slot on this machine review; `false` (the default) does not",
    (
        PROJECT_FILE,
        "advisory_reviewer.timeout_seconds",
    ): "seconds for the review request: above 0, at most 120 (default 30)",
    (
        PROJECT_FILE,
        "verify.held_out",
    ): "project paths (files or folders, at most 500) the model is never shown",
    (HOOK_FILE, "phase"): "when the hook runs: {phases}",
    (HOOK_FILE, "name"): "a plain name; the file is `.ract/hooks/<phase>_<name>.json`",
    (HOOK_FILE, "command"): "the command the hook runs",
    (
        HOOK_FILE,
        "can_block",
    ): "`true` makes it a policy hook in a blocking phase (pre, before-request, pre-compact); a notify hook may not",
    (
        HOOK_FILE,
        "permissions",
    ): "what the hook declares (`read`, `write`, `network`, `env`, `executes`, `model_body`); a hook without it is not run",
    (HOOK_FILE, "on"): "the one event a notify hook runs on; only a notify hook has it",
}


def config_keys() -> list[tuple[str, str]]:
    """(file, key) for every key of the closed blocks, read from the code."""
    from ract import advisory_reviewer, held_out, hook_system
    from ract.policy import layers

    # The user file's closed entries and the keys each may hold.
    sub_keys = {
        "commands": layers._COMMANDS_KEYS,
        "release": layers._RELEASE_KEYS,
        "sandbox": layers._SANDBOX_KEYS,
    }
    keys: list[tuple[str, str]] = []
    for key in sorted(layers._USER_KEYS):
        for sub in sorted(sub_keys.get(key, {""})):
            keys.append((USER_FILE, f"{key}.{sub}" if sub else key))
    for key in sorted(advisory_reviewer._KEYS):
        keys.append((PROJECT_FILE, f"{advisory_reviewer.SETTING}.{key}"))
    for key in sorted(held_out.KNOWN_KEYS):
        keys.append((PROJECT_FILE, f"verify.{key}"))
    for key in sorted(hook_system._REQUIRED_KEYS | hook_system._OPTIONAL_KEYS):
        keys.append((HOOK_FILE, key))
    return keys


def render_keys() -> list[str]:
    from ract import hook_system

    phases = ", ".join(f"`{phase}`" for phase in hook_system.PHASES)
    lines = [
        "",
        "## Configuration keys",
        "",
        "The keys of four blocks whose key set the code closes, so a key outside them is refused or reported:",
        "the user `config.yaml`, `advisory_reviewer` in `ract.yaml`, `verify` in `ract.yaml`, and a hook file",
        "(`.ract/hooks/<phase>_<name>.json`). The names are read from the code by `tests/docs/flags_table.py`.",
        "`ract.ship.yaml` is described in docs/SHIP.md and adapter files in docs/VERIFIER_ADAPTERS.md.",
        "Other `ract.yaml` keys are not listed here.",
        "",
        "| Key | File | What it does |",
        "| --- | --- | --- |",
    ]
    for where, key in config_keys():
        cell = KEY_HELP[(where, key)].format(phases=phases).replace("|", "\\|")
        lines.append(f"| `{key}` | {where} | {cell} |")
    return lines


def render(rows: list[tuple[str, str, str]]) -> str:
    lines = [
        "# Flags",
        "",
        "Generated by `tests/docs/flags_table.py` from the parsers themselves. Do not edit by hand.",
        "Each flag is listed once, with the first command that accepts it and the first line of its help.",
        "",
        "| Flag | Accepted by | What it does |",
        "| --- | --- | --- |",
    ]
    for flag, where, help_text in rows:
        cell = help_text.replace("|", "\\|") or "-"
        lines.append(f"| `{flag}` | `{where}` | {cell} |")
    lines.extend(render_keys())
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    if argv != ["--write"]:
        print("usage: python tests/docs/flags_table.py --write")
        return 2
    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("COLUMNS", "120")
    rows = collect()
    text = render(rows)
    (ROOT / "docs" / "FLAGS.md").write_text(text, encoding="utf-8", newline="\n")
    print(f"wrote docs/FLAGS.md ({len(rows)} flags, {len(config_keys())} keys)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
