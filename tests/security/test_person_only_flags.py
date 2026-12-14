"""The flags only a person may choose are one set, and the real parsers agree with it.

The matcher refuses a model command that names RACT and then any flag in
``ract.person_flags.PERSON_ONLY_FLAGS``. This test walks every parser the
command line has (``ract --help``, each verb, each verb's subcommands and the
headless ``ract -p`` parser, the way ``tests/docs/flags_table.py`` does) and
fails when a flag that trusts, allows, skips an approval or is terminal-only
is neither in the set nor reviewed here as not a person's choice. A new
person-only flag cannot be forgotten: its help text trips this test.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))

from docs import flags_table  # noqa: E402

from ract.person_flags import PERSON_ONLY_FLAGS  # noqa: E402

# A flag whose name or help says one of these is a candidate.
_NAME = re.compile(r"^--(trust|allow|accept|yolo|auto|force|no-anonymize)")
_HELP = re.compile(
    r"\btrust(s|ed)?\b|\ballow(s|ed)?\b|\bapprov|terminal only|without (the )?"
    r"(asking|approval|per-hunk|review)|\bskips?\b|apply even|even (when|if)|"
    r"overwrit|as if|\bunverified|no questions|\bbypass|\bunsafe\b|"
    r"\bdelet|\bdiscard|\bremov|\brewrit|\bprun|\bsynthes|\bextend|"
    r"\bwrites? (a |an |the )?(starter |new )?ract\.yaml|\badd (one more )?provider",
    re.IGNORECASE,
)

# Candidates that are NOT a person's choice, each with why. A flag here makes
# a command safer or only reads, shows, previews or names a file.
REVIEWED_NOT_PERSON_ONLY = {
    "--anchor": "checks a trace against a record; it only reads",
    "--bare": "loads fewer repository extensions: it narrows",
    "--no-prompt": "denies what would ask: it narrows",
    "--require-approval": "exits unless an approval exists: it narrows",
    "--approval": "names the approval record to check",
    "--fail-on-denial": "exits at a denied action: it narrows",
    "--list": "lists trusted repositories (the verb ract trust is refused whole)",
    "--remove": "removes trust (the verb ract trust is refused whole)",
    "--reason": "words for a record (the verbs that take it are refused or asks)",
    "--max-turns": "a count",
    "--skip-semantic": "skips building an index, not an approval",
    "--cold": "skips a cross-check inside a verifier that still verifies the chain",
    "--no-disk-check": "skips a check on a synthetic path in a read-only verifier",
    "--dry-run": "previews, applies nothing",
    "--check-providers": "reads provider health",
    "--adapters": "lists adapters and installs nothing",
    "--extensions": "lists extensions",
    "--json": "an output form",
    "--keep-prompts": "keeps redacted request bodies locally: not an approval",
    "--timeout": "a limit",
    "--refresh": "ignores a local cache",
    "--ask": "answers as a question: it narrows",
    "--token-budget": "a limit",
    "--min-schema": "a floor on a verifier",
    "--print": "a mode name",
    "--no-network": "refuses the network: it narrows",
    "--no-color": "an output form",
    "--no-stdin": "reads less",
    "--profile": "the minimal profile starts fewer extensions; every safety check stays on",
}


@pytest.fixture(scope="module")
def parsed_flags() -> list[tuple[str, str, str]]:
    """(flag, where, help) for every flag of every parser, without de-duplication."""
    from ract import cli, headless

    os.environ["COLUMNS"] = "200"
    rows: list[tuple[str, str, str]] = []

    def add(where: str, text: str) -> None:
        rows.extend((flag, where, help_) for flag, help_ in flags_table._options(text))

    add("ract", flags_table._help_text([]))
    for verb in sorted(cli.CLI_VERBS):
        verb_help = flags_table._help_text([verb])
        add(f"ract {verb}", verb_help)
        for sub in flags_table._subcommands(verb_help):
            sub_help = flags_table._help_text([verb, sub])
            add(f"ract {verb} {sub}", sub_help)
            for third in flags_table._subcommands(sub_help):
                add(
                    f"ract {verb} {sub} {third}",
                    flags_table._help_text([verb, sub, third]),
                )
    add("ract -p", headless._parser().format_help())
    return rows


def test_the_parsers_were_walked(parsed_flags) -> None:
    flags = {flag for flag, _where, _help in parsed_flags}
    assert len(flags) > 120
    assert {"--trust-project", "--allow-commands", "--yolo", "--auto"} <= flags


def test_the_set_names_the_flags_the_reviewer_found() -> None:
    assert {"--trust-project", "--allow-commands", "--yolo", "--auto"} <= set(
        PERSON_ONLY_FLAGS
    )


def test_every_entry_gives_a_reason_and_is_a_long_flag() -> None:
    for flag, reason in PERSON_ONLY_FLAGS.items():
        assert re.fullmatch(r"--[a-z][a-z0-9-]*[a-z0-9]", flag), flag
        assert len(reason) > 20, flag


def test_every_flag_in_the_set_is_a_flag_some_parser_has(parsed_flags) -> None:
    flags = {flag for flag, _where, _help in parsed_flags}
    stale = sorted(set(PERSON_ONLY_FLAGS) - flags)
    assert not stale, f"in PERSON_ONLY_FLAGS but in no parser: {stale}"


def test_no_flag_is_both_person_only_and_reviewed_as_not() -> None:
    assert not set(PERSON_ONLY_FLAGS) & set(REVIEWED_NOT_PERSON_ONLY)


def test_a_flag_that_trusts_allows_or_skips_an_approval_is_in_the_set(
    parsed_flags,
) -> None:
    unjudged = sorted(
        {
            f"{flag} ({where}): {help_[:90]}"
            for flag, where, help_ in parsed_flags
            if (_NAME.match(flag) or _HELP.search(help_))
            and flag not in PERSON_ONLY_FLAGS
            and flag not in REVIEWED_NOT_PERSON_ONLY
        }
    )
    assert not unjudged, (
        "a flag whose name or help trusts, allows, skips an approval or is "
        "terminal-only is neither in ract.person_flags.PERSON_ONLY_FLAGS nor "
        "reviewed here as not a person's choice:\n" + "\n".join(unjudged)
    )


def test_every_reviewed_flag_is_still_a_flag_some_parser_has(parsed_flags) -> None:
    flags = {flag for flag, _where, _help in parsed_flags}
    gone = sorted(set(REVIEWED_NOT_PERSON_ONLY) - flags)
    assert not gone, f"reviewed here but in no parser: {gone}"


def test_a_help_text_that_says_terminal_only_is_caught() -> None:
    # The guard itself: the words the walk looks for do match the known case.
    assert _HELP.search("apply even when the gates did not pass; a terminal only")
    assert _HELP.search("run this repository's own commands as if trusted")
    assert _HELP.search("Execute all steps without approval prompts.")
    # The kinds that delete, discard, rewrite or write the configuration.
    for text in (
        "Delete RACT's rootact/step/* branches whose tip is older than DAYS",
        "remove the held change, its ref and any claim on it; applies nothing",
        "Extend the on-disk log with synthesized close events",
        "Write a starter ract.yaml for the named provider and exit.",
        "add one more provider to ract.yaml (the same questions; a diff first)",
        "prune the old runs",
        "discard the draft",
        "rewrite the index",
    ):
        assert _HELP.search(text), text


# ------------------------------------------------- the matcher's structural rule


@pytest.fixture(scope="module")
def _classifier(tmp_path_factory):
    """``classify`` under the allow rules a person would write for RACT."""
    import stat
    from datetime import datetime, timedelta, timezone

    from ract.policy.grant import parse_policy
    from ract.policy.layers import UserRules
    from ract.policy.matcher import classify

    now = datetime(2026, 10, 30, 12, 0, tzinfo=timezone.utc)
    base = tmp_path_factory.mktemp("flags")
    project = base / "project"
    project.mkdir()
    bin_dir = base / "bin"
    bin_dir.mkdir()
    name = "ract.exe" if os.name == "nt" else "ract"
    program = bin_dir / name
    program.write_text("", encoding="utf-8")
    program.chmod(program.stat().st_mode | stat.S_IEXEC)
    policy = parse_policy(
        "version: 1\n"
        f"binding:\n  project_root: '{os.path.realpath(project)}'\n"
        f"issued_at: {now:%Y-%m-%dT%H:%M:%SZ}\n"
        f"expires_at: {now + timedelta(days=30):%Y-%m-%dT%H:%M:%SZ}\n"
        "key_id: ed25519:0123456789abcdef\n"
        "sandbox: best_effort\n"
        "commands:\n"
        "  allow:\n"
        "    - id: shipcheck\n      argv: [ract, ship, check]\n"
    )

    def classify_it(argv: list[str]):
        return classify(argv, policy, project, path_env=str(bin_dir), user=UserRules())

    return classify_it


def test_the_plain_command_matches_so_the_refusals_below_mean_something(
    _classifier,
) -> None:
    assert _classifier(["ract", "ship", "check"]).outcome == "matches"


@pytest.mark.parametrize("flag", sorted(PERSON_ONLY_FLAGS))
def test_the_matcher_refuses_every_person_only_flag_under_an_allow_rule(
    _classifier, flag: str
) -> None:
    """Reverting the matcher's structural rule fails this for every flag in the set."""
    for argv in (
        ["ract", "ship", "check", flag],
        ["ract", "ship", "check", f"{flag}=x"],
    ):
        match = _classifier(argv)
        assert match.outcome == "refused", (argv, match)
        assert "governance" in match.reason, (argv, match.reason)
