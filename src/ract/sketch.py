"""``ract sketch`` and ``ract promote``: a held change and its promotion (v0.7 WP10).

``ract sketch "<description>"`` runs one turn with the built-in ``sketch``
playbook's purpose and acceptance checks added to the description. The steps
run in their own worktrees as in any run, but nothing is reviewed or applied:
the change is held. The operator's files are not touched, the change is kept
under ``refs/ract/held/<id>`` so git keeps it, and it is listed in the user
state folder with the label ``unverified``. The ``unverified`` ship gate
reads that list, so ``ract ship check`` fails while a change is held.

``ract promote <id>`` runs the gates of the project's own ``ract.ship.yaml``
(read from the live project and trusted, never from the held change) on a
temporary checkout of the held change, and counts only the findings in the
files the change touches. When the gates pass it applies the change through
the per-hunk review and the digest-checked apply of a normal run. With
``--accept-unverified --reason "<text>"`` a person at a terminal may apply a
change whose gates did not pass; that is refused without a terminal and
under ``--yolo``, and it is recorded in the state folder.
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any, TextIO

LABEL = "unverified"
PLAYBOOK = "sketch"
HELD_REF = "refs/ract/held/"
MAX_STATE_BYTES = 1024 * 1024
# Files that tell RACT what to run. A held change that edits one is never
# checked by running gates: its own configuration would choose them.
CONTROL_FILES = frozenset({"ract.yaml", "ract.ship.yaml"})
EXIT_DONE = 0
EXIT_NOT_PROMOTED = 1
EXIT_USAGE = 2
EXIT_REFUSED = 3
_ID = re.compile(r"^s-[0-9a-f]{8}$")
_SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class SketchError(RuntimeError):
    """A held change could not be recorded or read. The message says why."""


# ------------------------------------------------------------------ state


def _state_folder(root: Path | str) -> Path:
    from ract.core.keys import _default_state_dir
    from ract.trust import repository_key

    key = hashlib.sha256(repository_key(root).encode("utf-8")).hexdigest()[:16]
    return _default_state_dir() / "ship" / key


def held_state_path(root: Path | str) -> Path:
    """The list of held changes for the repository at *root*."""
    return _state_folder(root) / "held.json"


def promotions_path(root: Path | str) -> Path:
    """The record of promotions for the repository at *root*, one JSON per line."""
    return _state_folder(root) / "promotions.jsonl"


class _locked:
    """Holds the state folder's lock file for one read and write of the list."""

    def __init__(self, root: Path | str) -> None:
        self._folder = _state_folder(root)
        self._fd = -1

    def __enter__(self) -> None:
        from ract.file_lock import lock_exclusive

        self._folder.mkdir(parents=True, exist_ok=True)
        lock_path = self._folder / "held.lock"
        self._fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            lock_exclusive(
                self._fd,
                contended=lambda n: SketchError(
                    f"the held list is locked by another ract (tried {n} times)"
                ),
                retries=100,
                backoff_s=0.05,
            )
        except BaseException:
            os.close(self._fd)
            raise

    def __exit__(self, *exc: object) -> None:
        from ract.file_lock import unlock

        try:
            unlock(self._fd, what="the held list")
        finally:
            os.close(self._fd)


def read_held(root: Path | str) -> list[dict[str, Any]]:
    """Every held change; raises ``SketchError`` when the list cannot be read."""
    path = held_state_path(root)
    if not path.exists():
        return []
    try:
        if path.is_symlink() or not path.is_file():
            raise SketchError(f"the held list could not be read: {path} is not a file")
        if path.stat().st_size > MAX_STATE_BYTES:
            raise SketchError(f"the held list could not be read: {path} is too large")
        data = json.loads(path.read_bytes().decode("utf-8"))
    except SketchError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise SketchError(
            f"the held list could not be read ({type(exc).__name__}): {path}"
        ) from exc
    if not isinstance(data, list) or not all(isinstance(e, dict) for e in data):
        raise SketchError(f"the held list could not be read: {path} is not a list")
    return data


