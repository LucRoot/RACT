"""The remaining built-in ship gates: secrets, trust-inventory, provenance,
unverified, coverage and mutation (v0.7 WP6, V7-23).

They follow the same rules as the first three gates (ract.ship_gates): the
project's tracked files are untrusted input read through the same helpers, a
gate that could not run is ``not_run``, and a pass is never inferred. The
secrets gate reports the path, the line and the pattern id; the value it
matched is never printed anywhere. The coverage and mutation gates run the
command the project configured (an argv list) in a bounded child process
with a scrubbed environment; without a configuration they are ``not_run``.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ract.ship_gates import (
    _clean,
    _finish,
    _finding,
    _outcome,
    _text,
    _tracked,
)

_TOOL = "ract"
# How long one configured command may run, and how much of its output is kept.
_COMMAND_SECONDS = 300.0
_COMMAND_OUTPUT_BYTES = 1024 * 1024


def secrets(root: Path) -> Any:
    """Secret-shaped text in tracked files: the path, the line and the pattern id.

    The value is never shown: not in the finding, not in the note, not in any
    log line. The severity comes from RACT's table for the pattern, never from
    the match itself.
    """
    from ract.redaction import NAMED_PATTERNS
    from ract.ship_check import check_deadline

    tree = _tracked(root)
    if tree is None:
        return _outcome("not_run", (), "git could not list the tracked files")
    # One severity per pattern name; anything not listed is high.
    severity = {
        "private key block": "critical",
        "aws access key id": "critical",
        "generic api key": "high",
        "bearer token": "high",
        "password assignment": "medium",
    }
    findings = []
    for name in tree.names:
        text = _text(root, name, tree)
        if text is None:
            continue
        if Path(name).suffix.lower() in (".lock",):
            continue  # lockfiles quote hashes that look like keys; a human reviews those
        for n, line in enumerate(text.splitlines(), start=1):
            check_deadline()
            for pattern_name, pattern in NAMED_PATTERNS:
                if pattern.search(line):
                    findings.append(
                        _finding(
                            "secrets",
                            pattern_name,
                            severity.get(pattern_name, "high"),
                            name,
                            n,
                            "remove the secret, rotate it, and use a variable instead",
                        )
                    )
                    break  # one finding per line: the strongest pattern is enough
    return _finish(findings, "secret-shaped matches", tree)


def trust_inventory(root: Path) -> Any:
    """The repository's extensions, listed as information: hooks, MCP servers,
    provider commands and network items. Nothing is executed to list them."""
    from ract.trust import trust_items

    tree = _tracked(root)
    if tree is None:
        return _outcome("not_run", (), "git could not list the tracked files")
    findings = []
    try:
        items = trust_items(root)
    except Exception as exc:  # noqa: BLE001 -- an unreadable extension is reported, not a crash
        return _outcome(
            "not_run",
            (),
            f"the extension inventory could not be read: {type(exc).__name__}",
        )
    for item in items:
        findings.append(
            _finding(
                "trust-inventory",
                item.kind,
                "info",
                f"{item.kind}/{_clean(item.name)}",
                0,
                _clean(item.detail)[:200],
            )
        )
    note = f"{len(findings)} extensions listed" if findings else "no extensions found"
    unread = tree.note_unread()
    if unread:
        return _outcome("warn", tuple(findings), unread)
    # The inventory is information: listing extensions never fails the gate.
    return _outcome("pass", tuple(findings), note)


def provenance(root: Path) -> Any:
    """Rootknot sidecars in the repository: an invalid or an unsigned one fails.

    A sidecar is ``.<name>.rootknot.json`` beside the artifact it signs. The
    artifact's digest and the signature are checked by the provenance
    verifier; a missing artifact or an unreadable sidecar fails the gate.
    """
    from ract.ship_check import check_deadline

    tree = _tracked(root)
    if tree is None:
        return _outcome("not_run", (), "git could not list the tracked files")
    findings = []
    unsigned = 0
    sidecars = [
        n
        for n in tree.names
        if n.endswith(".rootknot.json") and n.rsplit("/", 1)[-1].startswith(".")
    ]
    for name in sidecars:
        check_deadline()
        # The artifact path: drop the leading dot of the file name and the suffix.
        folder, _, base = name.rpartition("/")
        stem = base[1 : -len(".rootknot.json")]
        artifact_rel = f"{folder}/{stem}" if folder else stem
        artifact = root / artifact_rel
        try:
            from ract.provenance_cli import verify_artifact

            ok, message = verify_artifact(artifact, workspace_root=root)
        except Exception as exc:  # noqa: BLE001 -- a sidecar that cannot be checked is a failure
            ok, message = (
                False,
                f"the sidecar could not be checked: {type(exc).__name__}",
            )
        line = 1
        if ok:
            continue
        if "unsigned" in message.lower() or "not signed" in message.lower():
            unsigned += 1
            findings.append(
                _finding(
                    "provenance",
                    "unsigned artifact",
                    "low",
                    artifact_rel,
                    line,
                    "sign the artifact with the operator's key, or remove the stale sidecar",
                )
            )
        else:
            findings.append(
                _finding(
                    "provenance",
                    "invalid provenance",
                    "high",
                    artifact_rel,
                    line,
                    _clean(message)[:200]
                    or "re-sign the artifact; its sidecar does not verify",
                )
            )
    note = ""
    if unsigned:
        note = f"{unsigned} unsigned artifact(s); signing is an operator decision"
    return _finish(findings, "provenance problems", tree, note)


def held_changes(root: Path) -> list[dict[str, Any]]:
    """The changes a sketch held without promotion, from the state folder.

    The list is empty when nothing is held, when the folder is absent, or
    when the state file cannot be read (an unreadable state file is reported
    once by the caller, never silently ignored).
    """
    from ract.sketch import held_state_path

    path = held_state_path(root)
    if not path.is_file():
        return []
    try:
        if path.stat().st_size > 1024 * 1024:
            return [
                {
                    "id": "(held state over the read cap)",
                    "label": "unverified",
                    "files": [],
                }
            ]
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return [{"id": "(unreadable held state)", "label": "unverified", "files": []}]
    return data if isinstance(data, list) else []


def unverified(root: Path) -> Any:
    """No unpromoted sketch changes: a held, unverified change set fails the gate."""
    held = held_changes(root)
    findings = []
    for entry in held:
        findings.append(
            _finding(
                "unverified",
                "held unverified change",
                "high",
                str(entry.get("files", [""])[0])
                if entry.get("files")
                else "(no files)",
                0,
                f"run `ract promote {_clean(str(entry.get('id', '?')))}`, or remove it "
                f"with `ract promote {_clean(str(entry.get('id', '?')))} --drop`",
            )
        )
    if not findings:
        return _outcome("pass", (), "no held sketch changes")
    ids = ", ".join(_clean(str(entry.get("id", "?"))) for entry in held[:5])
    more = f" and {len(held) - 5} more" if len(held) > 5 else ""
    note = f"{len(held)} held unverified change(s): {ids}{more}"
    return _outcome("fail", tuple(findings), note)


def _configured_command(root: Path, key: str) -> list[str] | None:
    """The argv list the project configured for a gate, or None.

    A shell string is refused (it never runs); so is anything that is not a
    list of words.
    """
    # The config is read the way trust reads it: size-capped, parsed in the
    # bounded child. A config that cannot be read or parsed runs nothing: the
    # gate is not_run, never a run past the operator's trust decision.
    try:
        from ract.bounded_parse import Unparsed, parse

        path = root / "ract.yaml"
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > 64 * 1024:
            return None
        data = parse("yaml", path.read_bytes().decode("utf-8", "replace")) or {}
    except Unparsed:
        return None
    except Exception:  # noqa: BLE001 -- an unreadable config is handled by the caller
        return None
    cfg = (data.get(key) or {}) if isinstance(data, dict) else {}
    if not isinstance(cfg, dict) or not cfg.get("enabled"):
        return None
    command = cfg.get("command")
    if isinstance(command, str):
        raise ValueError(f"{key}: command must be an argv list, never a shell string")
    if (
        not isinstance(command, list)
        or not command
        or not all(isinstance(part, str) and part for part in command)
    ):
        return None
    return list(command)


def _run_bounded_command(
    root: Path, argv: list[str], *, gate_id: str
) -> tuple[int, str, str]:
    """Run *argv* inside the project with a scrubbed environment, a time
    limit and an output cap. Returns (exit code, kept stdout, kept stderr).

    Every ship route that runs a command the repository's configuration names
    (a command gate, the coverage and mutation commands in ract.yaml) comes
    through here, and follows one rule: it starts only with --allow-commands
    for this check and never while the network is off. Otherwise it raises
    CommandNotAllowed with the plain reason, and the gate is not_run.
    """
    from ract.ship_check import CommandNotAllowed, repository_command_refusal

    refused = repository_command_refusal(gate_id)
    if refused:
        raise CommandNotAllowed(refused)
    done = run_bounded_bytes(root, argv)
    out = done.out.decode("utf-8", "replace")
    err = done.err.decode("utf-8", "replace")
    if done.timed_out:
        err = f"timed out after {_COMMAND_SECONDS:.0f}s; the command's whole tree was stopped"
        return 124, out, err
    if done.not_started:
        return 126, out, err
    return done.code, out, err


@dataclass(frozen=True)
class BoundedRun:
    """One bounded run: the exit code, the kept output, and what RACT itself did.

    ``timed_out`` and ``not_started`` are RACT's own flags; the exit code is
    never read to decide either (a program may exit 124 or 126 itself).
    """

    code: int
    out: bytes
    err: bytes
    timed_out: bool = False
    not_started: bool = False


def run_bounded_bytes(
    root: Path,
    argv: list[str],
    *,
    seconds: float = _COMMAND_SECONDS,
    cap: int = _COMMAND_OUTPUT_BYTES,
) -> BoundedRun:
    """Run *argv* as :func:`_run_bounded_command` does; the output as bytes.

    At most *cap* + 1 bytes of each stream are kept, so a caller can tell an
    output that passed the cap from one that fit. A run past *seconds* is
    stopped and marked ``timed_out``; a program that could not start is
    marked ``not_started``.

    The command runs in its own process group (a Job Object on Windows), so a
    timeout stops the whole tree: a grandchild holding the output pipes cannot
    outlive the limit.
    """
    import threading

    from ract.executor import process_group
    from ract.security.command_sandbox import refuse_unconfined
    from ract.security.sandbox_env import build_sandbox_env, strip_ract_internal_keys

    # V7-R08: every ship route that starts a process (command gates, the
    # coverage and mutation gates, adapter gates and their version probes)
    # comes through here, and none is sandboxed: under strict nothing starts.
    refuse_unconfined("a command the ship check starts")

    scrubbed = build_sandbox_env(process_env=dict(os.environ), allowlist_file=None)
    env, _stripped = strip_ract_internal_keys(dict(scrubbed.env))
    # The repository's own code runs here: it carries the run marker, so it
    # can never pass the terminal test that consent verbs ask for.
    from ract.terminal_gate import mark_not_a_person  # noqa: PLC0415

    mark_not_a_person(env)
    try:
        handle = process_group.spawn(
            argv, cwd=str(root), env=env, stdin=subprocess.DEVNULL
        )
    except (OSError, ValueError) as exc:
        return BoundedRun(
            126,
            b"",
            f"the command could not be started: {exc}".encode(),
            not_started=True,
        )
    proc = handle.popen
    kept: dict[str, bytearray] = {"out": bytearray(), "err": bytearray()}
    limit = cap + 1

    def drain(stream: Any, key: str) -> None:
        while True:
            try:
                chunk = os.read(stream.fileno(), 65536)
            except (OSError, ValueError):
                return
            if not chunk:
                return
            room = limit - len(kept[key])
            if room > 0:
                kept[key] += chunk[:room]

    readers = [
        threading.Thread(target=drain, args=(proc.stdout, "out"), daemon=True),
        threading.Thread(target=drain, args=(proc.stderr, "err"), daemon=True),
    ]
    for reader in readers:
        reader.start()
    timed_out = False
    try:
        code = proc.wait(timeout=max(seconds, 0.0))
    except subprocess.TimeoutExpired:
        process_group.stop_group(handle)
        code = 124
        timed_out = True
    finally:
        process_group.stop_group(handle)
        for reader in readers:
            reader.join(timeout=2)
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
    return BoundedRun(code, bytes(kept["out"]), bytes(kept["err"]), timed_out=timed_out)


def _command_gate(key: str, label: str, gate_id: str):
    """The coverage or mutation gate: run the configured command in a bounded child.

    The command comes from the repository's ract.yaml, so it runs only as a
    command gate does: with --allow-commands, and not while the network is off.
    """

    def gate(root: Path) -> Any:
        tree = _tracked(root)
        if tree is None:
            return _outcome("not_run", (), "git could not list the tracked files")
        try:
            argv = _configured_command(root, key)
        except ValueError as exc:
            return _outcome("not_run", (), str(exc))
        if argv is None:
            return _outcome(
                "not_run", (), f"no {label} command is configured (set {key}.command)"
            )
        from ract.security.command_sandbox import StrictRefused
        from ract.ship_check import CommandNotAllowed

        try:
            code, out, err = _run_bounded_command(root, argv, gate_id=gate_id)
        except (StrictRefused, CommandNotAllowed) as exc:
            return _outcome("not_run", (), str(exc))
        if code == 0:
            return _outcome("pass", (), f"{label} command passed")
        note = f"{label} command exited {code}: {_clean((err or out).strip()[:200])}"
        finding = _finding(
            key, f"{label} command failed", "high", "(command output)", 0, note
        )
        return _outcome("fail", (finding,), note)

    return gate


coverage = _command_gate("coverage_gate", "coverage", "coverage")
mutation = _command_gate("mutation_gate", "mutation", "mutation")
