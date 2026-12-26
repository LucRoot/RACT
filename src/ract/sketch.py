"""``ract sketch`` and ``ract promote``: a held change and its promotion (v0.7 WP10).

``ract sketch "<description>"`` runs one turn with the built-in ``sketch``
playbook's purpose and acceptance checks added to the description. The steps
run in their own worktrees as in any run, but nothing is reviewed or applied:
the change is held. The operator's files are not touched, the change is kept
under ``refs/ract/held/<id>`` so git keeps it, and it is listed in the user
state folder with the label ``unverified``. The ``unverified`` ship gate
reads that list, so ``ract ship check`` fails while a change is held.

``ract promote <id>`` takes the gates of the project's own ``ract.ship.yaml``
(read from the live project and trusted, never from the held change). It
runs the built-in ones on a clone of the repository with no link back to
the live ``.git``, once on the held change and once on its base, and counts
only what the change adds. A held change is not run before review: command
gates, repository adapter gates and the coverage and mutation gates are not
run, and leave the change unverified. When the gates pass, the change is
applied through the per-hunk review and the digest-checked apply of a normal
run, and only onto the base it was made on. With ``--accept-unverified
--reason "<text>"`` a person at a terminal may apply a change whose gates did
not pass; that is refused without a terminal and under ``--yolo``, and it is
recorded in the state folder before anything is applied.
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
        except SketchError:
            os.close(self._fd)
            raise
        except OSError as exc:
            # A fault that is not contention: say what it was, as a SketchError.
            os.close(self._fd)
            raise SketchError(f"the held list cannot be locked: {exc}") from None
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


def _git(root: Path, *args: str, extra_env: dict[str, str] | None = None) -> Any:
    from ract.git_run import run_git

    return run_git(
        "-C",
        str(root),
        *args,
        extra_env=extra_env,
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


# ------------------------------------------------------------- the claim


def _claim_live(claim: Any) -> bool:
    """True while the process that claimed a held change still runs."""
    from ract.executor.process_identity import (
        ProcessIdentity,
        current_identity,
        same_process,
    )
    from ract.executor.worktree import _SYSTEM, _running

    if not isinstance(claim, dict):
        return False
    try:
        stored = ProcessIdentity(int(claim["pid"]), int(claim["created"]))
    except (KeyError, TypeError, ValueError):
        return False  # an unreadable claim vouches for nothing
    if claim.get("system", _SYSTEM) != _SYSTEM:
        return True  # made on the other system; its pid means nothing here
    if stored.pid == os.getpid():
        from ract.executor.process_identity import capture_identity

        mine = capture_identity(os.getpid())
        return stored.creation_time_ns == (mine.creation_time_ns if mine else 0)
    return same_process(stored, current_identity(stored.pid)) and _running(stored.pid)


def claim(root: Path | str, held_id: str) -> str:
    """Claim a held change for one promote; return the claim's token.

    The claim is taken under the lock, so two promotes of one change cannot
    both go through. Raises ``SketchError`` when the change is not held or a
    running promote holds it.
    """
    from ract.executor.process_identity import capture_identity
    from ract.executor.worktree import _SYSTEM

    with _locked(root):
        entries = read_held(root)
        entry = next((e for e in entries if e.get("id") == held_id), None)
        if entry is None:
            raise SketchError(f"no held sketch {held_id} in this repository")
        if _claim_live(entry.get("claim")):
            raise SketchError(f"{held_id} is already being promoted by another ract")
        token = secrets.token_hex(8)
        identity = capture_identity(os.getpid())
        entry["claim"] = {
            "token": token,
            "pid": os.getpid(),
            "created": identity.creation_time_ns if identity else 0,
            "system": _SYSTEM,
        }
        _write_held(root, entries)
    return token


def release(root: Path | str, held_id: str, token: str) -> None:
    """Give back a claim this promote took; a change no longer held is fine."""
    with _locked(root):
        entries = read_held(root)
        for entry in entries:
            held_claim = entry.get("claim")
            if (
                entry.get("id") == held_id
                and isinstance(held_claim, dict)
                and held_claim.get("token") == token
            ):
                del entry["claim"]
                _write_held(root, entries)
                return


# ------------------------------------------------------------- the gates

# Said for every gate that would run the project's own code on a held tree:
# a command gate, a repository adapter gate, and the coverage and mutation
# gates, which run a command the project configures.
NOT_RUN_HELD = "a held change is not run before review"
RUNS_PROJECT_CODE = frozenset({"coverage", "mutation"})


def _plain_path(name: Any) -> bool:
    return isinstance(name, str) and bool(name) and not name.startswith("(")


def _same_finding_key(finding: Any) -> str:
    """What makes two findings the same one: every field, as its digest.

    The id is gate, path and line, so a worse finding on the same line has
    the same id; its severity, category or evidence differs, and so does
    this key. A finding that cannot be keyed counts as new.
    """
    from ract.ship_finding import finding_digest

    try:
        return finding_digest(finding)
    except Exception as exc:  # noqa: BLE001 -- unkeyable: count it, never drop it
        return f"unkeyed:{id(finding)}:{type(exc).__name__}"


def compare_with_base(
    results: Iterable[Any],
    base: Iterable[Any],
    *,
    forced: set[str] | frozenset[str] = frozenset(),
) -> list[Any]:
    """The gate results of the change, with what the base already had not counted.

    A finding is dropped only when the same finding (the same id, severity,
    category, evidence and every other field) is in the same gate's result
    on the base. Every other finding counts. A gate that
    fails, warns or does not run with nothing new is not counted only when
    the base ended the same way; a gate that newly fails or newly does not
    run counts. A gate in *forced* (one that would run held code) counts as
    it is.
    """
    by_id = {r.gate.id: r for r in base}
    out: list[Any] = []
    for result in results:
        before = by_id.get(result.gate.id)
        if result.gate.id in forced or result.word == "pass" or before is None:
            out.append(result)
            continue
        known = {_same_finding_key(f) for f in before.findings}
        new = tuple(f for f in result.findings if _same_finding_key(f) not in known)
        dropped = len(result.findings) - len(new)
        counted = f"{dropped} finding(s) already in the base, not counted"
        if new:
            note = f"{result.note}; {counted}" if dropped else result.note
            out.append(dataclasses.replace(result, findings=new, note=note))
        elif before.word == result.word:
            note = counted if dropped else f"{result.word} on the base too, not counted"
            note += f"; {result.note}" if result.note else ""
            out.append(dataclasses.replace(result, word="pass", findings=(), note=note))
        else:
            out.append(result)
    return out


@dataclasses.dataclass
class Verdict:
    passed: bool
    reason: str
    results: list[Any] = dataclasses.field(default_factory=list)
    notes: list[str] = dataclasses.field(default_factory=list)


# The gates' clone reads no user or system git config: a held .gitattributes
# cannot name a filter driver the operator configured, and LFS does not smudge.
CLONE_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_LFS_SKIP_SMUDGE": "1",
}
_NO_LFS = ("-c", "filter.lfs.smudge=", "-c", "filter.lfs.process=")


class _Copy:
    """A clone of the live repository with no link back to it, removed on exit.

    ``git clone --no-local --no-hardlinks`` copies the objects, the held ref
    is fetched by name, and the remote is removed, so nothing run in the
    copy can reach the live ``.git`` through it.
    """

    def __init__(self, root: Path, held_id: str) -> None:
        self.root = root
        self.held_id = held_id
        self.folder = Path(tempfile.mkdtemp(prefix="ract-promote-"))
        self.tree = self.folder / "tree"

    def __enter__(self) -> _Copy:
        from ract.git_run import run_git

        try:
            done = run_git(
                *_NO_LFS,
                "clone",
                "--no-local",
                "--no-hardlinks",
                "--no-checkout",
                "--quiet",
                str(self.root),
                str(self.tree),
                capture_output=True,
                timeout=600,
                extra_env=CLONE_ENV,
            )
            if done.returncode != 0:
                raise SketchError("git could not copy the repository for the gates")
            ref = HELD_REF + self.held_id
            for args in (
                ("fetch", "--quiet", "--no-tags", "origin", f"+{ref}:{ref}"),
                ("remote", "remove", "origin"),
            ):
                if _git(self.tree, *_NO_LFS, *args, extra_env=CLONE_ENV).returncode:
                    raise SketchError(
                        "git could not copy the held change for the gates"
                    )
        except BaseException:
            self.__exit__()
            raise
        return self

    def checkout(self, commit: str) -> bool:
        done = _git(
            self.tree,
            *_NO_LFS,
            "checkout",
            "--quiet",
            "--force",
            "--detach",
            commit,
            extra_env=CLONE_ENV,
        )
        if done.returncode != 0:
            return False
        clean = _git(self.tree, "clean", "-ffdxq", extra_env=CLONE_ENV)
        return clean.returncode == 0

    def __exit__(self, *exc: object) -> None:
        try:
            # Git writes its objects read-only; Windows will not remove those.
            for folder, _dirs, files in os.walk(self.folder):
                for name in files:
                    os.chmod(os.path.join(folder, name), 0o600)
            shutil.rmtree(self.folder)
        except OSError as error:
            print(
                f"note: the gates' copy was not removed: {self.folder} ({error})",
                file=sys.stderr,
            )


def run_gates(root: Path, held_id: str, before: str, after: str) -> Verdict:
    """Run the trusted manifest's built-in gates on a copy of the held change.

    The same gates run on the change and on its base, and only what the
    change adds counts. Nothing the project's own code would run is run.
    """
    from ract import ship_check, trust, verifier_adapters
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
    attributes = sorted(p for p in paths if p.rpartition("/")[2] == ".gitattributes")
    if attributes:
        # Attributes choose git's filters and conversions, which run when
        # files are written; the change is left for a person to review.
        return Verdict(
            False,
            f"the change edits {', '.join(attributes)}, which chooses the git "
            "filters run when files are written, so no gate is run on it",
        )
    try:
        manifest = load_manifest(root, ship_check.builtin_ids())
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
    # The unverified gate fails on any held change, and this is one.
    gates = tuple(
        g for g in manifest.gates if not (g.kind == "builtin" and g.id == "unverified")
    )
    notes: list[str] = [
        "the gates run in a full local clone of the repository, made for "
        "each promote and removed after; on a large repository this may be slow"
    ]
    if len(gates) < len(manifest.gates):
        notes.append(
            "unverified: left out here; it fails on any held change, and "
            "the change being promoted is one"
        )
    if not gates:
        return Verdict(False, f"{MANIFEST_NAME} has no gate to run on a held change")
    builtin_adapters = (
        adapters.builtin
        if adapters is not None
        else verifier_adapters.builtin_definitions()
    )
    forced = {
        g.id
        for g in gates
        if g.kind == "command"
        or (g.kind == "adapter" and g.id not in builtin_adapters)
        or (g.kind == "builtin" and g.id in RUNS_PROJECT_CODE)
    }
    registry = dict(ship_check.BUILTINS)
    for gate_id in RUNS_PROJECT_CODE:
        registry[gate_id] = lambda _root: ship_check.GateOutcome(
            "not_run", note=NOT_RUN_HELD
        )
    only_builtin = verifier_adapters.AdapterSet(builtin=dict(builtin_adapters))
    checked = Manifest(path=manifest.path, digest=manifest.digest, gates=gates)

    def gated(tree: Path) -> list[Any]:
        result = ship_check.run_check(
            tree,
            checked,
            registry,
            allow_commands=False,
            adapters=only_builtin,
        )
        return [
            dataclasses.replace(r, word="not_run", findings=(), note=NOT_RUN_HELD)
            if r.gate.id in forced
            else r
            for r in result.results
        ]

    try:
        with _Copy(root, held_id) as copy:
            if not copy.checkout(after):
                return Verdict(False, "git could not check out the held change")
            changed = gated(copy.tree)
            if not copy.checkout(before):
                return Verdict(False, "git could not check out the change's base")
            base = gated(copy.tree)
    except ship_check.GateOutOfTime:
        return Verdict(False, "a gate ran out of time, so it did not run", [], notes)
    except SketchError as exc:
        return Verdict(False, str(exc), [], notes)
    results = compare_with_base(changed, base, forced=forced)
    blocked = [r for r in results if r.gate.blocking and r.word != "pass"]
    if not blocked:
        return Verdict(True, "every blocking gate passed", results, notes)
    if all(r.gate.id in forced for r in blocked):
        return Verdict(False, NOT_RUN_HELD, results, notes)
    return Verdict(False, "a blocking gate did not pass", results, notes)


# ------------------------------------------------------------- the screens


def _width() -> int:
    from ract.ship_cli import _screen_width

    return _screen_width()


def _say(out: TextIO, text: str, indent: str = "") -> None:
    from ract.ship_cli import _shown, _wrap

    for line in _wrap(_shown(text), _width() - len(indent)):
        print(f"{indent}{line}", file=out)


def _interactive() -> bool:
    from ract.terminal_gate import person_at_terminal

    return person_at_terminal()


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
    from ract.executor.steps import CUT_ANSWER_WORDS, cut_answer_steps

    if cut_answer_steps(getattr(result.unwrap(), "step_results", [])):
        # A cut-off answer is not a finished sketch: the failed-sketch words
        # and exit code, and nothing is held for promote.
        from ract.session_turn import exit_code_for

        _say(out, f"failed: {CUT_ANSWER_WORDS}")
        _say(out, "nothing is held and your files were not changed")
        return exit_code_for(CUT_ANSWER_WORDS)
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
            "Run the built-in ship gates of ract.ship.yaml on a copy of a held "
            "sketch and on its base, count only what the sketch adds, then "
            "apply it through the review. Command gates, repository adapter "
            "gates and the coverage and mutation gates are not run: a held "
            "change is not run before review, so those gates leave it "
            "unverified. A change whose gates did not pass is applied only "
            "when a person at a terminal accepts it unverified, with a reason."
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
        "--accept-unverified",
        dest="accept_unverified",
        action="store_true",
        help="apply even when the gates did not pass; a terminal only, "
        "never with --yolo, and recorded",
    )
    parser.add_argument(
        "--drop",
        action="store_true",
        help="remove the held change, its ref and any claim on it; applies nothing",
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
    if args.drop:
        if args.accept_unverified:
            _say(
                stream,
                "refused: --drop never applies; it cannot be used with --accept-unverified",
            )
            return EXIT_USAGE
        return _drop(repo, args.id, stream)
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
    if not person:
        # Applying a held change is a person's act, with or without the per-hunk
        # review (--yolo skips the review, not the person). A model's command
        # has no terminal, so it cannot promote its own sketch.
        _say(
            stream,
            "[ract] promoting a held change needs a person at a terminal, and "
            "this is not one. Type it yourself in a terminal; nothing was changed.",
        )
        return EXIT_USAGE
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
    try:
        token = claim(repo, args.id)
    except SketchError as exc:
        _say(stream, f"not promoted: {exc}")
        return EXIT_NOT_PROMOTED
    done = False
    try:
        code, done = _promote_claimed(repo, args, entry, reason, stream, reviewer)
        return code
    finally:
        if not done:
            release(repo, args.id, token)


def _drop(repo: Path, held_id: str, stream: TextIO) -> int:
    """``ract promote <id> --drop``: remove a held change; nothing is applied."""
    try:
        with _locked(repo):
            entries = read_held(repo)
            entry = next((e for e in entries if e.get("id") == held_id), None)
            if entry is None or not _ID.fullmatch(held_id):
                _say(stream, f"no held sketch {held_id} in this repository")
                return EXIT_USAGE
            _write_held(repo, [e for e in entries if e.get("id") != held_id])
            _append_promotion(
                repo,
                {
                    "event": "dropped",
                    "id": held_id,
                    "time": _now(),
                    "files": list(entry.get("files", [])),
                },
            )
    except SketchError as exc:
        _say(stream, f"{exc}; nothing was dropped")
        return EXIT_USAGE
    _git(repo, "update-ref", "-d", HELD_REF + held_id)
    _say(stream, f"dropped: {held_id}; nothing was applied to your files")
    return EXIT_DONE


def _tree_of(repo: Path, commit: str) -> str | None:
    found = _git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^{{tree}}")
    return found.stdout.strip() if found.returncode == 0 else None


def _moved_on(repo: Path, before: str, after: str) -> str | None:
    """Why a file the change touches is not as it was at its base, or None.

    Only the files the held change touches are compared; an unrelated edit in
    the live tree does not block a promote. Each live file is hashed the way
    git would store it and compared with its blob at the base; a file absent
    at the base must be absent now.
    """
    try:
        paths = changed_paths(repo, before, after)
    except SketchError as exc:
        return str(exc)
    for path in paths:
        base = _git(repo, "rev-parse", "--verify", "--quiet", f"{before}:{path}")
        base_blob = base.stdout.strip() if base.returncode == 0 else ""
        live = repo / path
        if live.is_symlink() or (live.exists() and not live.is_file()):
            return f"{path} is not a plain file now"
        if not live.exists():
            if base_blob:
                return f"{path} was removed"
            continue
        if not base_blob:
            return f"{path} was added"
        now = _git(repo, "hash-object", "--", path)
        if now.returncode != 0 or now.stdout.strip() != base_blob:
            return f"{path} changed"
    return None


def _promote_claimed(
    repo: Path,
    args: argparse.Namespace,
    entry: dict[str, Any],
    reason: str,
    stream: TextIO,
    reviewer: Any,
) -> tuple[int, bool]:
    """The promote of a claimed change: (exit code, whether the change left the list)."""
    before, after = str(entry["before"]), str(entry["after"])
    _say(stream, f"promote: {args.id} ({LABEL})")
    _say(stream, "files: " + ", ".join(str(f) for f in entry.get("files", [])))
    print("", file=stream)
    moved = _moved_on(repo, before, after)
    if moved is not None:
        _say(
            stream,
            f"not promoted: your files have moved on since the sketch ({moved}). "
            "The change is not applied onto a different base; it stays held. "
            f"Sketch it again, or remove it with ract promote {args.id} --drop.",
        )
        return EXIT_NOT_PROMOTED, False
    verdict = run_gates(repo, args.id, before, after)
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
            return EXIT_NOT_PROMOTED, False
    return _apply(repo, args, entry, verdict, reason, stream, reviewer)


def _apply(
    repo: Path,
    args: argparse.Namespace,
    entry: dict[str, Any],
    verdict: Verdict,
    reason: str,
    stream: TextIO,
    reviewer: Any,
) -> tuple[int, bool]:
    """Review (unless --yolo) and apply the held change, then record it."""
    from ract import turn_context, undo_backup
    from ract.executor import worktree
    from ract.executor.substrate_adapter import review_commit
    from ract.review_hunks import ReviewStopped

    before, after = str(entry["before"]), str(entry["after"])
    accepted = bool(args.accept_unverified and not verdict.passed)
    answers: dict[str, dict[str, str]] = {}
    partial = False
    with undo_backup.turn(repo, announce=lambda line: _say(stream, f"note: {line}")):
        apply_to = after
        if not args.yolo:
            ask = reviewer
            if ask is None:
                from ract.approval_callback import console_proposed_reviewer

                ask = console_proposed_reviewer

            def recording(path: str, old: bytes | None, new: bytes | None) -> Any:
                nonlocal partial
                decision = ask(path, old, new)
                answers[path] = {str(k): str(v) for k, v in decision.answers.items()}
                partial = partial or decision.content != new
                return decision

            try:
                apply_to = review_commit(repo, before, after, recording)
            except ReviewStopped:
                _say(
                    stream,
                    "the review ended without an answer; nothing was applied and "
                    "the change stays held",
                )
                return EXIT_NOT_PROMOTED, False
            except worktree.WorktreeError as exc:
                _say(stream, f"not applied: {exc}; the change stays held")
                return EXIT_NOT_PROMOTED, False
            if _tree_of(repo, apply_to) == _tree_of(repo, before):
                _say(
                    stream,
                    "the review kept nothing; nothing was applied and the change "
                    "stays held",
                )
                return EXIT_NOT_PROMOTED, False
        if accepted:
            # Recorded before anything reaches the files.
            _append_promotion(
                repo,
                {
                    "event": "accepted",
                    "id": entry["id"],
                    "time": _now(),
                    "reason": reason,
                    "gates_reason": verdict.reason,
                },
            )
            turn_context.report(
                "notice",
                {
                    "level": "warning",
                    "text": (
                        f"{entry['id']}: accepted unverified by a person at a "
                        f"terminal: {reason}"
                    ),
                },
            )
            _say(stream, f"accepted {LABEL} by a person at a terminal: {reason}")
        outcome = worktree.apply_commit_to_working_tree(repo, before, apply_to)
        if outcome.applied:
            undo_backup.keep_base(repo, before)
    applied = [p for p in outcome.applied if not _is_sidecar(p)]
    if not applied:
        _say(stream, "nothing was applied; the change stays held")
        for path, why in outcome.skipped.items():
            _say(stream, f"{path}: {why}", indent="  ")
        return EXIT_NOT_PROMOTED, False
    record = {
        "id": entry["id"],
        "time": _now(),
        "files": list(entry.get("files", [])),
        "gates": [{"id": r.gate.id, "word": r.word} for r in verdict.results],
        "gates_passed": verdict.passed,
        "gates_reason": verdict.reason,
        "accepted_unverified": accepted,
        "reason": reason if args.accept_unverified else "",
        "reviewed": not args.yolo,
        "hunks": answers,
        "partial": partial,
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
    _say(stream, "applied: " + ", ".join(applied))
    if partial:
        _say(
            stream,
            "the gates judged the whole change; the review kept only part of "
            "it, and that part was not gated on its own",
        )
    if accepted:
        _say(stream, f"recorded as accepted {LABEL}: {reason}")
    if outcome.skipped:
        left = "; ".join(f"{p} ({why})" for p, why in outcome.skipped.items())
        _say(stream, f"left as they are: {left}")
        if outcome.patch_path:
            _say(stream, f"their changes are saved in {outcome.patch_path}")
        return EXIT_NOT_PROMOTED, True
    return EXIT_DONE, True


__all__ = [
    "LABEL",
    "NOT_RUN_HELD",
    "SketchError",
    "claim",
    "compare_with_base",
    "find_held",
    "held_changes",
    "held_state_path",
    "hold",
    "promote_command",
    "promotions",
    "read_held",
    "release",
    "run_gates",
    "sketch_command",
]
