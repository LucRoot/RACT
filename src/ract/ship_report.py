"""``ract ship report``, ``approve`` and ``verify`` (v0.7 WP6, ADR-0052 D4, D5, V7-24).

The report (``ract.ship/1``) is a record of the checks listed: the commit and
whether the tree was dirty, RACT's version and source digest, the manifest's
digest, one result per gate with its duration, findings, the network facts,
the time and the digest of all of that. The report is unsigned and identified
by its digest (ADR-0052 D5); the approval is the signed object.

The approval (``ract.ship.approval/1``) is a human act at a terminal: it is
refused headless, refused for a report with a blocking failure, a report for
a commit that is not HEAD, or a dirty tree. With the operator's key set up it
is signed; without one it is recorded with ``signature: unsigned``, and
``ract ship verify --require-approval`` then reports exit 3, because an
approval that does not verify is not an approval.

``ract ship verify`` recomputes the report's digest, checks the signature
when the report carries one, checks that the report's commit is HEAD (or the
one named with ``--commit``), and, with ``--require-approval``, that an
approval of that digest exists and verifies. Exit codes: 0 when it holds, 1
when it does not, 3 when the approval is missing or does not verify.

Nothing here deploys, publishes, pushes, tags or merges, and nothing here
touches the network.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from ract.canonical import dumps_jcs
from ract.ship_check import CheckResult, builtin_ids, run_check
from ract.ship_manifest import MANIFEST_NAME, ManifestError, load_manifest

REPORT_SCHEMA = "ract.ship/1"
APPROVAL_SCHEMA = "ract.ship.approval/1"
EXIT_PASSED = 0
EXIT_FAILED = 1
EXIT_REFUSED = 2
EXIT_NO_APPROVAL = 3
CLOSING_SENTENCE = (
    "These checks passed. This is a record of the checks listed, not a security audit."
)


@dataclass
class ReportOutcome:
    returncode: int
    report_path: Path | None = None
    message: str = ""


def _repo_key(root: Path) -> str:
    from ract.trust import repository_key

    return hashlib.sha256(repository_key(root).encode("utf-8")).hexdigest()[:16]


def _state_folder(state_dir: Path, root: Path) -> Path:
    return Path(state_dir) / "ship" / _repo_key(root)


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    from ract.git_run import run_git

    return run_git(*args, cwd=root, timeout=60)


def _head_commit(root: Path) -> str | None:
    try:
        done = _git(root, "rev-parse", "HEAD")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("ascii", "replace").strip() or None


def _tree_dirty(root: Path) -> bool:
    try:
        done = _git(root, "status", "--porcelain")
    except (OSError, subprocess.TimeoutExpired):
        return True  # an unreadable tree is treated as dirty, never as clean
    return bool(done.stdout.decode("utf-8", "replace").strip())


def _safe_digest(body: dict[str, Any]) -> str | None:
    """The recomputed digest, or None when the body cannot be canonicalised
    (a hostile number in a tampered report is a refusal, not a crash)."""
    try:
        return _report_digest(body)
    except Exception:  # noqa: BLE001 -- a NaN or a huge number in a report: refused
        return None


def _report_digest(body: dict[str, Any]) -> str:
    """The digest over the canonical report without the digest and signature keys."""
    digest_body = {
        k: v for k, v in body.items() if k not in ("report_digest", "signature")
    }
    return hashlib.sha256(dumps_jcs(digest_body)).hexdigest()


def _assumptions(root: Path) -> list[dict[str, Any]]:
    """The assumptions registered during the checks: none, said honestly.

    A ship check runs no model and no plan step, so it registers no
    assumptions. The field stays in the schema so a report from a run that
    did carry assumptions is shaped the same.
    """
    return []


def copy_target_problem(target: Path, root: Path, state_dir: Path) -> str:
    """Why ``--out`` may not write *target*, in plain words; empty when it may.

    The copy goes inside the project folder or this repository's ship folder
    in the user state folder (its reports, not the approvals, the trust store
    or anything else there) and nowhere else. Inside the project it never goes
    into ``.git`` or ``.ract`` and never over the configuration or the ship
    manifest, and a file with other names (a hard link) is refused.
    """
    from ract.output_path import output_problem

    ship_folder = _state_folder(Path(state_dir), Path(root))
    problem = output_problem(Path(target), [Path(root), ship_folder], "--out")
    if problem:
        return problem
    try:
        resolved = Path(target).resolve()
        relative = resolved.relative_to(ship_folder.resolve())
    except (OSError, RuntimeError, ValueError):
        return ""  # inside the project, not the state folder
    if "approvals" in {part.rstrip(". ").lower() for part in relative.parts}:
        from ract.ship_cli import _shown

        return (
            f"--out {_shown(str(target))} would write the approvals; name another file"
        )
    return ""


def _write_copy(source: Path, target: Path) -> None:
    """Copy by a temporary file in the target's folder, then rename over it."""
    import tempfile

    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=target.parent, prefix=".ract-copy-")
    os.close(handle)
    try:
        shutil.copyfile(source, name)
        os.replace(name, target)
    except BaseException:
        try:
            os.unlink(name)
        except OSError as exc:
            print(f"[ract] temporary copy not removed: {exc}", file=sys.stderr)
        raise


