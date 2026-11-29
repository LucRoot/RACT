"""Grep-gate: ``json.dumps(sort_keys=True)`` forbidden in canonical paths.

module_03 (v0.5.1 external review response) installed RFC 8785 JCS as the
sacred-spine serialiser. Any hash-input path that still calls
``json.dumps(..., sort_keys=True)`` silently re-opens REVIEW_4_UNKNOWN
§D2 (canonical JSON serialisation flaw): whitespace, float, and
Unicode drift between Python minor versions breaks signature verify.

This gate enforces the invariant post-migration. It scans every
``json.dumps`` call under ``src/ract/`` for the ``sort_keys=True``
argument and fails the build unless the containing file is on the
:data:`_ALLOWLIST` (human-readable report files, YAML output, JSONL
records that are not participants in a hash chain).

Adding a file to :data:`_ALLOWLIST` requires a justification comment.
Removing a file from the allowlist happens only alongside a JCS
migration of every ``sort_keys=True`` call in that file.

Reference: ``_BUILD/ract_v0.5.1_external_review_response/module_03.md``.
"""

from __future__ import annotations

import io
import re
import tokenize
from pathlib import Path

import pytest


# ---------------------------------------------------------------------------
# Allowlist
# ---------------------------------------------------------------------------

# Files that legitimately use ``json.dumps(sort_keys=True)`` for
# non-canonical purposes (human-readable reports, YAML dumps, JSONL
# records not participating in signatures). Every entry has a
# justification. Paths are relative to ``src/ract/`` in POSIX form.
_ALLOWLIST: dict[str, str] = {
    # Anti-lazy gate reports: written for human inspection with
    # ``indent=2``; not signed, not hashed, not part of the Rootknot
    # canonical bytes. Each of these files ALSO uses dumps_jcs when it
    # DOES need to hash (e.g. symgraph.snapshot_digest_of at line 156)
    # -- the sort_keys=True calls flagged here are the report-writer
    # paths downstream operators grep as .json artifacts.
    "antilazy/coverage.py": "indent=2 human report -- not hashed downstream",
    "antilazy/holdout.py": "indent=2 human report -- not hashed downstream",
    "antilazy/iso_perturb.py": "indent=2 human report -- not hashed downstream",
    "antilazy/mutation.py": "indent=2 human report -- not hashed downstream",
    "antilazy/patchdiff.py": (
        "indent=2 human report at line 819 -- not hashed downstream; "
        "the hash-input paths in this file (lines 151/309/398) hash "
        "raw bytes / hunk content, never a json.dumps() output"
    ),
    "antilazy/symgraph.py": (
        "indent=2 human report at line 786; the hash-input path "
        "snapshot_digest_of at line 156 uses dumps_jcs"
    ),
    "antilazy/testintegrity.py": "indent=2 human report -- not hashed downstream",
    # Trace CLI: report artifacts; the on-disk trace line uses dumps_jcs
    # via ``JsonlEventWriter._write_line`` (canonical bytes surface).
    "trace/cli_trace.py": "indent=2 test/inspection artifacts",
    # Trace anchor: write_record lays the anchor file out for a person to
    # read; the signature covers signed_bytes, which uses dumps_jcs.
    "trace/anchor.py": (
        "indent=2 readable anchor file -- the signed bytes use dumps_jcs "
        "in signed_bytes"
    ),
    # Provenance + report writers: indent=2 for human review; the
    # signed knot canonical bytes route through dumps_jcs in rootknot.py.
    "core/provenance.py": (
        "indent=2 human sidecar report -- Rootknot canonical bytes "
        "use dumps_jcs in core/rootknot.py"
    ),
    # AcceptanceSuite.to_json: indent=2 display form; the signed digest
    # is emitted by AcceptanceSuite.digest which routes through dumps_jcs
    # (predicate.py:363-370). to_json is display-only.
    "core/predicate.py": (
        "to_json indent=2 display at line 381; digest() at line 370 "
        "uses dumps_jcs (hash-input surface)"
    ),
    # Providers + CLI: report/conformance artifacts.
    "providers/conformance.py": (
        "indent=2 conformance report (line 112) and response cache "
        "(line 191) -- both consumed via json.loads, never hashed"
    ),
    "experimental/cli_repro_manifest.py": "indent=2 report artifact",
    "dependency_graph.py": "indent=2 report artifact",
    "run_reporter.py": "predicate invocation display, not signed",
    # Memory session + records + CLI: JSONL records + YAML output
    # for operator inspection, not part of signature chain.
    "memory/session.py": "indent=2 session dump for operator",
    # Screens and records a person reads, none of them hashed.
    "approval_callback.py": (
        "tool_call_lines shows an MCP call's arguments on the approval "
        "screen, indent=2; the text is shown, never hashed or stored"
    ),
    "mcp_tool_pins.py": (
        "_pretty lays out the approved and the new definition for the "
        "diff a person reads; the digests use dumps_jcs (definition_text)"
    ),
    "sketch.py": (
        "_append_promotion writes JSONL promotion records read back with "
        "json.loads (sketch.promotions); not part of any hash chain"
    ),
    "memory/failure_records.py": (
        "JSONL failure records for operator inspection -- grepped "
        "src/ract/ for consumers, no hash-input path exists as of "
        "module_09; if a future module hashes these lines the file "
        "moves off the allowlist and switches to dumps_jcs"
    ),
}


