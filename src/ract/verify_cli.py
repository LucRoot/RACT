"""``ract verify`` — one offline check for a range of commits and a run.

Implements ADR-0050 D4 as amended by D-174: every changed line between
two commits is attributed to a recorded step (its file has a Rootknot
whose ``artifact_digest`` matches the bytes at the later commit, and the
knot verifies), and a run's trace chain verifies from GENESIS when the
run has one. A 0.6.0 run writes no trace (D-166), so a run without one
is reported as a fact, never as a break. The command reads only local
files and opens no socket.

Every report ends with :data:`CLOSE_STATEMENT`. The exit code is 0 only
when everything the command could check holds; the report names what it
could not check. A changed line no step wrote is reported as ``not
written by RACT`` and fails only with ``--strict``. Exit 1 when a check
that ran fails; exit 2 when there is nothing to check.

A range is checked against the commits: the bytes come from the later
commit and, when the later commit is not HEAD, the knot records are read
from it too (``git show <to>:<sidecar>``); a record then read from the
working tree is said so in the report. The working-tree line-ending
fallback runs only when the later commit is HEAD. A deleted file is
checked against the bytes at the earlier commit; when those fail, the
check retries against the bytes a checkout of that commit would hold
under the repository's declared line-ending normalization, and the
report says so. Only sidecar files
are RACT's own record; any other path under ``.ract/`` is checked like
a step's file.
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ract.core.provenance import (
    ProvenanceIndex,
    RootknotUnknownSidecarFormat,
    _knot_from_json,
)
from ract.core.rootknot import _KNOWN_SCHEMA_VERSIONS, _ZERO_DIGEST
from ract.core.types import digest_bytes
from ract.git_run import run_git
from ract.provenance_cli import (
    _partial_extended_fields,
    _resolve_pubkey,
    _sidecar_path,
)

CLOSE_STATEMENT = (
    "command records are not part of the signed Rootknot; in this version "
    "they are in the user state dir under keys/<repo-digest>/commands.jsonl, "
    "which is not signed"
)
TRACE_NONE = "trace: none recorded for this run"
NOT_WRITTEN = "not written by RACT"


# Statuses a changed file can get. ``fail`` entries decide the exit code
# (with --strict, ``unattributed`` entries fail too).
_OK = "ok"
_FAIL = "fail"
_UNATTRIBUTED = "unattributed"
_COULD_NOT_CHECK = "could not check"


@dataclass
class FileVerdict:
    status: str  # A | M | D as git named it
    path: str
    verdict: str
    kind: str = _FAIL  # one of _OK, _FAIL, _UNATTRIBUTED, _COULD_NOT_CHECK


SHOWN_LIMIT = 300


def _shown(text: str) -> str:
    """Trace-derived text as the screen shows it: the one printer cleans it
    (control characters escaped, newlines folded, length capped)."""
    from ract.trace.shown import shown_line  # noqa: PLC0415

    return shown_line(text, limit=SHOWN_LIMIT)


@dataclass
class VerifyReport:
    range_expr: str | None = None
    run_id: str | None = None
    files: list[FileVerdict] = field(default_factory=list)
    trace_line: str | None = None
    trace_failed: bool = False
    could_not_check: list[str] = field(default_factory=list)

    def render(self, width: int | None = None) -> str:
        """The screen, every line folded to *width* (default the terminal's,
        held between 40 and 80 columns); nothing is cut."""
        from ract.cell_wrap import wrap_cells  # noqa: PLC0415
        from ract.trace.inspect import screen_width  # noqa: PLC0415

        width = screen_width(width)
        lines: list[str] = ["ract verify"]

        def add(text: str, first: str = "", rest: str = "  ") -> None:
            lines.extend(
                wrap_cells(text, width, initial_indent=first, subsequent_indent=rest)
            )

        if self.range_expr:
            add(f"range: {_shown(self.range_expr)}")
        if self.run_id:
            add(f"run: {_shown(self.run_id)}")
        if self.files:
            lines.append("files:")
            for fv in self.files:
                add(
                    f"{fv.status} {_shown(fv.path)}: {_shown(fv.verdict)}",
                    "  ",
                    "    ",
                )
        if self.trace_line:
            add(f"trace: {_shown(self.trace_line)}")
        if self.could_not_check:
            lines.append("could not check:")
            for item in self.could_not_check:
                add(_shown(item), "  ", "    ")
        add(CLOSE_STATEMENT, rest="")
        return "\n".join(lines)

    def exit_code(self, *, strict: bool, checked_anything: bool) -> int:
        if not checked_anything:
            return 2
        for fv in self.files:
            if fv.kind == _FAIL:
                return 1
            if fv.kind == _UNATTRIBUTED and strict:
                return 1
        if self.trace_failed:
            return 1
        return 0


def _load_knot(
    repo: Path, path: str, *, at_commit: str | None, later_is_head: bool
) -> tuple[object | None, str | None, str]:
    """Load the Rootknot recorded for ``path``.

    Returns ``(knot, error, source)`` with ``source`` naming where the
    record was read: ``"commit"`` or ``"working tree"``. When the later
    commit is not HEAD the sidecar is read from the commit itself
    (``git show <to>:<sidecar>``); the working tree is only a fallback
    then, and the caller says so in the report. ``error`` carries a
    refused or unparseable sidecar's reason; ``(None, None, source)`` is
    the ``not written by RACT`` case.
    """
    artifact = repo / path
    sidecar = _sidecar_path(artifact)
    if not later_is_head and at_commit is not None:
        sidecar_rel = sidecar.relative_to(repo).as_posix()
        committed = _commit_bytes(repo, at_commit, sidecar_rel)
        if committed is not None:
            try:
                return (
                    _knot_from_json(committed.decode("utf-8")),
                    None,
                    "commit",
                )
            except RootknotUnknownSidecarFormat as exc:
                return (
                    None,
                    (
                        f"unknown sidecar schema literal: {exc}; known values are "
                        "'sidecar/v2', 'sidecar/v3', 'sidecar/v4' (or absent for the "
                        "legacy v0.3 v1 shape)"
                    ),
                    "commit",
                )
            except Exception as exc:  # noqa: BLE001 - malformed sidecar is a failure
                return None, f"sidecar unparseable: {exc}", "commit"
    if sidecar.is_file():
        try:
            return (
                _knot_from_json(sidecar.read_text(encoding="utf-8")),
                None,
                "working tree",
            )
        except RootknotUnknownSidecarFormat as exc:
            return (
                None,
                (
                    f"unknown sidecar schema literal: {exc}; known values are "
                    "'sidecar/v2', 'sidecar/v3', 'sidecar/v4' (or absent for the "
                    "legacy v0.3 v1 shape)"
                ),
                "working tree",
            )
        except Exception as exc:  # noqa: BLE001 - malformed sidecar is a failure
            return None, f"sidecar unparseable: {exc}", "working tree"
    try:
        index = ProvenanceIndex(repo)
        knot = index.load(artifact)
    except Exception as exc:  # noqa: BLE001 - surface any index failure
        return None, f"no sidecar and index load failed: {exc}", "working tree"
    if knot is None:
        return None, None, "working tree"
    return knot, None, "working tree"


def _check_knot_bytes(knot, data: bytes) -> tuple[str, str, str]:
    """Verify ``knot`` against ``data``. Returns ``(verdict, kind, detail)``.

    Mirrors ``provenance_cli._check_knot`` (schema invariants, v4 field
    presence, digest, signature, partial fields) but compares against
    bytes taken from a commit rather than a file on disk.
    """
    if knot.schema_version not in _KNOWN_SCHEMA_VERSIONS:
        return (
            f"refused at read: schema_version={knot.schema_version} is not a "
            "known major",
            _FAIL,
            "",
        )
    if knot.schema_version == 4:
        missing: list[str] = []
        if not knot.workspace_digest or knot.workspace_digest == _ZERO_DIGEST:
            missing.append("workspace_digest")
        if not knot.prompt_digest or knot.prompt_digest == _ZERO_DIGEST:
            missing.append("prompt_digest")
        if not knot.run_id:
            missing.append("run_id")
        if missing:
            return (
                f"refused at read: v4 schema-label but v4 fields empty: {missing}",
                _FAIL,
                "",
            )
    if digest_bytes(data) != knot.artifact_digest:
        return (
            "changed since it was signed (the bytes at this commit do not "
            "match the knot's artifact_digest)",
            _FAIL,
            "",
        )
    pubkey = _resolve_pubkey(knot)
    if pubkey is None:
        return (
            "cannot be checked: key "
            f"{knot.generator.public_key_id.hex()[:12]} not found",
            _COULD_NOT_CHECK,
            "",
        )
    if not knot.verify(pubkey):
        return (
            "signature does not verify against the generator public key",
            _FAIL,
            "",
        )
    partial = _partial_extended_fields(knot)
    if partial:
        return (
            "attributed and verified (partial: " + ", ".join(partial) + " unset)",
            _OK,
            "",
        )
    return ("attributed and verified", _OK, "")


def _changed_files(repo: Path, from_c: str, to_c: str) -> list[tuple[str, str]]:
    """``[(status, path)]`` between two commits, renames split, NUL-safe."""
    result = run_git(
        "-C",
        str(repo),
        "diff",
        "--name-status",
        "-z",
        "--no-renames",
        from_c,
        to_c,
    )
    if result.returncode != 0:
        raise SystemExit(
            f"ract verify: git could not diff {from_c}..{to_c}: "
            f"{result.stderr.decode('utf-8', 'replace').strip()}"
        )
    fields = [f for f in result.stdout.decode("utf-8", "replace").split("\0") if f]
    return list(zip(fields[0::2], fields[1::2]))


def _commit_bytes(repo: Path, commit: str, path: str) -> bytes | None:
    result = run_git("-C", str(repo), "show", f"{commit}:{path}")
    if result.returncode != 0:
        return None
    return result.stdout


def _checkout_bytes(repo: Path, commit: str, path: str) -> bytes | None:
    """Bytes a checkout of ``commit:path`` would hold on disk.

    ``git cat-file --filters`` applies the repository's declared
    conversion (core.autocrlf, eol attributes, smudge filters), so the
    result is what ``git checkout`` would write, not the blob itself.
    None when the path is not at the commit or the read failed.
    """
    result = run_git("-C", str(repo), "cat-file", "--filters", f"{commit}:{path}")
    if result.returncode != 0:
        return None
    return result.stdout


def _clean_paths(repo: Path, paths: list[str]) -> set[str] | None:
    """Paths among ``paths`` the working tree holds clean at the tip.

    git applies the clean filter before comparing, so a CRLF working file
    counts as clean against an LF blob. Returns None when git status could
    not run (the caller then never uses the working-tree comparison).
    """
    result = run_git("-C", str(repo), "status", "--porcelain", "-z")
    if result.returncode != 0:
        return None
    fields = [f for f in result.stdout.decode("utf-8", "replace").split("\0") if f]
    dirty: set[str] = set()
    for entry in fields:
        marker, _, rest = entry.partition(" ")
        rest = rest.split(" -> ", 1)[-1]
        dirty.add(rest)
    return {p for p in paths if p not in dirty}


def _rev_parse(repo: Path, ref: str) -> str | None:
    result = run_git("-C", str(repo), "rev-parse", ref)
    if result.returncode != 0:
        return None
    return result.stdout.decode("utf-8", "replace").strip()


def _is_ract_record(path: str) -> bool:
    """A sidecar file (``.NAME.rootknot.json``): RACT's own record.

    Where a path sits does not make it RACT's record: a file under
    ``.ract/`` that is not a sidecar is checked like any other path, so
    it is reported as ``not written by RACT`` when no step recorded it.
    """
    from pathlib import PurePosixPath

    posix = PurePosixPath(path)
    return posix.name.startswith(".") and posix.name.endswith(".rootknot.json")


def _tree_source_note(source: str, later_is_head: bool) -> str:
    if source == "working tree" and not later_is_head:
        return (
            " (the knot record was read from the working tree; the later "
            "commit is not HEAD)"
        )
    return ""


def verify_range(repo: Path, range_expr: str, report: VerifyReport) -> None:
    if ".." not in range_expr:
        raise SystemExit(
            "ract verify: a range is two commits separated by '..' "
            f"(got {range_expr!r})"
        )
    from_c, _, to_c = range_expr.partition("..")
    report.range_expr = range_expr
    changed = _changed_files(repo, from_c, to_c)
    clean = _clean_paths(repo, [p for _s, p in changed])
    # The line-ending fallback compares the working tree, so it applies
    # only when the later commit resolves to HEAD; for a range ending
    # before HEAD the working tree can hold bytes the commit never had.
    to_resolved = _rev_parse(repo, to_c)
    later_is_head = to_resolved is not None and to_resolved == _rev_parse(repo, "HEAD")
    for status, path in changed:
        if _is_ract_record(path):
            report.files.append(
                FileVerdict(
                    status,
                    path,
                    "RACT's own sidecar record (D-143); the file "
                    "it attests is checked on its own line",
                    _OK,
                )
            )
            continue
        if status in {"A", "M", "T"}:
            data = _commit_bytes(repo, to_c, path)
            if data is None:
                report.files.append(
                    FileVerdict(
                        status,
                        path,
                        "could not read the bytes at the later commit",
                        _COULD_NOT_CHECK,
                    )
                )
                report.could_not_check.append(f"{path}: bytes at {to_c[:12]}")
                continue
            knot, error, source = _load_knot(
                repo, path, at_commit=to_c, later_is_head=later_is_head
            )
            if error:
                report.files.append(
                    FileVerdict(
                        status,
                        path,
                        error + _tree_source_note(source, later_is_head),
                        _FAIL,
                    )
                )
            elif knot is None:
                report.files.append(
                    FileVerdict(status, path, NOT_WRITTEN, _UNATTRIBUTED)
                )
            else:
                verdict, kind, _detail = _check_knot_bytes(knot, data)
                if (
                    kind == _FAIL
                    and clean is not None
                    and path in clean
                    and later_is_head
                ):
                    # The blob can differ from the signed bytes by the
                    # repository's declared line-ending normalization
                    # (core.autocrlf). This fallback reads the working
                    # tree, so it applies only when the later commit is
                    # HEAD; for a clean path the working-tree bytes are
                    # then exactly what this checkout holds for that
                    # commit, and a knot that matches them attests that
                    # content.
                    try:
                        tree_bytes = (repo / path).read_bytes()
                    except OSError:
                        tree_bytes = None
                    if tree_bytes is not None:
                        verdict2, kind2, _d2 = _check_knot_bytes(knot, tree_bytes)
                        if kind2 == _OK:
                            verdict, kind = (
                                verdict2 + " (the repository normalizes line "
                                "endings; the later commit is HEAD, so the "
                                "digest matches the bytes as this checkout "
                                "holds them)",
                                kind2,
                            )
                verdict += _tree_source_note(source, later_is_head)
                report.files.append(FileVerdict(status, path, verdict, kind))
        elif status == "D":
            # The ADR's rule compares the bytes at the later commit; a
            # deleted file has none there, so the knot is checked against
            # the bytes at the earlier commit and the report says so.
            data = _commit_bytes(repo, from_c, path)
            knot, error, source = _load_knot(
                repo, path, at_commit=to_c, later_is_head=later_is_head
            )
            if data is None:
                report.files.append(
                    FileVerdict(
                        status,
                        path,
                        "deleted; could not read the bytes at the earlier commit",
                        _COULD_NOT_CHECK,
                    )
                )
                report.could_not_check.append(f"{path}: bytes at {from_c[:12]}")
            elif error:
                report.files.append(
                    FileVerdict(
                        status,
                        path,
                        error + _tree_source_note(source, later_is_head),
                        _FAIL,
                    )
                )
            elif knot is None:
                report.files.append(
                    FileVerdict(
                        status,
                        path,
                        f"deleted at {to_c[:12]}; {NOT_WRITTEN}",
                        _UNATTRIBUTED,
                    )
                )
            else:
                verdict, kind, _detail = _check_knot_bytes(knot, data)
                if kind == _FAIL:
                    # The blob can differ from the signed bytes by the
                    # repository's declared line-ending normalization
                    # (core.autocrlf): the sidecar signed the CRLF disk
                    # bytes while the commit stores LF. Retry against the
                    # bytes a checkout of the earlier commit would hold;
                    # git itself declares those the same content. This
                    # reads only the earlier commit through the
                    # repository's filters and never the working tree, so
                    # unlike the A/M fallback it holds for any later
                    # commit; the report says which bytes matched.
                    checkout = _checkout_bytes(repo, from_c, path)
                    if checkout is not None and checkout != data:
                        verdict2, kind2, _d2 = _check_knot_bytes(knot, checkout)
                        if kind2 == _OK:
                            verdict, kind = (
                                verdict2 + " (the repository normalizes "
                                "line endings; the digest matches the bytes "
                                "as a checkout of the earlier commit "
                                f"{from_c[:12]} holds them)",
                                kind2,
                            )
                verdict += _tree_source_note(source, later_is_head)
                report.files.append(
                    FileVerdict(
                        status,
                        path,
                        f"deleted at {to_c[:12]}; content at {from_c[:12]}: {verdict}",
                        kind,
                    )
                )
        else:  # U, X and friends: an unmerged or exotic entry
            report.files.append(
                FileVerdict(
                    status, path, "could not check this entry kind", _COULD_NOT_CHECK
                )
            )
            report.could_not_check.append(f"{path}: entry kind {status}")


def verify_run(repo: Path, run_id: str, runs_root: Path, report: VerifyReport) -> bool:
    """Check the run's trace when it has one. Returns whether it had one."""
    report.run_id = run_id
    # V7-11: one reader for every trace path (the state folder first, D1); a
    # link, a junction, an oversized or an unreadable trace is refused in words.
    from ract.trace.run_trace import TraceRefused, locate_trace  # noqa: PLC0415

    try:
        found = locate_trace(repo, run_id, runs_root)
    except (TraceRefused, OSError) as exc:
        report.trace_line = f"refused ({exc})"
        report.trace_failed = True
        return True
    if found is None:
        report.trace_line = TRACE_NONE.replace("trace: ", "")
        return False
    log_path = found
    from ract.trace.run_trace import runs_root as _state_runs, trace_id_for  # noqa: PLC0415

    if log_path.resolve().is_relative_to(_state_runs().resolve()):
        # The cold check takes the run id from the trace itself; a trace copied in
        # from another run must not pass as this one's (ADR-0051 D1).
        from ract.trace.writer import EventReader  # noqa: PLC0415

        expected = trace_id_for(run_id)
        try:
            others = {e.run_id.hex() for e in EventReader.read_all_events(log_path)} - {
                expected
            }
        except (UnicodeDecodeError, RecursionError, ValueError, RuntimeError, OSError):
            others = set()  # the chain check below reports an unreadable trace
        if others:
            report.trace_line = (
                f"belongs to another run (events of {', '.join(sorted(others))[:80]})"
            )
            report.trace_failed = True
            return True
    from ract.trace.verify import verify_trace

    try:
        result = verify_trace(log_path, run_id_hex=run_id, force_cold=True)
    except Exception as exc:  # noqa: BLE001 -- any failure is a refusal in words
        from ract import redaction  # noqa: PLC0415

        # Redacted whole, then cut (B-198): a key at the cut would pass half masked.
        report.trace_line = (
            f"unreadable ({type(exc).__name__}: {redaction.body(str(exc), 120)})"
        )
        report.trace_failed = True
        return True
    if result.status in {"VALID", "TORN_TAIL"} and result.events_verified == 0:
        report.trace_line = f"empty (no events; status {result.status})"
        report.trace_failed = True
        return True
    if result.status in {"VALID", "TORN_TAIL"}:
        report.trace_line = (
            f"valid ({result.events_verified} events; status {result.status})"
        )
        # V7-11 (ADR-0051 D4): each kept body against the body digest in the trace.
        # Every exception from a kept body is a refusal for that body (V7-11);
        # the wrapper refuses the whole check only if the walk itself fails.
        from ract import redaction  # noqa: PLC0415 -- used in the fallback below

        # Each finding names the request by its number, never the body's
        # file name (the digest of what was sent).
        from ract.trace.checklist import kept_body_findings  # noqa: PLC0415

        not_checked: list[str] = []
        try:
            problems, not_checked = kept_body_findings(log_path)
        except Exception as exc:  # noqa: BLE001 -- a refusal in words, never a traceback
            problems = [
                f"the kept bodies could not be checked ({type(exc).__name__}: "
                f"{redaction.body(str(exc), 120)})"
            ]
        if problems:
            report.trace_line += f"; kept bodies: {'; '.join(problems)}"
            report.trace_failed = True
        # A kept body that could not be checked (its key is missing or not
        # the run's, or no body file is here, as for a copied trace) is
        # named under could not check; the chain's verdict stands alone.
        for item in not_checked:
            report.could_not_check.append(
                item if item.startswith("a kept") else f"kept body of {item}"
            )

    else:
        report.trace_line = (
            f"broken at event {result.tamper_details.get('offset') if result.tamper_details else '?'} "
            f"(status {result.status}; {result.reason})"
        )
        report.trace_failed = True
    # ADR-0050 D4 step 4: verifier runs named in the trace against the
    # output digests in their command records. The trace stores digests,
    # not outputs, so the digests can only be counted, not recomputed;
    # the report says so. The count comes from the one loader (V7-11);
    # a trace with refused lines cannot be counted.
    from ract.trace.writer import TraceDocumentRefused, read_trace_document  # noqa: PLC0415

    try:
        doc = read_trace_document(log_path)
    except TraceDocumentRefused as exc:
        report.could_not_check.append(
            f"the trace's command records could not be read for output digests ({exc})"
        )
        return True
    if doc.refusal_count:
        report.could_not_check.append(
            "the trace's command records could not be read for output digests "
            f"({doc.refusal_count} refused line(s))"
        )
        return True
    checked = sum(
        1
        for event in doc.events
        if isinstance(event.payload, dict) and event.payload.get("output_digest")
    )
    if checked:
        report.could_not_check.append(
            f"{checked} command records carry an output digest; the outputs "
            "are not stored, so the digests could not be recomputed"
        )
    return True


