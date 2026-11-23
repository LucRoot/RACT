"""Facts for the turn summary that the harness, not the model, reports (B-038).

LR:: A model's closing sentence is a claim. Published records of agent
runs find many "all tests pass" endings where the tests did not pass, and
RACT's intent is that the model never decides it is done. The summary is
assembled from what RACT observed: the files it changed and by how many
lines, whether it ran a verifier, and the model's own claims that nothing
verified. The claim check is a short pattern list, deliberately
conservative: it finds a reply that says tests pass, lint is clean or a
build works, and nothing else. Whether a receipt backs the claim is
``claim_check``'s question (V7-R11).
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any

# A reply that says these things makes a claim only a verifier run can back.
CLAIM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "tests pass",
        re.compile(
            r"\b(?:all\s+(?:of\s+)?(?:the\s+|my\s+)?)?(?:unit\s+)?tests?\s+"
            r"(?:are\s+|is\s+)?(?:now\s+|all\s+|still\s+)*pass(?:es|ed|ing)?\b"
            r"|\b(?:the\s+)?test\s+suite\s+(?:now\s+|is\s+)*(?:pass(?:es|ed|ing)?|green)\b"
            r"|\btests?\s*:\s*(?:all\s+)?pass(?:es|ed|ing)\b",
            re.I,
        ),
    ),
    (
        "tests pass",
        re.compile(
            r"\bpass(?:es|ed)?\s+(?:all\s+(?:the\s+)?)?(?:\d+\s+)?tests?\b", re.I
        ),
    ),
    (
        "verified",
        re.compile(r"\b(?:I\s+(?:have\s+)?)?verified\s+(?:that|it|the)\b", re.I),
    ),
    ("tested", re.compile(r"\b(?:fixed|done)\s+and\s+tested\b", re.I)),
    # V7-R11: lint and build claims, kept as conservative as the test ones.
    (
        "lint clean",
        re.compile(
            r"\b(?:the\s+)?lint(?:er|ing)?\s+(?:now\s+|is\s+|are\s+)*"
            r"(?:clean|pass(?:es|ed)?|green)\b"
            r"|\b(?:ruff|flake8|eslint|pylint)(?:\s+check)?\s+(?:now\s+|is\s+)*"
            r"(?:clean|pass(?:es|ed)?|green|happy)\b"
            r"|\bno\s+(?:more\s+)?lint(?:er)?\s+(?:errors?|warnings?|issues?)\b"
            r"|\blint[- ]clean\b",
            re.I,
        ),
    ),
    (
        "build works",
        re.compile(
            r"\b(?:the\s+)?build\s+(?:now\s+|is\s+)*"
            r"(?:works|succeeds|succeeded|pass(?:es|ed)?|green|clean)\b"
            r"|\bbuilds\s+(?:cleanly|successfully|fine)\b"
            r"|\b(?:the\s+)?(?:code|project|program|it|everything)\s+(?:now\s+)?"
            r"compiles(?:\s+(?:cleanly|successfully|fine))?\b",
            re.I,
        ),
    ),
    (
        "checks pass",
        re.compile(
            r"\ball\s+(?:the\s+)?checks\s+(?:now\s+|are\s+)*pass(?:es|ed|ing)?\b"
            r"|\b(?:the\s+)?CI\s+is\s+(?:now\s+)?green\b",
            re.I,
        ),
    ),
)

# V7-R11: the kind of harness run that can back each claim. "verified" and
# "checks pass" name no one check: a passing test, lint or build run backs them.
CLAIM_KINDS: dict[str, str] = {
    "tests pass": "tests",
    "tested": "tests",
    "lint clean": "lint",
    "build works": "build",
    "verified": "any",
    "checks pass": "any",
}

# Claims that need not end their clause ("I verified that the loader ...").
_ANY_ENDING = frozenset({"verified"})

# A word among the three just before a match, in the same clause, that makes
# it an instruction, a condition, a negation or a wish ("check that the tests
# pass", "until the tests pass", "no tests pass"). Further back it is another
# clause's business: "Fixed the failing test; all tests pass now." is a claim.
_NEAR_NOT_A_CLAIM = re.compile(
    r"^(?:check|checks|checking|ensure|sure|verify|confirm|whether|if|until|"
    r"unless|should|see|expect|when|not|never|no|none|nothing|run|rerun|hope|"
    r"might|may|could|would|want|need|fail\w*|\w+n't)$",
    re.I,
)
# What may follow the matched verb before its clause ends: an adverb, or a
# short place ("on this machine"). "passes --release to cargo", "passes over
# each file" and "passes 3 tests to the runner" do not end the clause.
_TRAILER = (
    r"(?:now|again|too|locally|cleanly|successfully|fine|as\s+well|here"
    r"|in\s+CI|only\s+on\s+\w+|with\s+-{1,2}[\w=-]+|\([^()\n]{0,80}\)"
    r"|under\s+[\w-]+(?:\.\d+)*(?:\s+[\w-]+(?:\.\d+)*){0,2}"
    r"|(?:on|in|under|with|for)\s+(?:this|the|my|your|all|both|every|each)\s+\w+)"
)
_CLAUSE_END = re.compile(
    rf"\s*(?:{_TRAILER}\s*(?:and\s+(?={_TRAILER}))?)*"
    r"(?:$|[.,;:!)\n]|(?:and|but|so)\b)",
    re.I,
)
# A sentence whose first clause starts with one of these is a condition:
# "If you rerun, tests pass." "Once fixed, tests pass."
_CONDITION_LEAD = frozenset({"if", "when", "whenever", "once", "unless", "until"})
# "When I ran it, the tests passed." reports what happened: a "when" or
# "once" clause with a subject and a past-tense verb, and no present "is".
_REPORT_LEAD = frozenset({"when", "once"})
_PAST = re.compile(
    r"^(?:\w{2,}ed|ran|was|were|did|had|made|wrote|got|saw|built|put|set)$", re.I
)
_PRESENT = frozenset({"is", "are", "am", "be", "gets", "get", "has", "have"})
# The most claims of one kind read from one reply, matches rejected included.
_MATCHES_PER_PATTERN = 50


# A request that names a test (a test file, a test function, a node id) or
# says a test fails (B-121, hosted FOUND 3). J11 (operator order
# 2026-11-03 A6) adds an explicit ask to run the tests: "run the tests" is a
# request RACT can answer with the granted run, not a vague mention, and
# without it the granted test run never offered on the plainest wording a
# beginner uses. The ask still goes through the tier-3 gate (no grant, or
# nobody to answer, runs nothing), so the wider match only widens the offer.
_NAMES_A_TEST = re.compile(
    r"(?:\btests?/[\w./-]*\.py\b|::test_\w+|\btest_\w+"
    r"|\b(?:failing|broken|red)\s+tests?\b"
    r"|\btests?\s+(?:is\s+|are\s+)?(?:fail\w*|broken|red)\b"
    r"|\b(?:run|execute)\s+(?:the\s+|all\s+|my\s+|these\s+|unit\s+)*tests?\b)",
    re.I,
)


def names_a_test(intent: str) -> bool:
    """True when *intent* names a test or says one fails (B-121).

    Until RACT can run tests (slice c), such a turn is not verified, and the
    summary says so instead of ending on "done".
    """
    return bool(_NAMES_A_TEST.search(intent or ""))


def unverified_claims(text: str) -> list[str]:
    """Distinct claims in ``text`` that a verifier run would have to back."""
    return [name for name, _sentence in claim_sentences(text)]


# The claim text an event carries is cut to this many characters, after
# redaction (claim_check). The sentence kept here is cut far later, so a
# key is never cut in half before it is redacted.
CLAIM_TEXT_CAP = 160
_SENTENCE_CAP = 4000


def _is_claim(name: str, text: str, head: str, end: int, sentence: str) -> bool:
    """False for an instruction, a condition, a negation or a question.

    *head* is the sentence up to the match.
    """
    lead = sentence.strip().lower()
    if lead.startswith("none of") or sentence.rstrip().endswith("?"):
        return False
    if "," in head:
        first = head.split(",", 1)[0].split()
        if first and first[0].lower() in _CONDITION_LEAD:
            rest = [w.lower() for w in first[1:]]
            report = (
                first[0].lower() in _REPORT_LEAD
                and len(rest) >= 2
                and any(_PAST.match(w) for w in rest)
                and not _PRESENT & set(rest)
            )
            if not report:
                return False
    clause = re.split(r"[.!?\n,;:(]", head[-400:])[-1]
    if any(_NEAR_NOT_A_CLAIM.match(word) for word in clause.split()[-3:]):
        return False
    return name in _ANY_ENDING or bool(_CLAUSE_END.match(text, end, end + 400))


def claim_sentences(text: str) -> list[tuple[str, str]]:
    """Each distinct claim in ``text`` with the sentence that makes it (V7-R11).

    Runs of white space in the sentence are one space. Anything that is not
    a string has no claims.
    """
    if not isinstance(text, str):
        return []
    found: list[tuple[str, str]] = []
    for name, pattern in CLAIM_PATTERNS:
        if any(name == seen for seen, _ in found):
            continue
        for seen, match in enumerate(pattern.finditer(text)):
            if seen >= _MATCHES_PER_PATTERN:
                break
            # Each search stays inside one sentence's reach, so a long reply
            # costs time in proportion to its length.
            low = max(0, match.start() - _SENTENCE_CAP)
            sentence_start = max(
                low - 1,
                *(text.rfind(c, low, match.start()) for c in ".\n!?"),
            )
            high = match.end() + _SENTENCE_CAP
            ends = [
                i for i in (text.find(c, match.end(), high) for c in ".\n!?") if i >= 0
            ]
            end = min(ends) + 1 if ends else min(len(text), high)
            raw = text[sentence_start + 1 : end]
            head = text[sentence_start + 1 : match.start()]
            if not _is_claim(name, text, head, match.end(), raw):
                continue
            sentence = " ".join(raw.split())[:_SENTENCE_CAP]
            found.append((name, sentence))
            break
    return found


def _lines(data: bytes) -> list[str] | None:
    try:
        return data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None


def diffstat(
    project: Path, paths: list[str], before: Path | None, saved: set[str]
) -> dict[str, dict[str, Any]]:
    """Lines added and removed per changed path, by this turn only.

    LR:: The previous bytes of every file the turn replaced are in the
    turn's backup (``before``, holding ``saved``), so the count is exactly
    what RACT changed. Comparing with git HEAD also counted the operator's
    own uncommitted edits to the same file and did not work outside a git
    repository (G-059). A path with no backup was created by the turn and
    counts as ``new``; a backed-up path that is gone counts as ``deleted``.
    """
    stats: dict[str, dict[str, Any]] = {}
    for path in paths:
        full = project / path
        try:
            after = full.read_bytes() if full.is_file() else None
            old = (
                (before / path).read_bytes()
                if before is not None and path in saved
                else None
            )
        except OSError as exc:
            print(f"note: could not count changed lines in {path}: {exc}", flush=True)
            continue
        if old is None:
            if after is not None:
                new_lines = _lines(after)
                stats[path] = (
                    {"binary": True} if new_lines is None else {"new": len(new_lines)}
                )
            continue
        if after is None:
            stats[path] = {"deleted": True}
            continue
        old_lines, new_lines = _lines(old), _lines(after)
        if old_lines is None or new_lines is None:
            stats[path] = {"binary": True}
            continue
        added = removed = 0
        matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag in ("replace", "delete"):
                removed += i2 - i1
            if tag in ("replace", "insert"):
                added += j2 - j1
        stats[path] = {"added": added, "removed": removed}
    return stats


def describe_change(path: str, stat: dict[str, Any] | None) -> str:
    """``src/calc.py (+1 -1)``, ``notes.md (new, 12 lines)``."""
    if not stat:
        return path
    if stat.get("binary"):
        return f"{path} (binary)"
    if stat.get("deleted"):
        return f"{path} (deleted)"
    if "new" in stat:
        unit = "line" if stat["new"] == 1 else "lines"
        return f"{path} (new, {stat['new']} {unit})"
    return f"{path} (+{stat.get('added', 0)} -{stat.get('removed', 0)})"


__all__ = [
    "CLAIM_KINDS",
    "CLAIM_PATTERNS",
    "CLAIM_TEXT_CAP",
    "claim_sentences",
    "describe_change",
    "diffstat",
    "unverified_claims",
]
