"""V7-21: the finding schema ``ract.finding/1`` (v0.7 WP6), tests first.

A finding is what a ship gate or a verifier adapter reports. Its fields are closed and listed in the governed
harness spec, WP6. The severity is set by the adapter's table, never by the tool's own text. Evidence is a
reference (a digest, or a path and line), never the value that was found.
"""

from __future__ import annotations

import dataclasses

import pytest

from ract import ship_finding as sf

FIELDS = (
    "id",
    "source",
    "severity",
    "category",
    "file",
    "line",
    "evidence_ref",
    "remediation",
    "confidence",
    "tool",
    "tool_version",
    "config_hash",
    "offline",
    "network_used",
)
DIGEST = "sha256:" + "a" * 64


def _finding(**overrides: object) -> sf.Finding:
    base: dict[str, object] = {
        "id": "workflow-pins.0001",
        "source": "builtin:workflow-pins",
        "severity": "high",
        "category": "workflow-pin",
        "file": ".github/workflows/ci.yml",
        "line": 12,
        "evidence_ref": "path:.github/workflows/ci.yml:12",
        "remediation": "pin the action to a 40-character commit",
        "confidence": "high",
        "tool": "ract",
        "tool_version": "0.7.0",
        "config_hash": DIGEST,
        "offline": True,
        "network_used": False,
    }
    base.update(overrides)
    return sf.Finding(**base)  # type: ignore[arg-type]


def test_the_finding_has_exactly_the_listed_fields() -> None:
    assert tuple(f.name for f in dataclasses.fields(sf.Finding)) == FIELDS


def test_severity_is_closed_to_five_levels() -> None:
    assert sf.SEVERITIES == ("info", "low", "medium", "high", "critical")
    with pytest.raises(sf.FindingError, match="severity"):
        _finding(severity="catastrophic")


def test_an_unknown_table_label_maps_to_medium_with_a_note() -> None:
    level, note = sf.severity_from_table({"ERROR": "high"}, "WARNING-X")
    assert level == "medium"
    assert note and "WARNING-X" in note


def test_the_adapter_table_sets_the_level_not_the_tool_text() -> None:
    level, note = sf.severity_from_table({"ERROR": "high"}, "ERROR")
    assert (level, note) == ("high", None)


def test_evidence_is_a_digest_or_a_path_and_line_never_a_value() -> None:
    assert _finding(evidence_ref=DIGEST).evidence_ref == DIGEST
    assert _finding().evidence_ref == "path:.github/workflows/ci.yml:12"
    with pytest.raises(sf.FindingError, match="evidence"):
        _finding(evidence_ref="AKIAIOSFODNN7EXAMPLE")


def test_to_dict_is_canonical_and_its_digest_moves_with_any_field() -> None:
    first = _finding()
    again = _finding()
    other = _finding(line=13, evidence_ref="path:.github/workflows/ci.yml:13")
    assert sf.finding_digest(first) == sf.finding_digest(again)
    assert sf.finding_digest(first) != sf.finding_digest(other)
    assert tuple(first.to_dict()) == FIELDS


def test_evidence_refuses_a_trailing_newline() -> None:
    with pytest.raises(sf.FindingError, match="evidence"):
        _finding(evidence_ref=DIGEST + "\n")