def _write_held(root: Path | str, entries: list[dict[str, Any]]) -> None:
    from ract.atomic_write import write_atomic

    text = json.dumps(entries, indent=2, ensure_ascii=True) + "\n"
    write_atomic(held_state_path(root), text.encode("utf-8"))


def held_changes(root: Path | str) -> list[dict[str, Any]]:
    """What the ``unverified`` ship gate sees (an unreadable list is one entry)."""
    from ract.ship_gates_more import held_changes as gate_view

    return gate_view(Path(root))


def find_held(root: Path | str, held_id: str) -> dict[str, Any] | None:
    """The held change with *held_id*, or None."""
    if not _ID.fullmatch(held_id or ""):
        return None
    return next((e for e in read_held(root) if e.get("id") == held_id), None)


def promotions(root: Path | str) -> list[dict[str, Any]]:
    """The promotion records; a line that does not parse is kept as a marker."""
    path = promotions_path(root)
    if not path.is_file() or path.is_symlink():
        return []
    raw = path.read_bytes()[: MAX_STATE_BYTES * 8]
    out: list[dict[str, Any]] = []
    for number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            item = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            out.append({"unreadable_line": number})
            continue
        out.append(item if isinstance(item, dict) else {"unreadable_line": number})
    return out


def _append_promotion(root: Path | str, record: dict[str, Any]) -> None:
    path = promotions_path(root)
    line = json.dumps(record, ensure_ascii=True, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line)


# -------------------------------------------------------------------- git


def _git(root: Path, *args: str) -> Any:
    from ract.git_run import run_git

    return run_git(
        "-C",
        str(root),
        *args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=120,
    )


def _resolve(root: Path, rev: str) -> str | None:
    done = _git(root, "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}")
    sha = done.stdout.strip() if done.returncode == 0 else ""
    return sha if _SHA.fullmatch(sha) else None


def _is_sidecar(path: str) -> bool:
    name = path.rpartition("/")[2]
    return name.startswith(".") and name.endswith(".rootknot.json")


def changed_paths(root: Path, before: str, after: str) -> list[str]:
    """Every path the change touches (``.ract/`` left out); raises SketchError."""
    done = _git(
        root,
        "diff",
        "--name-only",
        "--no-renames",
        "-z",
        before,
        after,
        "--",
        ".",
        ":(exclude).ract",
    )
    if done.returncode != 0:
        raise SketchError("git could not list the held change's files")
    return [p for p in done.stdout.split("\0") if p]


def hold(root: Path | str, *, before: str, after: str, description: str) -> str:
    """Hold the change from *before* to *after* as a sketch; return its id.

    The commit is kept by a ref so git does not collect it, and the change is
    listed with the label ``unverified``. Raises ``SketchError`` when the
    commits cannot be resolved, the change touches no file, or the list cannot
    be written.
    """
    from ract.session_events import safe_text

    repo = Path(root).resolve()
    base, tip = _resolve(repo, before), _resolve(repo, after)
    if base is None or tip is None:
        raise SketchError("the change to hold is not a commit in this repository")
    files = [p for p in changed_paths(repo, base, tip) if not _is_sidecar(p)]
    if not files:
        raise SketchError("the change touches no file; nothing is held")
    held_id = "s-" + secrets.token_hex(4)
    ref = HELD_REF + held_id
    if _git(repo, "update-ref", ref, tip).returncode != 0:
        raise SketchError(f"git could not keep the held commit under {ref}")
    entry = {
        "id": held_id,
        "label": LABEL,
        "playbook": PLAYBOOK,
        "description": safe_text(description).replace("\n", " ")[:200],
        "files": files[:500],
        "before": base,
        "after": tip,
        "ref": ref,
        "time": _now(),
    }
    with _locked(repo):
        entries = read_held(repo)
        entries.append(entry)
        _write_held(repo, entries)
    return held_id


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------- the gates


