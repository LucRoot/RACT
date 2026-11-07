"""``ract ship``: the ship gates on the command line (v0.7 WP6, ADR-0052, V7-22).

This build has ``ract ship check``. It reads ``ract.ship.yaml`` (hostile input, D1), refuses it
until the project is trusted (an unattended run refuses it without ``--trust-project``), runs the
gates in phase order (D2) and prints one line per gate in the words of SCREEN_SPEC_SHIP.md, then
``result: pass (exit 0)``, ``result: fail (exit 1)`` or ``manifest: ... (exit 2)``. No ``ract ship``
command deploys, publishes, pushes, tags or merges (D6), and no model turn can start one.
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from pathlib import Path
from typing import TextIO

from ract.ship_check import EXIT_INVALID, CheckResult, builtin_ids, run_check
from ract.ship_manifest import MANIFEST_NAME, Manifest, ManifestError, load_manifest

WIDTH = 60


def ship_command(argv: list[str], *, out: TextIO | None = None) -> int:
    stream = out or sys.stdout
    parser = argparse.ArgumentParser(
        prog="ract ship",
        description=(
            "Ship gates (ADR-0052): run the checks ract.ship.yaml declares, in a fixed "
            "phase order. Nothing here deploys, publishes, pushes, tags or merges."
        ),
    )
    verbs = parser.add_subparsers(dest="verb")
    check = verbs.add_parser("check", help="Run the declared gates on this commit.")
    check.add_argument(
        "--trust-project",
        action="store_true",
        help="Use this project's ract.ship.yaml for this run without `ract trust` "
        "(nothing is stored).",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_INVALID if exc.code else 0
    if args.verb != "check":
        parser.print_help(stream)
        return EXIT_INVALID
    return check_project(Path.cwd(), trust_project=args.trust_project, out=stream)


def check_project(root: Path, *, trust_project: bool, out: TextIO) -> int:
    """``ract ship check`` for the project at *root*; the exit code (ADR-0052 D3)."""
    from ract import trust

    try:
        manifest = load_manifest(root, builtin_ids())
    except ManifestError as exc:
        return _manifest_refused(out, "invalid", str(exc))
    if manifest is None:
        return _manifest_refused(out, "missing", f"no {MANIFEST_NAME} in {root}")
    if trust_project:
        trust.allow_for_this_process(root)
    if not trust.allowed_now(root):
        return _manifest_refused(
            out,
            "untrusted",
            f"{MANIFEST_NAME} is not trusted here; review it, then run `ract trust`, "
            "or pass --trust-project for this run",
        )
    result = run_check(root, manifest)
    _print_check(out, root, manifest, result)
    return result.exit_code


def _manifest_refused(out: TextIO, state: str, reason: str) -> int:
    for line in textwrap.wrap(reason, WIDTH):
        print(line, file=out)
    print(f"manifest: {state} (exit {EXIT_INVALID})", file=out)
    return EXIT_INVALID


def _print_check(
    out: TextIO, root: Path, manifest: Manifest, result: CheckResult
) -> None:
    print(f"ship check: {root.name}, manifest {MANIFEST_NAME}", file=out)
    width = max(len(r.gate.id) for r in result.results) + 2
    phase = None
    for r in result.results:
        if r.gate.phase != phase:
            phase = r.gate.phase
            print(f"phase {phase}", file=out)
        print(f"  {r.gate.id.ljust(width)}{r.word}", file=out)
        if r.note:
            for line in textwrap.wrap(r.note, WIDTH - 4):
                print(f"    {line}", file=out)
    word = "pass" if result.passed else "fail"
    print("", file=out)
    print(f"result: {word} (exit {result.exit_code})", file=out)


__all__ = ["WIDTH", "check_project", "ship_command"]
