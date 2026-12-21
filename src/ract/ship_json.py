"""The machine-readable form of ``ract ship check`` (v0.7 WP6, V7-09).

One JSON document, printed with ``--json``: the same facts the screen shows,
with the per-gate results and the findings. The output is exactly one
document and parses with ``json.loads``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, TextIO

from ract.ship_check import builtin_ids, run_check
from ract.ship_manifest import MANIFEST_NAME, ManifestError, load_manifest

CHECK_SCHEMA = "ract.ship.check/1"


def check_json(
    root: Path,
    *,
    trust_project: bool = False,
    out: TextIO | None = None,
    allow_commands: bool = False,
    allow_network: tuple[str, ...] = (),
) -> int:
    """The output is exactly one JSON document: anything a gate prints on its
    own behalf goes to the error stream, never into the document."""
    """Run the gates and print one JSON document. Exit codes as on the screen."""

    from ract import trust

    stream = out if out is not None else sys.stdout
    document: dict[str, object] = {"schema": CHECK_SCHEMA}
    try:
        manifest = load_manifest(root, builtin_ids())
    except ManifestError as exc:
        document.update(
            {"manifest": "invalid", "reason": str(exc), "gates": [], "exit": 2}
        )
        print(json.dumps(document, indent=2), file=stream)
        return 2
    if manifest is None:
        document.update(
            {
                "manifest": "missing",
                "reason": f"no {MANIFEST_NAME} in {root}",
                "gates": [],
                "exit": 2,
            }
        )
        print(json.dumps(document, indent=2), file=stream)
        return 2
    try:
        if trust_project:
            trust.allow_for_this_process(root)
        allowed, adapters = trust.ship_check_allowed(root, manifest.digest)
    except Exception as exc:  # noqa: BLE001 -- a hostile project file: refused, exit 2
        document.update(
            {
                "manifest": "untrusted",
                "reason": f"the project's trust items cannot be read ({exc})",
                "gates": [],
                "exit": 2,
            }
        )
        print(json.dumps(document, indent=2), file=stream)
        return 2
    if not allowed:
        from ract.ship_manifest import untrusted_reason  # noqa: PLC0415

        document.update(
            {
                "manifest": "untrusted",
                "reason": untrusted_reason(root, hint=False),
                "gates": [],
                "exit": 2,
            }
        )
        print(json.dumps(document, indent=2), file=stream)
        return 2
    result, gate_notes = _run_captured(
        root, manifest, allow_commands, adapters, allow_network
    )
    document.update(
        {
            "manifest": "ok",
            "gates": [
                {
                    "id": r.gate.id,
                    "phase": r.gate.phase,
                    "kind": r.gate.kind,
                    "blocking": r.gate.blocking,
                    "word": r.word,
                    "duration_ms": r.duration_ms,
                    "note": r.note,
                    "network": r.network or None,
                    "findings": [
                        {
                            "id": f.id,
                            "severity": f.severity,
                            "category": f.category,
                            "file": f.file,
                            "line": f.line,
                            "evidence_ref": f.evidence_ref,
                            "remediation": f.remediation,
                        }
                        for f in r.findings
                    ],
                }
                for r in result.results
            ],
            "exit": result.exit_code,
        }
    )
    print(json.dumps(document, indent=2), file=stream)
    if gate_notes.strip():
        sys.stderr.write(gate_notes)
    return result.exit_code


def _run_captured(
    root: Path,
    manifest: Any,
    allow_commands: bool,
    adapters: Any = None,
    allow_network: tuple[str, ...] = (),
):
    """Run the gates with stdout captured, so a gate's own notes never land
    inside the JSON document. Returns (result, captured text)."""
    import contextlib
    import io

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        result = run_check(
            root,
            manifest,
            allow_commands=allow_commands,
            adapters=adapters,
            allow_network=allow_network,
        )
    return result, buffer.getvalue()