def _plain_path(name: Any) -> bool:
    """A finding's file that names a path in the tree, not a label like (command output)."""
    return (
        isinstance(name, str)
        and bool(name)
        and not name.startswith("(")
        and not name.startswith("/")
        and ":" not in name
    )


def scope_results(
    results: Iterable[Any], scope: set[str] | frozenset[str]
) -> list[Any]:
    """The gate results with only the findings in *scope* (the changed files) counted.

    A finding that names another file of the tree is not counted. A gate
    whose every finding was outside the scope passes, unless its note says
    files were left unread, which stays a warning. A result with no finding
    (a failed command, a gate that did not run) is kept exactly: nothing is
    inferred from a gate that says nothing about files.
    """
    out: list[Any] = []
    for result in results:
        findings = tuple(result.findings)
        inside = tuple(
            f for f in findings if not _plain_path(f.file) or f.file in scope
        )
        outside = len(findings) - len(inside)
        if not outside:
            out.append(result)
            continue
        counted = f"{outside} finding(s) outside the changed files, not counted"
        if inside:
            out.append(
                dataclasses.replace(
                    result, findings=inside, note=f"{result.note}; {counted}"
                )
            )
            continue
        unread = "could not be read" in result.note or "were not read" in result.note
        word = result.word
        if word in ("fail", "warn"):
            word = "warn" if unread else "pass"
        note = counted + (f"; {result.note}" if unread else "")
        out.append(dataclasses.replace(result, word=word, findings=(), note=note))
    return out


@dataclasses.dataclass
class Verdict:
    passed: bool
    reason: str
    results: list[Any] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)


def run_gates(root: Path, before: str, after: str, *, allow_commands: bool) -> Verdict:
    """Run the trusted manifest's gates on a checkout of *after*, scoped to its changes."""
    from ract import trust
    from ract.ship_check import CheckResult, builtin_ids, run_check
    from ract.ship_manifest import MANIFEST_NAME, Manifest, ManifestError, load_manifest

    try:
        paths = changed_paths(root, before, after)
    except SketchError as exc:
        return Verdict(False, str(exc))
    control = sorted(CONTROL_FILES.intersection(paths))
    if control:
        return Verdict(
            False,
            f"the change edits {', '.join(control)}, which chooses what the "
            "gates run, so no gate is run on it",
        )
    try:
        manifest = load_manifest(root, builtin_ids())
    except ManifestError as exc:
        return Verdict(False, f"{MANIFEST_NAME} is not valid: {exc}")
    if manifest is None:
        return Verdict(False, f"no {MANIFEST_NAME}: no gate checks this change")
    try:
        allowed, adapters = trust.ship_check_allowed(root, manifest.digest)
    except Exception as exc:  # noqa: BLE001 -- unreadable trust items: not verified
        return Verdict(False, f"the trust items cannot be read ({type(exc).__name__})")
    if not allowed:
        return Verdict(
            False,
            f"{MANIFEST_NAME} is not trusted here (or changed since); review it, "
            "then run `ract trust`",
        )
    # The unverified gate looks for held changes; the one being promoted is
    # one, so it is left out here and named.
    gates = tuple(
        g for g in manifest.gates if not (g.kind == "builtin" and g.id == "unverified")
    )
    notes: list[str] = []
    if len(gates) < len(manifest.gates):
        notes.append(
            "unverified: left out here; it fails on any held change, and "
            "the change being promoted is one"
        )
    if not gates:
        return Verdict(False, f"{MANIFEST_NAME} has no gate to run on a held change")
    checked = Manifest(path=manifest.path, digest=manifest.digest, gates=gates)
    folder = Path(tempfile.mkdtemp(prefix="ract-promote-"))
    tree = folder / "tree"
    added = _git(root, "worktree", "add", "--detach", "--quiet", str(tree), after)
    try:
        if added.returncode != 0:
            return Verdict(False, "git could not check out the held change")
        result = run_check(
            tree, checked, allow_commands=allow_commands, adapters=adapters
        )
    finally:
        removed = _git(root, "worktree", "remove", "--force", str(tree))
        if removed.returncode != 0:
            print(
                f"note: the temporary checkout was not removed: {tree}",
                file=sys.stderr,
            )
        _git(root, "worktree", "prune")
        shutil.rmtree(folder, ignore_errors=True)
    scoped = CheckResult(results=scope_results(result.results, set(paths)))
    if scoped.passed:
        return Verdict(True, "every blocking gate passed", scoped.results, notes)
    return Verdict(False, "a blocking gate did not pass", scoped.results, notes)


