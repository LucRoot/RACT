"""A test source that talks about a hostile character spells it as an escape.

A raw bidirectional override in a source file changes how the file reads in
an editor or a review tool. The trust prompt tests name that character with
the ``\\u202e`` escape, never the character itself.
"""

from __future__ import annotations

from pathlib import Path

# The embedding, override and isolate controls, the two direction marks and
# the Arabic letter mark.
HOSTILE = {
    *range(0x202A, 0x202F),
    *range(0x2066, 0x206A),
    0x200E,
    0x200F,
    0x061C,
}
FILES = ("tests/test_ship_trust_prompt.py",)
ROOT = Path(__file__).resolve().parents[2]


def test_the_trust_prompt_tests_hold_no_raw_bidirectional_character() -> None:
    for name in FILES:
        text = (ROOT / name).read_text(encoding="utf-8")
        for number, line in enumerate(text.splitlines(), start=1):
            raw = [hex(ord(ch)) for ch in line if ord(ch) in HOSTILE]
            assert not raw, f"{name}:{number} holds a raw bidi character {raw}"


def test_the_escape_is_what_the_trust_prompt_tests_use() -> None:
    text = (ROOT / "tests/test_ship_trust_prompt.py").read_text(encoding="utf-8")
    assert '"\\u202e" not in' in text