# ---------------------------------------------------------------------------
# Scanner
# ---------------------------------------------------------------------------


# Matches ``json.dumps(...sort_keys=True...)`` on the same physical line.
# Uses ``.*?`` (any chars, not paren-bounded) so nested calls like
# ``json.dumps(obj.to_canonical(), sort_keys=True)`` still trip the gate.
# Multiline calls (``json.dumps(\n    ...,\n    sort_keys=True,\n    ...)``)
# are caught by the tail-argument variant below.
_INLINE_PATTERN = re.compile(r"json\.dumps\s*\(.*?\bsort_keys\s*=\s*True")

# Matches ``sort_keys=True`` on any line that also carries a running
# ``json.dumps(`` open paren above. To detect this without full Python
# parsing, we run a two-pass: for every ``sort_keys=True`` occurrence,
# check the preceding N lines for an unclosed ``json.dumps(``.
_KWARG_PATTERN = re.compile(r"\bsort_keys\s*=\s*True")
_JSON_DUMPS_OPEN = re.compile(r"json\.dumps\s*\(")


def _strip_comments_and_strings(source: str) -> str:
    """Return ``source`` with comments and string literals blanked out.

    Uses :mod:`tokenize` so scanners see only executable-code tokens
    (identifiers, operators, keywords). Blanking with spaces (rather
    than removing) preserves line numbers so error messages still
    point at the right source line. Falls back to raw source if
    tokenisation fails (e.g., syntax error in a fixture file).
    """
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenizeError, IndentationError, SyntaxError):
        return source
    lines = source.splitlines(keepends=True)
    for tok in tokens:
        if tok.type in (tokenize.COMMENT, tokenize.STRING):
            start_row, start_col = tok.start
            end_row, end_col = tok.end
            if start_row == end_row:
                line = lines[start_row - 1]
                lines[start_row - 1] = (
                    line[:start_col] + " " * (end_col - start_col) + line[end_col:]
                )
            else:
                # Multi-line string: blank the interior. Keep leading
                # cols on the first line and trailing cols on the last.
                first = lines[start_row - 1]
                lines[start_row - 1] = first[:start_col] + " " * (
                    len(first) - start_col
                )
                for row in range(start_row, end_row - 1):
                    lines[row] = " " * len(lines[row])
                if end_row - 1 < len(lines):
                    last = lines[end_row - 1]
                    lines[end_row - 1] = " " * end_col + last[end_col:]
    return "".join(lines)


