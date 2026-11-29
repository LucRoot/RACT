"""The trace folder guide, the inspect and compare walk-through and the ship guide.

docs/TRACE.md, docs/SHIP.md and docs/ux/v07/J12_TRACE_INSPECT_AND_COMPARE.md
quote real output. Each ``text`` block in them is copied from a capture under
docs/ux/v07/captures/ (written by tests/docs/walkthrough_captures.py from real
runs against the fake server), so a sample cannot be typed in by hand, and
each sample line fits 60 columns. Every prose paragraph, list item or table
row that says something does not happen names the test that would fail if it
started to happen, and that test exists.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = (
    ROOT / "docs" / "TRACE.md",
    ROOT / "docs" / "SHIP.md",
    ROOT / "docs" / "ux" / "v07" / "J12_TRACE_INSPECT_AND_COMPARE.md",
)
CAPTURES = ROOT / "docs" / "ux" / "v07" / "captures"
FENCE = re.compile(r"^```([^\n]*)\n(.*?)^```", re.S | re.M)
NEGATIVE = re.compile(
    r"\b(does not|do not|never|nothing|cannot|could not|is not|refused|without"
    r"|no [a-z][\w-]*)\b",
    re.I,
)
TEST_REF = re.compile(r"`(tests/[\w/]+\.py)::(test_\w+)`")
MACHINE = re.compile(r"[A-Za-z]:\\Users|/home/\w|AppData\\|/Users/\w")
WIDTH = 60


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _samples(path: Path) -> list[str]:
    return [
        m.group(2).rstrip("\n")
        for m in FENCE.finditer(_text(path))
        if m.group(1).strip() == "text"
    ]


def _paragraphs(path: Path) -> list[tuple[int, str]]:
    """Prose outside code fences, one entry per paragraph, list item or table row."""
    found: list[tuple[int, str]] = []
    current: list[str] = []
    start = 0
    inside = False

    def close() -> None:
        if current:
            found.append((start, " ".join(current)))
            current.clear()

    for number, line in enumerate(_text(path).splitlines(), start=1):
        if line.startswith("```"):
            close()
            inside = not inside
            continue
        if inside:
            continue
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith(("#", "|"))
            or re.match(r"(- |\d+\. )", stripped)
        ):
            close()
        if not stripped:
            continue
        if not current:
            start = number
        current.append(stripped)
        if stripped.startswith(("#", "|")):
            close()
    close()
    return found


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_the_document_exists_and_quotes_real_output(doc: Path) -> None:
    assert doc.is_file(), f"{doc.relative_to(ROOT)} is missing"
    samples = _samples(doc)
    assert samples, f"{doc.name} quotes no output"
    captures = "\n".join(_text(p) for p in sorted(CAPTURES.glob("*.txt")))
    for sample in samples:
        assert sample in captures, f"{doc.name}: not in a capture: {sample[:80]!r}"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_sample_line_fits_sixty_columns(doc: Path) -> None:
    for sample in _samples(doc):
        for line in sample.split("\n"):
            assert len(line) <= WIDTH, f"{doc.name}: {len(line)} columns: {line!r}"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_does_not_names_a_test_that_exists(doc: Path) -> None:
    for number, line in _paragraphs(doc):
        if not NEGATIVE.search(line):
            continue
        refs = TEST_REF.findall(line)
        assert refs, f"{doc.name}:{number}: a 'does not' with no test: {line[:160]}"
        for file, name in refs:
            source = ROOT / file
            assert source.is_file(), f"{doc.name}:{number}: no file {file}"
            assert re.search(rf"^def {name}\(", _text(source), re.M), (
                f"{doc.name}:{number}: no test {name} in {file}"
            )


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_test_a_document_names_exists(doc: Path) -> None:
    """Every ``tests/...py::test_...`` in the document, whatever it says around it."""
    refs = TEST_REF.findall(_text(doc))
    assert refs, f"{doc.name} names no test"
    for file, name in refs:
        source = ROOT / file
        assert source.is_file(), f"{doc.name}: no file {file}"
        assert re.search(rf"^(async )?def {name}\(", _text(source), re.M), (
            f"{doc.name}: no test {name} in {file}"
        )


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_no_long_dash_and_no_machine_path(doc: Path) -> None:
    text = _text(doc)
    assert chr(0x2014) not in text and chr(0x2013) not in text
    assert not MACHINE.search(text), MACHINE.search(text).group(0)


def test_each_capture_says_how_it_was_made_and_holds_no_machine_path() -> None:
    captures = sorted(CAPTURES.glob("*.txt"))
    assert {p.name for p in captures} >= {
        "trace_walkthrough.txt",
        "ship_walkthrough.txt",
    }
    for path in captures:
        text = _text(path)
        head = text.splitlines()[:2]
        assert head[0].startswith("# Captured:") and "fake server" in head[0], path.name
        assert "walkthrough_captures.py" in head[1], path.name
        assert not MACHINE.search(text), (path.name, MACHINE.search(text).group(0))


def test_the_documents_are_linked_where_a_reader_looks() -> None:
    index = _text(ROOT / "docs" / "index.md")
    assert "(TRACE.md)" in index and "(SHIP.md)" in index
    quickstart = _text(ROOT / "docs" / "QUICKSTART.md")
    assert "(TRACE.md)" in quickstart and "(SHIP.md)" in quickstart
    assert "(TRACE.md)" in _text(ROOT / "docs" / "SESSION_GUIDE.md")
    assert "(ux/v07/J12_TRACE_INSPECT_AND_COMPARE.md)" in _text(DOCS[0])
    for doc in DOCS:
        for target in re.findall(r"\]\(([^)#\s]+)\)", _text(doc)):
            if not target.startswith("http"):
                assert (doc.parent / target).exists(), f"{doc.name}: {target}"


def test_the_trace_and_ship_guides_are_scanned_for_commands() -> None:
    from tests.docs.doc_commands import DOC_FILES
    from tests.docs.test_flags_table import USER_DOCS

    for name in (
        "docs/TRACE.md",
        "docs/SHIP.md",
        "docs/ux/v07/J12_TRACE_INSPECT_AND_COMPARE.md",
    ):
        assert name in DOC_FILES and name in USER_DOCS, name
    # Every ract command line of the ship guide is scanned: none hides behind
    # an environment assignment at the start of the line.
    ship = _text(ROOT / "docs" / "SHIP.md")
    assert not re.search(r"(?m)^[A-Z_]+=\S+ ract ", ship)
