"""``ract ship``: the ship gates on the command line (v0.7 WP6, ADR-0052, V7-22).

This build has ``ract ship init``, ``check``, ``report``, ``approve`` and
``verify``. ``check`` reads ``ract.ship.yaml`` (hostile input, D1), refuses it
until the project is trusted (an unattended run refuses it without ``--trust-project``), runs the
gates in phase order (D2) and prints one line per gate in the words of SCREEN_SPEC_SHIP.md, then
``result: pass (exit 0)``, ``result: fail (exit 1)`` or ``manifest: ... (exit 2)``. RACT's own ship
code never deploys, publishes, pushes, tags or merges (D6), and no model turn can start a ship verb.
A command gate runs the program its manifest names, only with ``--allow-commands`` (D6).
"""

from __future__ import annotations

import argparse
import os
import shutil
import json
import sys
from pathlib import Path
from typing import Any, TextIO

from ract.ship_check import EXIT_INVALID, CheckResult, builtin_ids, run_check
from ract.ship_manifest import MANIFEST_NAME, Manifest, ManifestError, load_manifest

WIDTH = 60
# A gate's note is indented four spaces and wraps at 40 columns at most (SCREEN_SPEC_SHIP golden).
NOTE_WIDTH = 40
_MIN_WIDTH, _MAX_WIDTH = 40, 80
_SHOWN_CAP = 400


def _screen_width() -> int:
    """The terminal's width, held between 40 and 80 columns like the other screens."""
    columns = shutil.get_terminal_size((WIDTH, 24)).columns
    return max(_MIN_WIDTH, min(_MAX_WIDTH, columns))


def _shown(text: str) -> str:
    """Text from the manifest or the tree as the screen shows it: cleaned, one line, capped."""
    from ract.session_events import safe_text

    clean = safe_text(str(text)).replace("\n", " ").replace("\t", " ")
    return clean if len(clean) <= _SHOWN_CAP else clean[:_SHOWN_CAP] + "... (cut)"


def _wrap(text: str, width: int, indent: str = "") -> list[str]:
    """Words to lines of at most *width*; a longer word (a path) breaks after a separator.

    Every line after the first starts with *indent*, inside the width.
    """
    lines: list[str] = []
    line = ""

    def room() -> int:
        return width if not lines else max(width - len(indent), 1)

    for word in text.split():
        while len(word) > room():
            if line:
                lines.append(line)
                line = ""
            r = room()
            cut = max(word.rfind("/", 0, r), word.rfind("\\", 0, r))
            cut = cut + 1 if cut > 0 else r
            lines.append(word[:cut])
            word = word[cut:]
        if not line:
            line = word
        elif len(line) + 1 + len(word) <= room():
            line += " " + word
        else:
            lines.append(line)
            line = word
    if line:
        lines.append(line)
    return [part if n == 0 else indent + part for n, part in enumerate(lines)]