def report(
    root: Path,
    *,
    state_dir: Path,
    trust_project: bool = False,
    out: TextIO | None = None,
    width: int = 60,
    allow_commands: bool = False,
    json_output: bool = False,
    allow_network: tuple[str, ...] = (),
    copy_to: Path | None = None,
) -> ReportOutcome:
    """Run the gates and write the report. The exit code is the check's.

    With ``json_output`` the screen is not printed at all: the output is
    exactly one JSON document (the report file's own), and anything a gate
    prints on its own behalf goes to the error stream. *copy_to* (``--out``)
    is a copy of the report written there as well; the screen names it in
    place of the report file under the state folder (SCREEN_SPEC_SHIP).
    """
    import contextlib
    import io

    import ract as ract_package
    from ract import trust
    from ract.source_digest import GOLDEN_HASH_CONSTANT
    from ract.ship_check import EXIT_INVALID

    import sys

    stream = out if out is not None else io.StringIO()
    root = Path(root)
    if copy_to is not None:
        problem = copy_target_problem(Path(copy_to), root, Path(state_dir))
        if problem:
            return ReportOutcome(EXIT_INVALID, message=problem)
    try:
        manifest = load_manifest(root, builtin_ids())
    except ManifestError as exc:
        return ReportOutcome(EXIT_INVALID, message=f"invalid manifest: {exc}")
    if manifest is None:
        return ReportOutcome(EXIT_INVALID, message=f"no {MANIFEST_NAME} in {root}")
    try:
        if trust_project:
            trust.allow_for_this_process(root)
        allowed, adapters = trust.ship_check_allowed(root, manifest.digest)
    except Exception as exc:  # noqa: BLE001 -- a hostile project file: refused, not a crash
        return ReportOutcome(
            EXIT_INVALID, message=f"the project's trust items cannot be read ({exc})"
        )
    if not allowed:
        return ReportOutcome(
            EXIT_INVALID,
            message=(
                f"{MANIFEST_NAME} is not trusted here (or changed since); review it, then "
                "run `ract trust`, or pass --trust-project for this run"
            ),
        )
    captured = io.StringIO()
    with contextlib.redirect_stdout(captured):
        result = run_check(
            root,
            manifest,
            allow_commands=allow_commands,
            adapters=adapters,
            allow_network=allow_network,
        )
    network_used = any(r.network == "used" for r in result.results)
    commit = _head_commit(root)
    body: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "commit": commit or "",
        "dirty": _tree_dirty(root),
        "ract_version": ract_package.__version__,
        "source_digest": GOLDEN_HASH_CONSTANT,
        "manifest_digest": manifest.digest,
        "gates": [
            {
                "id": r.gate.id,
                "phase": r.gate.phase,
                "kind": r.gate.kind,
                "blocking": r.gate.blocking,
                "word": r.word,
                "duration_ms": r.duration_ms,
                "note": r.note,
                "network": _gate_network(r),
                "findings": [_finding_json(f) for f in r.findings],
            }
            for r in result.results
        ],
        "offline": not network_used,
        "network_used": network_used,
        "artifacts": "no build artifacts are collected by this build's gates",
        "assumptions": _assumptions(root),
        "time": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }
    body["report_digest"] = _report_digest(body)
    body["signature"] = "unsigned"
    folder = _state_folder(state_dir, root)
    folder.mkdir(parents=True, exist_ok=True)
    stamp = body["time"].replace(":", "").replace("-", "")
    path = folder / f"report-{stamp}-{body['report_digest'][:8]}.json"
    path.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
    from ract.session_events import safe_text
    from ract.ship_cli import _shown

    copy_failed = ""
    if copy_to is not None:
        copy_to = Path(copy_to)
        try:
            # Checked again right before the write: the folder may have changed
            # while the gates ran.
            late = copy_target_problem(copy_to, root, Path(state_dir))
            if late:
                raise OSError(0, late)
            _write_copy(path, copy_to)
        except OSError as exc:
            # The report itself was written; the screen names it, and the
            # copy that was not written is said on stderr, never a traceback.
            copy_failed = (
                f"the copy was not written to {safe_text(str(copy_to))}: "
                f"{safe_text(exc.strerror or type(exc).__name__)}"
            )
    if copy_to is not None and not copy_failed:
        where = f"report copied to: {_shown(str(copy_to))}"
    else:
        where = f"report file: {_shown(str(path))}"
    if json_output:
        import sys

        if captured.getvalue().strip():
            sys.stderr.write(captured.getvalue())
        print(json.dumps(body, indent=2), file=stream)
        if copy_to is not None and not copy_failed:
            # stdout stays the one document; the note is one line on stderr,
            # the path whole (escaped, not cut) so a script can read it.
            print(f"report copied to: {safe_text(str(copy_to))}", file=sys.stderr)
        if copy_failed:
            print(copy_failed, file=sys.stderr)
    else:
        _print_report_screen(stream, root, body, result, width, where)
        if captured.getvalue().strip():
            sys.stderr.write(captured.getvalue())
        if copy_failed:
            _say(sys.stderr, copy_failed)
        if out is None:
            _echo(stream)
    if copy_failed:
        return ReportOutcome(EXIT_INVALID, report_path=path)
    return ReportOutcome(result.exit_code, report_path=path)


