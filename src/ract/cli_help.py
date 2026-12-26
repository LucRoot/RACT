"""Full-parser help builder for ``ract --help`` (Lens A C1 CRITICAL closure).

v0.5.1 wiring module_10 adds a comprehensive help surface WITHOUT
rewriting the 60-verb argv[0] dispatcher in :func:`ract.cli.main`.
The trade: retain per-verb argparse.ArgumentParser instances (each
verb owns its own subparser today) and add a top-level "discovery"
argparse that enumerates every verb + one-line description via
``add_subparsers()``. When the user types ``ract --help``, ``ract -h``,
or ``ract help``, the discovery parser prints. When they type
``ract help <verb>``, the dispatcher routes to the verb's own
``--help`` output.

Rationale for keeping argv[0] dispatch:

- The dispatcher currently threads ~60 verb handlers, several of
  which lazy-import expensive modules (calibrate, infer, repro-
  manifest, trace, provenance). A full-subparser rewrite would
  either force eager imports (regression) or reproduce every lazy
  import inside the subparser's ``set_defaults(func=...)``
  callback (churn without behavior change).
- Every verb's own ``--help`` output continues to work: the verb
  handlers instantiate their own argparse and dispatch to their
  own subverbs. The audit finding C1 is about DISCOVERABILITY of
  the top-level verbs, not about their internal help.

The verb registry :data:`VERB_DESCRIPTIONS` is the single source of
truth for the one-line help each verb gets in the discovery output;
it is cross-checked against :data:`ract.cli.CLI_VERBS` by
``tests/unit/test_cli_help_shows_all_subverbs.py``.

The README verb index generator (Lens A M8 closure) reads the same
dict, so the README table auto-updates on any change here.
"""

from __future__ import annotations

import argparse
from typing import Iterable

from ract.cell_wrap import wrap_cells
from ract.tui import terminal_width

_EPILOG = (
    "Examples:\n"
    '  ract "add a test for utils.py" --config ract.yaml\n'
    '  ract run "refactor the parser" --loop --yolo --max-iterations 5\n'
    "  ract memory init\n"
    '  ract retrieval query "parser"\n'
    "  ract manifest ledger verify\n"
    "  ract help <verb>   # per-verb help\n"
    "\n"
    "See docs/QUICKSTART.md and docs/USE_CASES.jsonl for full details.\n"
)


def _fold(text: str, width: int) -> str:
    """One paragraph folded to ``width`` terminal columns (package S)."""
    return "\n".join(wrap_cells(text, width) or [""])


def _fold_epilog(text: str, width: int) -> str:
    """The epilog line by line: a line folds, and an indented line keeps its indent."""
    out: list[str] = []
    for line in text.split("\n"):
        indent = line[: len(line) - len(line.lstrip(" "))]
        out.extend(wrap_cells(line, width, subsequent_indent=indent + "  ") or [""])
    return "\n".join(out)