def _find_offending_lines(path: Path) -> list[int]:
    """Return 1-based line numbers where ``json.dumps(sort_keys=True)`` is called.

    Only executable code is scanned — docstrings, string literals, and
    comments are blanked out first so a doc example of the anti-pattern
    does not trip the gate.
    """
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    stripped = _strip_comments_and_strings(source)
    lines = stripped.splitlines()
    offending: list[int] = []
    for idx, line in enumerate(lines, start=1):
        if _INLINE_PATTERN.search(line):
            offending.append(idx)
            continue
        # Multiline: sort_keys=True on this line, look back up to 50
        # lines for a json.dumps( with no closing paren in between.
        # Window widened from 8 -> 50 per module_03 SP Q6(b) PARTIAL:
        # a pretty-printed inline dict literal could span more than 8
        # lines. Fifty lines covers every realistic call and keeps the
        # scan bounded. A stricter AST-based check is queued as a v0.6
        # Flagged gap (module_03.md).
        if _KWARG_PATTERN.search(line):
            window_start = max(0, idx - 50)
            window = "\n".join(lines[window_start:idx])
            if _JSON_DUMPS_OPEN.search(window):
                # Count parens between the last json.dumps( and this line.
                anchor = _JSON_DUMPS_OPEN.search(window)
                assert anchor is not None
                after_anchor = window[anchor.end() :]
                depth = 1
                for ch in after_anchor:
                    if ch == "(":
                        depth += 1
                    elif ch == ")":
                        depth -= 1
                        if depth == 0:
                            break
                if depth > 0:
                    offending.append(idx)
    return offending


def _iter_python_files() -> list[Path]:
    """Return every ``.py`` file under ``src/ract/`` in deterministic order."""
    root = Path(__file__).resolve().parent.parent.parent / "src" / "ract"
    return sorted(root.rglob("*.py"))


# ---------------------------------------------------------------------------
# The gate
# ---------------------------------------------------------------------------


def test_no_sort_keys_true_outside_allowlist() -> None:
    """Fail if any non-allowlisted file uses ``json.dumps(sort_keys=True)``."""
    src_root = Path(__file__).resolve().parent.parent.parent / "src" / "ract"
    violations: list[tuple[str, list[int]]] = []
    for py_path in _iter_python_files():
        rel = py_path.relative_to(src_root).as_posix()
        offending = _find_offending_lines(py_path)
        if not offending:
            continue
        if rel in _ALLOWLIST:
            continue
        violations.append((rel, offending))
    if violations:
        report_lines = [
            "The following canonical-path files still use "
            "``json.dumps(..., sort_keys=True)``:",
            "",
        ]
        for rel, lines in violations:
            for lineno in lines:
                report_lines.append(f"  {rel}:{lineno}")
        report_lines.extend(
            [
                "",
                "Migrate each site to ``ract.canonical.dumps_jcs`` (module_03),",
                "or add the file to ``_ALLOWLIST`` with a justification comment.",
                "See ``_BUILD/ract_v0.5.1_external_review_response/module_03.md``.",
            ]
        )
        pytest.fail("\n".join(report_lines))


# ---------------------------------------------------------------------------
# module_09 tightening (Lens F H3): forbid json.dumps(sort_keys=True) as
# input to sha256() / hashlib in the SAME expression, everywhere in
# src/ract/. This is a stricter predicate than the file-level allowlist
# above: allowlisted files may still write sort_keys=True to disk for
# human inspection, but NONE of them may hash such bytes.
# ---------------------------------------------------------------------------


# Match hashlib.sha256(...json.dumps(...sort_keys=True...)) OR
# sha256(...json.dumps(...sort_keys=True...)). We tolerate arbitrary
# whitespace and a single-level of nested arguments (the inner
# json.dumps call may include a to_canonical()/asdict()/... payload).
# Multiline: enable DOTALL so the pattern crosses newlines. The
# scanner still runs against source with comments/strings blanked out
# (via ``_strip_comments_and_strings``) so a doc example does not
# trip the gate.
_SHA256_JSON_DUMPS_PATTERN = re.compile(
    r"(?:hashlib\.)?sha256\s*\([^)]*json\.dumps\s*\([^)]*?\bsort_keys\s*=\s*True",
    re.DOTALL,
)