def _counts(words: list[str]) -> str:
    order = ("pass", "fail", "warn", "not_run")
    parts = [f"{words.count(word)} {word}" for word in order if words.count(word)]
    return ", ".join(parts) or "no gates"


def _severity_counts(findings: list[dict[str, Any]]) -> str:
    order = ("critical", "high", "medium", "low", "info")
    parts = []
    for severity in order:
        n = sum(1 for f in findings if f.get("severity") == severity)
        if n:
            parts.append(f"{n} {severity}")
    return ", ".join(parts) or "none"


def _print_report_screen(
    stream: TextIO,
    root: Path,
    body: dict[str, Any],
    result: CheckResult,
    width: int,
    where: str = "",
) -> None:
    """The report screen: the summary shape of docs/ux/v07/golden/ship_report_60.txt.

    *where* names the file the report is in; it comes before the closing
    sentence, which is always the last text.
    """
    from ract.ship_cli import _shown

    _say(stream, f"ship report: {_shown(root.name)}")
    print("", file=stream)
    commit = str(body.get("commit", ""))
    print(f"commit: {commit[:12] or '(none)'} (HEAD)", file=stream)
    print(f"tree: {'dirty' if body.get('dirty') else 'clean'}", file=stream)
    print(f"RACT version: {body.get('ract_version', '')}", file=stream)
    print(f"manifest hash: {str(body.get('manifest_digest', ''))[:12]}", file=stream)
    print(f"gates: {_counts([r.word for r in result.results])}", file=stream)
    all_findings = [f for r in result.results for f in r.findings]
    print(
        f"findings: {_severity_counts([_finding_json(f) for f in all_findings])}",
        file=stream,
    )
    print(f"signature: {body.get('signature', 'unsigned')}", file=stream)
    digest = str(body.get("report_digest", ""))
    print("report digest:", file=stream)
    for n in range(0, len(digest), 32):
        print(f"  {digest[n : n + 32]}", file=stream)
    if where:
        _say(stream, where)
    print("", file=stream)
    import shutil  # noqa: PLC0415
    import textwrap  # noqa: PLC0415

    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))
    closing = (
        CLOSING_SENTENCE
        if result.passed
        else "These checks did not all pass. This is a record of the checks "
        "listed, not a security audit."
    )
    for line in textwrap.wrap(closing, width):
        print(line, file=stream)