# ------------------------------------------------------------- the screens


def _width() -> int:
    from ract.ship_cli import _screen_width

    return _screen_width()


def _say(out: TextIO, text: str, indent: str = "") -> None:
    from ract.ship_cli import _shown, _wrap

    for line in _wrap(_shown(text), _width() - len(indent)):
        print(f"{indent}{line}", file=out)


def _interactive() -> bool:
    from ract import turn_context
    from ract.tui import stdin_is_terminal

    return (
        stdin_is_terminal() and sys.stdout.isatty() and not turn_context.has_reporter()
    )


# ------------------------------------------------------------- ract sketch


def sketch_command(argv: list[str]) -> int:
    """``ract sketch "<description>"``: hold a change, never apply it."""
    parser = argparse.ArgumentParser(
        prog="ract sketch",
        description=(
            "Make a change as a sketch: it is held, not applied, and labelled "
            "unverified until `ract promote <id>` runs the ship gates on it "
            "and applies it through the review."
        ),
    )
    parser.add_argument("description", help="what the change should do")
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--yolo",
        action="store_true",
        help="run without asking before the plan; the change is still held",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_DONE
    out = sys.stdout
    from ract.tui import stdin_is_terminal

    terminal = stdin_is_terminal()
    if not terminal and not args.yolo:
        _say(
            out,
            "refused: ract sketch has no terminal to ask before it works. Pass "
            "--yolo to run it without asking; the change is held either way.",
        )
        return EXIT_REFUSED
    from ract.playbooks.loader import PlaybookError, load_builtin_playbooks

    try:
        playbook = load_builtin_playbooks()[PLAYBOOK]
    except (PlaybookError, KeyError) as exc:
        _say(out, f"the sketch playbook could not be loaded: {exc}")
        return EXIT_USAGE
    checks = "\n".join(f"- {item}" for item in playbook.data["acceptance"])
    intent = (
        f"{args.description}\n\nPlaybook {playbook.name}: "
        f"{playbook.data['purpose']}\nAcceptance checks:\n{checks}"
    )
    config = args.config
    root = config.resolve().parent
    collector: dict[str, str] = {}
    from ract import run_checkpoint
    from ract.cli import _interruptible
    from ract.ract_runner import run_ract

    result = _interruptible(
        run_ract,
        config,
        intent,
        yolo=args.yolo,
        auto=not args.yolo,
        hold=collector,
        run_id=run_checkpoint.new_run_id(),
    )
    if result is None:
        return 5
    if not result.is_ok():
        from ract import plan_gate
        from ract.session_turn import exit_code_for

        error = result.error or ""
        if error.startswith(plan_gate.CANCELLED):
            _say(out, error)
            return EXIT_DONE
        _say(out, f"failed: {error}")
        _say(out, "nothing is held and your files were not changed")
        return exit_code_for(error)
    if not collector.get("after"):
        _say(out, "the sketch changed no file; nothing is held")
        return EXIT_DONE
    try:
        held_id = hold(
            root,
            before=collector["before"],
            after=collector["after"],
            description=args.description,
        )
    except SketchError as exc:
        _say(out, f"not held: {exc}")
        return EXIT_NOT_PROMOTED
    entry = find_held(root, held_id) or {}
    print("", file=out)
    _say(out, f"held: {held_id} ({LABEL})")
    _say(out, "files: " + ", ".join(entry.get("files", [])))
    _say(out, "your files were not changed; no gate has checked this change")
    _say(out, f"next: ract promote {held_id}")
    return EXIT_DONE


