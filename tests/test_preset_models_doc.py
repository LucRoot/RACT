"""Every cloud preset's default model is listed with a date in PRESET_MODELS.md.

The ids a preset writes go stale. The document says which ids were last
confirmed and when; a row older than 90 days fails here so that someone
looks again. The age check takes the clock as an argument so the test is
fixed, and the real check compares with today.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from ract.provider_presets import PRESETS, list_presets

DOC = Path(__file__).resolve().parents[1] / "docs" / "PRESET_MODELS.md"
MAX_AGE_DAYS = 90
ROW = re.compile(r"^\|\s*(\w+)\s*\|\s*`([^`]+)`\s*\|\s*(.*?)\s*\|\s*$")
DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


def _cloud_defaults() -> dict[str, str]:
    found: dict[str, str] = {}
    for name in list_presets():
        block = PRESETS[name]["providers"][name]
        if str(block.get("api_key", "")).startswith("${"):
            found[name] = str(block["model"])
    return found


def _rows() -> dict[str, tuple[str, str]]:
    rows: dict[str, tuple[str, str]] = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        match = ROW.match(line)
        if match:
            rows[match.group(1)] = (match.group(2), match.group(3))
    return rows


def stale_rows(today: date) -> list[str]:
    """The presets whose row has no date or a date over 90 days before *today*."""
    stale: list[str] = []
    for name, (_model, note) in sorted(_rows().items()):
        found = DATE.search(note)
        if found is None:
            stale.append(name)
        elif (today - date.fromisoformat(found.group(1))).days > MAX_AGE_DAYS:
            stale.append(name)
    return stale


def test_the_anthropic_preset_writes_a_current_model() -> None:
    assert _cloud_defaults()["anthropic"] == "claude-sonnet-5-5"


def test_every_cloud_preset_default_is_listed_with_a_date() -> None:
    rows = _rows()
    defaults = _cloud_defaults()
    assert {"anthropic", "openai", "zai", "glm", "openrouter"} <= set(defaults)
    for name, model in defaults.items():
        assert name in rows, f"{name} is missing from docs/PRESET_MODELS.md"
        assert rows[name][0] == model, f"{name}: the document lists another id"
        assert DATE.search(rows[name][1]), (
            f"{name}: no date in the status and date column"
        )
    assert set(rows) == set(defaults), "the document lists a preset that is not cloud"


def test_a_row_older_than_90_days_fails_with_a_fixed_clock() -> None:
    # Each row ages from its own date in the file, not from a shared date.
    assert stale_rows(date(2026, 12, 16)) == []
    assert stale_rows(date(2027, 3, 16)) == []  # day 90 for the 2026-12-16 rows
    assert stale_rows(date(2027, 3, 17)) == ["glm", "openrouter", "zai"]  # day 91
    assert stale_rows(date(2027, 3, 25)) == ["glm", "openrouter", "zai"]
    assert stale_rows(date(2027, 3, 26)) == ["glm", "openrouter", "zai"]  # day 90
    assert stale_rows(date(2027, 3, 27)) == sorted(
        _cloud_defaults()
    )  # day 91 for 2026-12-26


def test_no_row_is_stale_today() -> None:
    assert stale_rows(date.today()) == []