def _say(stream: TextIO, text: str) -> None:
    """One screen line folded to the terminal (40 to 80 columns); a value that
    wraps goes on under its label, indented by two spaces (SCREEN_SPEC_SHIP).
    A path longer than the room breaks after a separator; a single name
    longer than the line is cut at the width."""
    from ract.ship_cli import _screen_width, _wrap  # noqa: PLC0415

    for line in _wrap(text, _screen_width(), indent="  ") or [""]:
        print(line, file=stream)


def _echo(stream: TextIO) -> None:
    """The report's screen text when no stream was given: shown, not lost."""
    import io
    import sys

    if isinstance(stream, io.StringIO):
        sys.stdout.write(stream.getvalue())


def _gate_network(r: Any) -> str:
    """What the report says about one gate's network use."""
    if r.gate.kind == "adapter":
        return {
            "used": "used: the operator allowed it with --allow-network",
            "refused": "refused: the adapter needs the network and it was not allowed",
        }.get(
            r.network,
            "network declared none or not allowed this run (not confined by RACT)",
        )
    if r.gate.kind == "command" or r.gate.id in ("coverage", "mutation"):
        return "not confined: this gate runs the project's own program"
    return "none: the gate reads local files only"


def _finding_json(f: Any) -> dict[str, Any]:
    return {
        "id": getattr(f, "id", ""),
        "source": getattr(f, "source", ""),
        "severity": getattr(f, "severity", ""),
        "category": getattr(f, "category", ""),
        "file": getattr(f, "file", ""),
        "line": getattr(f, "line", 0),
        "evidence_ref": getattr(f, "evidence_ref", ""),
        "remediation": getattr(f, "remediation", ""),
        "tool": getattr(f, "tool", ""),
        "network_used": bool(getattr(f, "network_used", False)),
    }


_REPORT_MAX_BYTES = 8 * 1024 * 1024


def _load_report(path: Path) -> dict[str, Any] | None:
    """A report file is untrusted input: read through the shared hostile-file
    reader (a link, a path that leaves its folder, and anything over the cap
    is refused before it is read); anything unreadable or not a report is
    None (a refusal, not a crash)."""
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted

    path = Path(path)
    try:
        raw = read_untrusted(path, max_bytes=_REPORT_MAX_BYTES)
    except UntrustedFileRefused:
        return None
    if raw is None:
        return None
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError, MemoryError):
        return None
    if not isinstance(data, dict) or data.get("schema") != REPORT_SCHEMA:
        return None
    return data


def _blocking_failure(report_body: dict[str, Any]) -> bool:
    gates = report_body.get("gates")
    if not isinstance(gates, list):
        return False
    return any(
        isinstance(g, dict) and g.get("blocking") and g.get("word") != "pass"
        for g in gates
    )


def approval_path(report_path: Path) -> Path:
    """The approval record sits beside its report (the readable fallback)."""
    return Path(report_path).with_name(Path(report_path).stem + ".approval.json")


def approvals_folder(state_dir: Path, root: Path) -> Path:
    """Where approvals live (ADR-0052 D4): the state folder, per repository."""
    folder = _state_folder(Path(state_dir), Path(root))
    return folder / "approvals"


def _write_approval(
    root: Path, state_dir: Path, report_path: Path, record: dict[str, Any]
) -> Path:
    """The approval is written to the state folder's approvals folder, named by
    the report digest, and beside the report so the two stay together."""
    folder = approvals_folder(Path(state_dir), Path(root))
    folder.mkdir(parents=True, exist_ok=True)
    primary = folder / f"{record.get('report_digest', '')[:16]}.approval.json"
    primary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    beside = approval_path(report_path)
    beside.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return primary


@dataclass
class _OperatorSigner:
    """The operator's public key with a way to sign (the unlocked private key)."""

    key_id: str
    _private: Any
    _public: Any

    def sign_message(self, message: bytes) -> bytes:
        return self._private.sign(message)

    def verify(self, signature: bytes, message: bytes) -> bool:
        return self._public.verify(signature, message)


