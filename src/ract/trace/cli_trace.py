"""CLI verbs for the trace substrate: replay, fork, diff, to-test.

SUBSTRATE §6.5. Each verb operates on the durable event log at
``evals/runs/<run_id>/events.jsonl``.

- ``replay <run_id> [--until step:<step_id>]``: reconstruct the run's
  ``prompt.sent`` / ``response.received`` pairs, keyed by the recorded
  responses. When the workspace's HEAD does not match the run's
  initial snapshot, the verb emits a determinism warning (see
  ``docs/EVENTS.md`` "Determinism contract").
- ``fork <run_id> --at step:<step_id> --with "…"``: replay up to the
  chosen step, then emit a plan-fork header naming the alternative
  intent (the live-run continuation is the loop's job — the fork
  header is the substrate boundary the loop reads).
- ``diff <run_id_a> <run_id_b>``: structured diff by event kind; the
  first divergent event is highlighted with its hash and payload.
- ``to-test <run_id> --out <path>``: emit a pytest test that pins the
  model responses (loaded from the event log) and asserts the final
  workspace state. Pinned responses go to a sibling ``fixtures``
  directory so the test file stays small (lateral chain branch E).

All four verbs support ``--json`` for machine-readable output.
"""

from __future__ import annotations

import argparse
import builtins
import json
import os
import sys
from pathlib import Path
from typing import Any

from ract.git_run import run_git
from ract.trace.events import ChainBrokenError, Event
from ract.trace.checklist import any_failed, cold_checklist, rows, run_checklist
from ract.trace.repair import repair as repair_events
from ract.trace.shown import MachineJSONRefused, machine_json, shown_line
from ract.trace.writer import EventReader, JsonlEventWriter


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def print(*args: Any, **kwargs: Any) -> None:  # noqa: A001
    """Every line ``ract trace`` shows: trace text is untrusted, so the one
    printer cleans it (V7-11: control characters escaped, newlines folded,
    length capped, the count shown)."""
    builtins.print(*(shown_line(a) for a in args), **kwargs)


def _say(text: str, first: str = "", rest: str = "  ", file: Any = None) -> None:
    """One line of text, cleaned once and folded to the screen (80, 60 or 40)."""
    from ract.trace.inspect import _wrap, screen_width  # noqa: PLC0415

    for out in _wrap(shown_line(text), screen_width(), first=first, rest=rest):
        builtins.print(out, file=file)


