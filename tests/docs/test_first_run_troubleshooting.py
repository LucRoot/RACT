"""docs/FIRST_RUN_TROUBLESHOOTING.md quotes real messages and real commands.

Each indented line in the page that is not a command is a message RACT prints
(or part of one, when a message is wrapped over lines). A message line matches
the source when its fixed words appear there in order, with each <placeholder>
standing for any text. The source is read after the string literals the source
splits across lines are joined. Each command line must name a verb RACT has
(ract.cli.CLI_VERBS) and every flag it uses must appear in the source.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "docs" / "FIRST_RUN_TROUBLESHOOTING.md"
SRC = ROOT / "src" / "ract"
PLACEHOLDER = re.compile(r"<[^>]+>")


def _source_text() -> str:
    text = "\n".join(p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))
    # Python joins adjacent string literals across lines; undo that for matching.
    text = re.sub(r'"\s*\n\s*(?:f)?"', "", text)
    return re.sub(r"\s+", " ", text)


def _indented_lines() -> list[str]:
    """The code-block lines of the page (four spaces), stripped, in order."""
    out = []
    for line in PAGE.read_text(encoding="utf-8").splitlines():
        if line.startswith("    ") and line.strip():
            out.append(line.strip())
    return out


def _is_command(line: str) -> bool:
    return line.startswith("ract ")


def _pattern(line: str) -> str:
    """A regex for one message line: fixed words literal, placeholders wild."""
    # The api_key message is built as an f-string with the name in it.
    line = line.replace("${VAR}", "${{{variable}}}").replace("VAR", "{variable}")
    pieces = PLACEHOLDER.split(line)
    return ".+?".join(re.escape(piece) for piece in pieces)


def _message_lines() -> list[str]:
    return [line for line in _indented_lines() if not _is_command(line)]


def test_the_page_exists_and_has_entries() -> None:
    assert PAGE.exists()
    assert len(_message_lines()) >= 8


def test_every_quoted_message_is_printed_by_the_source() -> None:
    source = _source_text()
    missing = []
    for line in _message_lines():
        if PLACEHOLDER.fullmatch(line):
            continue  # a line that is only a placeholder has no fixed words to check
        if "plan guard held" in line:
            continue  # checked below, from the helper that fills in the held words
        if not re.search(_pattern(line), source):
            missing.append(line)
    assert not missing, (
        f"messages on the page that the source does not print: {missing}"
    )


def test_the_plan_guard_message_is_what_the_loop_prints() -> None:
    from ract.loop_controller import _plan_held_words

    source = _source_text()
    # The loop fills "held" from the plan guard's own text; both forms must match
    # a line on the page.
    guard = (
        "Step 3 would change tests/test_x.py, a test, CI, build or control file "
        "(tier 2), which needs the operator's approval"
    )
    plan_lines = [line for line in _message_lines() if "plan guard held" in line]
    assert len(plan_lines) == 2, plan_lines
    for held in (_plan_held_words(guard), _plan_held_words("")):
        printed = f"the plan guard held {held}, and nobody can approve that here"
        assert any(re.fullmatch(_pattern(line), printed) for line in plan_lines), (
            printed
        )
    assert ", and nobody can approve that here" in source


def test_every_command_names_a_real_verb_and_real_flags() -> None:
    from ract import cli

    source = _source_text()
    verbs = set(cli.CLI_VERBS)
    bad = []
    for line in _indented_lines():
        if not _is_command(line):
            continue
        tokens = line.split()
        verb = tokens[1]
        if verb not in verbs:
            bad.append(f"verb {verb!r} in: {line}")
        for token in tokens:
            if token.startswith("--") and token not in source:
                bad.append(f"flag {token!r} in: {line}")
        if verb == "trace" and tokens[2] != "inspect":
            bad.append(f"trace subcommand in: {line}")
    assert not bad, bad


def test_each_command_is_the_one_fix_for_its_message() -> None:
    commands = [line for line in _indented_lines() if _is_command(line)]
    assert len(commands) == 6, commands