def _operator_key() -> _OperatorSigner | None:
    """The operator's key when one is set up here, else None (approve stays unsigned)."""
    try:
        from ract.policy import operator_key

        key = operator_key.load_public()
        passphrase = operator_key.read_passphrase()
        private_key = operator_key.unlock(passphrase)
    except Exception:  # noqa: BLE001 -- no key, a closed terminal or a wrong passphrase: unsigned
        return None
    return _OperatorSigner(key.key_id, private_key, key)


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode("ascii")


def _unb64(text: Any) -> bytes | None:
    import base64

    if not isinstance(text, str):
        return None
    try:
        return base64.b64decode(text, validate=True)
    except Exception:  # noqa: BLE001 -- malformed base64 is "does not verify"
        return None


def approve(
    root: Path,
    report_path: Path,
    *,
    reason: str,
    state_dir: Path,
    interactive: bool | None = None,
    out: TextIO | None = None,
    json_output: bool = False,
) -> ReportOutcome:
    """Record a human approval of a report. Terminal-only; refused headless."""
    root = Path(root)
    report_path = Path(report_path)
    body = _load_report(report_path)
    if body is None:
        return ReportOutcome(
            EXIT_REFUSED, message="the report is unread or not a report"
        )
    digest = str(body.get("report_digest", ""))
    recomputed = _safe_digest(body)
    if recomputed is None or recomputed != digest:
        return ReportOutcome(
            EXIT_REFUSED,
            message="the report's digest does not hold; run the checks again",
        )

    def _screen_header(stream: TextIO) -> None:
        from ract.ship_cli import _shown

        # The shape of docs/ux/v07/golden/ship_approve_60.txt.
        print(f"ship approve: report {digest[:12]}...", file=stream)
        print("", file=stream)
        gates = body.get("gates") or []
        words = [str(g.get("word", "")) for g in gates if isinstance(g, dict)]
        print(f"summary: {_counts(words)}", file=stream)
        blocking = [
            g
            for g in gates
            if isinstance(g, dict) and g.get("blocking") and g.get("word") != "pass"
        ]
        if blocking:
            names = ", ".join(f"{g.get('id')} ({g.get('word')})" for g in blocking[:3])
            _say(stream, f"blocking: {_shown(names)}")
        print("", file=stream)

    if _blocking_failure(body):
        if out is not None:
            _screen_header(out)
            _say(out, "the report has a blocking failure, so approval is refused.")
            print("nothing was recorded.", file=out)
        return ReportOutcome(EXIT_REFUSED, message="the report has a blocking failure")
    head = _head_commit(root)
    if head is None or body.get("commit") != head:
        return ReportOutcome(
            EXIT_REFUSED,
            message="the report is for another commit; run the checks again on this one",
        )
    if body.get("dirty"):
        return ReportOutcome(
            EXIT_REFUSED,
            message="the report was made on a dirty tree; commit your changes "
            "and run the checks again",
        )
    if _tree_dirty(root):
        return ReportOutcome(
            EXIT_REFUSED, message="the working tree is dirty; commit or stash first"
        )
    if interactive is None:
        from ract.terminal_gate import person_at_terminal

        interactive = person_at_terminal()
    if not interactive:
        return ReportOutcome(
            EXIT_REFUSED,
            message="approving needs a person at a terminal; it is never done headless",
        )
    if not reason or not reason.strip():
        return ReportOutcome(EXIT_REFUSED, message="an approval needs a reason")
    record: dict[str, Any] = {
        "schema": APPROVAL_SCHEMA,
        "report_digest": digest,
        "commit": str(body.get("commit", "")),
        "reason": reason.strip()[:500],
        "time": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }
    key = _operator_key()
    if key is not None:
        record["key_id"] = key.key_id
        raw = key.sign_message(dumps_jcs(record))
        record["signature"] = {
            "format": "ed25519",
            "key_id": key.key_id,
            "signature": _b64(raw),
        }
    else:
        record["key_id"] = "unsigned"
        record["signature"] = "unsigned"
    path = _write_approval(root, state_dir, report_path, record)
    if out is not None:
        from ract.ship_cli import _shown

        if json_output:
            print(json.dumps(record, indent=2), file=out)
        else:
            # The words of docs/ux/v07/SCREEN_SPEC_SHIP.md, `ract ship approve`.
            print(f"ship approve: report {digest[:12]}...", file=out)
            print("", file=out)
            if record["signature"] == "unsigned":
                _say(
                    out,
                    f"approval recorded as a note for report {digest[:12]}...; "
                    "unsigned; verify --require-approval will not accept it",
                )
            else:
                _say(out, f"approval signed for report {digest[:12]}...")
            _say(out, f"approval: {_shown(str(path))}")
    return ReportOutcome(EXIT_PASSED, report_path=path)