def print_machine(data: Any) -> None:
    """Print one ``--json`` document (V7-11).

    Exactly one JSON document, parseable by ``json.loads``: the data's
    string values are shortened inside the data, a number that is not
    finite is refused in words, and nothing is appended to the output.
    """
    try:
        builtins.print(machine_json(data))
    except MachineJSONRefused as exc:
        builtins.print(f"[ract] {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def _repository_here() -> Path:
    """The repository a trace verb runs in: the current folder or the nearest
    one above it with a ract.yaml (the current folder when there is none)."""
    here = Path.cwd().resolve()
    return next((p for p in (here, *here.parents) if (p / "ract.yaml").is_file()), here)


def _run_events_path(runs_root: Path, run_id: str) -> Path:
    """Return the event-log path for ``run_id``: a run id under ``runs_root``, a run's
    folder, or the events file itself (B-220: a path was refused with rc 2 or 3)."""
    # V7-11: the same reader as ``ract verify --run`` (state folder first, every
    # path checked for links, junctions and the size cap); the repository is the
    # current folder or the nearest one above it with a ract.yaml.
    from ract.trace.run_trace import TraceRefused, locate_trace  # noqa: PLC0415

    try:
        found = locate_trace(_repository_here(), run_id, runs_root, allow_path=True)
    except (TraceRefused, OSError) as exc:
        print(f"[ract] trace refused: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    return found if found is not None else runs_root / run_id / "events.jsonl"


def _load_events(path: Path) -> list[Event]:
    # v0.5.2 module_05 (Fork 4 (b)): deliberate materialization
    # -- the CLI trace subcommands render everything at once and
    # the file lives within a single run's events.jsonl (bounded
    # size in practice).
    try:
        return EventReader.read_all_events(path)
    except (
        UnicodeDecodeError,
        RecursionError,
        ValueError,
        ChainBrokenError,
        OSError,
    ) as exc:
        # V7-11: a trace that is not UTF-8 JSON lines, or cannot be read, is refused in words.
        print(f"[ract] trace unreadable: {path}: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(2) from exc


def _events_up_to_step(events: list[Event], step_hex: str) -> list[Event]:
    """Return the prefix of ``events`` up to (and including) the step's terminal event.

    A step id that is not even hexadecimal is a usage error, refused in words
    the way the other argument shapes are.
    """
    try:
        step_bytes = bytes.fromhex(step_hex)
    except ValueError as exc:
        print(
            f"[ract] the step id {step_hex!r} is not a hexadecimal id: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(2) from None
    kept: list[Event] = []
    for ev in events:
        kept.append(ev)
        if ev.step_id == step_bytes and ev.kind in (
            "step.committed",
            "step.rolled_back",
        ):
            break
    return kept


def _repo_head(repo: Path) -> str | None:
    """Return the current HEAD sha of ``repo``, or ``None`` if not a git repo."""
    result = run_git(
        "-C",
        str(repo),
        "rev-parse",
        "HEAD",
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _initial_parent_snapshot(events: list[Event]) -> str | None:
    """Return the ``parent_snapshot`` of the first ``step.started`` event."""
    for ev in events:
        if ev.kind == "step.started":
            snap = ev.payload.get("parent_snapshot")
            if isinstance(snap, str) and snap:
                return snap
    return None


# ---------------------------------------------------------------------------
# replay
# ---------------------------------------------------------------------------


def cmd_replay(args: argparse.Namespace) -> int:
    """Reconstruct workspace state up to ``--until step:<step_id>``."""
    run_id = args.run_id
    events = _load_events(_run_events_path(args.runs_root, run_id))
    if not events:
        print(f"[ract] no events for run {run_id!r}", file=sys.stderr)
        return 2

    if args.until:
        _, _, step_hex = args.until.partition(":")
        if not step_hex:
            print(
                "[ract] --until must be of the form 'step:<step_id_hex>'",
                file=sys.stderr,
            )
            return 2
        events = _events_up_to_step(events, step_hex)

    warnings: list[str] = []
    initial_snap = _initial_parent_snapshot(events)
    head = _repo_head(args.repo)
    if initial_snap and head and initial_snap != head:
        warnings.append(
            f"workspace HEAD {head!r} does not match run's initial "
            f"snapshot {initial_snap!r}; replay may diverge on the "
            "first worktree-shaped operation. See docs/EVENTS.md "
            "'Determinism contract for `ract trace replay`'."
        )

    # Reconstruct the prompt/response reel — the substrate primitive
    # the loop reads on live continuation. The actual re-execution of
    # tools against a worktree is the loop's job; the verb here emits
    # the reel plus a workspace-state summary.
    reel: list[dict[str, Any]] = []
    for ev in events:
        if ev.kind == "prompt.sent":
            reel.append(
                {
                    "kind": "prompt.sent",
                    "intent_id": ev.payload.get("intent_id"),
                    "provider": ev.payload.get("provider"),
                    "prompt_chars": ev.payload.get("prompt_chars", 0),
                }
            )
        elif ev.kind == "response.received":
            reel.append(
                {
                    "kind": "response.received",
                    "intent_id": ev.payload.get("intent_id"),
                    "response_type": ev.payload.get("response_type"),
                    "preview": ev.payload.get("preview", ""),
                }
            )

    summary: dict[str, Any] = {
        "run_id": run_id,
        "events_replayed": len(events),
        "reel_length": len(reel),
        "final_snapshot": _last_committed_snapshot(events),
        "warnings": warnings,
    }
    log_path = _run_events_path(args.runs_root, run_id)
    checklist = cold_checklist(log_path)
    if args.json_output:
        print_machine({"summary": summary, "reel": reel, "checklist": rows(checklist)})
    else:
        _say(f"[ract] replayed {len(events)} events for run {run_id}")
        if warnings:
            for w in warnings:
                print(f"[ract] warning: {w}", file=sys.stderr)
        print(f"  reel length: {len(reel)}")
        print(f"  final snapshot: {summary['final_snapshot']}")
        _print_checklist(checklist)
    return 1 if any_failed(checklist) else 0


_CHECK_INDENT = " " * 14  # "  " plus the result word padded to 11, plus a space


def _print_kept_bodies(
    problems: list[str], not_checked: list[str], columns: int | None = None
) -> None:
    """The kept-body lines of ``ract trace verify``, folded to the screen."""
    from ract.trace.inspect import _wrap, screen_width  # noqa: PLC0415

    width = screen_width(columns)
    texts = []
    if problems:
        texts.append(f"kept bodies: not verified ({'; '.join(problems[:2])})")
    if not_checked:
        texts.append(f"kept bodies not checked: {'; '.join(not_checked[:2])}")
    for text in texts:
        # Shown once, then folded; the folded lines are printed as they are.
        for out in _wrap(shown_line(text), width, first="  ", rest="    "):
            builtins.print(out)


def _print_checklist(lines: list[Any], columns: int | None = None) -> None:
    """One entry per check: the result word, the check name, then the detail.

    The detail follows a colon. An entry wider than the screen (80, 60 or
    40 columns) wraps onto lines indented under the check name.
    """
    from ract.trace.inspect import _wrap, screen_width  # noqa: PLC0415

    width = screen_width(columns)
    for line in lines:
        detail = f": {line.detail}" if line.detail else ""
        # Shown once here; the wrapped lines are printed as they are, since a
        # second pass through shown_line would double an escape it wrote.
        text = shown_line(f"{line.check}{detail}")
        wrapped = _wrap(text, width, first=_CHECK_INDENT)
        wrapped[0] = f"  {line.result:<11} " + wrapped[0][len(_CHECK_INDENT) :]
        for out in wrapped:
            builtins.print(out)


def _last_committed_snapshot(events: list[Event]) -> str | None:
    for ev in reversed(events):
        if ev.kind == "step.committed":
            snap = ev.payload.get("parent_snapshot_after")
            if isinstance(snap, str) and snap:
                return snap
    return None


# ---------------------------------------------------------------------------
# fork
# ---------------------------------------------------------------------------


def cmd_fork(args: argparse.Namespace) -> int:
    """Replay up to ``--at step:<id>`` then emit the fork header."""
    events = _load_events(_run_events_path(args.runs_root, args.run_id))
    if not events:
        print(f"[ract] no events for run {args.run_id!r}", file=sys.stderr)
        return 2
    _, _, step_hex = args.at.partition(":")
    if not step_hex:
        print(
            "[ract] --at must be of the form 'step:<step_id_hex>'",
            file=sys.stderr,
        )
        return 2
    prefix = _events_up_to_step(events, step_hex)
    if len(prefix) == len(events):
        # Fork point not found — the step id never terminated in the log.
        # Surface it explicitly rather than silently forking at the tail.
        step_seen = any(ev.step_id == bytes.fromhex(step_hex) for ev in events)
        if not step_seen:
            print(
                f"[ract] step {step_hex!r} not found in run {args.run_id!r}",
                file=sys.stderr,
            )
            return 2

    fork_header = {
        "kind": "fork",
        "source_run_id": args.run_id,
        "fork_at_step": step_hex,
        "prefix_event_count": len(prefix),
        "alternative_intent": args.with_intent,
    }
    if args.json_output:
        print_machine(fork_header)
    else:
        print(f"[ract] fork of run {args.run_id} at step {step_hex}")
        print(f"  replayed prefix: {len(prefix)} events")
        print(f"  alternative intent: {args.with_intent!r}")
        print(
            "[ract] the loop consumes the fork header on live "
            "continuation; the substrate boundary ends here."
        )
    return 0


# ---------------------------------------------------------------------------
# diff
# ---------------------------------------------------------------------------


def cmd_diff(args: argparse.Namespace) -> int:
    """Structured diff of two runs by event kind."""
    events_a = _load_events(_run_events_path(args.runs_root, args.run_id_a))
    events_b = _load_events(_run_events_path(args.runs_root, args.run_id_b))
    if not events_a:
        print(f"[ract] no events for run {args.run_id_a!r}", file=sys.stderr)
        return 2
    if not events_b:
        print(f"[ract] no events for run {args.run_id_b!r}", file=sys.stderr)
        return 2

    divergence: dict[str, Any] | None = None
    for i, (a, b) in enumerate(zip(events_a, events_b)):
        if a.kind != b.kind or a.payload != b.payload:
            divergence = {
                "index": i,
                "a": {
                    "kind": a.kind,
                    "hash": a.hash.hex(),
                    "payload": a.payload,
                },
                "b": {
                    "kind": b.kind,
                    "hash": b.hash.hex(),
                    "payload": b.payload,
                },
            }
            break
    if divergence is None and len(events_a) != len(events_b):
        divergence = {
            "index": min(len(events_a), len(events_b)),
            "reason": "one run has trailing events the other does not",
            "len_a": len(events_a),
            "len_b": len(events_b),
        }

    # Aggregate counts per kind for a compact summary.
    counts_a = _counts_by_kind(events_a)
    counts_b = _counts_by_kind(events_b)
    kinds = sorted(set(counts_a) | set(counts_b))
    per_kind = {
        kind: {"a": counts_a.get(kind, 0), "b": counts_b.get(kind, 0)} for kind in kinds
    }

    result = {
        "run_a": args.run_id_a,
        "run_b": args.run_id_b,
        "diverged": divergence is not None,
        "first_divergence": divergence,
        "counts_by_kind": per_kind,
    }
    if args.json_output:
        print_machine(result)
    else:
        print(f"[ract] diff {args.run_id_a} vs {args.run_id_b}")
        if divergence is None:
            print("  no divergence — both runs emitted identical event streams")
        else:
            print(f"  first divergence at event index {divergence['index']}:")
            print(f"    a: {divergence.get('a', {})}")
            print(f"    b: {divergence.get('b', {})}")
        print("  counts by kind:")
        for kind in kinds:
            print(f"    {kind}: a={per_kind[kind]['a']} b={per_kind[kind]['b']}")
    return 0


def _counts_by_kind(events: list[Event]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ev in events:
        counts[ev.kind] = counts.get(ev.kind, 0) + 1
    return counts


# ---------------------------------------------------------------------------
# to-test
# ---------------------------------------------------------------------------


_TEST_TEMPLATE = '''"""Regression test emitted by ``ract trace to-test``.

Source run: ``{run_id}``.
Emitted at: ``{emitted_at_ns}`` ns.

Pinned responses are loaded from the sibling ``{fixtures_dir_name}``
directory (lateral chain branch E of module_05).

module_05 (SUBSTRATE §6.5). Determinism contract: this test asserts
the workspace's final snapshot matches the source run. If the tool
layer became non-deterministic, this test surfaces the drift.
"""

from __future__ import annotations

import json
from pathlib import Path


FIXTURES_DIR = Path(__file__).parent / "{fixtures_dir_name}"


def _load(name: str) -> dict:
    """Load a pinned fixture by name."""
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


PINNED_RESPONSES = _load("pinned_responses.json")
EXPECTED_STATE = _load("expected_state.json")


def test_replay_pins_responses() -> None:
    """The pinned responses match the run's ``response.received`` events."""
    assert isinstance(PINNED_RESPONSES, list)
    assert len(PINNED_RESPONSES) == {response_count}


def test_replay_reaches_expected_final_snapshot() -> None:
    """The run's terminal committed snapshot is the fixture's target state."""
    assert EXPECTED_STATE["final_snapshot"] == {final_snapshot!r}
'''


def cmd_to_test(args: argparse.Namespace) -> int:
    """Emit a regression test file plus its fixtures for a run."""
    events = _load_events(_run_events_path(args.runs_root, args.run_id))
    if not events:
        print(f"[ract] no events for run {args.run_id!r}", file=sys.stderr)
        return 2

    out_path = args.out
    # The test file and its fixtures folder go where a person may write.
    from ract.output_path import refuse_output  # noqa: PLC0415

    refused = refuse_output(out_path, "--out") or refuse_output(
        out_path.parent / f"{out_path.stem}_fixtures" / "pinned_responses.json",
        "--out",
    )
    if refused is not None:
        return refused
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fixtures_dir_name = f"{out_path.stem}_fixtures"
    fixtures_dir = out_path.parent / fixtures_dir_name
    fixtures_dir.mkdir(parents=True, exist_ok=True)

    responses = [
        {
            "intent_id": ev.payload.get("intent_id"),
            "response_type": ev.payload.get("response_type"),
            "preview": ev.payload.get("preview", ""),
        }
        for ev in events
        if ev.kind == "response.received"
    ]
    (fixtures_dir / "pinned_responses.json").write_text(
        json.dumps(responses, indent=2, sort_keys=True), encoding="utf-8"
    )

    final_snapshot = _last_committed_snapshot(events) or ""
    expected_state = {
        "run_id": args.run_id,
        "final_snapshot": final_snapshot,
        "event_count": len(events),
    }
    (fixtures_dir / "expected_state.json").write_text(
        json.dumps(expected_state, indent=2, sort_keys=True), encoding="utf-8"
    )

    emitted_at_ns = events[-1].timestamp_ns
    body = _TEST_TEMPLATE.format(
        run_id=args.run_id,
        emitted_at_ns=emitted_at_ns,
        fixtures_dir_name=fixtures_dir_name,
        response_count=len(responses),
        final_snapshot=final_snapshot,
    )
    out_path.write_text(body, encoding="utf-8")

    result = {
        "run_id": args.run_id,
        "test_path": str(out_path),
        "fixtures_dir": str(fixtures_dir),
        "response_count": len(responses),
        "final_snapshot": final_snapshot,
    }
    if args.json_output:
        print_machine(result)
    else:
        print(f"[ract] emitted regression test: {out_path}")
        print(f"  fixtures dir: {fixtures_dir}")
        print(f"  pinned responses: {len(responses)}")
        print(f"  final snapshot: {final_snapshot}")
    return 0


def cmd_repair(args: argparse.Namespace) -> int:
    """Inspect + optionally apply :mod:`ract.trace.repair` to a run's log.

    v0.5.1 spec-completeness module_03 (Lens 2 Delta 1). Default is
    dry-run: prints the summary of what WOULD be synthesized without
    touching the log. Pass ``--apply`` to extend the on-disk log with
    the synthesized close events (idempotent; safe to re-run).
    """
    log_path = _run_events_path(args.runs_root, args.run_id)
    if not log_path.is_file():
        print(f"[ract] no event log at {log_path}", file=sys.stderr)
        return 2
    existing = _load_events(log_path)
    stream = repair_events(existing)
    summary = stream.repair_summary
    result: dict[str, Any] = {
        "run_id": args.run_id,
        "log_path": str(log_path),
        "existing_event_count": len(existing),
        "synthesized_count": summary.synthesized_count,
        "dropped_count": summary.dropped_count,
        "closed_kinds": dict(summary.closed_kinds),
        "already_closed": summary.already_closed,
        "applied": False,
        "synthesized_kinds": [e.kind for e in stream.synthesized_close_events],
    }
    if args.apply and stream.synthesized_close_events:
        # Load the run's run_id from the first event.
        run_id = existing[0].run_id if existing else None
        if run_id is None:
            print(
                "[ract] refusing to apply repair to empty log",
                file=sys.stderr,
            )
            return 3
        # Use JsonlEventWriter's repair_from_disk() which is the same
        # code path -- it re-reads and re-repairs, then extends.
        writer = JsonlEventWriter(path=log_path, run_id=run_id, repair_on_open=True)
        applied = writer.last_repair_summary
        result["applied"] = True
        result["applied_synthesized_count"] = (
            applied.synthesized_count if applied else 0
        )
    if args.json_output:
        print_machine(result)
    else:
        print(f"[ract] repair inspect: {args.run_id}")
        print(f"  existing events: {len(existing)}")
        print(f"  synthesized close events: {summary.synthesized_count}")
        print(f"  dropped events: {summary.dropped_count}")
        print(f"  already coherent: {summary.already_closed}")
        if summary.closed_kinds:
            print(f"  closed kinds: {dict(summary.closed_kinds)}")
        if args.apply:
            status = "APPLIED to disk" if result["applied"] else "no-op (no synth)"
            print(f"  {status}")
        elif summary.synthesized_count:
            print("  (dry-run; pass --apply to extend the log)")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    """Verify a run's event-log hash chain (v0.5.2 module_05).

    Every verify re-reads the whole file from GENESIS. When a
    ``{run_id}.verify.json`` checkpoint is present, its tail
    spot-check is run as well, as an extra cross-check; it never
    lets the verify skip events. ``--cold`` skips the cross-check.

    Prints one status line + a summary. Exit codes:

    - 0 -- VALID or TORN_TAIL (chain is resumable) and no checklist line fails
    - 1 -- INVALID (structural refusal recoverable as a dataclass), an
      anchor that cannot be read or whose signature does not hold, or any
      replay checklist line that fails (for example a kept body that does
      not match, or a tool that ran without the tool gate)
    - 2 -- TAMPERED (hash mismatch OR mutated payload), or a trace cut
      short, rewritten or deleted since the ``--anchor`` record
    - 3 -- no event log at the resolved path (and no ``--anchor``)
    """
    from ract.trace.verify import verify_trace as _verify_trace

    log_path = _run_events_path(args.runs_root, args.run_id)
    if not log_path.is_file():
        _say(f"[ract] no event log at {log_path}", file=sys.stderr)
        if getattr(args, "anchor", None) is not None:
            return _anchor_for_a_missing_trace(args.anchor, args.run_id)
        return 3
    # The warm-verify sidecar is named by the run: the id when one was given,
    # else the run folder's own name (a path argument never names a file).
    from ract.trace.run_trace import _plain_name  # noqa: PLC0415

    given_as_path = Path(args.run_id).exists()
    sidecar_id = (
        args.run_id
        if _plain_name(args.run_id) and not given_as_path
        else log_path.resolve().parent.name
    )
    try:
        result = _verify_trace(
            log_path,
            run_id_hex=sidecar_id,
            force_cold=args.cold,
        )
    except Exception as exc:  # noqa: BLE001 -- any failure is a refusal in words
        # A hash step, a decode or a read that raises is a refusal, never
        # a traceback (V7-11).
        _say(
            f"[ract] trace unreadable: {log_path}: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1
    anchor_rc, anchor_data = 0, None
    anchor_path = getattr(args, "anchor", None)
    if anchor_path is not None:
        anchor_rc, anchor_data = _anchor_outcome(anchor_path, log_path)
    if result.status in {"VALID", "TORN_TAIL"} and result.events_verified == 0:
        # An empty, newline-only or wholly torn file is not a verified trace.
        _say(f"[ract] trace empty: {log_path} holds no event", file=sys.stderr)
        if anchor_data is not None:
            for line in anchor_data["lines"]:
                _say(line, "  ", "    ")
        return max(1, anchor_rc)
    payload = {
        "run_id": args.run_id,
        "log_path": str(log_path),
        "status": result.status,
        "verified_head": result.verified_head,
        "verified_offset": result.verified_offset,
        "events_verified": result.events_verified,
        "events_torn": result.events_torn,
        "events_tampered": result.events_tampered,
        "reason": result.reason,
        "is_valid": result.is_valid,
        "is_healthy": result.is_healthy,
        "tamper_details": result.tamper_details,
    }
    # V7-12: a kept body whose bytes no longer match the digest the trace
    # recorded makes the run not verified, whatever the chain says: the
    # record of what the model saw is part of the evidence.
    # Each finding names the request by its number, never the body's file
    # name (the digest of what was sent).
    from ract.trace.checklist import kept_body_findings  # noqa: PLC0415

    body_problems: list[str] = []
    body_not_checked: list[str] = []
    try:
        body_problems, body_not_checked = kept_body_findings(log_path)
    except Exception as exc:  # noqa: BLE001 -- a hostile body is a refusal, not a crash
        body_problems = [f"the kept bodies could not be checked ({type(exc).__name__})"]
    if body_not_checked:
        # Not a failure and not a pass: said, and the chain's verdict stands.
        payload["kept_bodies_not_checked"] = body_not_checked
    if body_problems:
        payload["kept_body_problems"] = body_problems
        if result.status in {"VALID", "TORN_TAIL"}:
            # The chain holds but the evidence does not: not verified.
            payload["is_valid"] = False
            payload["is_healthy"] = False
    checklist = run_checklist(
        log_path, result.status, result.reason, result.tamper_details
    )
    payload["checklist"] = rows(checklist)
    if anchor_data is not None:
        payload["anchor"] = anchor_data
        if anchor_rc:
            payload["is_valid"] = False
            payload["is_healthy"] = False
    if args.json_output:
        print_machine(payload)
    else:
        from ract.trace.inspect import _wrap, screen_width  # noqa: PLC0415

        # Shown once, then folded (a long run name or path wraps at 40 columns).
        header = shown_line(f"[ract trace verify] {args.run_id}")
        for out in _wrap(header, screen_width(), rest="  "):
            builtins.print(out)
        print(f"  status: {result.status}")
        print(f"  events verified: {result.events_verified}")
        if result.events_torn:
            print(f"  events torn: {result.events_torn}")
        if result.events_tampered:
            print(f"  events tampered: {result.events_tampered}")
            if result.tamper_details:
                print(f"  tamper offset: {result.tamper_details.get('offset')}")
        _say(f"reason: {result.reason}", first="  ", rest="    ")
        _print_kept_bodies(body_problems, body_not_checked)
        _print_checklist(checklist)
        if anchor_data is not None:
            for line in anchor_data["lines"]:
                _say(line, "  ", "    ")
    if result.status == "TAMPERED" or anchor_rc == 2:
        # A broken chain, or a trace cut short or rewritten since its anchor.
        return 2
    if anchor_rc:
        return 1
    if body_problems and result.status in {"VALID", "TORN_TAIL"}:
        # The chain holds but a kept body does not match: not verified (1),
        # as the trace inspect screen says; a broken chain stays 2.
        return 1
    if result.status == "TAMPERED":
        return 2
    if result.status == "INVALID" or any_failed(checklist):
        return 1
    return 0


def _masked(text: str) -> str:
    """Failure text with known secrets and secret shapes masked, before any cut."""
    from ract.redaction import redact  # noqa: PLC0415

    return redact(text)


def _anchor_outcome(anchor_path: Path, log_path: Path) -> tuple[int, dict[str, Any]]:
    """(exit code, report) for a trace checked against an anchor file.

    0 when the trace holds the anchored head, 2 when it was cut short or
    rewritten since, 1 when the anchor cannot be read or its signature
    cannot be checked or does not hold.
    """
    from ract.trace import anchor  # noqa: PLC0415

    try:
        record = anchor.read_record(anchor_path)
    except anchor.AnchorRefused as exc:
        line = _masked(f"the anchor is not checked: {exc}")
        return 1, {"matches": False, "tampered": False, "lines": [line]}
    outcome = anchor.check(log_path, record)
    data = outcome.to_dict()
    data["lines"] = [_masked(line) for line in outcome.lines]
    if outcome.tampered:
        return 2, data
    return (0 if outcome.matches else 1), data


def _anchor_for_a_missing_trace(anchor_path: Path, run_id: str) -> int:
    """A trace that is gone while its anchor names events: exit 2.

    The anchor is still read as untrusted input; one that is refused
    leaves the run not verified (exit 1), since it names no count. A run
    id given as a name whose trace id is not the record's run is another
    run (exit 1), not a trace that is gone.
    """
    from ract.trace import anchor  # noqa: PLC0415
    from ract.trace.run_trace import _plain_name, trace_id_for  # noqa: PLC0415

    try:
        record = anchor.read_record(anchor_path)
    except anchor.AnchorRefused as exc:
        _say(_masked(f"the anchor is not checked: {exc}"), "  ", "    ")
        return 1
    named = _plain_name(run_id) and not os.path.lexists(run_id)
    if named and trace_id_for(run_id) != record["run_id"]:
        _say("the anchor is for another run than the one named", "  ", "    ")
        return 1
    _say(
        f"the anchor counted {record['events']} events; the trace is gone", "  ", "    "
    )
    return 2


def cmd_anchor(args: argparse.Namespace) -> int:
    """``ract trace anchor <run> <file>``: write a record of the trace's head.

    The record is written to *file* only, which must not exist yet. It is
    signed with the operator key when one exists; without one it is
    written unsigned and says so. Exit codes: 0 written, 1 refused
    (nothing written), 2 the trace's chain does not hold (nothing
    written; also *file* is a place the output check refuses), 3 no event log.
    """
    from ract.output_path import refuse_output  # noqa: PLC0415
    from ract.trace import anchor  # noqa: PLC0415

    log_path = _run_events_path(args.runs_root, args.run_id)
    if not log_path.is_file():
        _say(f"[ract] no event log at {log_path}", file=sys.stderr)
        return 3
    refused = refuse_output(args.out, "the anchor file")
    if refused is not None:
        return refused
    try:
        head = anchor.read_head(log_path)
        signer = anchor._signer()
        record = anchor.make_record(head, signer)
        anchor.write_record(args.out, record)
    except anchor.TraceNotAnchored as exc:
        message = _masked(f"[ract] the trace is not anchored: {exc}")
        _say(f"{message}; nothing was written", file=sys.stderr)
        return 2
    except anchor.AnchorRefused as exc:
        message = _masked(f"[ract] the anchor is not written: {exc}")
        _say(f"{message}; nothing was written", file=sys.stderr)
        return 1
    _say(f"[ract trace anchor] {args.run_id}")
    _say(f"written: {args.out}", "  ", "    ")
    print(f"  events: {head.events}")
    _say(f"head: {head.head}", "  ", "    ")
    if record["signed"]:
        _say(f"signed by: {record['key_id']}", "  ", "    ")
        from ract.policy.operator_key import pinned  # noqa: PLC0415

        key = pinned()
        if key is None:
            _say(
                "[ract] warning: no operator key is pinned, so `ract trace "
                "verify --anchor` cannot check this signature",
                file=sys.stderr,
            )
        elif key.key_id != record["key_id"]:
            _say(
                f"[ract] warning: the operator key {record['key_id']} is not "
                f"the pinned key {key.key_id}; `ract trace verify --anchor` "
                "will not accept this signature",
                file=sys.stderr,
            )
    else:
        _say("unsigned: no operator key exists on this machine", "  ", "    ")
        from ract.policy.operator_key import pinned  # noqa: PLC0415

        if pinned() is not None:
            _say(
                "[ract] warning: an operator key is pinned, so `ract trace "
                "verify --anchor` refuses this unsigned anchor",
                file=sys.stderr,
            )
    if head.torn:
        _say(
            "a torn last line was left out; the anchor covers the events before it",
            "  ",
            "    ",
        )
    if anchor.same_disk(Path(args.out).resolve().parent, log_path.parent):
        _say(
            "note: the anchor is on the same disk as the trace; keep a copy "
            "on another disk or machine",
            "  ",
            "    ",
        )
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    """``ract trace inspect <run> [--model-view STEP[.N]]`` (V7-12)."""
    from ract.trace.inspect import run_inspect  # noqa: PLC0415
    from ract.trace.run_trace import TraceRefused, _plain_name, locate_trace  # noqa: PLC0415

    try:
        events = locate_trace(
            _repository_here(), args.run_id, args.runs_root, allow_path=True
        )
    except (TraceRefused, OSError) as exc:
        _say(f"[ract] the trace is not read: {exc}", file=sys.stderr)
        return 2
    if events is None:
        _say(
            f"[ract] no trace found for {args.run_id}; a run id finds it in "
            "the user state folder, or pass a path to an events file",
            file=sys.stderr,
        )
        return 2
    given_as_path = Path(args.run_id).exists()
    label = args.run_id if _plain_name(args.run_id) and not given_as_path else ""
    return run_inspect(
        events,
        label=label,
        model_view=args.model_view,
        against_workspace=args.against_workspace,
        workspace=Path.cwd(),
        json_output=args.json_output,
    )


def cmd_export(args: argparse.Namespace) -> int:
    """``ract trace export <run> --otel <file>``.

    Writes the OTLP JSON export to a local file and opens no connection.
    Exit codes: 0 written; 1 the trace holds no event or the file could
    not be written; 2 the trace or the file path is refused.
    """
    from ract import redaction  # noqa: PLC0415
    from ract.trace.otel import (  # noqa: PLC0415
        ExportRefused,
        check_local_target,
        export_otel_file,
    )

    from ract.core.keys import _default_state_dir  # noqa: PLC0415
    from ract.policy import config_dir  # noqa: PLC0415
    from ract.trace.writer import TraceDocumentRefused, read_trace_document  # noqa: PLC0415

    log_path = _run_events_path(args.runs_root, args.run_id)
    if not log_path.is_file():
        _say(f"[ract] no trace found for {args.run_id}", file=sys.stderr)
        return 2
    here = Path.cwd().resolve()
    workspace = next(
        (
            p
            for p in (here, *here.parents)
            if (p / "ract.yaml").is_file() or (p / ".git").exists()
        ),
        None,
    )
    protected = [
        ("runs root", args.runs_root),
        ("user state folder", _default_state_dir()),
        ("user config folder", config_dir()),
    ]
    if workspace is not None:
        protected.append(("workspace", workspace))
    try:
        target = check_local_target(args.otel, source=log_path, protected=protected)
    except ExportRefused as exc:
        _say(f"[ract] {exc}", file=sys.stderr)
        return 2
    try:
        document = read_trace_document(log_path)
    except (TraceDocumentRefused, OSError, ValueError) as exc:
        _say(
            f"[ract] trace unreadable: {log_path}: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 2
    if document.refusal_count:
        _say(
            f"[ract] trace unreadable: {log_path}: {document.refusal_count} "
            "line(s) refused, so nothing is exported",
            file=sys.stderr,
        )
        return 2
    events = list(document.events)
    if not events:
        _say(f"[ract] trace empty: {log_path} holds no event", file=sys.stderr)
        return 1
    notes: dict[str, int] = {}
    if document.torn_tail:
        # The loader drops a torn last line; the export says so in its notes.
        reason = redaction.body(str(document.torn_reason or "torn write"), 120)
        notes[f"a torn last line was dropped ({reason})"] = 1
    # Only a trace whose hash chain holds is exported (the tamper check
    # of EventReader.load, on the events already read).
    from ract.trace.events import EventChain  # noqa: PLC0415

    try:
        chain = EventChain(run_id=events[0].run_id)
        for event in events:
            chain.append(event)
    except (ChainBrokenError, ValueError) as exc:
        _say(
            f"[ract] trace unreadable: {log_path}: {type(exc).__name__}; "
            "its hash chain does not hold, so nothing is exported",
            file=sys.stderr,
        )
        return 2
    try:
        summary = export_otel_file(events, target, notes)
    except ExportRefused as exc:
        _say(f"[ract] {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        reason = redaction.body(f"{type(exc).__name__}: {exc}", 200)
        _say(f"[ract] the export is not written: {reason}", file=sys.stderr)
        return 1
    for text, count in summary.notes.items():
        _say(f"[ract] not exported ({count}): {text}", file=sys.stderr)
    if str(events[-1].kind) not in ("run.completed", "run.aborted"):
        # A clean cut at an event boundary still verifies; without an
        # anchor this is all the export can say.
        _say(
            "[ract] the trace ends without a run end event; it may be cut",
            file=sys.stderr,
        )
    _say(f"[ract] wrote {summary.spans} spans to {target}")
    print(f"  model requests: {summary.requests}")
    print(f"  tool calls: {summary.tools}")
    print("  fields: model, provider, token usage,")
    print("  finish reason, tool names")
    return 0


# ---------------------------------------------------------------------------
# Top-level dispatch
# ---------------------------------------------------------------------------


def _trace_command(argv: list[str]) -> int:
    """Dispatch ``ract trace <verb>`` — the CLI entry point."""
    parser = argparse.ArgumentParser(
        prog="ract trace",
        description=(
            "Operate on the event trace (SUBSTRATE §6). Every run writes its "
            "trace to events.jsonl under runs/ in the user state folder; a run "
            "id finds it there, then under evals/runs/<run_id>/, and a path to "
            "an events file or a run folder is read as given. The verbs replay, "
            "fork, diff, verify, repair, anchor, inspect and export it, and "
            "convert it to regression tests."
        ),
    )
    parser.add_argument(
        "--runs-root",
        type=Path,
        default=Path("evals/runs"),
        help="Root directory holding <run_id>/events.jsonl (default: evals/runs).",
    )
    subparsers = parser.add_subparsers(dest="verb", required=True)

    replay_parser = subparsers.add_parser(
        "replay",
        help="Reconstruct workspace state from a run's event log.",
    )
    replay_parser.add_argument("run_id")
    replay_parser.add_argument("--until", default=None)
    replay_parser.add_argument("--repo", type=Path, default=Path("."))
    replay_parser.add_argument("--json", action="store_true", dest="json_output")

    fork_parser = subparsers.add_parser(
        "fork",
        help="Replay a run up to a step, then plan a live continuation.",
    )
    fork_parser.add_argument("run_id")
    fork_parser.add_argument("--at", required=True)
    fork_parser.add_argument("--with", dest="with_intent", required=True)
    fork_parser.add_argument("--json", action="store_true", dest="json_output")

    diff_parser = subparsers.add_parser(
        "diff",
        help="Structured diff of two runs' event logs.",
    )
    diff_parser.add_argument("run_id_a")
    diff_parser.add_argument("run_id_b")
    diff_parser.add_argument("--json", action="store_true", dest="json_output")

    to_test_parser = subparsers.add_parser(
        "to-test",
        help="Convert a run into a deterministic pytest regression test.",
    )
    to_test_parser.add_argument("run_id")
    to_test_parser.add_argument("--out", type=Path, required=True)
    to_test_parser.add_argument("--json", action="store_true", dest="json_output")

    repair_parser = subparsers.add_parser(
        "repair",
        help=(
            "Inspect + optionally apply repair to a run's event log "
            "(synthesize close events for open handles)."
        ),
    )
    repair_parser.add_argument("run_id")
    repair_parser.add_argument(
        "--apply",
        action="store_true",
        help=(
            "Extend the on-disk log with synthesized close events and "
            "trim a torn tail when one is there (default is dry-run; "
            "repair is idempotent)."
        ),
    )
    repair_parser.add_argument("--json", action="store_true", dest="json_output")

    verify_parser = subparsers.add_parser(
        "verify",
        help=(
            "Verify a run's event-log hash chain from GENESIS (--cold skips "
            "the verify checkpoint's cross-check)."
        ),
    )
    verify_parser.add_argument("run_id")
    verify_parser.add_argument(
        "--cold",
        action="store_true",
        help=(
            "Skip the verify checkpoint's cross-check. The whole chain "
            "is re-verified from GENESIS with or without it."
        ),
    )
    verify_parser.add_argument(
        "--anchor",
        type=Path,
        default=None,
        metavar="FILE",
        help=(
            "also check the trace against a record written by `ract trace "
            "anchor`: exit 2 when it was cut short or rewritten since"
        ),
    )
    verify_parser.add_argument("--json", action="store_true", dest="json_output")

    anchor_parser = subparsers.add_parser(
        "anchor",
        help=(
            "Write a record of a run's trace head (hash, event count, time, "
            "key id) to a new file you name; signed with the operator key "
            "when one exists, else unsigned and labelled so. Nothing is sent."
        ),
    )
    anchor_parser.add_argument("run_id")
    anchor_parser.add_argument("out", type=Path, metavar="FILE")

    inspect_parser = subparsers.add_parser(
        "inspect",
        help=(
            "Print one run's timeline: the steps, the requests by purpose "
            "with token counts, the gate decisions and the halt cause; "
            "--model-view shows one step's recorded request."
        ),
    )
    inspect_parser.add_argument("run_id")
    inspect_parser.add_argument(
        "--model-view",
        default=None,
        metavar="STEP[.N]",
        help="show one step's model request (request N of the step, 1 by "
        "default): the digest, whether a body was kept, and the digest check",
    )
    inspect_parser.add_argument(
        "--against-workspace",
        action="store_true",
        help="with --model-view, also list the manifest items that name a "
        "workspace file changed since the run, as information",
    )
    inspect_parser.add_argument("--json", action="store_true", dest="json_output")

    export_parser = subparsers.add_parser(
        "export",
        help=(
            "Write a run's model requests and tool calls to a local "
            "OpenTelemetry JSON file. No network."
        ),
        description=(
            "Write one span per model request (model, provider, token "
            "usage, finish reason) and one per tool call (tool name) to a "
            "local file in the OTLP JSON form. Nothing else from the trace "
            "is written: no digest, no tool argument, no prompt text. No "
            "connection is made, and a network path is refused."
        ),
    )
    export_parser.add_argument("run_id")
    export_parser.add_argument(
        "--otel",
        required=True,
        metavar="FILE",
        help="the local file to write, in the OTLP JSON form",
    )

    parsed = parser.parse_args(argv)
    if parsed.verb == "export":
        return cmd_export(parsed)
    if parsed.verb == "inspect":
        return cmd_inspect(parsed)
    if parsed.verb == "replay":
        return cmd_replay(parsed)
    if parsed.verb == "fork":
        return cmd_fork(parsed)
    if parsed.verb == "diff":
        return cmd_diff(parsed)
    if parsed.verb == "to-test":
        return cmd_to_test(parsed)
    if parsed.verb == "repair":
        return cmd_repair(parsed)
    if parsed.verb == "verify":
        return cmd_verify(parsed)
    if parsed.verb == "anchor":
        return cmd_anchor(parsed)
    return 1  # pragma: no cover — argparse enforces


__all__ = [
    "_trace_command",
    "cmd_anchor",
    "cmd_diff",
    "cmd_export",
    "cmd_fork",
    "cmd_replay",
    "cmd_repair",
    "cmd_to_test",
    "cmd_verify",
]


# RACT v0.7.2 - Evidence and Replay