# ------------------------------------------------------------ ract promote


def promote_command(
    argv: list[str],
    *,
    root: Path | None = None,
    out: TextIO | None = None,
    interactive: bool | None = None,
    reviewer: Any = None,
) -> int:
    """``ract promote <id>``: gate the held change, then review and apply it."""
    stream = out or sys.stdout
    parser = argparse.ArgumentParser(
        prog="ract promote",
        description=(
            "Run the ship gates of ract.ship.yaml on a held sketch, counting "
            "only the findings in the files it changes, then apply it through "
            "the review. Nothing is applied when a blocking gate does not pass."
        ),
    )
    parser.add_argument("id", help="the held sketch, as ract sketch printed it")
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--yolo",
        action="store_true",
        help="apply without the per-hunk review; the gates still run",
    )
    parser.add_argument(
        "--allow-commands",
        dest="allow_commands",
        action="store_true",
        help="run the manifest's command gates (they run the project's own program)",
    )
    parser.add_argument(
        "--accept-unverified",
        dest="accept_unverified",
        action="store_true",
        help="apply even when the gates did not pass; a terminal only, "
        "never with --yolo, and recorded",
    )
    parser.add_argument(
        "--reason",
        default="",
        help="why the change is accepted unverified (needed by --accept-unverified)",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_DONE
    repo = (Path(root) if root is not None else args.config.resolve().parent).resolve()
    person = _interactive() if interactive is None else interactive
    reason = " ".join(args.reason.split())[:500]
    if args.accept_unverified:
        if not reason:
            _say(
                stream,
                'refused: --accept-unverified needs --reason "<text>" saying why',
            )
            return EXIT_USAGE
        if args.yolo:
            _say(
                stream,
                "refused: --accept-unverified is never taken with --yolo; run it "
                "at a terminal without --yolo",
            )
            return EXIT_REFUSED
        if not person:
            _say(
                stream,
                "refused: --accept-unverified needs a person at a terminal; it is "
                "never taken headless",
            )
            return EXIT_REFUSED
    elif reason:
        _say(stream, "note: --reason is used only with --accept-unverified")
    if not person and not args.yolo:
        _say(
            stream,
            "refused: ract promote has no terminal to review the change. Run it "
            "at a terminal, or pass --yolo to apply it without the review (the "
            "gates still run).",
        )
        return EXIT_REFUSED
    try:
        entry = find_held(repo, args.id)
    except SketchError as exc:
        _say(stream, f"{exc}; nothing was promoted")
        return EXIT_USAGE
    if entry is None:
        _say(
            stream,
            f"no held sketch {args.id} in this repository; the unverified gate "
            "of `ract ship check` lists the held ones",
        )
        return EXIT_USAGE
    before, after = str(entry.get("before", "")), str(entry.get("after", ""))
    if not (_SHA.fullmatch(before) and _SHA.fullmatch(after)):
        _say(stream, f"the held entry {args.id} is damaged; nothing was promoted")
        return EXIT_USAGE
    if _resolve(repo, HELD_REF + args.id) != after:
        _say(
            stream,
            f"the held commit of {args.id} is gone from this repository; "
            "nothing was promoted",
        )
        return EXIT_USAGE

    _say(stream, f"promote: {args.id} ({LABEL})")
    _say(stream, "files: " + ", ".join(str(f) for f in entry.get("files", [])))
    print("", file=stream)
    verdict = run_gates(repo, before, after, allow_commands=args.allow_commands)
    for result in verdict.results:
        _say(stream, f"{result.gate.id}: {result.word}", indent="  ")
        if result.note:
            _say(stream, result.note, indent="    ")
    for note in verdict.notes:
        _say(stream, note, indent="  ")
    print("", file=stream)
    if verdict.passed:
        _say(stream, f"gates: pass ({verdict.reason})")
    else:
        _say(stream, f"gates: not passed ({verdict.reason})")
        if not args.accept_unverified:
            _say(
                stream,
                "not promoted: the change stays held. Fix it and sketch again, "
                "or at a terminal pass --accept-unverified --reason "
                '"<text>" to apply it unverified.',
            )
            return EXIT_NOT_PROMOTED
        _say(stream, f"accepted {LABEL} by a person at a terminal: {reason}")
    return _apply(repo, args, entry, verdict, reason, stream, reviewer)


def _apply(
    repo: Path,
    args: argparse.Namespace,
    entry: dict[str, Any],
    verdict: Verdict,
    reason: str,
    stream: TextIO,
    reviewer: Any,
) -> int:
    """Review (unless --yolo) and apply the held change, then record it."""
    from ract import undo_backup
    from ract.executor.substrate_adapter import review_commit
    from ract.executor.worktree import WorktreeError, apply_commit_to_working_tree
    from ract.review_hunks import ReviewStopped

    before, after = str(entry["before"]), str(entry["after"])
    with undo_backup.turn(repo, announce=lambda line: _say(stream, f"note: {line}")):
        apply_to = after
        if not args.yolo:
            if reviewer is None:
                from ract.approval_callback import console_proposed_reviewer

                reviewer = console_proposed_reviewer
            try:
                apply_to = review_commit(repo, before, after, reviewer)
            except ReviewStopped:
                _say(
                    stream,
                    "the review ended without an answer; nothing was applied and "
                    "the change stays held",
                )
                return EXIT_NOT_PROMOTED
            except WorktreeError as exc:
                _say(stream, f"not applied: {exc}; the change stays held")
                return EXIT_NOT_PROMOTED
        outcome = apply_commit_to_working_tree(repo, before, apply_to)
        if outcome.applied:
            undo_backup.keep_base(repo, before)
    applied = [p for p in outcome.applied if not _is_sidecar(p)]
    record = {
        "id": entry["id"],
        "time": _now(),
        "files": list(entry.get("files", [])),
        "gates": [{"id": r.gate.id, "word": r.word} for r in verdict.results],
        "gates_passed": verdict.passed,
        "gates_reason": verdict.reason,
        "accepted_unverified": bool(args.accept_unverified and not verdict.passed),
        "reason": reason if args.accept_unverified else "",
        "reviewed": not args.yolo,
        "applied": applied,
        "skipped": dict(outcome.skipped),
        "patch": outcome.patch_path,
    }
    with _locked(repo):
        entries = [e for e in read_held(repo) if e.get("id") != entry["id"]]
        _write_held(repo, entries)
        _append_promotion(repo, record)
    _git(repo, "update-ref", "-d", HELD_REF + str(entry["id"]))
    _say(stream, f"promoted: {entry['id']}")
    _say(stream, "applied: " + (", ".join(applied) or "nothing"))
    if record["accepted_unverified"]:
        _say(stream, f"recorded as accepted {LABEL}: {reason}")
    if outcome.skipped:
        left = "; ".join(f"{p} ({why})" for p, why in outcome.skipped.items())
        _say(stream, f"left as they are: {left}")
        if outcome.patch_path:
            _say(stream, f"their changes are saved in {outcome.patch_path}")
        return EXIT_NOT_PROMOTED
    return EXIT_DONE


__all__ = [
    "LABEL",
    "SketchError",
    "find_held",
    "held_changes",
    "held_state_path",
    "hold",
    "promote_command",
    "promotions",
    "read_held",
    "run_gates",
    "scope_results",
    "sketch_command",
]