# One-line description per verb. Grouped by category for the README
# generator. Order within each group is the display order (matches
# CLI_VERBS ordering where possible).
VERB_DESCRIPTIONS: dict[str, str] = {
    # Core execute + planning
    "run": "Execute an intent as a planned-and-verified RACT run.",
    "plan": "Load, save, replay, diff, or analyse a serialized plan.",
    "session": "List, export, import, backup, or restore saved sessions.",
    # Discovery / status
    "doctor": (
        "Diagnose RACT installation, config, and workspace state; `--sandbox` "
        "says what confines a command here, `--extensions` lists the "
        "repository's hooks and MCP servers, `--adapters` the verifier adapters."
    ),
    "status": "Print a one-line summary of the current workspace state.",
    "self-audit": "Count the Python files under src and tests and print a summary.",
    "audit": "Audit a workspace or run for anti-rot and provenance issues.",
    "leaderboard": "Print the provider leaderboard by success rate.",
    "source-digest": "Print the SHA-256 digest of a source file or workspace.",
    "verify": "Check a commit range and/or a run: every changed line attributed to a signed step, each Rootknot verified, the trace chain when the run has one.",
    # Init / project setup
    "init": "Initialize a new RACT project from a template.",
    "docs": "Generate or regenerate documentation for the workspace.",
    "openapi": "Generate an OpenAPI client or server scaffold.",
    # Provider / config
    "provider": "List, add, or configure provider adapters and presets.",
    "router": "Inspect or reconfigure the provider router policy.",
    "config": "Inspect or edit ract.yaml keys.",
    "cost": "Report accumulated provider cost from receipts.",
    # Memory / retrieval
    "memory": "Init, apply-narrowings, and inspect memory-discipline indexes.",
    "retrieval": "Search the retrieval adapter; query the three memory indexes.",
    "intent": "Operator-signed intent recompile appending a new suite version.",
    "repl": "Open an interactive session: type intents, use /commands, keep context.",
    # Handshake / approval
    "handshakes": "List, approve, reject, defer, or review pending handshakes.",
    "operator-queue": "List or drain the operator-approval queue.",
    "whisper": "Brief the conventions and recent history that bear on a task (writes nothing).",
    "auction": "List or resolve entries in the dead-code auction.",
    "fence": "List or resolve Chesterton's fence entries.",
    "undo": "Reverse the last RACT turn: restore the files it replaced, remove the files it created.",
    "redo": "Reverse the last undo.",
    "setup": "Check this machine, choose a local or cloud model, and write a working ract.yaml.",
    "ship": "Write a starter ract.ship.yaml (`init`), run the gates in it (`check`), write the evidence `report`, record a person's `approve` at a terminal, and `verify` a report with or without its approval; RACT's own ship code never deploys, publishes, pushes, tags or merges, and a command gate runs the program its manifest names.",
    "sketch": "Make a change as a sketch: held, not applied, and labelled unverified until it is promoted.",
    "promote": "Run the built-in ship gates on a held sketch and its base, then apply what passes through the review; --accept-unverified --reason works at a terminal only.",
    "trust": "Trust this repository's own commands and endpoints (hooks, MCP servers, gates), or list and remove trust.",
    "policy": "The operator key and the signed tier-3 grant: keygen, init --guided, add-rule, sign, status, revoke.",
    # Skills / marketplace
    "skills": "List and inspect builtin and installed skills.",
    "marketplace": "(alias) Same as skills marketplace; browse skill packages.",
    "mcp": (
        "Manage and invoke MCP tools registered with RACT (`list`, `invoke`); "
        "`serve` a read-only evidence server over stdio, print an editor's "
        "block for it (`config`), `import` the editor servers a person confirms "
        "into ract.yaml."
    ),
    # Refactor / edit
    "refactor": "Run a scoped refactor over a named target.",
    "rename": "Rename a symbol project-wide through the symbol renamer.",
    "diff": "Show and apply RACT-authored diffs against the workspace.",
    "explain": "Explain a plan, step, or artifact with its provenance chain.",
    "consolidate": "Scan for consolidation candidates and propose merges.",
    # Reports
    "report": "Render run reports in markdown or HTML.",
    "trace": "Inspect a run's events.jsonl trace. Every run writes one under runs/ in the user state folder. `inspect` prints its timeline, `anchor` writes a record of its head, `export --otel` writes a local OTLP JSON file.",
    "eval": "Compare two recorded runs side by side with their replay checklists (`compare`); rebuild a run's model requests and answer them from the recording (`replay`).",
    # Quality / anti-lazy
    "quality": "Compute the plan quality scorecard.",
    "load-bearing": "Inspect or manage load-bearing annotations across the workspace.",
    "novelty": "Report novelty budget usage and scan for overruns.",
    "coverage": "Report coverage deltas and status.",
    "mutation": "Run mutation-testing checks over the workspace.",
    "conformance": "Run the provider conformance suite.",
    "rot-report": "Print the anti-rot report.",
    "rot": "Detect and quarantine rot in the workspace.",
    "merge-gate": "Evaluate the mutation-testing merge gate.",
    # Provenance / receipts
    "provenance": "Verify Rootknot signatures for artifacts and workspaces.",
    "receipt": "List, show, or verify receipts.",
    "receipt-export": "Print the signed receipts in a directory as JSON.",
    "manifest": "Repro-manifest alias + ledger verify/inspect/show/proof.",
    "repro-manifest": "Produce a reproducibility manifest for a run.",
    "policy-gate": "Evaluate a run against the configured policy.",
    "run-fingerprint": "Print or diff a run's fingerprint.",
    "ai-sbom": "Emit an AI Software Bill of Materials.",
    # Release / experimental
    "release": "List, create, or update GitHub releases.",
    "calibrate": "Run provider calibration (experimental).",
    "infer": "Run a single inference call (experimental).",
}


