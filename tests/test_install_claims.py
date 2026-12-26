"""Install claims: the docs tell a reader only what works today (0.7.1, G185).

There is no ``ract`` package on PyPI yet, so ``pip install ract`` fails. Until
the operator publishes, no document outside the release history may tell a
reader to run a bare ``pip install ract`` (or ``pip install ract[extra]``).
Setting ``PYPI_PUBLISHED`` to True, when the operator publishes, is the whole
switch: the bare line is then true.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYPI_PUBLISHED = False

# Release history names a past release, so it may keep the old claim.
HISTORY_MARKERS = ("RELEASE_NOTES", "CHANGELOG")

# A bare name of the package in an install instruction: right after the install
# verb (pip install, uv pip install, "Install `ract[x]`"), with only option flags
# between, optionally quoted. Prose such as "installed `ract`" is not a claim. A
# requirement with a URL after it
# ("ract[dev] @ <wheel>") names the file, not the index, so it is not a claim.
BARE_INSTALL = re.compile(
    r"\b[Ii]nstall\s+(?:-\S+\s+)*[\"'`]?"
    r"ract(?!\[[^\]\n]*\]\s*@)(?:\[[^\]\n]*\])?(?![\w.\-])(?!\s*@)"
)
NEGATED = re.compile(r"does not work|not on PyPI|not published")
RELEASE_WHEEL = re.compile(
    r"pip install https://github\.com/LucRoot/RACT/releases/download/v\S+?\.whl"
)
SOURCE_INSTALL = "./scripts/install.sh --local --venv"


def _claim_files() -> list[Path]:
    named = [
        ROOT / "README.md",
        ROOT / "pyproject.toml",
        ROOT / "scripts" / "install.sh",
        ROOT / "scripts" / "clean_install_check.py",
        ROOT / "hf-space" / "index.html",
        ROOT / "assets" / "hf-space" / "index.html",
    ]
    found = [p for p in named if p.is_file()]
    found += sorted((ROOT / "docs").rglob("*.md"))
    found += sorted((ROOT / "src" / "ract").rglob("*.py"))
    return [p for p in found if not any(m in p.name for m in HISTORY_MARKERS)]


def test_no_document_tells_a_reader_to_install_an_unpublished_package() -> None:
    if PYPI_PUBLISHED:
        return  # the bare line is true once the operator publishes
    found: list[str] = []
    for path in _claim_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        for number, line in enumerate(text.splitlines(), 1):
            # A line that says the command does not work is the honest warning.
            if BARE_INSTALL.search(line) and not NEGATED.search(line):
                where = path.relative_to(ROOT).as_posix()
                found.append(f"{where}:{number}: {line.strip()}")
    assert not found, "bare install of a package not on PyPI:\n" + "\n".join(found)


def test_readme_install_leads_with_the_release_wheel_then_the_source() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    install = text[text.index("## Install") : text.index("## Quickstart")]
    wheel = RELEASE_WHEEL.search(install)
    assert wheel, "the install section must name the release wheel"
    assert SOURCE_INSTALL in install, "the install section must give the source install"
    assert wheel.start() < install.index(SOURCE_INSTALL)


def test_quickstart_install_names_the_release_wheel_and_the_source() -> None:
    text = (ROOT / "docs" / "QUICKSTART.md").read_text(encoding="utf-8")
    assert RELEASE_WHEEL.search(text), "QUICKSTART must name the release wheel"
    assert SOURCE_INSTALL in text


def test_the_bare_pattern_matches_the_claims_and_not_the_honest_forms() -> None:
    for claim in (
        "pip install ract",
        "pip install -U ract",
        "pip install ract[embedding]",
        "    pip install ract[dev]",
        'pip install "ract[dev]"',
        "uv pip install ract[dev]",
        "Install `ract[polyglot]` to enable it.",
    ):
        assert BARE_INSTALL.search(claim), claim
    for honest in (
        'pip install "ract[dev] @ https://example.invalid/x.whl"',
        "ract[polyglot] is an extra name in a sentence",
        'pip install -e ".[dev]"',
        "pip install https://github.com/LucRoot/RACT/releases/download/v0.7.1/x.whl",
        "pip install ractor",
        "the ract package is not on PyPI",
    ):
        assert not BARE_INSTALL.search(honest), honest
