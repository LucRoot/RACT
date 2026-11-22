"""The shell escape's paste limit is written where the paste question is documented.

The operator decides to type from the help and the release notes, so the honest
limit sentence sits in the `!` banner, in the QUICKSTART's shell-escape section
and in the CHANGELOG bullet that documents the paste question.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

LIMIT = (
    "a very large or slow paste may not be recognised as a paste; "
    "type only commands you mean to run"
)


def _wrapped(text: str) -> str:
    """The text as a sentence flow: wrapped lines joined, spaces collapsed."""
    return re.sub(r"\s+", " ", text)


def test_the_limit_is_written_where_the_question_is_documented() -> None:
    banner = (ROOT / "src" / "ract" / "repl.py").read_text(encoding="utf-8")
    assert LIMIT.casefold() in _wrapped(banner).casefold(), (
        "the `!` banner does not say the paste limit"
    )

    quickstart = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    section = quickstart.split("Run your own command:", 1)
    assert len(section) == 2, "the QUICKSTART has no shell-escape section"
    paragraph = _wrapped(section[1].split("\n\n", 1)[0])
    assert LIMIT.casefold() in paragraph.casefold(), (
        "the QUICKSTART's shell-escape paragraph does not say the paste limit"
    )

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    bullet = changelog.split("looks pasted", 1)
    assert len(bullet) == 2, "the CHANGELOG does not document the paste question"
    assert LIMIT.casefold() in _wrapped(bullet[1]).casefold(), (
        "the CHANGELOG's paste-question bullet does not say the paste limit"
    )