def build_discovery_parser(cli_verbs: Iterable[str]) -> argparse.ArgumentParser:
    """Return a top-level parser that enumerates every verb in ``--help``.

    The returned parser is used ONLY for its ``--help`` output; the
    real dispatch stays in :func:`ract.cli.main`. Every verb listed
    in ``cli_verbs`` gets an ``add_parser()`` call with the
    :data:`VERB_DESCRIPTIONS` one-liner as ``help=``. Unknown verbs
    (present in ``cli_verbs`` but missing from
    :data:`VERB_DESCRIPTIONS`) fall back to a placeholder description
    so ``--help`` never omits a verb the dispatcher can route to.
    """
    width = terminal_width()
    parser = argparse.ArgumentParser(
        prog="ract",
        description=_fold(
            "RACT - an Agentic Coding Tool by Dr. Lucas Root, Ph.D. "
            "Forged on Windows, loved everywhere.",
            width,
        ),
        epilog=_fold_epilog(_EPILOG, width),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(
        dest="verb",
        metavar="VERB",
        title="verbs",
        description=_fold(
            "RACT subcommands. Run 'ract help <verb>' for verb-level help.", width - 2
        ),
    )
    for verb in cli_verbs:
        desc = VERB_DESCRIPTIONS.get(verb, f"({verb} verb -- see 'ract help {verb}')")
        # Keep help short: argparse truncates in the two-column layout.
        sub.add_parser(verb, help=desc, add_help=False)
    # Top-level flags shown by every ract --help.
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print the RACT version and exit.",
    )
    parser.add_argument(
        "--about",
        action="store_true",
        help="Print the RACT manifesto, authorship, and license summary.",
    )
    parser.add_argument(
        "--welcome",
        action="store_true",
        help="Print the RACT welcome letter and exit.",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help=(
            "Run pytest in the current folder (300 second limit); not a check "
            "of RACT itself. Does not start when sandbox.strict is on. No "
            "tests gives a non-zero result (pytest exit 5)."
        ),
    )
    parser.add_argument(
        "--init-provider",
        dest="init_provider",
        help="Write a starter ract.yaml for the named provider and exit.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON for commands that support it.",
    )
    # B-220: the global flags every verb takes were in no --help.
    parser.add_argument(
        "-p",
        "--print",
        dest="print_prompt",
        metavar="PROMPT",
        help="Run one turn without a terminal and print the result (ract -p --help).",
    )
    parser.add_argument(
        "--no-color", action="store_true", help="Print without color (NO_COLOR=1 too)."
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="Labels instead of color, boxes or redraws (for screen readers and logs).",
    )
    parser.add_argument(
        "--no-network",
        action="store_true",
        help="refuse every request to a host that is not this machine; a model server on localhost still works.",
    )
    return parser


def print_discovery_help(cli_verbs: Iterable[str]) -> None:
    """Print the discovery help output. Called on ``ract --help`` / ``ract -h``."""
    build_discovery_parser(cli_verbs).print_help()


# RACT 0.5.1 -- v0.5.1 wiring module_10 (Lens A C1)