def ship_command(
    argv: list[str], *, out: TextIO | None = None, root: Path | None = None
) -> int:
    """``ract ship``; *root* is the project (default: found from the cwd)."""
    stream = out or sys.stdout
    parser = argparse.ArgumentParser(
        prog="ract ship",
        description=(
            "Ship gates (ADR-0052): run the checks ract.ship.yaml declares, in a fixed "
            "phase order. RACT's own ship code never deploys, publishes, pushes, tags "
            "or merges; a command gate runs the program its manifest names, only with "
            "--allow-commands."
        ),
    )
    verbs = parser.add_subparsers(dest="verb")
    init_verb = verbs.add_parser(
        "init",
        help="Write a starter ract.ship.yaml of the built-in gates; never "
        "overwrites and never trusts it.",
    )
    init_verb.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="one JSON document with the path written and the next steps",
    )
    check = verbs.add_parser("check", help="Run the declared gates on this commit.")
    check.add_argument(
        "--trust-project",
        action="store_true",
        help="run this repository's own commands (hooks, MCP servers, gates) "
        "for this run, as if trusted; a setting in the repository cannot do this",
    )
    check.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="one JSON document with the per-gate results",
    )
    check.add_argument(
        "--allow-commands",
        dest="allow_commands",
        action="store_true",
        help="run commands the repository chose: command gates, the coverage and "
        "mutation commands, repository adapters",
    )
    check.add_argument(
        "--allow-network",
        dest="allow_network",
        action="append",
        default=[],
        metavar="ADAPTER",
        help="let this verifier adapter use the network for this run (repeat for "
        "more); --no-network wins",
    )
    report_verb = verbs.add_parser(
        "report", help="Run the declared gates and write the evidence report."
    )
    report_verb.add_argument(
        "--trust-project",
        action="store_true",
        help="run this repository's own commands (hooks, MCP servers, gates) "
        "for this run, as if trusted; a setting in the repository cannot do this",
    )
    report_verb.add_argument(
        "--out",
        type=Path,
        default=None,
        help="also write the report to this path (the state folder copy is always written)",
    )
    report_verb.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="print the report's JSON document instead of the screen summary",
    )
    report_verb.add_argument(
        "--allow-commands",
        dest="allow_commands",
        action="store_true",
        help="run commands the repository chose: command gates, the coverage and "
        "mutation commands, repository adapters",
    )
    report_verb.add_argument(
        "--allow-network",
        dest="allow_network",
        action="append",
        default=[],
        metavar="ADAPTER",
        help="let this verifier adapter use the network for this run (repeat for "
        "more); --no-network wins",
    )
    approve_verb = verbs.add_parser(
        "approve", help="Record a person's approval of a report (terminal only)."
    )
    approve_verb.add_argument(
        "report",
        type=Path,
        nargs="?",
        default=None,
        help="the report file (default: the newest report for this repository)",
    )
    approve_verb.add_argument("--reason", default="", help="why this is approved")
    approve_verb.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="one JSON document with the approval's facts",
    )
    verify_verb = verbs.add_parser(
        "verify", help="Check that a report holds, optionally with an approval."
    )
    verify_verb.add_argument(
        "report",
        type=Path,
        nargs="?",
        default=None,
        help="the report file (default: the newest report for this repository)",
    )
    verify_verb.add_argument(
        "--require-approval",
        action="store_true",
        help="exit 3 unless an approval of this report exists and verifies",
    )
    verify_verb.add_argument(
        "--commit", default=None, help="check against this commit instead of HEAD"
    )
    verify_verb.add_argument(
        "--approval",
        type=Path,
        default=None,
        help="the approval record to check (default: the one in the state folder)",
    )
    verify_verb.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="one JSON document with the facts",
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return EXIT_INVALID if exc.code else 0
    if args.verb == "init":
        from ract.ship_init import init_project

        if root is None:
            # The same rule `ship check` uses; the unresolved folder is what
            # init inspects for links, the resolved one is what check reads.
            folder = _project_root(Path.cwd(), resolve=False)
            agree = _project_root(Path.cwd())
        else:
            folder, agree = Path(root), Path(root).resolve()
        return init_project(
            folder, out=stream, json_output=args.json_output, agree_with=agree
        )
    root = _project_root(Path.cwd()) if root is None else Path(root).resolve()
    if args.verb == "check":
        if args.json_output:
            from ract.ship_json import check_json

            return check_json(
                root,
                trust_project=args.trust_project,
                out=stream,
                allow_commands=args.allow_commands,
                allow_network=tuple(args.allow_network),
            )
        return check_project(
            root,
            trust_project=args.trust_project,
            out=stream,
            allow_commands=args.allow_commands,
            allow_network=tuple(args.allow_network),
        )
    from ract.core.keys import _default_state_dir
    from ract import ship_report as report_module

    state_dir = _default_state_dir()
    if args.verb in ("approve", "verify") and args.report is None:
        from ract.ship_report import latest_report

        args.report = latest_report(root, state_dir)
        if args.report is None:
            report_module._say(
                stream,
                "no report found: run `ract ship report` first (its screen ends with "
                "the report digest)",
            )
            return EXIT_INVALID

    def _refusal(outcome: Any) -> None:
        """A refused command says why: the reason on stderr, or as a JSON
        refusal document when --json was asked for."""
        if outcome.message and getattr(args, "json_output", False):
            print(
                json.dumps(
                    {
                        "schema": "ract.refusal/1",
                        "command": args.verb,
                        "reason": outcome.message,
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
        elif outcome.message:
            report_module._say(sys.stderr, f"not run: {outcome.message}")

    if args.verb == "report":
        outcome = report_module.report(
            root,
            state_dir=state_dir,
            trust_project=args.trust_project,
            out=stream,
            allow_commands=args.allow_commands,
            json_output=args.json_output,
            allow_network=tuple(args.allow_network),
            # The copy is written by the report, so its screen names it before
            # the closing sentence; with --json the note goes to stderr.
            copy_to=args.out,
        )
        if outcome.returncode not in (0, 1):
            _refusal(outcome)
        return outcome.returncode
    if args.verb == "approve":
        outcome = report_module.approve(
            root,
            args.report,
            reason=args.reason,
            state_dir=state_dir,
            out=stream,
            json_output=args.json_output,
        )
        _refusal(outcome)
        return outcome.returncode
    if args.verb == "verify":
        outcome = report_module.verify(
            root,
            args.report,
            require_approval=args.require_approval,
            state_dir=state_dir,
            commit=args.commit,
            out=stream,
            json_output=args.json_output,
            approval_path_arg=args.approval,
        )
        return outcome.returncode
    parser.print_help(stream)
    return EXIT_INVALID


def _project_root(here: Path, *, resolve: bool = True) -> Path:
    """The nearest folder with a ract.yaml (where ract.ship.yaml sits, D1), else *here*.

    Links are resolved unless *resolve* is False (``ship init`` looks at them).
    """
    here = here.resolve() if resolve else Path(os.path.abspath(here))
    return next((p for p in (here, *here.parents) if (p / "ract.yaml").is_file()), here)


def check_project(
    root: Path,
    *,
    trust_project: bool,
    out: TextIO,
    width: int | None = None,
    allow_commands: bool = False,
    allow_network: tuple[str, ...] = (),
) -> int:
    """``ract ship check`` for the project at *root*; the exit code (ADR-0052 D3)."""
    from ract import trust

    width = width or _screen_width()
    try:
        manifest = load_manifest(root, builtin_ids())
    except ManifestError as exc:
        return _manifest_refused(out, "invalid", str(exc), width)
    if manifest is None:
        return _manifest_refused(out, "missing", f"no {MANIFEST_NAME} in {root}", width)
    try:
        if trust_project:
            trust.allow_for_this_process(root)
        # Trust is decided on the manifest bytes already read and parsed above, with
        # the other items read once: a file swapped between reads cannot run.
        allowed, adapters = trust.ship_check_allowed(root, manifest.digest)
    except Exception as exc:  # noqa: BLE001 -- a hostile ract.yaml or hook file: refused, exit 2
        return _manifest_refused(
            out,
            "untrusted",
            f"the project's trust items cannot be read ({_refusal(exc)}); "
            "fix ract.yaml or the hook files",
            width,
        )
    if not allowed:
        return _manifest_refused(
            out,
            "untrusted",
            f"{MANIFEST_NAME} is not trusted here (or changed since); review it, then run "
            "`ract trust`, or pass --trust-project for this run",
            width,
        )
    result = run_check(
        root,
        manifest,
        allow_commands=allow_commands,
        adapters=adapters,
        allow_network=allow_network,
    )
    _print_check(out, root, manifest, result, width)
    return result.exit_code


def _refusal(exc: Exception) -> str:
    """A refused trust item is named; any other failure only by its kind."""
    from ract import redaction  # noqa: PLC0415

    if isinstance(exc, ValueError):
        return redaction.body(str(exc), 300)
    return type(exc).__name__


def _manifest_refused(out: TextIO, state: str, reason: str, width: int = WIDTH) -> int:
    for line in _wrap(_shown(reason), width):
        print(line, file=out)
    print(f"manifest: {state} (exit {EXIT_INVALID})", file=out)
    return EXIT_INVALID


def _print_check(
    out: TextIO, root: Path, manifest: Manifest, result: CheckResult, width: int = WIDTH
) -> None:
    for line in _wrap(
        f"ship check: {_shown(root.name)}, manifest {MANIFEST_NAME}", width
    ):
        print(line, file=out)
    print("", file=out)
    column = max(len(r.gate.id) for r in result.results) + 2
    note_width = min(NOTE_WIDTH, width - 4)
    phase = None
    for r in result.results:
        if r.gate.phase != phase:
            phase = r.gate.phase
            print(f"phase {phase}", file=out)
        print(f"  {r.gate.id.ljust(column)}{r.word}", file=out)
        if r.note:
            for line in _wrap(_shown(r.note), note_width):
                print(f"    {line}", file=out)
    word = "pass" if result.passed else "fail"
    print("", file=out)
    print(f"result: {word} (exit {result.exit_code})", file=out)


__all__ = ["WIDTH", "check_project", "ship_command"]
