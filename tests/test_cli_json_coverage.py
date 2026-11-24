"""V7-09: every CLI verb supports ``--json`` or is exempt with a reason.

A verb supports ``--json`` when its own help lists the flag, or when one of its
subcommands does. The help text is read in-process through ``ract.cli.main``.
A verb that does neither must appear in ``EXEMPT`` with the reason it has no
structured output yet. The second test keeps the list honest: an exemption
must name a real verb with a reason, and a verb that gains ``--json`` must
leave the list. The third test shows that a verb added without either is named.
"""

from __future__ import annotations

import contextlib
import io
import re

import pytest

from ract.cli import CLI_VERBS, main

# An option token: --json, not a longer flag such as --json-out, and not the word in prose.
JSON_FLAG = re.compile(r"(?<![\w-])--json(?![\w-])")


def _has_json_flag(text: str) -> bool:
    return JSON_FLAG.search(text) is not None


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, monkeypatch):
    # main() runs a migration on the working folder and reads the home and state folders, so every
    # in-process help call runs in a temporary folder with the home and state folders pointed there.
    monkeypatch.chdir(tmp_path)
    for key in ("LOCALAPPDATA", "APPDATA", "HOME", "USERPROFILE", "XDG_STATE_HOME"):
        monkeypatch.setenv(key, str(tmp_path))


TEXT_ONLY = "text output only; no --json yet"

# Verbs with no --json at the verb or subcommand level. Each reason is what the
# verb does today. Remove the entry when the verb gains --json.
EXEMPT: dict[str, str] = {
    "setup": "interactive setup that writes ract.yaml; it asks questions, it does not report a result",
    "undo": "changes files (restores them); its output is a status line",
    "redo": "changes files (reapplies an undo); its output is a status line",
    "sketch": "runs a model turn and holds its change; its output is the run's screen and the held id",
    "promote": "changes files (applies a held change after its gates and review); its output is for people",
    "trust": "changes the trust store (adds or removes trust); its output is a list for people",
    "rename": "changes files (a project-wide rename); its preview output is a diff for people",
    "docs": "writes documentation files into the workspace",
    "init": "creates a project from a template; it writes files",
    "openapi": "writes a client or server scaffold into the workspace",
    "coverage": TEXT_ONLY + " (coverage delta and status)",
    "mutation": TEXT_ONLY + " (mutation-testing run)",
    "release": TEXT_ONLY + " (lists and creates GitHub releases)",
    "merge-gate": TEXT_ONLY + " (mutation merge-gate verdict)",
    "receipt-export": "exports receipts to disk or uploads them to an archive",
    "policy-gate": TEXT_ONLY + " (policy verdict for a run)",
    "ai-sbom": TEXT_ONLY + " (writes an SBOM document; the document is its output)",
    "repro-manifest": TEXT_ONLY + " (writes a reproducibility manifest)",
    "manifest": "alias for repro-manifest plus ledger verify, inspect and show; text output",
    "provenance": TEXT_ONLY + " (signature verification report)",
    "source-digest": TEXT_ONLY + " (prints one digest; the digest is its output)",
    "intent": "appends a signed intent version to a suite; it changes state",
    "policy": "key, grant and rule management (init, add-rule, keygen, sign, revoke); it prints status and prompts for people, and no subcommand has --json yet",
    "repl": "interactive session; it has no single result to print",
    "report": "its output is the rendered report itself; the format is the subcommand (text, json, html, markdown)",
}

# ``run`` is the bare intent form: its help is the root parser's usage, which names no verb.
ROOT_USAGE_VERBS = frozenset({"run"})


def _help(args: list[str]) -> str:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        try:
            main([*args, "--help"])
        except SystemExit:
            pass
    return buffer.getvalue()


def _subcommands(verb: str) -> list[str]:
    match = re.search(r"\{([A-Za-z0-9_,-]+)\}", _help([verb]))
    return match.group(1).split(",") if match else []


def _supports_json(verb: str) -> bool:
    # An unknown verb prints the top-level help, which lists --json. Only help whose usage block
    # names the verb (``ract <...> <verb>``) counts as the verb's own help.
    own = _help([verb])
    usage = own.split("\n\n", 1)[0]
    named = re.search(rf"\bract (?:\S+ )*{re.escape(verb)}\b", usage)
    if verb not in ROOT_USAGE_VERBS and not named:
        return False
    if _has_json_flag(own):
        return True
    return any(_has_json_flag(_help([verb, sub])) for sub in _subcommands(verb))


def test_every_verb_supports_json_or_is_exempt_with_a_reason() -> None:
    missing = [
        verb for verb in CLI_VERBS if verb not in EXEMPT and not _supports_json(verb)
    ]
    assert not missing, f"verbs with no --json and no exemption: {missing}"


def test_an_exemption_names_a_real_verb_without_json_and_a_reason() -> None:
    unknown = [verb for verb in EXEMPT if verb not in CLI_VERBS]
    assert not unknown, f"exempt entries that are not verbs: {unknown}"
    blank = [verb for verb, reason in EXEMPT.items() if not reason.strip()]
    assert not blank, f"exempt entries with no reason: {blank}"
    stale = [verb for verb in EXEMPT if _supports_json(verb)]
    assert not stale, f"exempt verbs that now support --json: {stale}"


def test_a_new_verb_without_json_or_an_exemption_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The scratch-parser case: a verb added to the list with neither --json nor an EXEMPT row.
    import tests.test_cli_json_coverage as this

    monkeypatch.setattr(this, "CLI_VERBS", (*CLI_VERBS, "zzprobe"))
    with pytest.raises(AssertionError, match="zzprobe"):
        this.test_every_verb_supports_json_or_is_exempt_with_a_reason()