def verify_command(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="ract verify",
        description=(
            "Check a range of commits and/or a run: every changed line "
            "attributed to a signed step, each Rootknot verified, and the "
            "run's trace chain verified when the run has one. A kept "
            "request body that does not match its digest fails the run; one "
            "that cannot be checked (no key for the trace's project, or no "
            "body file here, as for a copied trace) is listed under could "
            "not check and does not change the exit code. Offline; reads "
            "only local files."
        ),
    )
    parser.add_argument(
        "range_expr",
        nargs="?",
        default=None,
        metavar="FROM..TO",
        help="Two commits; every line changed between them is checked.",
    )
    parser.add_argument(
        "--run",
        dest="run_id",
        default=None,
        help="A run id: its trace chain and its kept request bodies are checked.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="A changed line no step wrote fails the run (default: reported).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Print the report as JSON.",
    )
    parser.add_argument(
        "--repo",
        default=".",
        type=Path,
        help="The repository (default: the working directory).",
    )
    parser.add_argument(
        "--runs-root",
        default=Path("evals/runs"),
        type=Path,
        help="Root directory holding <run_id>/events.jsonl (default: evals/runs).",
    )
    args = parser.parse_args(argv)
    if not args.range_expr and not args.run_id:
        # At least one of a range and a run (D-174 answer 1); argparse's
        # usage error exits 2, the same code as nothing to check.
        parser.error("a commit range and/or --run is required")

    repo = args.repo.resolve()
    report = VerifyReport()
    checked_anything = False
    if args.range_expr:
        verify_range(repo, args.range_expr, report)
        checked_anything = True
    if args.run_id:
        checked_anything = (
            verify_run(repo, args.run_id, args.runs_root, report) or checked_anything
        )

    if args.json_output:
        # V7-11: one JSON document, parseable by json.loads, written with
        # allow_nan=False; hostile text is shortened inside the data.
        from ract.trace.shown import MachineJSONRefused, machine_json  # noqa: PLC0415

        document = {
            "range": report.range_expr,
            "run": report.run_id,
            "files": [
                {
                    "status": f.status,
                    "path": f.path,
                    "verdict": f.verdict,
                    "kind": f.kind,
                }
                for f in report.files
            ],
            "trace": report.trace_line,
            "could_not_check": report.could_not_check,
            "closing": CLOSE_STATEMENT,
        }
        try:
            print(machine_json(document))
        except MachineJSONRefused as exc:
            print(f"[ract] {exc}", file=sys.stderr)
            return 2
    else:
        print(report.render())
    return report.exit_code(strict=args.strict, checked_anything=checked_anything)


if __name__ == "__main__":
    sys.exit(verify_command(sys.argv[1:]))