def _approval_holds(
    root: Path,
    report_path: Path,
    state_dir: Path,
    approval_path_arg: Path | None = None,
) -> tuple[bool, str]:
    """(holds, why not): the approval exists, names this digest and verifies.

    Looked for at the named path, then the state folder's approvals folder
    (ADR-0052 D4). The copy beside the report is a convenience and is never
    consulted: deleting the state-folder record revokes the approval even
    though the copy exists.
    """
    named = Path(approval_path_arg) if approval_path_arg is not None else None
    if named is not None and not named.is_file():
        return False, f"the named approval file does not exist: {named}"
    candidates = []
    if named is not None:
        candidates.append(named)
    body_for_name = _load_report(report_path)
    digest_prefix = (
        str(body_for_name.get("report_digest", ""))[:16] if body_for_name else ""
    )
    candidates.append(
        approvals_folder(Path(state_dir), Path(root)) / f"{digest_prefix}.approval.json"
    )
    path = next((c for c in candidates if c.is_file()), candidates[0])
    if not path.is_file():
        return False, "no approval record in the state folder's approvals folder"
    try:
        from ract.untrusted_file import UntrustedFileRefused, read_untrusted

        raw = read_untrusted(path, max_bytes=_REPORT_MAX_BYTES)
        if raw is None:
            return False, "the approval record is not there"
        data = json.loads(raw.decode("utf-8", "replace"))
    except UntrustedFileRefused as exc:
        return False, f"the approval record is not read: {exc.reason}"
    except (OSError, ValueError, RecursionError):
        return False, "the approval record is unreadable"
    if not isinstance(data, dict) or data.get("schema") != APPROVAL_SCHEMA:
        return False, "the approval record is not an approval"
    body = _load_report(report_path)
    if body is None or data.get("report_digest") != body.get("report_digest"):
        return False, "the approval names another report digest"
    signature = data.get("signature")
    if signature == "unsigned":
        return (
            False,
            "the approval is unsigned, and --require-approval needs one that verifies",
        )
    if not isinstance(signature, dict):
        return False, "the approval's signature is not readable"
    try:
        from ract.policy import operator_key

        key = operator_key.pinned()
        if key is None:
            key = operator_key.load_public()
    except Exception:  # noqa: BLE001 -- no key here: nothing can verify
        return False, "no operator public key is set up on this machine"
    if key is None:
        return False, "no operator public key is set up on this machine"
    raw = _unb64(signature.get("signature"))
    if raw is None:
        return False, "the approval's signature is not readable"
    message = dumps_jcs({k: v for k, v in data.items() if k != "signature"})
    if not key.verify(raw, message):
        return False, "the approval's signature does not verify"
    return True, ""


