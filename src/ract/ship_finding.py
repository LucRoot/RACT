"""ract.finding/1: the normalized finding a ship gate or a verifier adapter reports (v0.7 WP6, V7-21).

The fields are closed. The severity is the adapter's table's level, never the tool's own text; an unknown label
maps to ``medium`` with a note. Evidence is a reference: a ``sha256:`` digest, or ``path:<file>:<line>``. A value
that was found is never stored here.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from typing import Any

from ract.canonical import dumps_jcs

SCHEMA = "ract.finding/1"
SEVERITIES: tuple[str, ...] = ("info", "low", "medium", "high", "critical")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_PATH_LINE = re.compile(r"^path:[^\n]+:[0-9]+$")


class FindingError(ValueError):
    """A finding was refused. The message says which field and why, in plain words."""


@dataclass(frozen=True)
class Finding:
    id: str
    source: str
    severity: str
    category: str
    file: str | None
    line: int | None
    evidence_ref: str | None
    remediation: str
    confidence: str
    tool: str
    tool_version: str
    config_hash: str
    offline: bool
    network_used: bool

    def __post_init__(self) -> None:
        if self.severity not in SEVERITIES:
            raise FindingError(f"severity must be one of {', '.join(SEVERITIES)}")
        if self.evidence_ref is not None and not (
            _DIGEST.fullmatch(self.evidence_ref)
            or _PATH_LINE.fullmatch(self.evidence_ref)
        ):
            raise FindingError(
                "evidence must be a sha256 digest or path:<file>:<line>, never the value"
            )

    def to_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def severity_from_table(table: Mapping[str, str], label: str) -> tuple[str, str | None]:
    """The level the adapter's table gives ``label``, or ``medium`` and a note when the label is unknown."""
    if label in table:
        level = table[label]
        if level not in SEVERITIES:
            raise FindingError(
                f"the adapter table maps {label!r} to an unknown severity"
            )
        return level, None
    return "medium", f"unknown severity label {label!r}; mapped to medium"


def finding_digest(finding: Finding) -> str:
    """The SHA-256 of the finding in canonical JSON; it changes with any field."""
    return hashlib.sha256(dumps_jcs(finding.to_dict())).hexdigest()