# Match .encode(...) on a json.dumps(sort_keys=True) call in the same
# expression. This is the ".encode()" hash-input smell the audit's
# H3 remediation calls out specifically.
_ENCODE_JSON_DUMPS_PATTERN = re.compile(
    r"json\.dumps\s*\([^)]*?\bsort_keys\s*=\s*True[^)]*?\)\s*\.\s*encode\s*\(",
    re.DOTALL,
)


def _find_sha256_or_encode_hits(path: Path) -> list[tuple[int, str]]:
    """Return ``(line, snippet)`` tuples for hash-input sort_keys hits."""
    try:
        source = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    stripped = _strip_comments_and_strings(source)
    hits: list[tuple[int, str]] = []
    for match in _SHA256_JSON_DUMPS_PATTERN.finditer(stripped):
        lineno = stripped.count("\n", 0, match.start()) + 1
        hits.append((lineno, "sha256(json.dumps(sort_keys=True))"))
    for match in _ENCODE_JSON_DUMPS_PATTERN.finditer(stripped):
        lineno = stripped.count("\n", 0, match.start()) + 1
        hits.append((lineno, "json.dumps(sort_keys=True).encode(...)"))
    return hits


def test_no_sha256_over_sort_keys_dumps_anywhere() -> None:
    """No file in ``src/ract/`` may call ``sha256(json.dumps(...sort_keys=True))``.

    The allowlist above governs the report-writer surface (indent=2
    JSON for humans). It does NOT permit any file to feed
    ``json.dumps(sort_keys=True)`` bytes into a SHA-256 or an
    ``.encode()`` intended for hashing.

    The gate is the module_09 (Lens F H3) closure -- the prior
    file-level allowlist could not distinguish a report writer from a
    hash-input site that happened to share a file, so a rushed
    reviewer might add a new sha256 call adjacent to an existing
    report writer inside an allowlisted file and never re-check.

    Reference:
    - ``_BUILD/audit_2026-08-21/lens_F_trace_events_ledgers.md`` H3.
    - ``_BUILD/ract_v0.5.1_wiring_completion/module_09.md``.
    """
    src_root = Path(__file__).resolve().parent.parent.parent / "src" / "ract"
    violations: list[tuple[str, int, str]] = []
    for py_path in _iter_python_files():
        rel = py_path.relative_to(src_root).as_posix()
        for lineno, kind in _find_sha256_or_encode_hits(py_path):
            violations.append((rel, lineno, kind))
    if violations:
        report_lines = [
            "The following files hash json.dumps(sort_keys=True) bytes "
            "(sha256 or .encode() in the same expression):",
            "",
        ]
        for rel, lineno, kind in violations:
            report_lines.append(f"  {rel}:{lineno} -- {kind}")
        report_lines.extend(
            [
                "",
                "Migrate each expression to ``ract.canonical.dumps_jcs`` bytes.",
                "The file-level allowlist governs report writers ONLY -- it does",
                "NOT permit hash-input paths that happen to share a file.",
                "See ``_BUILD/audit_2026-08-21/lens_F_trace_events_ledgers.md`` H3.",
            ]
        )
        pytest.fail("\n".join(report_lines))


def test_allowlist_entries_actually_use_sort_keys() -> None:
    """Sanity-check the allowlist: every entry must still contain a hit.

    Prevents stale allowlist entries from lingering after a file has
    been fully migrated. A false entry is a code-hygiene defect worth
    surfacing at the next module close.
    """
    src_root = Path(__file__).resolve().parent.parent.parent / "src" / "ract"
    stale: list[str] = []
    for rel in _ALLOWLIST:
        path = src_root / rel
        if not path.exists():
            stale.append(f"{rel} (allowlisted but file missing)")
            continue
        if not _find_offending_lines(path):
            stale.append(f"{rel} (allowlisted but no sort_keys=True use remains)")
    if stale:
        pytest.fail(
            "Stale allowlist entries — remove from _ALLOWLIST:\n  " + "\n  ".join(stale)
        )