def verify(
    root: Path,
    report_path: Path,
    *,
    require_approval: bool,
    state_dir: Path,
    commit: str | None = None,
    out: TextIO | None = None,
    json_output: bool = False,
    approval_path_arg: Path | None = None,
) -> ReportOutcome:
    """Check the report's digest, its commit and (when asked) its approval."""
    import json as _json
    import sys

    from ract.ship_cli import _shown

    root = Path(root)
    report_path = Path(report_path)
    stream = out or sys.stdout
    facts: dict[str, Any] = {
        "schema": "ract.ship.verify/1",
        "hold": False,
        "checks": [],
    }

    def note(check: str, ok: bool, detail: str = "") -> None:
        facts["checks"].append({"check": check, "ok": ok, "detail": detail})

    def say(message: str) -> None:
        if json_output:
            return
        _say(stream, message)

    def finish(code: int, hold: bool = False) -> ReportOutcome:
        if json_output:
            facts["hold"] = hold
            print(_json.dumps(facts, indent=2), file=stream)
        return ReportOutcome(code)

    body = _load_report(report_path)
    if body is None:
        say("the report is unread or not a report")
        note("readable", False, "not a report")
        return finish(EXIT_REFUSED)

    # The screen shape is docs/ux/v07/golden/ship_verify_60.txt: the facts of
    # each check, then one result line, then the note that goes with it.
    def _screen(
        hold: bool,
        digest_line: str,
        commit_line: str,
        approval_line: str,
        result_line: str,
        tail: str,
    ) -> None:
        from ract.ship_cli import _shown

        say(f"ship verify: report {_shown(str(body.get('report_digest', ''))[:12])}...")
        say("")
        say(digest_line)
        say(commit_line)
        say(approval_line)
        say("")
        say(result_line)
        if tail:
            say(tail)

    recorded = body.get("report_digest", "")
    digest_ok = bool(recorded) and _safe_digest(body) == recorded
    if not digest_ok:
        note("digest", False)
        if not json_output:
            _screen(
                False,
                "report digest: changed",
                f"commit: {_shown(str(body.get('commit', ''))[:12])}",
                "approval: not looked at",
                f"result: the report does not hold (exit {EXIT_FAILED})",
                "",
            )
        return finish(EXIT_FAILED)
    note("digest", True)
    expected = commit or _head_commit(root)
    commit_ok = body.get("commit") == expected
    if not commit_ok:
        note("commit", False)
        if not json_output:
            _screen(
                False,
                "report digest: present",
                f"commit: {_shown(str(body.get('commit', ''))[:12])}, not HEAD "
                f"{_shown(str(expected)[:12])}",
                "approval: not looked at",
                f"result: the report is stale (exit {EXIT_FAILED})",
                "",
            )
        return finish(EXIT_FAILED)
    note("commit", True)
    if body.get("dirty"):
        note("clean tree", False)
        if not json_output:
            _screen(
                False,
                "report digest: present",
                f"commit: HEAD ({_shown(str(expected)[:12])})",
                "approval: not looked at",
                f"result: the tree was dirty when the checks ran (exit {EXIT_FAILED})",
                "",
            )
        return finish(EXIT_FAILED)
    note("clean tree", True)
    gates = body.get("gates")
    if not isinstance(gates, list):
        gates = []
    blocking_bad = [
        g
        for g in gates
        if isinstance(g, dict) and g.get("blocking") and g.get("word") != "pass"
    ]
    if blocking_bad:
        from ract.ship_cli import _screen_width, _wrap

        names = ", ".join(_shown(str(g.get("id", "?"))) for g in blocking_bad[:3])
        for line in _wrap(
            f"the report shows a blocking gate that did not pass: {names}; "
            "the checks must pass before the report can hold",
            _screen_width(),
        ):
            say(line)
        note("blocking gates", False, names)
        return finish(EXIT_FAILED)
    note("blocking gates", True)
    approval_line = "approval: not required"
    tail = ""
    if require_approval:
        holds, why = _approval_holds(
            root, report_path, state_dir, approval_path_arg=approval_path_arg
        )
        note("approval", holds, why)
        if not holds:
            if "unsigned" in why:
                approval_line = "approval: unsigned (a note, no operator signature)"
                result_line = f"result: approval unsigned (exit {EXIT_NO_APPROVAL})"
                tail = "a note is not proof; --require-approval does not accept it"
            else:
                approval_line = "approval: missing"
                result_line = f"result: approval is missing (exit {EXIT_NO_APPROVAL})"
                tail = "CI cannot approve. A person runs ship approve."
            if not json_output:
                _screen(
                    False,
                    "report digest: present",
                    f"commit: HEAD ({_shown(str(expected)[:12])})",
                    approval_line,
                    result_line,
                    tail,
                )
            return finish(EXIT_NO_APPROVAL)
        approval_line = "approval: it verifies"
    if not json_output:
        _screen(
            True,
            "report digest: present",
            f"commit: HEAD ({_shown(str(expected)[:12])})",
            approval_line,
            f"result: the report holds (exit {EXIT_PASSED})",
            "",
        )
    return finish(EXIT_PASSED, hold=True)


def latest_report(root: Path, state_dir: Path) -> Path | None:
    """The newest report for this repository, or None when there is none."""
    folder = _state_folder(Path(state_dir), Path(root))
    if not folder.is_dir():
        return None
    reports = sorted(folder.glob("report-*.json"))
    return reports[-1] if reports else None
