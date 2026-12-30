from __future__ import annotations


"""Command-line interface for RACT."""

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any, NoReturn

import yaml

from ract import config_errors, redaction
from ract import programs
from ract.builtin_skill_library import BuiltinSkillLibrary
from ract.chestertons_fence import ChestertonsFence
from ract.code_review_mode import CodeReviewMode
from ract.compression_novelty_detector import CompressionNoveltyDetector
from ract.config_check import find_config_problems, resolve_manager_provider
from ract.console_interrupt import read_line
from ract.consolidate import ConsolidationScanner, MergeProposal
from ract.dead_code_auction import DeadCodeAuction
from ract.skill_marketplace import SkillMarketplace
from ract.doc_generator import DocGenerator
from ract.diff_applier import DiffApplier
from ract.github_release import GitHubReleaseClient, GitHubReleaseError
from ract.handshake_registry import HandshakeRegistry
from ract.legacy_whisperer import LegacyWhisperer
from ract.session_events import safe_text
from ract.tui import console
from ract.load_bearing_guard import LoadBearingGuard
from ract.mcp_adapter import McpToolRegistry
from ract.mutation_merge_gate import MergePolicy, MutationMergeGateEngine
from ract.mutation_runner import run_mutation_tests
from ract.providers.router import ProviderRouter
from ract.openapi_client_generator import OpenApiClientGenerator
from ract.doctor import RactDoctor, sandbox_status
from ract.openapi_server_generator import OpenApiServerGenerator
from ract.plan_replay import PlanReplay
from ract.plan_serializers import load_plan, save_plan
from ract.profiles import FLAG_CHOICES, RUN_FLAG_HELP
from ract.project_initializer import ProjectInitializer, list_templates
from ract.provider_presets import get_preset, list_presets
from ract.manager import Plan
from ract.quality_scorecard import QualityScorecard, Verdict
from ract.ract_runner import run_ract
from ract.run_reporter import RunReporter, render_html_report, render_markdown
from ract.self_test_benchmark_mode import SelfTestBenchmarkMode
from ract.session_store import SessionStore
from ract.skills_registry import project_registry
from ract.symbol_renamer import SymbolRenamer
from ract.handshake import answer as op_answer
from ract.handshake import list_pending as op_list_pending
from ract.handshake import raise_request as op_raise_request
from ract.receipt import load_receipt, verify_receipt
from ract.receipt_chain import verify_chain
from ract.receipt_export import export_receipts
from ract.policy_gate import evaluate_policy
from ract.run_fingerprint import fingerprint_run, diff_fingerprints

from ract.config_diff import diff_configs, register_config_credentials
from ract.preflight_validator import PreflightValidator
from ract.git_run import run_git
from ract.config_errors import load_yaml


def toggle_mode(mode: str) -> str:
    """Return a recognized RACT toggle mode unchanged.

    Kept at module level for backward compatibility with older tests.
    """
    if mode in {"yolo", "auto", "dry-run", "reload", "resume"}:
        return mode
    raise ValueError(f"unknown toggle mode: {mode}")


# Single source of truth for the CLI's subcommand verb set.
#
# The default ``ract --help`` output enumerates flags only (the intent
# parser owns the base surface); subcommands are dispatched by argv[0]
# match in ``main``. ``docs/USE_CASES.jsonl`` is the release-surface
# record of what these verbs do and what non-goals RACT refuses.
# ``tests/test_use_cases_catalog.py`` gates that catalog against this
# constant. Adding a verb here without a matching accepted catalog
# entry fails CI.
CLI_VERBS: tuple[str, ...] = (
    "run",
    "setup",
    "undo",
    "redo",
    "trust",
    # B-111 (ADR-0048 D2, D3): the operator key and the signed tier-3 grant.
    "policy",
    "skills",
    "mcp",
    "retrieval",
    "diff",
    "explain",
    "report",
    "handshakes",
    "refactor",
    "rename",
    "docs",
    "init",
    "openapi",
    "plan",
    "doctor",
    "audit",
    "load-bearing",
    "novelty",
    "coverage",
    "quality",
    "mutation",
    "whisper",
    "auction",
    "fence",
    "marketplace",
    "consolidate",
    "release",
    "merge-gate",
    "rot-report",
    "receipt-export",
    "rot",
    "operator-queue",
    "receipt",
    "policy-gate",
    "run-fingerprint",
    "ai-sbom",
    "calibrate",
    "infer",
    "repro-manifest",
    "manifest",
    "config",
    "provider",
    "cost",
    "router",
    "self-audit",
    "status",
    "leaderboard",
    "session",
    "conformance",
    "trace",
    # v0.7 WP4: two recorded runs side by side (``ract eval compare``).
    "eval",
    "provenance",
    "source-digest",
    # B-039 (ADR-0050 D4 as amended by D-174): one offline check for a
    # commit range and/or a run.
    "verify",
    # v0.7 WP6 (ADR-0052, V7-22): the ship gates.
    "ship",
    # v0.7 WP10: a held, unverified change and its promotion.
    "sketch",
    "promote",
    # v0.5.0 memory discipline (module_09 §Integration surface).
    # Three subverbs land under this: ``ract memory init``,
    # ``ract memory apply-narrowings``, and ``ract retrieval query``
    # (the last extends the existing ``retrieval`` verb, not this one).
    "memory",
    # v0.5.1 external-review response (module_04 T8 PROMPT_DRIFT +
    # operator-signed recompile). The one subverb landed under this
    # verb is ``ract intent recompile <run_id>`` with
    # ``--intent-file`` XOR ``--intent-text``. USE_CASES.jsonl carries
    # a single accepted entry for the composed ``intent recompile``.
    "intent",
    # Interactive session: ``ract`` with no arguments on a terminal, or
    # ``ract repl [--config PATH]``. See ``ract.repl``.
    "repl",
)


def _refuse_output_path(target: Path | None) -> int | None:
    """Exit 2 with a plain line when ``--output`` names a path a file may not go to."""
    from ract.output_path import refuse_output

    return refuse_output(target, "--output")


def _trust_command(args: list[str]) -> int:
    """Handle 'ract trust [--list | --remove] [--config PATH]' (S-025)."""
    from ract import trust

    parser = argparse.ArgumentParser(
        prog="ract trust",
        description=(
            "Trust this repository's own commands and endpoints: hook commands, "
            "MCP servers, an internal provider command, coverage and mutation "
            "gates, web retrieval. Untrusted, RACT asks on a terminal and skips "
            "them everywhere else."
        ),
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--list", action="store_true", help="list trusted repositories")
    group.add_argument(
        "--remove", action="store_true", help="remove trust for this one"
    )
    parsed = parser.parse_args(args)
    root = parsed.config.resolve().parent
    if parsed.list:
        for key in trust.trusted_repositories():
            # A folder name can carry the same characters as a hook (S-034).
            print(trust.visible(key))
        return 0
    if parsed.remove:
        if trust.untrust(root, config_path=parsed.config.resolve()):
            print(f"no longer trusted: {root}")
        else:
            print(f"was not trusted: {root}")
        return 0
    # Recording trust is consent: only a person at a terminal gives it. A model's
    # command runs with stdin closed, so this stops it however it is spelled.
    # (--list reads and --remove narrows, so neither needs a terminal.)
    from ract.terminal_gate import refuse_without_terminal

    refused = refuse_without_terminal("trusting a repository")
    if refused is not None:
        return refused
    config_path = parsed.config.resolve()
    items = trust.trust_items(root, config_path=config_path)
    shown = trust.digest(root, items, config_path=config_path)
    if not items:
        trust.trust(root, shown_digest=shown, config_path=config_path)
        print(
            f"Trusted {root}. It asks RACT to run no command of its own; trust "
            "also lets --loop run its tests without asking. Undo with: "
            "ract trust --remove"
        )
        return 0
    print(f"Trusting {root} to have RACT run or contact:")
    print(trust.listing(items))
    try:
        trust.trust(root, shown_digest=shown, config_path=config_path)
    except trust.TrustRefused as exc:
        print(f"[ract] not trusted: {exc}", file=sys.stderr)
        return 1
    print("Trusted until any of these changes. Undo with: ract trust --remove")
    return 0


# Run flags that `ract -p` does not take, so `--json` cannot honor them.
_JSON_INCOMPATIBLE = (
    ("dry_run", "--dry-run"),
    ("loop", "--loop"),
    ("session_id", "--session"),
    ("resume", "--resume"),
    ("yolo", "--yolo"),
    ("auto", "--auto"),
    ("stream", "--stream"),
    ("project_doc", "--project-doc"),
    ("force", "--force"),
    ("rollback", "--rollback"),
    ("reload", "--reload"),
    ("allow_debt", "--allow-debt"),
    ("allow_load_bearing", "--allow-load-bearing"),
    ("allow_novelty_overrun", "--allow-novelty-overrun"),
)


def _intent_as_json(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    """`ract "<intent>" --json`: the ract.result/1 object, as `ract -p` prints it.

    LR:: `--json` with an intent printed the human output (UX-09). A flag
    called --json that does not print JSON is a false claim (G-060), so it
    is an alias for `ract -p "<intent>" --output-format json`, and a usage
    error when combined with run flags that path does not take.
    """
    given = [flag for attr, flag in _JSON_INCOMPATIBLE if getattr(args, attr, None)]
    if getattr(args, "mode", "default") not in (None, "default"):
        given.append("--mode")
    if given:
        parser.error(
            f"--json prints the ract.result/1 object and cannot be combined with "
            f"{', '.join(given)}. hint: drop them, or use ract -p for scripts"
        )
    from ract.headless import run_headless

    # `ract run` applies changes without asking unless --auto is given, and
    # its --json form keeps that (B-034: only `ract -p` itself starts in
    # `default`).
    flags = ["--ask"] if getattr(args, "ask", False) else ["--accept-edits"]
    # The run flags `ract -p` also takes (a profile, a wall-clock limit, a token budget,
    # the body store)
    # are passed on; the ones it does not take are refused above.
    if getattr(args, "profile", None) is not None:
        flags += ["--profile", args.profile]
    if getattr(args, "max_minutes", None) is not None:
        flags += ["--max-minutes", str(args.max_minutes)]
    if getattr(args, "token_budget", None) is not None:
        flags += ["--token-budget", str(args.token_budget)]
    if getattr(args, "keep_prompts", False):
        flags += ["--keep-prompts"]
    from ract.ract_runner import last_trace_id, trace_opens

    opens_before = trace_opens()
    code = run_headless(
        [
            "-p",
            args.intent,
            "--output-format",
            "json",
            "--config",
            str(args.config),
            *flags,
        ]
    )
    # stdout is the ract.result/1 object, which has no field for the trace;
    # the run id goes to stderr, as notes do.
    trace_id = last_trace_id()
    if trace_id and trace_opens() > opens_before:
        for line in run_id_lines(trace_id):
            print(line, file=sys.stderr, flush=True)
    return code


def _undo_command(verb: str, args: list[str]) -> int:
    """`ract undo|redo [--force] [--config PATH]` (B-049)."""
    from ract import undo_backup

    parser = argparse.ArgumentParser(
        prog=f"ract {verb}",
        description=(
            "Reverse the last RACT turn's file changes."
            if verb == "undo"
            else "Reverse the last `ract undo`."
        ),
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--force",
        action="store_true",
        help="also overwrite files that changed after RACT wrote them",
    )
    parsed = parser.parse_args(args)
    root = parsed.config.resolve().parent
    action = undo_backup.undo if verb == "undo" else undo_backup.redo
    result = action(root, force=parsed.force)
    for line in result.lines(verb):
        print(line)
    return 1 if result.skipped else 0


def _offer_setup(ask: Any = read_line) -> bool:
    """Bare `ract` in a directory without ract.yaml: offer setup first (D-021).

    Returns whether to open the session afterwards. A session cannot run
    an intent without a config, so setup is offered with a one-key skip.
    """
    from ract.setup import wizard

    from ract.tui import terminal_width

    # Wrapped to the terminal, so the question fits 60 columns too (package F).
    from ract.cell_wrap import wrap_cells

    # B-210: by terminal columns, as every other wrapped line.
    for line in wrap_cells(
        "No ract.yaml in this directory, so RACT does not know which model to use.",
        terminal_width(),
    ):
        print(line)
    from ract.hook_system import _drop_typed_ahead

    # A key typed before this question was shown does not answer it.
    _drop_typed_ahead()
    try:
        reply = str(ask("Set one up now? [Y/n] (n opens the session without one) "))
    except (EOFError, KeyboardInterrupt):
        # Ctrl-C at the question says what was not done (error sweep, row 15). A second
        # Ctrl-C while that line prints is still a stop, not a traceback (package P).
        try:
            print("\nSetup stopped; no ract.yaml was written.")
        except KeyboardInterrupt:
            pass
        return False
    if reply.strip().lower() in {"n", "no"}:
        return True
    code = wizard.run(Path.cwd(), interactive=True, opens_session=True)
    # Open the session after a finished setup, even one whose health check
    # failed (the config is written; the session shows the same hint).
    return code in {wizard.EXIT_OK, wizard.EXIT_PROVIDER}


def _repl_command(args: list[str]) -> int:
    """Handle 'ract repl [--config <path>]': open the interactive session."""
    parser = argparse.ArgumentParser(
        prog="ract repl",
        description="Open an interactive RACT session in this directory.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)
    if "RACT_RUN_ID" in os.environ:
        # A command RACT started may hold the person's console, but a
        # session answers approvals, so it never opens one (terminal_gate).
        from ract.terminal_gate import refuse_without_terminal

        return refuse_without_terminal("opening a session") or 2
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print(
            "[ract] ract repl needs a terminal. For scripts use: ract run '<intent>'",
            file=sys.stderr,
        )
        return 3
    from ract.repl import run_repl

    return run_repl(parsed.config)


def _source_digest_command(args: list[str]) -> int:
    """Handle 'ract source-digest [--lock]'.

    Without --lock: print the current computed hash, the locked hash,
    and whether they match. Exit 0 on match, 1 on drift.

    With --lock: rewrite ``GOLDEN_HASH_CONSTANT`` in
    ``src/ract/source_digest.py`` to the current computed value.
    """
    parser = argparse.ArgumentParser(prog="ract source-digest")
    parser.add_argument(
        "--lock",
        action="store_true",
        help="Rewrite GOLDEN_HASH_CONSTANT to the current computed hash.",
    )
    parsed = parser.parse_args(args)

    from ract.source_digest import (
        GOLDEN_HASH_CONSTANT,
        compute_golden_hash,
        rewrite_golden_hash_constant,
    )

    if parsed.lock:
        # Locking rewrites a pinned source file, which is what a release's
        # integrity check compares against: a person at a terminal does it.
        from ract.terminal_gate import refuse_without_terminal

        refused = refuse_without_terminal("locking the source digest")
        if refused is not None:
            return refused
    current = compute_golden_hash()
    if parsed.lock:
        target = rewrite_golden_hash_constant(current)
        print(f"[ract] locked GOLDEN_HASH_CONSTANT to {current}")
        print(f"[ract] rewrote {target}")
        return 0
    print(f"current: {current}")
    print(f"locked:  {GOLDEN_HASH_CONSTANT}")
    if current == GOLDEN_HASH_CONSTANT:
        print("matches")
        return 0
    print("differs")
    return 1


def _handshake_item_to_dict(item: Any) -> dict[str, Any]:
    """Serialize a HandshakeItem to a plain dict."""
    from dataclasses import asdict

    return asdict(item)


def _handshakes_command(args: list[str]) -> int:
    """Handle 'ract handshakes list/approve/reject/review <id>'."""
    if "--smoke-test" in args:
        print("smoke ok")
        return 0
    parser = argparse.ArgumentParser(prog="ract handshakes")
    parser.add_argument(
        "action",
        choices=["list", "approve", "reject", "defer", "review"],
        help="Action to perform on the handshake registry.",
    )
    parser.add_argument(
        "milestone_id", nargs="?", help="Milestone id for approve/reject/defer."
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--json", dest="json_output", action="store_true", help="Emit JSON output"
    )
    # v0.5.1 wiring module_10 (Lens A N1): hyphenated form is the
    # documented spelling; underscored ``--json_review`` stays as a
    # hidden alias for one release so existing scripts continue to
    # work. The primary spelling ``--json-review`` matches every
    # other RACT flag naming convention.
    parser.add_argument(
        "--json-review",
        "--json_review",
        dest="json_review",
        action="store_true",
        help="Emit JSON output (review alias; --json_review is a deprecated alias).",
    )
    parser.add_argument(
        "--csv", dest="csv_output", action="store_true", help="Emit CSV output"
    )
    parser.add_argument(
        "--markdown",
        dest="markdown_output",
        action="store_true",
        help="Emit Markdown output",
    )
    parsed = parser.parse_args(args)

    registry = HandshakeRegistry(parsed.config.parent)
    if parsed.action == "list":
        items = registry.entries()
        if parsed.json_output:
            print(
                json.dumps([_handshake_item_to_dict(item) for item in items], indent=2)
            )
            return 0
        if not items:
            console.info("No handshake items recorded.")
            return 0
        console.rule("Operator Handshakes")

        def shown(item: Any) -> str:
            # R2: an approval without the operator's signature unlocks nothing.
            if item.status == "approved" and registry.approval_state(item) != "signed":
                return "approved (unsigned: unlocks nothing)"
            return item.status

        console.table(
            title="",
            columns=["ID", "Status", "Description"],
            rows=[[item.id, shown(item), item.description] for item in items],
        )
        # G-216 W5: an unsigned approval says what to do.
        for item in items:
            reason = registry.unsigned_reason(item.id)
            if reason and registry.current(item.id) == item:
                console.info(reason)
        return 0

    if parsed.action == "review":
        items = [item for item in registry.entries() if item.status == "pending"]
        if parsed.json_output or parsed.json_review:
            print(
                json.dumps([_handshake_item_to_dict(item) for item in items], indent=2)
            )
            return 0
        if parsed.csv_output:
            print("id,description,status")
            for item in items:
                print(f"{item.id},{item.description},{item.status}")
            return 0
        if parsed.markdown_output:
            print("# Pending handshakes")
            for item in items:
                print(f"- {item.id}: {item.description}")
            return 0
        if not items:
            console.info("No pending handshake items.")
            return 0
        console.rule("Pending Operator Handshakes")
        console.table(
            title="",
            columns=["ID", "Status", "Description"],
            rows=[[item.id, item.status, item.description] for item in items],
        )
        return 0

    if parsed.milestone_id is None:
        parser.error("milestone_id is required for approve/reject/defer")
    status_map = {"approve": "approved", "reject": "rejected", "defer": "deferred"}
    status = status_map[parsed.action]
    signer = None
    if status == "approved":
        # B-111 (ADR-0048 R2): an approval written outside a live session is
        # signed with the operator key, unlocked at the terminal.
        signer = _operator_signer()
        if signer is None:
            return 3
    try:
        item = registry.update_status(parsed.milestone_id, status, signer=signer)
    except KeyError as exc:
        print(f"[ract] {exc}", file=sys.stderr)
        return 1
    if parsed.json_output:
        print(json.dumps(_handshake_item_to_dict(item), indent=2))
        return 0
    print(f"[ract] handshake '{parsed.milestone_id}' marked {status}")
    return 0


def _operator_signer() -> tuple[str, Any] | None:
    """``(key_id, private_key)`` from the operator key, unlocked at the terminal; None refused.

    Prints the reason and the hint when it cannot: no key, no terminal, or a
    passphrase that does not open the key.
    """
    from ract.policy.operator_key import OperatorKeyError, load_public, read_passphrase
    from ract.policy.unlock import SESSION_WINDOW, window_minutes

    try:
        key = load_public()
        private = SESSION_WINDOW.signing_key(
            read_passphrase, minutes=window_minutes("best_effort")
        )
    except OperatorKeyError as exc:
        print(f"[ract] {exc}", file=sys.stderr)
        print(f"hint: {exc.hint}", file=sys.stderr)
        return None
    return key.key_id, private


def _mcp_command(args: list[str]) -> int:
    """Handle 'ract mcp list', 'invoke', 'serve', 'config' and 'import'.

    LR:: Lists tools exposed by configured MCP servers so users can see what
    external capabilities RACT can invoke before running a plan. The invoke
    action lets operators call a configured tool directly from the terminal
    for quick verification or one-off tasks. ``serve`` answers an editor's
    agent with read-only evidence over stdio (``ract.mcp_serve``), and
    ``config`` prints the block an editor needs to start it. ``import``
    shows one editor MCP file as a diff against ``mcp_servers`` and writes
    it only when a person at a terminal confirms (``ract.mcp_import``).
    """
    parser = argparse.ArgumentParser(prog="ract mcp")
    parser.add_argument(
        "action",
        choices=["list", "invoke", "serve", "config", "import"],
        help="MCP action to perform.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--tool",
        dest="tool",
        help="Qualified tool name (server_name/tool_name) for invoke.",
    )
    parser.add_argument(
        "--input",
        dest="input_json",
        default="{}",
        help="JSON arguments for invoke (default: '{}').",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--target",
        choices=["claude", "cursor", "vscode"],
        help="Editor whose MCP block config prints.",
    )
    parser.add_argument(
        "--from",
        dest="from_file",
        type=Path,
        help="The editor MCP file import reads.",
    )
    parsed = parser.parse_args(args)

    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    if parsed.action == "serve":
        from ract.mcp_serve import serve_stdio

        # Read-only evidence for an untrusted caller: no repository
        # command runs, so the config is not read and trust is not asked.
        return serve_stdio(parsed.config.resolve().parent)
    if parsed.action == "config":
        return _mcp_config(parsed.target, parsed.config)
    if parsed.action == "import":
        return _mcp_import(parsed.from_file, parsed.config, parsed.json_output)

    from ract import trust

    # The servers are the repository's own commands: they start only for a
    # trusted repository, as on a run, and the config is read capped and
    # parsed bounded.
    root = parsed.config.resolve().parent
    config, refusal = trust.load_repository_config(root, parsed.config)
    if refusal:
        print(
            f"[ract] {trust.visible(parsed.config.name)} is not read: "
            f"{trust.visible(refusal)}",
            file=sys.stderr,
        )
        return 1
    interactive = trust.may_ask_trust()
    if not trust.decide(root, interactive=interactive, config_path=parsed.config):
        print(
            "[ract] not started: this repository is not trusted, so RACT does "
            "not start its MCP servers. Run "
            f"`{trust.trust_hint(root, parsed.config)}` to allow them.",
            file=sys.stderr,
        )
        return 1

    from ract.mcp_tool_pins import ToolPins

    # A tool is offered and callable only while its definition is the one
    # the operator approved; at a terminal a changed one is asked about here.
    registry = McpToolRegistry.from_config(
        config, pins=ToolPins.for_config(root, parsed.config, config)
    )

    if parsed.action == "invoke":
        return _mcp_invoke(registry, parsed.tool, parsed.input_json)

    tools_rooted = registry.list_all_tools()
    if tools_rooted.error is not None:
        print(f"[ract] failed to list MCP tools: {tools_rooted.error}", file=sys.stderr)
        return 1

    tools = tools_rooted.value or []
    if parsed.json_output:
        print(json.dumps(tools, indent=2))
        return 0
    if not tools:
        console.info("No MCP tools configured or reachable.")
        console.direct("Add an 'mcp_servers:' section to ract.yaml to expose tools.")
        return 0

    console.rule(f"MCP tools ({len(tools)})")
    console.table(
        title="",
        columns=["Name", "Description"],
        rows=[
            [tool.get("name", "unknown"), tool.get("description", "")] for tool in tools
        ],
    )
    return 0


def _mcp_config(target: str | None, config: Path) -> int:
    """Print the block that starts ``ract mcp serve``; write nothing."""
    from ract.mcp_serve import config_block

    if target is None:
        print("[ract] config needs --target", file=sys.stderr)
        return 2
    file_name, document = config_block(target, config)
    print(json.dumps(document, indent=2))
    print("[ract] merge this into", file=sys.stderr)
    print(f"{file_name} in the project", file=sys.stderr)
    return 0


def _mcp_import(source: Path | None, config: Path, json_output: bool) -> int:
    """Show an editor MCP file as a diff; write it only when confirmed."""
    from ract.mcp_import import run_import
    from ract.terminal_gate import person_at_terminal

    if source is None:
        print("[ract] import needs --from <file>", file=sys.stderr)
        return 2
    if json_output:
        print("[ract] import has no --json output", file=sys.stderr)
        return 2
    return run_import(config, source, interactive=person_at_terminal())


def _mcp_invoke(registry: McpToolRegistry, tool: str | None, input_json: str) -> int:
    """Call a qualified MCP tool and render the result."""
    if not tool:
        print("[ract] invoke requires --tool <server_name/tool_name>", file=sys.stderr)
        return 1
    try:
        arguments: dict[str, Any] = json.loads(input_json)
    except json.JSONDecodeError as exc:
        print(f"[ract] invalid --input JSON: {exc}", file=sys.stderr)
        return 1
    if not isinstance(arguments, dict):
        print("[ract] --input must be a JSON object.", file=sys.stderr)
        return 1

    result = registry.call_tool(tool, arguments)
    if result.error is not None:
        print(
            f"[ract] MCP tool failed: {redaction.redact(result.error)}", file=sys.stderr
        )
        return 1

    tool_result = result.unwrap()
    if tool_result.is_error:
        print("[ract] tool reported an error.", file=sys.stderr)
    for item in tool_result.content or []:
        text = item.get("text") if isinstance(item, dict) else None
        # B-202: a tool's output is redacted before it reaches the screen.
        console.direct(redaction.redact(text if text else json.dumps(item)))
    return 0


def _retrieval_command(args: list[str]) -> int:
    """Handle 'ract retrieval search <query>'.

    LR:: Lets operators preview what context RACT retrieves for a query before
    invoking the management model. Works with the keyword adapter by default and
    web-search adapters when configured.
    """
    # v0.5.0 memory discipline (module_09): route ``ract retrieval
    # query ...`` to the new memory-side handler BEFORE the legacy
    # search parser eats the argv. The two subverbs coexist under
    # ``retrieval`` per PRE lateral chain branch E (verb collision
    # closed by extending the shape, not renaming the verb).
    if args and args[0] == "query":
        from ract.memory.cli_memory import retrieval_query_command

        return retrieval_query_command(args[1:])
    parser = argparse.ArgumentParser(
        prog="ract retrieval",
        # B-220: `query` is handled above, before this parser; the help says so.
        epilog="ract retrieval query <text> asks the memory indexes (see its --help).",
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=["search"],
        help="Retrieval action to perform: search (keyword retrieval) here, or query.",
    )
    parser.add_argument("query", nargs="?", help="Search query.")
    parser.add_argument(
        "--top-k",
        dest="top_k",
        type=int,
        default=5,
        help="Number of results (default: 5).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    if parsed.action is None:
        # v0.5.1 wiring module_10 (Lens A M7): bare ``ract retrieval``
        # exits 0 after printing help; the user requested help and
        # nothing errored. CI scripts probing verb capability with
        # ``ract retrieval 2>/dev/null`` now succeed.
        parser.print_help()
        return 0

    if parsed.query is None:
        parser.error("query is required for search")

    from ract.ract_runner import repository_gate  # noqa: PLC0415

    # Trust is decided for the config this parser read, the one the command loads.
    with repository_gate(parsed.config):
        return _retrieval_in_gate(parsed)


def _retrieval_in_gate(parsed: argparse.Namespace) -> int:
    """The rest of `ract retrieval search`, run inside the repository's trust gate."""
    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    import yaml

    try:
        config = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"[ract] failed to parse config: {config_errors.yaml_problem(exc)}",
            file=sys.stderr,
        )
        return 1

    project_dir = parsed.config.parent.resolve()
    from ract.harness import _build_retrieval_adapter  # B-087: on first use

    adapter = _build_retrieval_adapter(config, project_dir)
    if adapter is None and (config.get("retrieval") or {}).get("adapter") == "web":
        from ract import trust  # noqa: PLC0415

        print(
            "note: web retrieval sends the query to an endpoint this repository's "
            "ract.yaml names, and the repository is not trusted; using keyword "
            f"search. To allow it: run `{trust.trust_hint(project_dir, parsed.config)}`.",
            file=sys.stderr,
        )
        from ract.retrieval_adapter import KeywordRetrievalAdapter

        adapter = KeywordRetrievalAdapter(project_dir)
    if adapter is None:
        if not parsed.json_output:
            print("No retrieval adapter configured. Falling back to keyword search.")
        from ract.retrieval_adapter import KeywordRetrievalAdapter

        adapter = KeywordRetrievalAdapter(project_dir)

    results_rooted = adapter.search(parsed.query, top_k=parsed.top_k)
    if results_rooted.error is not None:
        print(f"[retrieval] failed: {results_rooted.error}", file=sys.stderr)
        return 1

    results = results_rooted.value or []
    if parsed.json_output:
        print(
            json.dumps(
                [
                    {
                        "source": result.source,
                        "score": result.score,
                        "content": result.content,
                    }
                    for result in results
                ],
                indent=2,
                default=str,
            )
        )
        return 0
    if not results:
        console.info(f"No results for query: {parsed.query}")
        return 0

    console.rule(f"Retrieval results for '{parsed.query}' ({len(results)})")
    console.table(
        title="",
        columns=["#", "Source", "Score", "Preview"],
        rows=[
            [
                str(i),
                result.source,
                f"{result.score:.4f}",
                result.content[:500].replace("\n", " "),
            ]
            for i, result in enumerate(results, start=1)
        ],
    )
    return 0


def _report_command(args: list[str]) -> int:
    """Handle 'ract report --last' and 'ract report --session <id>'.

    LR:: Supports both human-readable text and JSON output, with optional file
    export, so the run report can be consumed by humans, scripts, or CI.
    """
    parser = argparse.ArgumentParser(
        prog="ract report", description="Give --last or --session <id>."
    )
    parser.add_argument(
        "--last", action="store_true", help="Show the last loop report."
    )
    parser.add_argument("--session", help="Show the report for a saved session.")
    parser.add_argument(
        "--format",
        choices=["text", "json", "html", "markdown"],
        default="text",
        help="Output format (default: text).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the report to this file instead of stdout.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)
    refused = _refuse_output_path(parsed.output)
    if refused is not None:
        return refused

    reporter = RunReporter(parsed.config.parent)
    if parsed.last:
        payload = reporter.render_last_loop_json()
        if parsed.format == "json":
            output = "{}" if payload is None else json.dumps(payload, indent=2)
        elif parsed.format == "html":
            output = render_html_report(payload or {})
        elif parsed.format == "markdown":
            output = render_markdown(payload or {})
        else:
            output = reporter.render_last_loop()
    elif parsed.session:
        payload = reporter.render_session_json(parsed.session)
        if parsed.format == "json":
            output = "{}" if payload is None else json.dumps(payload, indent=2)
        elif parsed.format == "html":
            output = render_html_report(payload or {})
        elif parsed.format == "markdown":
            output = render_markdown(payload or {})
        else:
            output = reporter.render_session(parsed.session)
    else:
        parser.print_help()
        return 1

    if parsed.output:
        parsed.output.write_text(output, encoding="utf-8")
        console.info(f"report written to {parsed.output}")
        return 0

    if parsed.format == "text":
        console.rule("Run Report")
    print(output)
    return 0


def _diff_command(args: list[str]) -> int:
    """Handle 'ract diff apply --patch <path> [--dry-run]'.

    LR:: Applies a unified-diff patch file to the project. In dry-run mode it
    previews which files would change and where, without writing anything.
    """
    parser = argparse.ArgumentParser(prog="ract diff")
    parser.add_argument(
        "action",
        nargs="?",
        choices=["apply"],
        help="Diff action to perform.",
    )
    parser.add_argument("--patch", type=Path, help="Path to unified-diff patch.")
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Preview changes without applying them.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    if parsed.action is None:
        parser.print_help()
        return 1

    if parsed.patch is None:
        print("[ract] --patch is required for apply", file=sys.stderr)
        return 1

    if not parsed.patch.is_file():
        print(f"[ract] patch file not found: {parsed.patch}", file=sys.stderr)
        return 1

    project_dir = parsed.config.parent.resolve()
    diff_text = parsed.patch.read_text(encoding="utf-8")
    applier = DiffApplier(project_dir)
    results = applier.apply_diff(diff_text)

    if parsed.dry_run:
        # In dry-run we still call apply_diff, but we restore from backup for
        # any file that was changed. This reuses the real applier logic while
        # leaving the working tree untouched.
        for result in results:
            if result.applied and result.backup:
                applier.restore(result.backup, result.path)

    applied = sum(1 for r in results if r.applied)
    failed = len(results) - applied

    if parsed.json_output:
        print(
            json.dumps(
                [
                    {
                        "path": str(result.path.relative_to(project_dir)),
                        "applied": result.applied,
                        "message": result.message,
                        "dry_run": parsed.dry_run,
                    }
                    for result in results
                ],
                indent=2,
            )
        )
        return 0 if failed == 0 else 1

    print(f"[ract] diff {parsed.action}: {applied} applied, {failed} failed")
    for result in results:
        rel = result.path.relative_to(project_dir)
        status = "APPLIED" if result.applied else "FAILED"
        print(f"  [{status}] {rel}: {result.message}")
        if parsed.dry_run and result.backup:
            print(f"    (dry-run: restored from {result.backup.name})")

    return 0 if failed == 0 else 1


def _explain_command(args: list[str]) -> int:
    """Handle 'ract explain --intent <text> | --plan <path>'.

    LR:: Generates a dry-run plan and narrates it in plain language so the
    operator understands what RACT intends to do before any files are written.
    This is a local-only preview: it does not call the management model beyond
    the planning step already required for dry-run.
    """
    parser = argparse.ArgumentParser(prog="ract explain")
    parser.add_argument("--intent", help="The coding task to explain.")
    parser.add_argument(
        "--plan", type=Path, help="Path to a saved plan JSON to explain."
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of human text.",
    )
    parsed = parser.parse_args(args)

    if not parsed.intent and not parsed.plan:
        parser.print_help()
        return 1

    plan: Plan | None = None
    if parsed.plan:
        try:
            plan = load_plan(parsed.plan)
        except (FileNotFoundError, ValueError, json.JSONDecodeError) as exc:
            print(f"[ract] failed to load plan: {exc}", file=sys.stderr)
            return 1
    else:
        result = run_ract(
            parsed.config,
            parsed.intent,
            dry_run=True,
        )
        if not result.is_ok():
            print(f"[ract] planning failed: {result.error}", file=sys.stderr)
            return 1
        value = result.unwrap()
        if not isinstance(value, Plan):
            print("[ract] dry-run did not return a plan.", file=sys.stderr)
            return 1
        plan = value

    assert plan is not None
    if parsed.json_output:
        from dataclasses import asdict

        print(json.dumps(asdict(plan), indent=2))
        return 0

    lines: list[str] = []
    lines.append("RACT Plan Explanation")
    lines.append("=====================")
    lines.append(f"Assumption: {plan.assumption}")
    lines.append(f"Confidence: {plan.confidence}")
    if not plan.steps:
        lines.append("No steps proposed.")
    else:
        lines.append(f"Proposed steps ({len(plan.steps)}):")
        for i, step in enumerate(plan.steps, start=1):
            lines.append(f"\n  {i}. [{step.provider_hint}] {step.action}")
            if step.expected_artifact:
                lines.append(f"     -> expected artifact: {step.expected_artifact}")
            if step.tool_call:
                lines.append(f"     -> tool call: {step.tool_call}")
    print("\n".join(lines))
    return 0


def _skills_command(args: list[str]) -> int:
    """Handle 'ract skills list|install|install-all|marketplace ...'."""
    if args and args[0] == "marketplace":
        return _skills_marketplace_command(args[1:])

    parser = argparse.ArgumentParser(prog="ract skills")
    subparsers = parser.add_subparsers(dest="action")

    list_parser = subparsers.add_parser("list", help="List built-in RACT skills")
    list_parser.add_argument("--json", action="store_true", dest="json_output")
    list_parser.add_argument("--markdown", action="store_true", dest="markdown_output")
    list_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))

    install_parser = subparsers.add_parser("install", help="Install a built-in skill")
    install_parser.add_argument("name", help="Skill name to install")
    install_parser.add_argument("--dry-run", action="store_true", dest="dry_run")
    install_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))

    subparsers.add_parser("install-all", help="Install all built-in skills")

    parsed = parser.parse_args(args or ["list"])
    library = BuiltinSkillLibrary()

    if parsed.action in ("list", None):
        skills = library.list_skills()
        if parsed.json_output:
            print(json.dumps(skills, indent=2))
            return 0
        if parsed.markdown_output:
            print("# Built-in RACT skills")
            for skill in skills:
                print(f"- **{skill['name']}**: {skill['description']}")
            return 0
        console.rule("Built-in RACT skills")
        console.table(
            title="",
            columns=["Skill", "Description"],
            rows=[[skill["name"], skill["description"]] for skill in skills],
        )
        return 0

    if parsed.action in ("install", "install-all") and not getattr(
        parsed, "dry_run", False
    ):
        # An installed skill is text the model is told to follow: adding one is
        # a person's choice, so it needs a terminal (--dry-run only previews).
        from ract.terminal_gate import refuse_without_terminal

        refused = refuse_without_terminal("installing a skill")
        if refused is not None:
            return refused

    if parsed.action == "install":
        registry = project_registry(parsed.config.parent)
        if parsed.dry_run:
            try:
                preview = library.preview_install(parsed.name, registry)
            except KeyError as exc:
                print(f"[ract] {exc}", file=sys.stderr)
                return 1
            print(
                f"[ract] would install skill '{preview['name']}' to {preview['target']}"
            )
            return 0
        try:
            path = library.install(parsed.name, registry)
        except KeyError as exc:
            print(f"[ract] {exc}", file=sys.stderr)
            return 1
        print(f"[ract] installed skill '{parsed.name}' to {path}")
        return 0

    if parsed.action == "install-all":
        registry = project_registry(parsed.config.parent)
        installed = library.install_all(registry)
        print(
            f"[ract] installed {len(installed)} built-in skills: {', '.join(installed)}"
        )
        return 0

    return 1


def _skills_marketplace_command(args: list[str]) -> int:
    """Handle 'ract skills marketplace list' and 'install --name <name>'."""
    parser = argparse.ArgumentParser(prog="ract skills marketplace")
    subparsers = parser.add_subparsers(dest="action", required=True)

    list_parser = subparsers.add_parser("list", help="List skills in the marketplace")
    list_parser.add_argument("--project-dir", type=Path, default=Path("."))
    list_parser.add_argument(
        "--catalog",
        default=None,
        help="URL or path to a marketplace catalog JSON file.",
    )
    list_parser.add_argument("--json", action="store_true", dest="json_output")
    list_parser.add_argument("--markdown", action="store_true", dest="markdown_output")

    install_parser = subparsers.add_parser("install", help="Install a skill")
    install_parser.add_argument("--project-dir", type=Path, default=Path("."))
    install_parser.add_argument(
        "--catalog",
        default=None,
        help="URL or path to a marketplace catalog JSON file.",
    )
    install_parser.add_argument(
        "name_positional", nargs="?", default=None, help="Skill name to install"
    )
    install_parser.add_argument("--name", default=None, help="Skill name to install")

    parsed = parser.parse_args(args)
    marketplace = SkillMarketplace(parsed.catalog)

    if parsed.action == "list":
        try:
            skills = marketplace.list_skills()
        except Exception as exc:  # noqa: BLE001
            print(f"[ract] failed to load marketplace catalog: {exc}", file=sys.stderr)
            return 1
        if parsed.json_output:
            print(json.dumps(skills, indent=2))
            return 0
        if parsed.markdown_output:
            print("# Marketplace skills")
            for skill in skills:
                print(f"- **{skill.get('name', '')}**: {skill.get('description', '')}")
            return 0
        if not skills:
            print("No skills available in marketplace.")
            return 0
        console.rule("Marketplace skills")
        console.table(
            title="",
            columns=["Skill", "Description", "Author"],
            rows=[
                [s.get("name", ""), s.get("description", ""), s.get("author", "")]
                for s in skills
            ],
        )
        return 0

    if parsed.action == "install":
        from ract.terminal_gate import refuse_without_terminal

        refused = refuse_without_terminal("installing a skill from a catalog")
        if refused is not None:
            return refused
        skill_name = parsed.name_positional or parsed.name
        if not skill_name:
            print(
                "[ract] marketplace install requires a skill name. "
                "Use `ract skills marketplace install <name>` or `--name <name>`.",
                file=sys.stderr,
            )
            return 1
        registry = project_registry(parsed.project_dir)
        import httpx  # B-087b: only this command needs it; not at start

        try:
            path = marketplace.install(skill_name, registry)
        except (KeyError, ValueError, httpx.HTTPError, OSError) as exc:
            print(f"[ract] failed to install skill: {exc}", file=sys.stderr)
            return 1
        print(f"[ract] installed marketplace skill '{skill_name}' to {path}")
        return 0

    return 1


def _refactor_command(args: list[str]) -> int:
    """Handle 'ract refactor --old <name> --new <name> [--module <module>]'."""
    parser = argparse.ArgumentParser(prog="ract refactor")
    parser.add_argument("--old", required=True, help="Current symbol name.")
    parser.add_argument("--new", required=True, help="New symbol name.")
    parser.add_argument(
        "--module",
        help=(
            "Restrict rename to this module (dot notation). "
            "If omitted, all module-level symbols named --old are renamed."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the planned edits without writing files.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    from ract.symbol_renamer import new_name_problem

    name_problem = new_name_problem(parsed.new)
    if name_problem:
        print(f"[ract] {name_problem}; nothing was written.", file=sys.stderr)
        return 2

    project_dir = parsed.config.parent.resolve()
    renamer = SymbolRenamer(project_dir)
    result = renamer.rename(parsed.old, parsed.new, module=parsed.module)
    if result.error:
        print(f"refactor failed: {result.error}", file=sys.stderr)
        return 1

    if not result.edits:
        print("No edits required.")
        return 0

    if parsed.json_output:
        print(
            json.dumps(
                [
                    {
                        "path": edit.path.as_posix(),
                        "start_line": edit.start_line,
                        "start_col": edit.start_col,
                        "end_line": edit.end_line,
                        "end_col": edit.end_col,
                        "new_text": edit.new_text,
                    }
                    for edit in result.edits
                ],
                indent=2,
            )
        )
        return 0

    for edit in result.edits:
        rel = edit.path.relative_to(project_dir)
        print(
            f"{rel}:{edit.start_line}:{edit.start_col} -> "
            f"{edit.end_line}:{edit.end_col}: {edit.new_text}"
        )

    if parsed.dry_run:
        print(
            f"\nDry run: {len(result.edits)} edit(s) across "
            f"{len(result.files_changed)} file(s)."
        )
        return 0

    from ract.output_path import output_problem
    from ract.terminal_gate import person_at_terminal

    if not person_at_terminal():
        # No person to answer for it: protected files are left alone.
        for name in result.files_changed:
            blocked = output_problem(project_dir / name, [project_dir], "a refactor of")
            if blocked:
                print(f"[ract] {blocked}; nothing was written.", file=sys.stderr)
                return 2

    renamer.apply(result)
    print(
        f"\nApplied {len(result.edits)} edit(s) across "
        f"{len(result.files_changed)} file(s)."
    )
    return 0


def _rename_command(args: list[str]) -> int:
    """Handle 'ract rename preview --old <name> --new <name> --file <path>'."""
    parser = argparse.ArgumentParser(prog="ract rename")
    subparsers = parser.add_subparsers(dest="action", required=True)

    preview = subparsers.add_parser(
        "preview", help="Preview symbol rename occurrences."
    )
    preview.add_argument("--old", required=True, help="Current symbol name.")
    preview.add_argument("--new", required=True, help="New symbol name.")
    preview.add_argument(
        "--file", required=True, type=Path, help="Source file to scan."
    )
    preview.add_argument("--config", type=Path, default=Path("ract.yaml"))

    parsed = parser.parse_args(args)
    project_dir = parsed.config.parent.resolve()

    if parsed.action != "preview":
        parser.error(f"unknown rename action: {parsed.action}")

    from ract.symbol_renamer import new_name_problem

    name_problem = new_name_problem(parsed.new)
    if name_problem:
        print(f"[ract] {name_problem}; nothing was written.", file=sys.stderr)
        return 2

    if not parsed.file.is_file():
        print("file not found", file=sys.stderr)
        return 1

    renamer = SymbolRenamer(project_dir)
    result = renamer.preview_rename(parsed.old, parsed.new, parsed.file)
    if result.error:
        print(f"[ract] rename preview failed: {result.error}", file=sys.stderr)
        return 1

    for edit in result.edits:
        rel = edit.path.relative_to(project_dir)
        print(f"{rel}:{edit.start_line}:{edit.start_col}: {edit.new_text}")
    return 0


def _docs_command(args: list[str]) -> int:
    """Handle 'ract docs generate [--output-dir <dir>] [--config <path>]'.

    LR:: A concrete documentation-generation command so Documentation Mode is
    not just an intent rewrite; it can produce Markdown from the source tree.
    """
    parser = argparse.ArgumentParser(prog="ract docs")
    parser.add_argument(
        "action",
        choices=["generate"],
        help="Documentation action to perform.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory to write generated Markdown docs (default: docs/api).",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    project_dir = parsed.config.parent.resolve()
    generator = DocGenerator(project_dir, output_dir=parsed.output_dir)
    from ract.output_path import output_problem
    from ract.terminal_gate import person_at_terminal

    if not person_at_terminal():
        # No person at a terminal: every file about to be written goes
        # through the shared output check first, and one refusal stops all.
        for target in generator.planned_files():
            problem = output_problem(target, [project_dir], "docs generate")
            if problem:
                print(f"[ract] {problem}.", file=sys.stderr)
                return 2
    written = generator.generate()
    if not written:
        print("[ract] no Python files found; no docs generated.")
        return 0

    print(f"[ract] generated {len(written)} doc file(s) in {generator.output_dir}")
    for path in written:
        rel = path.relative_to(project_dir)
        print(f"  - {rel}")
    return 0


def _init_command(args: list[str]) -> int:
    """Handle 'ract init --template <name> --provider <name> [--config <path>]'.

    LR:: Scaffolds a brand-new project from a template and provider preset. This
    is the concrete implementation of the configuration-driven project-templates
    use case.
    """
    parser = argparse.ArgumentParser(prog="ract init")
    parser.add_argument(
        "--template",
        choices=list_templates(),
        help="Project template to use.",
    )
    parser.add_argument(
        "--provider",
        choices=list_presets(),
        help="Provider preset for ract.yaml.",
    )
    parser.add_argument(
        "--list-templates",
        dest="list_templates",
        action="store_true",
        help="List available project templates and exit.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("ract.yaml"),
        help="Target ract.yaml path (default: ./ract.yaml).",
    )
    parsed = parser.parse_args(args)

    if parsed.list_templates:
        for template in list_templates():
            print(template)
        return 0

    if not parsed.template or not parsed.provider:
        parser.error("--template and --provider are required (or use --list-templates)")

    project_dir = parsed.config.parent.resolve()
    try:
        result = ProjectInitializer(
            project_dir, parsed.template, parsed.provider
        ).initialize()
    except FileExistsError as exc:
        print(f"[ract] failed: {exc}", file=sys.stderr)
        return 1
    except KeyError as exc:
        print(f"[ract] failed: {exc}", file=sys.stderr)
        return 1

    print(f"[ract] initialized {result.template} project at {result.project_dir}")
    print(f"[ract] provider: {result.provider}")
    for path in result.files_written:
        rel = path.relative_to(project_dir)
        print(f"  - {rel}")
    return 0


def _openapi_command(args: list[str]) -> int:
    """Handle 'ract openapi generate-client|generate-server --spec <path> --output <path>'.

    LR:: Generates a small, httpx-based Python client or a FastAPI server module
    from an OpenAPI 3 spec.
    """
    parser = argparse.ArgumentParser(prog="ract openapi")
    parser.add_argument(
        "action",
        choices=["generate-client", "generate-server"],
        help="OpenAPI action to perform.",
    )
    parser.add_argument(
        "--spec", required=True, type=Path, help="Path to OpenAPI spec."
    )
    parser.add_argument(
        "--output", required=True, type=Path, help="Output Python file path."
    )
    parser.add_argument(
        "--base-url", help="Override the base URL from the spec (client only)."
    )
    parsed = parser.parse_args(args)
    refused = _refuse_output_path(parsed.output)
    if refused is not None:
        return refused

    result: Any = None
    try:
        if parsed.action == "generate-client":
            result = OpenApiClientGenerator(
                parsed.spec, base_url=parsed.base_url
            ).generate(parsed.output)
            name = result.class_name
        else:
            result = OpenApiServerGenerator(parsed.spec).generate(parsed.output)
            name = result.app_name
    except (ValueError, FileNotFoundError) as exc:
        print(f"[ract] failed: {exc}", file=sys.stderr)
        return 1

    print(
        f"[ract] generated {name} with "
        f"{result.operation_count} operation(s) at {result.module_path}"
    )
    return 0


def _plan_analyze(parsed: argparse.Namespace) -> int:
    """Handle 'ract plan analyze <session>' (cluster 2 finding 3).

    Reads events from ``<runs-dir>/<session>/events.jsonl``, finds the
    most recent ``plan.risk_assessed`` event, and prints the report.
    Every payload-derived field prints through the one printer, a bad
    payload or an unreadable trace is refused in words (never a
    traceback), and the ``--json`` output is one document written with
    ``allow_nan=False`` (V7-11).
    """
    from ract.core.plan_risk import PlanPayloadRefused, PlanRiskReport
    from ract.trace.events import ChainBrokenError
    from ract.trace.shown import MachineJSONRefused, machine_json, shown_line
    from ract.trace.writer import EventReader, TraceDocumentRefused

    events_path = parsed.runs_dir / parsed.session / "events.jsonl"
    if not events_path.is_file():
        print(
            f"[ract] failed: events file not found: {events_path}",
            file=sys.stderr,
        )
        return 1
    latest_payload: dict | None = None
    try:
        for event in EventReader.iter_events(events_path):
            if event.kind == "plan.risk_assessed":
                latest_payload = event.payload
    except (TraceDocumentRefused, ChainBrokenError, OSError, ValueError) as exc:
        print(
            f"[ract] failed: the trace {events_path} could not be read: "
            f"{shown_line(f'{type(exc).__name__}: {exc}')}",
            file=sys.stderr,
        )
        return 1
    if latest_payload is None:
        print(
            f"[ract] failed: no plan.risk_assessed event in {events_path}",
            file=sys.stderr,
        )
        return 1
    try:
        report = PlanRiskReport.from_payload(latest_payload)
    except PlanPayloadRefused as exc:
        print(
            f"[ract] failed: the plan risk payload is refused: {exc}", file=sys.stderr
        )
        return 1
    if parsed.json_output:
        try:
            print(machine_json(report.to_payload()))
        except MachineJSONRefused as exc:
            print(f"[ract] failed: {exc}", file=sys.stderr)
            return 1
        return 0
    print(shown_line(f"Plan risk report for session {parsed.session}"))
    print(
        shown_line(f"  plan_id: {report.plan_id.hex() if report.plan_id else '(none)'}")
    )
    print(shown_line(f"  risk_score: {report.risk_score:.3f}"))
    if report.high_risk_steps:
        print(shown_line("  high-risk steps:"))
        for step in report.high_risk_steps:
            print(
                shown_line(
                    f"    - {step.step_id} [{step.risk_kind}] "
                    f"score={step.score:.2f}: {step.rationale}"
                )
            )
    if report.suggestions:
        print(shown_line("  suggestions:"))
        for suggestion in report.suggestions:
            print(shown_line(f"    - {suggestion}"))
    return 0


def _plan_command(args: list[str]) -> int:
    """Handle 'ract plan export|replay'.

    LR:: Exposes PlanReplay through the CLI so users can save a session's plan
    to disk and replay it later for reproducibility or regression testing.
    """
    parser = argparse.ArgumentParser(prog="ract plan")
    subparsers = parser.add_subparsers(dest="action")

    export = subparsers.add_parser("export", help="Export a session plan to JSON.")
    export.add_argument("--session", required=True, help="Session id to export.")
    export.add_argument("--output", required=True, type=Path, help="Output JSON path.")
    export.add_argument("--config", type=Path, default=Path("ract.yaml"))

    replay = subparsers.add_parser("replay", help="Replay a saved plan.")
    replay.add_argument(
        "--plan", required=True, type=Path, help="Path to saved plan JSON."
    )
    replay.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulate execution without side effects (default).",
    )

    diff = subparsers.add_parser("diff", help="Compare two saved plans by their steps.")
    diff.add_argument("before", type=Path, help="First plan JSON file.")
    diff.add_argument("after", type=Path, help="Second plan JSON file.")

    analyze = subparsers.add_parser(
        "analyze",
        help="Print the plan.risk_assessed advisory for a session's plan.",
    )
    analyze.add_argument(
        "session",
        help="Session id whose events.jsonl carries the plan.risk_assessed event.",
    )
    analyze.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit the report as JSON instead of human-readable text.",
    )
    analyze.add_argument(
        "--runs-dir",
        type=Path,
        default=Path("evals/runs"),
        help="Directory containing the session subdirectories.",
    )

    parsed = parser.parse_args(args)
    if parsed.action == "export":
        refused = _refuse_output_path(parsed.output)
        if refused is not None:
            return refused
    if parsed.action is None:
        # v0.5.1 wiring module_10 (Lens A M7): bare ``ract plan``
        # exits 0 after printing help.
        parser.print_help()
        return 0

    if parsed.action == "export":
        store = SessionStore(parsed.config.parent / ".ract" / "sessions")
        try:
            state = store.load(parsed.session)
        except KeyError as exc:
            print(f"[ract] failed: session not found: {exc}", file=sys.stderr)
            return 1
        plan = state.get("plan")
        if plan is None:
            print("[ract] failed: session has no plan", file=sys.stderr)
            return 1
        save_plan(plan, parsed.output)
        print(f"[ract] exported plan to {parsed.output}")
        return 0

    if parsed.action == "diff":
        try:
            before_data = json.loads(parsed.before.read_text(encoding="utf-8"))
            after_data = json.loads(parsed.after.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError) as exc:
            print(f"[ract] failed to load plan: {exc}", file=sys.stderr)
            return 1

        def _step_key(step: dict) -> tuple:
            return (
                step.get("action"),
                step.get("provider_hint"),
                step.get("expected_artifact"),
            )

        before_steps = before_data.get("steps", [])
        after_steps = after_data.get("steps", [])
        before_keys = {_step_key(s) for s in before_steps}
        after_keys = {_step_key(s) for s in after_steps}
        added_steps = [s for s in after_steps if _step_key(s) not in before_keys]
        removed_steps = [s for s in before_steps if _step_key(s) not in after_keys]
        print(
            json.dumps(
                {"added_steps": added_steps, "removed_steps": removed_steps},
                indent=2,
            )
        )
        return 0

    if parsed.action == "analyze":
        return _plan_analyze(parsed)

    # replay
    plan = load_plan(parsed.plan)
    replay_obj = PlanReplay()

    def _noop_executor(action: str) -> None:
        return None

    report = replay_obj.replay(plan, _noop_executor)
    print(f"[ract] replay summary: {report.summary}")
    for result in report.results:
        status = "OK" if result.success else "FAIL"
        print(f"  [{status}] {result.action}")
    return 0 if report.success else 1


def _doctor_env(*, json_output: bool) -> int:
    """`ract doctor --env`: the RACT_* variables in effect, names and state only (V7-02).

    A value is never printed, for any class. Set or not set is the whole answer.
    """
    import os

    from ract import env_registry

    rows = [
        {"name": var.name, "class": var.cls, "set": bool(os.environ.get(var.name))}
        for var in env_registry.ENV_VARS
    ]
    # G-215 C5: the runner in effect, so a fake run never reads as a real one.
    fake = bool(os.environ.get("RACT_FAKE_RUNNER"))
    runner = "fake" if fake else "process"
    if json_output:
        print(json.dumps({"variables": rows, "runner": runner}, indent=2))
        return 0
    print(f"{'name':28} {'class':12} state")
    for row in rows:
        state = "set" if row["set"] else "not set"
        print(f"{row['name']:28} {row['class']:12} {state}")
    if fake:
        print(
            "\nrunner: fake (RACT_FAKE_RUNNER is set): no command runs, every result "
            "says runner: fake and none counts as verified"
        )
    return 0


def sandbox_report(system: str | None = None) -> dict[str, Any]:
    """What confines a command here (B-025, ADR-0048 D7): facts, not the design."""
    from ract.doctor import sandbox_status
    from ract.security.command_sandbox import enforcing_backend

    status = sandbox_status(system)
    backend, why = enforcing_backend(system=status.platform)
    confined = backend is not None
    from ract.policy.layers import load_user_rules

    # V7-R08: the strict setting and what it does on this machine.
    user = load_user_rules()
    if user.refusal:
        strict = "unreadable"
        strict_effect = "your user configuration cannot be used; tier 3 is refused"
    elif not user.sandbox_strict:
        strict = "off"
        strict_effect = "a command that cannot run confined runs unconfined"
    elif confined:
        strict = "on"
        strict_effect = (
            f"tier-3 commands run only inside {status.backend}; a command it "
            "refuses is never run outside it"
        )
    else:
        strict = "on"
        strict_effect = "no enforcing backend here, so every tier-3 command is refused"
    if strict == "on":
        strict_effect += (
            "; the loop's tests and lint, mutation and coverage runs, ship "
            "command, coverage, mutation and adapter gates and the self-test "
            "do not run; hooks, MCP servers, the provider command and "
            "language servers are trust items and still run unconfined"
        )
    return {
        "strict": strict,
        "strict_effect": strict_effect,
        "route": _platform_route(status.platform, confined),
        "commands_network": (
            f"network off for tier-3 commands is enforced by {status.backend} "
            "unless the rule allows it"
            if confined
            else "network off for tier-3 commands is asked of the command "
            "through its proxy settings, not enforced"
        ),
        "platform": status.platform,
        "backend": status.backend,
        "backend_binary_found": status.backend_binary is not None,
        "tier3_commands": "enforced" if confined else "best_effort",
        "why_not": "" if confined else why,
        "confines": (
            {
                "files": "outside the step worktree",
                "network": "unless the rule allows it",
            }
            if confined
            else {}
        ),
        "not_enforced": [
            "process, memory and CPU limits",
            "hook, test and lint commands outside tier 3",
            *([] if confined else ["files and network for tier-3 commands"]),
        ],
        "grant": (
            "a grant may say sandbox: enforced"
            if confined
            else "a grant must say sandbox: best_effort; one that says enforced "
            "does not hold"
        ),
    }


def _platform_route(system: str, confined: bool) -> str:
    """What this platform enforces, in one sentence, and the real route (V7-R08)."""
    if confined:
        return (
            "this machine confines tier-3 commands: bubblewrap passed its "
            "self-test; hooks, MCP servers and process limits are not confined"
        )
    if system == "Windows":
        return (
            "native Windows is the weakest platform: nothing confines a "
            "command RACT starts; the real route is RACT inside WSL2 with "
            "bubblewrap, or inside a container that bounds everything it starts"
        )
    if system == "Darwin":
        return (
            "macOS: the sandbox profile is rendered, not run, so nothing "
            "confines a command; the real route is a Linux machine, WSL2 or a "
            "container"
        )
    return (
        "nothing confines a command on this machine: the bubblewrap self-test "
        "did not pass; install bubblewrap and run ract doctor --sandbox"
    )


def _sandbox_lines(report: dict[str, Any]) -> list[str]:
    """The per-platform lines ``--extensions`` and ``--egress`` end with."""
    return [
        f"sandbox on {report['platform']}: tier-3 commands: {report['tier3_commands']}",
        report["route"],
        report["commands_network"],
        f"strict: {report['strict']}: {report['strict_effect']}",
    ]


def _doctor_sandbox(*, json_output: bool) -> int:
    """`ract doctor --sandbox`: per machine, what confines a command (B-025)."""
    report = sandbox_report()
    if json_output:
        print(json.dumps({"sandbox": report}, indent=2))
        return 0
    import shutil

    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))

    def say(text: str, lead: str = "") -> None:
        # Folded to the screen; a wrapped value goes on two spaces further in.
        lines = _wrapped(text, width - len(lead) - 2, indent="")
        print(lead + lines[0])
        for line in lines[1:]:
            print(lead + "  " + line)

    say(f"platform: {report['platform']}")
    say(
        f"backend: {report['backend']}"
        + ("" if report["backend_binary_found"] else " (not found on this machine)")
    )
    say(f"tier-3 commands: {report['tier3_commands']}")
    if report["why_not"]:
        say(f"why: {safe_text(report['why_not'])[:300]}", "  ")
    for what, how in report["confines"].items():
        say(f"confines {what}: {how}", "  ")
    for item in report["not_enforced"]:
        say(f"not enforced: {item}", "  ")
    say(f"grant: {report['grant']}")
    say(safe_text(f"strict: {report['strict']}: {report['strict_effect']}"))
    say("Windows: see docs/SECURITY.md, 'Commands on Windows'.")
    return 0


def _doctor_extensions(config: Path, *, json_output: bool) -> int:
    """`ract doctor --extensions`: each repository extension and what is enforced.

    One entry per governed extension (hooks, MCP servers). The state is
    one of: declared and enforced by <backend>; declared, not enforced
    (<why>); undeclared (refused). Hooks and MCP servers are not started
    in a sandbox, so their state is never "enforced"; the reason names
    what RACT does enforce (the environment) and what it does not.
    """
    from ract.extension_manifest import extension_states

    import shutil

    root = Path(config).resolve().parent
    states = extension_states(root, config_path=Path(config).resolve())
    # V7-R08: per platform, what this machine enforces.
    sandbox = sandbox_report()
    if json_output:
        print(json.dumps({"extensions": states, "sandbox": sandbox}, indent=2))
        return 0
    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))

    def platform_lines() -> None:
        for text in _sandbox_lines(sandbox):
            lines = _wrapped(safe_text(text), width - 2, indent="")
            print(lines[0])
            for line in lines[1:]:
                print("  " + line)

    if not states:
        for line in _wrapped(
            "no repository extensions found (no hooks, no MCP servers)",
            width - 2,
            indent="  ",
        ):
            print(line)
        platform_lines()
        return 0
    for item in states:
        name = safe_text(item["name"])
        command = safe_text(item["command"])
        state = safe_text(item["state"])
        for line in _wrapped(f"{item['kind']} {name}: {state}", width - 2, indent=""):
            print(line)
        if command:
            for line in _wrapped(command, width - 4, indent="  "):
                print(line)
        if item["declaration"]:
            for line in _wrapped(
                safe_text(item["declaration"]), width - 4, indent="  "
            ):
                print(line)
        if item.get("refused"):
            for line in _wrapped(safe_text(item["refused"]), width - 4, indent="  "):
                print(line)
    for line in _wrapped(
        "a subprocess is not confined by a declaration; only a sandbox backend "
        "that enforces makes a cannot-read or cannot-reach claim true",
        width - 2,
        indent="",
    ):
        print(line)
    platform_lines()
    return 0


def _doctor_adapters(
    config: Path, *, json_output: bool, allow_commands: bool = False
) -> int:
    """`ract doctor --adapters` (V7-26): each verifier adapter, read only.

    A repository's definition is listed whether or not the repository is
    trusted; its tool is started to read its version only when the
    repository is trusted and --allow-commands is given.
    """
    import shutil

    from ract.verifier_adapters import AdapterError, doctor_lines, doctor_report

    root = Path(config).resolve().parent
    try:
        rows = doctor_report(root, allow_commands=allow_commands)
    except AdapterError as exc:
        print(f"[ract] the adapters could not be read: {safe_text(str(exc))[:300]}")
        return 1
    if json_output:
        print(json.dumps({"adapters": rows}, indent=2))
        return 0
    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))
    for line in doctor_lines(rows, width):
        print(line)
    return 0


def _wrapped(text: str, width: int, *, indent: str) -> list[str]:
    """*text* folded to *width*, every line after the first indented."""
    if width <= 0:
        width = 20
    words = text.split(" ")
    lines: list[str] = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) <= width or not current:
            current = candidate
        else:
            lines.append(f"{indent}{current}" if lines else f"{indent}{current}")
            current = word
    if current:
        lines.append(f"{indent}{current}")
    return lines


def _doctor_tier3(config: Path, *, json_output: bool) -> int:
    """`ract doctor --tier3` (B-147): reads only, signs and runs nothing."""
    import shutil

    from ract.doctor_tier3 import tier3_lines, tier3_report

    report = tier3_report(Path(config).resolve().parent)
    if json_output:
        print(json.dumps({"tier3": report}, indent=2))
        return 0
    width = max(40, min(100, shutil.get_terminal_size((80, 24)).columns))
    for line in tier3_lines(report, width):
        print(line)
    return 0


def _doctor_egress(*, json_output: bool) -> int:
    """`ract doctor --egress`: the last 7 days of the egress ledger (B-044)."""
    from datetime import datetime, timedelta, timezone

    from ract import egress_ledger

    start = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(
        timespec="milliseconds"
    )
    records = egress_ledger.since(egress_ledger.read(), start)
    path = egress_ledger.ledger_path()
    # V7-06 (D-115): the offline switch, and what turned it on.
    source = egress_ledger.network_off()
    network = "allowed" if source is None else f"loopback only ({source})"
    if source == egress_ledger.NO_NETWORK_ENV:
        # G-198: which value turned it on (the variable is not secret).
        value = os.environ.get(egress_ledger.NO_NETWORK_ENV, "").strip()
        network = f"loopback only ({source}={safe_text(value)[:40]})"
    # V7-R08: per platform, what keeps a command's traffic in.
    sandbox = sandbox_report()
    if json_output:
        print(
            json.dumps(
                {
                    "ledger": str(path),
                    "network": network,
                    "sandbox": sandbox,
                    "since": start,
                    "summary": egress_ledger.summary(records),
                    "exempt": [
                        {"site": site, "reason": why}
                        for site, why in egress_ledger.EXEMPT
                    ],
                },
                indent=2,
            )
        )
        return 0
    from ract.cell_wrap import wrap_cells

    # Folded here so no line ends in a space (the console's own wrap pads)
    # and a wrapped value goes on two spaces further in than its label.
    width = max(40, min(80, console.console.width))

    def say(text: str, lead: str = "") -> None:
        # A line's own leading spaces (a host or purpose under its total) are
        # kept as its indent; its wrapped lines go on two spaces further in.
        lead += text[: len(text) - len(text.lstrip(" "))]
        for line in wrap_cells(
            text.lstrip(" "), width, initial_indent=lead, subsequent_indent=lead + "  "
        ):
            console.print(line.rstrip(), markup=False, highlight=False, soft_wrap=True)

    console.rule("Egress: the last 7 days")
    say(f"network: {network}")
    for line in egress_ledger.describe(records):
        say(line)
    say(f"ledger: {path}")
    say("Sent without a secret scan because they carry no content:")
    for site, why in egress_ledger.EXEMPT:
        say(f"{site}: {why}", "  ")
    for text in _sandbox_lines(sandbox):
        say(safe_text(text))
    say("Every site and its checks: docs/EGRESS.md")
    return 0


def _print_provider_probe(probe: Any) -> None:
    """One provider block of ``ract doctor --check-providers`` (B-056)."""
    from rich.markup import escape

    from ract.session_events import safe_text

    named = "  (named by this repository's ract.yaml)" if probe.repo_named else ""
    # The model gets its own line: a long URL must not wrap across "model:".
    console.print(escape(safe_text(f"provider {probe.name} ({probe.url})")))
    console.print(escape(safe_text(f"  model: {probe.model}{named}")))
    for finding in probe.findings:
        label = f"  {finding.label}:"
        status = finding.status
        if finding.detail:
            status += f" ({finding.detail})"
        console.print(escape(safe_text(f"{label:<20}{status}")))
        if finding.next_step:
            console.print(escape(safe_text(f"{'':<20}{finding.next_step}")))


def _doctor_command(args: list[str]) -> int:
    """Handle 'ract doctor [--config <path>] [--check-providers]'.

    LR:: Runs configuration and project-structure diagnostics so users can fix
    setup problems before invoking a model. Add --check-providers to actually
    ping each configured provider endpoint.
    """
    parser = argparse.ArgumentParser(prog="ract doctor")
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--check-providers",
        dest="check_providers",
        action="store_true",
        help="Ping each configured provider endpoint (slower, requires network).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )
    parser.add_argument(
        "--prune-step-branches",
        dest="prune_days",
        type=float,
        nargs="?",
        const=14.0,
        default=None,
        metavar="DAYS",
        help=(
            "Delete RACT's rootact/step/* branches whose tip is older than DAYS "
            "(default 14). Each one records what a step committed."
        ),
    )
    parser.add_argument(
        "--egress",
        action="store_true",
        help="Show what left this machine in the last 7 days (the egress ledger) "
        "and the sites exempt from the secret scan.",
    )
    parser.add_argument(
        "--env",
        action="store_true",
        help="List the RACT_* environment variables: names, classes and whether "
        "each is set. Values are never shown.",
    )
    parser.add_argument(
        "--sandbox",
        action="store_true",
        help="Say what confines a command on this machine (B-025); on Linux this "
        "runs the sandbox's self-test once.",
    )
    parser.add_argument(
        "--tier3",
        action="store_true",
        help="One report of the tier-3 state: the grant, the key, the sandbox, the "
        "tools, and the command that fixes each problem (B-147).",
    )
    parser.add_argument(
        "--extensions",
        action="store_true",
        help="Each repository extension (hooks, MCP servers) with what it "
        "declares and what this machine can enforce.",
    )
    parser.add_argument(
        "--adapters",
        action="store_true",
        help="Each verifier adapter: found on PATH or not, its version, its "
        "network need and its declared license. Installs nothing.",
    )
    parser.add_argument(
        "--allow-commands",
        dest="allow_commands",
        action="store_true",
        help="With --adapters: start a trusted repository adapter's tool to read "
        "its version (it is a command the repository chose).",
    )
    parsed = parser.parse_args(args)
    if parsed.adapters:
        return _doctor_adapters(
            parsed.config,
            json_output=parsed.json_output,
            allow_commands=parsed.allow_commands,
        )
    if parsed.tier3:
        return _doctor_tier3(parsed.config, json_output=parsed.json_output)
    if parsed.extensions:
        return _doctor_extensions(parsed.config, json_output=parsed.json_output)
    if parsed.sandbox:
        return _doctor_sandbox(json_output=parsed.json_output)
    if parsed.egress:
        return _doctor_egress(json_output=parsed.json_output)
    if parsed.env:
        return _doctor_env(json_output=parsed.json_output)

    from ract.executor.worktree import list_step_branches, prune_step_branches

    project_root = Path(parsed.config).resolve().parent
    pruned: list[str] = []
    if parsed.prune_days is not None:
        pruned = prune_step_branches(project_root, parsed.prune_days)
    step_branches = list_step_branches(project_root)

    from ract.ract_runner import repository_gate  # noqa: PLC0415

    # Contacting the providers sends requests to the hosts the project's config
    # names: inside the trust gate, as a run does.
    with (
        repository_gate(Path(parsed.config))
        if parsed.check_providers and Path(parsed.config).is_file()
        else contextlib.nullcontext()
    ):
        doctor = RactDoctor(parsed.config)
        results = doctor.diagnose(check_providers=parsed.check_providers)
    sandbox = sandbox_status()
    passed = sum(1 for r in results if r.passed)
    total = len(results)

    if parsed.json_output:
        print(
            json.dumps(
                {
                    "passed": passed,
                    "total": total,
                    "providers_contacted": bool(parsed.check_providers),
                    "step_branches": {
                        "count": len(step_branches),
                        "oldest_days": round(step_branches[0].age_days, 1)
                        if step_branches
                        else None,
                        "pruned": pruned,
                    },
                    "sandbox": {
                        "platform": sandbox.platform,
                        "backend": sandbox.backend,
                        "backend_binary_found": sandbox.backend_binary is not None,
                        "executes_commands": sandbox.executes_commands,
                        "properties": sandbox.properties,
                    },
                    "checks": [
                        {
                            "check": result.name,
                            "passed": result.passed,
                            "message": result.message,
                        }
                        for result in results
                    ],
                    "providers": [probe.to_dict() for probe in doctor.probes],
                    "advice": doctor.advice,
                },
                indent=2,
            )
        )
        return 0 if passed == total else 1

    # LR:: Without --check-providers the doctor reads files and config only.
    # "7/7 checks passed" for a server that was never started sent first-run
    # users straight into a failing intent (UX baseline UX-05). The title and
    # a closing line now say what was and was not checked.
    scope = "checks passed" if parsed.check_providers else "config checks passed"
    console.rule(f"Doctor: {passed}/{total} {scope}")
    console.table(
        title="",
        columns=["Status", "Check", "Message"],
        rows=[
            [
                "PASS" if result.passed else "FAIL",
                safe_text(result.name),
                safe_text(result.message),
            ]
            for result in results
        ],
    )
    for probe in doctor.probes:
        _print_provider_probe(probe)
    if doctor.advice:
        import shutil

        from rich.markup import escape

        from ract.doctor_advice import render

        width = max(60, min(shutil.get_terminal_size((80, 24)).columns, 100))
        console.print("Advice")
        for row in render(doctor.advice, width):
            console.print(escape(row))
    if not parsed.check_providers:
        console.print(
            "Providers were not contacted. To check that each one answers, run: "
            "ract doctor --check-providers"
        )
    console.print(
        # S-015b: a run signs what it writes; this line said it did not.
        "Provenance: each file a run writes is signed, and `ract provenance "
        "verify <file>` checks it. When signing cannot be set up, the run names "
        "the files it left unsigned and says why. See docs/PROVENANCE.md."
    )
    # B-225: the slice (e) posture screen. A machine whose backend does
    # not run commands is best effort, never "none": a Windows grant says
    # sandbox: best_effort and tier 3 can still be granted there.
    from ract.tui import terminal_width
    from ract.ui.posture_screens import (
        BEST_EFFORT,
        ENFORCED,
        SandboxPosture,
        doctor_sandbox_lines,
    )

    found = (
        sandbox.backend
        if sandbox.backend_binary
        else (
            f"no backend for {sandbox.platform}"
            if sandbox.backend == "none"
            else f"{sandbox.backend} not found on PATH"
        )
    )
    posture = SandboxPosture(
        backend=found, posture=ENFORCED if sandbox.executes_commands else BEST_EFFORT
    )
    for line in doctor_sandbox_lines(posture, max(terminal_width() - 1, 40)):
        console.print(line, markup=False)
    for prop, state in sandbox.properties.items():
        console.print(f"  {prop}: {state}")
    if pruned:
        console.print(f"Deleted {len(pruned)} step branch(es): {', '.join(pruned)}")
    if step_branches:
        console.print(
            f"Step branches: {len(step_branches)} rootact/step/* branch(es), the "
            f"oldest {step_branches[0].age_days:.0f} day(s) old. Each records what "
            "a step committed. Delete old ones with: "
            "ract doctor --prune-step-branches DAYS"
        )
    return 0 if passed == total else 1


def _audit_command(args: list[str]) -> int:
    """Handle 'ract audit [--config <path>] [--json]'.

    LR:: Runs RACT's own diagnostic tools against the project and prints a
    unified pass/fail report. This is the single command an operator can run
    before a release to confirm the codebase is healthy and the tool is
    calibrated.
    """
    parser = argparse.ArgumentParser(prog="ract audit")
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )
    parser.add_argument(
        "--deep",
        action="store_true",
        help="Run slower checks (consolidate scan, mutation-score drift).",
    )
    parsed = parser.parse_args(args)

    project_dir = parsed.config.parent.resolve()
    config: dict[str, Any] | None = None
    if parsed.config.is_file():
        import yaml

        try:
            config = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            config = None

    findings: list[dict[str, Any]] = []

    doctor_results = RactDoctor(parsed.config).diagnose()
    for result in doctor_results:
        findings.append(
            {
                "tool": "doctor",
                "name": result.name,
                "passed": result.passed,
                "message": result.message,
            }
        )

    auction = DeadCodeAuction(
        project_dir,
        config.get("dead_code_auction", {}) if config else {},
    )
    try:
        candidates = auction.scan()
    except Exception as exc:  # noqa: BLE001
        candidates = []
        findings.append(
            {
                "tool": "auction",
                "name": "dead_code_scan",
                "passed": False,
                "message": f"dead-code auction failed: {exc}",
            }
        )
    if candidates:
        findings.append(
            {
                "tool": "auction",
                "name": "dead_code_candidates",
                "passed": False,
                "message": f"{len(candidates)} dead-code candidate(s) found",
            }
        )
    else:
        findings.append(
            {
                "tool": "auction",
                "name": "dead_code_candidates",
                "passed": True,
                "message": "no dead-code candidates found",
            }
        )

    if parsed.deep and config is not None:
        scanner = ConsolidationScanner(project_dir)
        try:
            consolidation = scanner.scan()
            proposals = consolidation.proposals
            findings.append(
                {
                    "tool": "consolidate",
                    "name": "merge_proposals",
                    "passed": len(proposals) == 0,
                    "message": (
                        f"{len(proposals)} merge proposal(s) found"
                        if proposals
                        else "no merge proposals found"
                    ),
                }
            )
        except Exception as exc:  # noqa: BLE001
            findings.append(
                {
                    "tool": "consolidate",
                    "name": "merge_proposals",
                    "passed": False,
                    "message": f"consolidate scan failed: {exc}",
                }
            )

        mutation_cfg = config.get("mutation_gate", {})
        badge_path = project_dir / "docs" / "mutation-badge.json"
        if not badge_path.is_file():
            findings.append(
                {
                    "tool": "mutation",
                    "name": "mutation_score_drift",
                    "passed": False,
                    "message": "no mutation badge found; run `ract mutation run`",
                }
            )
        else:
            try:
                badge = json.loads(badge_path.read_text(encoding="utf-8"))
                current_text = badge.get("message", "")
                current_score = float(current_text.rstrip("%"))
                floor = config_errors.config_number(
                    mutation_cfg.get("min_score", 0.0), "mutation_gate.min_score"
                )
                if current_score < floor:
                    findings.append(
                        {
                            "tool": "mutation",
                            "name": "mutation_score_drift",
                            "passed": False,
                            "message": (
                                f"mutation score {current_score:.2f}% is below "
                                f"floor {floor:.2f}%"
                            ),
                        }
                    )
                else:
                    findings.append(
                        {
                            "tool": "mutation",
                            "name": "mutation_score_drift",
                            "passed": True,
                            "message": (
                                f"mutation score {current_score:.2f}% meets "
                                f"floor {floor:.2f}%"
                            ),
                        }
                    )
            except (json.JSONDecodeError, ValueError) as exc:
                findings.append(
                    {
                        "tool": "mutation",
                        "name": "mutation_score_drift",
                        "passed": False,
                        "message": f"could not parse mutation badge: {exc}",
                    }
                )

    passed = sum(1 for f in findings if f["passed"])
    total = len(findings)

    if parsed.json:
        print(
            json.dumps(
                {"passed": passed, "total": total, "findings": findings}, indent=2
            )
        )
    else:
        console.rule(f"RACT Audit: {passed}/{total} checks passed")
        console.table(
            title="",
            columns=["Tool", "Check", "Status", "Message"],
            rows=[
                [f["tool"], f["name"], "PASS" if f["passed"] else "FAIL", f["message"]]
                for f in findings
            ],
        )

    return 0 if passed == total else 1


def _load_bearing_command(args: list[str]) -> int:
    """Handle 'ract load-bearing list [--config <path>]'.

    LR:: Lists annotated load-bearing regions so operators can see what legacy
    code RACT will refuse to modify without an explicit override.
    """
    parser = argparse.ArgumentParser(prog="ract load-bearing")
    parser.add_argument(
        "action",
        choices=["list"],
        help="Load-bearing action to perform.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    guard = LoadBearingGuard(parsed.config.parent)
    regions_by_file = guard.scan_project()

    if parsed.json_output:
        payload = [
            {
                "file": Path(rel_path).as_posix(),
                "start_line": region.start_line,
                "end_line": region.end_line,
                "annotation_line": region.annotation_line,
                "reason": region.reason,
            }
            for rel_path, regions in sorted(regions_by_file.items())
            for region in regions
        ]
        print(json.dumps(payload, indent=2))
        return 0

    if not regions_by_file:
        console.info("No load-bearing annotations found.")
        return 0

    console.rule("Load-bearing regions")
    rows = []
    for rel_path, regions in sorted(regions_by_file.items()):
        for region in regions:
            rows.append(
                [
                    rel_path,
                    f"{region.start_line}-{region.end_line}",
                    str(region.annotation_line),
                    region.reason,
                ]
            )
    console.table(
        title="",
        columns=["File", "Lines", "Annotation", "Reason"],
        rows=rows,
    )
    return 0


def _novelty_command(args: list[str]) -> int:
    """Handle 'ract novelty scan [--json|--html] [--config <path>] [--deep] [--timeout]'.

    LR:: Exposes the compression-based novelty detector so operators can preview
    which files are structurally close to the existing codebase (low novelty /
    possible duplication) and which are outliers (high novelty / needs strong
    review). This is a local-only, information-theoretic anti-rot signal.
    """
    parser = argparse.ArgumentParser(prog="ract novelty")
    parser.add_argument(
        "action",
        choices=["scan"],
        help="Novelty action to perform.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )
    parser.add_argument(
        "--html",
        dest="html_output",
        action="store_true",
        help="Emit an HTML report instead of a text table.",
    )
    parser.add_argument(
        "--deep",
        dest="deep",
        action="store_true",
        help="Run a deeper (slower) scan.",
    )
    parser.add_argument(
        "--timeout",
        dest="timeout",
        type=float,
        default=None,
        help="Maximum seconds to allow the scan before returning partial results.",
    )
    parser.add_argument(
        "--fast",
        dest="fast",
        action="store_true",
        help="Run a faster dictionary-only novelty scan.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    project_dir = parsed.config.parent.resolve()
    detector = CompressionNoveltyDetector(project_dir)

    if parsed.fast:
        result = detector.scan_project_fast()
        if parsed.json_output:
            print(json.dumps(result, indent=2))
            return 0
        console.rule(f"novelty scan (fast): {project_dir}")
        console.info(
            f"dictionary trained: {result.get('has_dictionary', False)} "
            f"({result.get('sample_count', 0)} samples)"
        )
        scores = result.get("scores", {})
        if not scores:
            console.info("no Python files found.")
            return 0
        rows = []
        for rel, score in sorted(scores.items(), key=lambda kv: kv[1]["ratio"]):
            detail = score["detail"]
            if len(detail) > 60:
                detail = detail[:57] + "..."
            rows.append([rel, f"{score['ratio']:.3f}", score["verdict"], detail])
        console.table(
            title="",
            columns=["Artifact", "Ratio", "Verdict", "Detail"],
            rows=rows,
        )
        return 0

    if parsed.timeout is not None:
        import concurrent.futures

        from ract.runtime import run_with_ambient

        # v0.5.1 wiring module_06 (Lens H C4) closure: propagate the
        # ambient run_id (if any -- CLI diagnostic paths typically run
        # outside a ``bind_run_id`` scope, in which case the wrap is a
        # no-op) into the pool worker via
        # :func:`ract.runtime.run_with_ambient`. Prevents the "bare
        # submit hides ambient" architecture-test grep-gate from
        # flagging this site.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(run_with_ambient(detector.scan_project))
            try:
                result = future.result(timeout=parsed.timeout)
            except concurrent.futures.TimeoutError:
                result = {
                    "has_dictionary": False,
                    "sample_count": 0,
                    "scores": {},
                    "timeout_reached": True,
                    "timeout_seconds": parsed.timeout,
                }
    else:
        result = detector.scan_project()

    if parsed.json_output:
        print(json.dumps(result, indent=2))
        return 0

    if parsed.html_output:
        lines = [
            "<!DOCTYPE html>",
            "<html><head><title>RACT Novelty Scan</title></head><body>",
            f"<h1>RACT Novelty Scan: {project_dir}</h1>",
            f"<p>dictionary trained: {result['has_dictionary']} "
            f"({result['sample_count']} samples)</p>",
            "<table border='1'><tr><th>Artifact</th><th>Ratio</th><th>Verdict</th><th>Detail</th></tr>",
        ]
        for rel, score in sorted(
            result.get("scores", {}).items(), key=lambda kv: kv[1]["ratio"]
        ):
            detail = score["detail"]
            if len(detail) > 120:
                detail = detail[:117] + "..."
            lines.append(
                f"<tr><td>{rel}</td><td>{score['ratio']:.3f}</td>"
                f"<td>{score['verdict']}</td><td>{detail}</td></tr>"
            )
        lines.append("</table></body></html>")
        print("\n".join(lines))
        return 0

    console.rule(f"novelty scan: {project_dir}")
    console.info(
        f"dictionary trained: {result['has_dictionary']} "
        f"({result['sample_count']} samples)"
    )
    if not result.get("scores"):
        console.info("no Python files found.")
        return 0

    rows = []
    for rel, score in sorted(result["scores"].items(), key=lambda kv: kv[1]["ratio"]):
        detail = score["detail"]
        if len(detail) > 60:
            detail = detail[:57] + "..."
        rows.append([rel, f"{score['ratio']:.3f}", score["verdict"], detail])
    console.table(
        title="",
        columns=["Artifact", "Ratio", "Verdict", "Detail"],
        rows=rows,
    )
    return 0


def _parsed_coverage_config(path: Path) -> dict[str, Any] | None:
    """The coverage command's config, or None after a line naming its YAML problem."""
    import yaml

    try:
        data = load_yaml(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"[ract] coverage: {path.name} could not be read: "
            f"{config_errors.yaml_problem(exc)}",
            file=sys.stderr,
        )
        return None
    return data if isinstance(data, dict) else {}


def _coverage_command(args: list[str]) -> int:
    """Handle 'ract coverage <delta|baseline|status|badge>'.

    LR:: Exposes the earned-coverage gate. ``delta`` compares two existing
    pytest-cov JSON reports or runs pytest directly. ``baseline`` establishes
    the stored baseline. ``status`` prints the stored baseline. ``badge`` writes
    a Shields endpoint JSON file from the current run.
    """
    parser = argparse.ArgumentParser(prog="ract coverage")
    parser.add_argument(
        "action",
        choices=["delta", "delta-export", "baseline", "status", "badge"],
        help="Coverage action to perform.",
    )
    parser.add_argument(
        "--run",
        dest="run_snapshot",
        action="store_true",
        help="Run pytest and compute the delta directly (delta action only).",
    )
    parser.add_argument(
        "--before", type=Path, help="Path to a pytest-cov coverage.json (before)."
    )
    parser.add_argument(
        "--after", type=Path, help="Path to a pytest-cov coverage.json (after)."
    )
    parser.add_argument(
        "--min-percent",
        dest="min_percent",
        type=float,
        default=None,
        help="Minimum required coverage percent for the after snapshot.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Path for the generated badge JSON (badge action only).",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    from ract.coverage_delta import (
        compute_delta,
        gate,
        load_baseline,
        read_snapshot,
        run_snapshot,
        save_baseline,
        save_coverage_badge,
    )

    project_dir = parsed.config.parent.resolve()
    config = _parsed_coverage_config(parsed.config)
    if config is None:
        return 2
    cg_cfg = config.get("coverage_gate", {})
    per_file_min_percent = {
        str(k).replace("\\", "/"): config_errors.config_number(
            v, f"coverage_gate.per_file.{k}"
        )
        for k, v in (cg_cfg.get("per_file") or {}).items()
    }
    badge_path = parsed.output
    if parsed.action == "badge":
        from ract.output_path import output_problem
        from ract.terminal_gate import person_at_terminal

        # The file is written under the project folder, wherever it was named
        # from. A path read from the configuration is never trusted past the
        # project folder; one the caller typed follows the usual rule.
        from_config = badge_path is None
        if badge_path is None:
            cfg_badge = cg_cfg.get("badge_path")
            badge_path = (
                Path(cfg_badge)
                if cfg_badge
                else project_dir / "docs" / "coverage-badge.json"
            )
        # Resolved once against the configuration's folder: this exact path
        # is checked and, later, written.
        badge_target = (
            badge_path if badge_path.is_absolute() else project_dir / badge_path
        )
        badge_problem = output_problem(
            badge_target,
            [project_dir],
            "--output" if not from_config else "the configured badge_path",
            confine=from_config or not person_at_terminal(),
        )
        if badge_problem:
            print(f"[ract] {badge_problem}.", file=sys.stderr)
            return 2

    if parsed.action == "status":
        baseline = load_baseline(project_dir)
        if baseline is None:
            print("[ract] no coverage baseline found. Run `ract coverage baseline`.")
            return 1
        print(f"Coverage baseline: {baseline}")
        return 0

    if parsed.action == "baseline":
        snapshot_rooted = run_snapshot(
            project_dir,
            timeout=config_errors.config_number(
                cg_cfg.get("timeout", 300.0), "coverage_gate.timeout"
            ),
        )
        if not snapshot_rooted.is_ok():
            print(
                f"[ract] coverage baseline failed: {snapshot_rooted.error}",
                file=sys.stderr,
            )
            return 1
        snapshot = snapshot_rooted.unwrap()
        path = save_baseline(project_dir, snapshot)
        print(f"[ract] coverage baseline established at {path}")
        print(snapshot)
        return 0

    if parsed.action == "badge":
        snapshot_rooted = run_snapshot(
            project_dir,
            timeout=config_errors.config_number(
                cg_cfg.get("timeout", 300.0), "coverage_gate.timeout"
            ),
        )
        if not snapshot_rooted.is_ok():
            print(
                f"[ract] coverage badge failed: {snapshot_rooted.error}",
                file=sys.stderr,
            )
            return 1
        snapshot = snapshot_rooted.unwrap()
        save_coverage_badge(snapshot, badge_target)
        print(f"[ract] coverage badge written to {badge_target}")
        print(snapshot)
        return 0

    # delta action
    if parsed.run_snapshot:
        delta_rooted = gate(
            project_dir,
            min_percent=parsed.min_percent,
            per_file_min_percent=per_file_min_percent,
        )
        if not delta_rooted.is_ok():
            print(f"[ract] coverage gate failed: {delta_rooted.error}", file=sys.stderr)
            return 1
        delta = delta_rooted.unwrap()
    else:
        if parsed.before is None or parsed.after is None:
            print(
                "[ract] coverage delta requires --before and --after, or --run.",
                file=sys.stderr,
            )
            return 1
        before_rooted = read_snapshot(parsed.before)
        if not before_rooted.is_ok():
            print(
                f"[ract] failed to read before snapshot: {before_rooted.error}",
                file=sys.stderr,
            )
            return 1
        after_rooted = read_snapshot(parsed.after)
        if not after_rooted.is_ok():
            print(
                f"[ract] failed to read after snapshot: {after_rooted.error}",
                file=sys.stderr,
            )
            return 1
        delta = compute_delta(
            before_rooted.unwrap(),
            after_rooted.unwrap(),
            min_percent=parsed.min_percent,
        )

    print(delta)
    return 0 if delta.verdict in {"earn", "baseline"} else 1


def _quality_command(args: list[str]) -> int:
    """Handle 'ract quality scorecard [--json]'.

    LR:: Emits the anti-rot verifier scorecard for a perfect baseline so the
    CLI surface is testable even before live verdicts are recorded.
    """
    parser = argparse.ArgumentParser(prog="ract quality")
    subparsers = parser.add_subparsers(dest="action", required=True)
    scorecard_parser = subparsers.add_parser(
        "scorecard", help="Emit quality scorecard."
    )
    scorecard_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON.",
    )
    parsed = parser.parse_args(args)

    if parsed.action != "scorecard":
        parser.error(f"unknown quality action: {parsed.action}")

    verdict = Verdict(
        build_passes=True,
        tests_pass=True,
        lint_clean=True,
        imports_resolve=True,
        diff_minimal=True,
        no_secrets=True,
        net_entropy_change=-1.0,
        error_mask_count=0,
        duplication_similarity=0.0,
        gravity_adherence=1.0,
        mutation_score=100.0,
    )
    scorecard = QualityScorecard().score_verdict(verdict)

    if parsed.json_output:
        print(json.dumps(scorecard, indent=2, ensure_ascii=False))
        return 0

    print(f"passed: {scorecard['passed']}")
    print(f"total: {scorecard['total']}")
    print(f"threshold: {scorecard['threshold']}")
    print("signals:")
    for signal, value in scorecard["signals"].items():
        print(f"  {signal}: {value}")
    return 0


def _mutation_command(args: list[str]) -> int:
    """Handle 'ract mutation run [--script <path>] [--timeout <sec>] [--wsl-distro <name>] [--config <path>]'.

    LR:: Wraps the WSL mutation-testing script and prints a structured mutation
    score. This makes mutation testing accessible from the main CLI instead of
    requiring a manual WSL invocation.
    """
    parser = argparse.ArgumentParser(prog="ract mutation")
    parser.add_argument(
        "action",
        choices=["run"],
        help="Mutation action to perform.",
    )
    parser.add_argument(
        "--script",
        dest="script_path",
        type=Path,
        default=None,
        help="Path to a mutmut-compatible runner script.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=7200.0,
        help="Maximum seconds to wait for the mutation run.",
    )
    parser.add_argument(
        "--wsl-distro",
        dest="wsl_distro",
        type=str,
        default=None,
        help="WSL distro to use (defaults to a running Linux distro).",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)

    project_dir = parsed.config.parent.resolve()
    report_rooted = run_mutation_tests(
        project_dir,
        script_path=parsed.script_path,
        timeout=parsed.timeout,
        wsl_distro=parsed.wsl_distro,
    )
    if not report_rooted.is_ok():
        _print_error_lines(
            "[ract] mutation testing failed: ", report_rooted.error or ""
        )
        return 1
    report = report_rooted.unwrap()
    print(report)
    return 0


def _untrusted_provider_refusal(provider: Any, config_path: Path) -> str | None:
    """Why the manager provider will be sent nothing here, or None when it may run.

    In a repository not trusted, an internal provider's command is not run and a
    model host the repository names is sent nothing. A command that needs the
    model stops on this one line instead of reporting an empty result.
    """
    from ract import turn_context  # noqa: PLC0415
    from ract.providers.internal_provider import InternalProvider  # noqa: PLC0415
    from ract.providers.openai_provider import OpenAICompatibleProvider  # noqa: PLC0415

    if not turn_context.extensions_off():
        return None
    if isinstance(provider, InternalProvider):
        reason = (
            "the manager provider runs a command from this repository's ract.yaml, "
            "and the repository is not trusted"
        )
    elif isinstance(provider, OpenAICompatibleProvider):
        refusal = provider._untrusted_host_refusal()
        if refusal is None:
            return None
        reason = str(refusal.error).removeprefix("refused: ")
    else:
        return None
    from ract import trust  # noqa: PLC0415

    hint = trust.trust_hint(config_path.resolve().parent, config_path)
    return f"{reason}. hint: run `{hint}` to allow it"


def _whisper_command(args: list[str]) -> int:
    """Handle 'ract whisper --intent <text> [--paths p1,p2] [--config <path>]'.

    LR:: Runs the Legacy Whisperer subagent to produce a pre-planning brief on
    the codebase's dialect, conventions, and recent history. No files are
    written; this is a pure orientation call.
    """
    parser = argparse.ArgumentParser(prog="ract whisper")
    parser.add_argument("--intent", required=True, help="The coding task to orient.")
    parser.add_argument(
        "--paths",
        help="Comma-separated list of files to focus the brief on.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON.",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)
    from ract.ract_runner import repository_gate  # noqa: PLC0415

    # Trust is decided for the config this parser read, the one the command loads.
    with repository_gate(parsed.config):
        return _whisper_in_gate(parsed)


def _whisper_in_gate(parsed: argparse.Namespace) -> int:
    """The rest of `ract whisper`, run inside the repository's trust gate."""

    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    import yaml

    try:
        config = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"[ract] failed to parse config: {config_errors.yaml_problem(exc)}",
            file=sys.stderr,
        )
        return 1

    router = ProviderRouter(config.get("providers", {}))
    manager_provider, manager_error = resolve_manager_provider(config)
    if manager_provider is None:
        print(f"[ract] {manager_error}", file=sys.stderr)
        return 1
    adapter_rooted = router.get_adapter(manager_provider)
    if not adapter_rooted.is_ok():
        print(
            f"[ract] failed to load provider '{manager_provider}': {adapter_rooted.error}",
            file=sys.stderr,
        )
        return 1
    refused = _untrusted_provider_refusal(adapter_rooted.unwrap(), parsed.config)
    if refused:
        print(f"[ract] whisper not run: {refused}", file=sys.stderr)
        return 1

    whisperer = LegacyWhisperer(
        parsed.config.parent.resolve(),
        adapter_rooted.unwrap(),
        config=config.get("legacy_whisperer", {}),
    )
    paths = (
        [p.strip() for p in parsed.paths.split(",") if p.strip()]
        if parsed.paths
        else None
    )
    brief_rooted = whisperer.brief(parsed.intent, paths=paths)
    if not brief_rooted.is_ok():
        print(f"[ract] whisper failed: {brief_rooted.error}", file=sys.stderr)
        return 1

    brief = brief_rooted.unwrap()
    if parsed.json_output:
        print(
            json.dumps(
                {"intent": parsed.intent, "brief": brief},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 0

    print("Legacy Whisperer brief")
    print("======================")
    print(brief)
    print()
    print("Note: this brief is advisory; the loop still verifies every artifact.")
    return 0


def _auction_command(args: list[str]) -> int:
    """Handle 'ract auction list [--min-age-days N] [--json] [--config <path>]'.

    LR:: Lists dead-code candidates: old Python modules with no inbound
    references from the rest of the project. The list is for review; nothing is
    deleted automatically.
    """
    parser = argparse.ArgumentParser(prog="ract auction")
    parser.add_argument(
        "action",
        choices=["list", "html-report"],
        help="Auction action to perform.",
    )
    parser.add_argument(
        "--min-age-days",
        dest="min_age_days",
        type=int,
        default=None,
        help="Minimum file age in days to be considered (default: 180).",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Output path (html-report action only).",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parsed = parser.parse_args(args)
    if parsed.action == "html-report":
        refused = _refuse_output_path(parsed.output)
        if refused is not None:
            return refused

    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    import yaml

    try:
        config = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"[ract] failed to parse config: {config_errors.yaml_problem(exc)}",
            file=sys.stderr,
        )
        return 1

    auction_cfg = dict(config.get("dead_code_auction", {}))
    if parsed.min_age_days is not None:
        auction_cfg["min_age_days"] = parsed.min_age_days
    min_age_days = int(
        auction_cfg.get("min_age_days", DeadCodeAuction.DEFAULT_MIN_AGE_DAYS)
    )

    project_dir = parsed.config.parent.resolve()
    auction = DeadCodeAuction(project_dir, config=auction_cfg)
    items = auction.scan()

    if parsed.json_output:
        payload = {
            "project": str(project_dir),
            "min_age_days": min_age_days,
            "items": [
                {
                    "path": item.relative_path,
                    "last_modified_days": item.last_modified_days,
                    "inbound_references": item.inbound_references,
                    "reason": item.reason,
                }
                for item in items
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0

    if parsed.action == "html-report":
        output = parsed.output or project_dir / "dead-code-auction.html"
        rows = "\n".join(
            f"<tr><td>{item.relative_path}</td>"
            f"<td>{item.last_modified_days}</td>"
            f"<td>{item.inbound_references}</td></tr>"
            for item in items
        )
        html = (
            "<html><head><title>Dead Code Auction</title></head><body>"
            f"<h1>Dead Code Auction</h1>"
            f"<p>Project: {project_dir}</p>"
            f"<p>Minimum age: {min_age_days} days</p>"
            "<table border='1'><tr><th>Path</th><th>Age (days)</th>"
            "<th>Inbound refs</th></tr>"
            f"{rows}</table></body></html>"
        )
        output.write_text(html, encoding="utf-8")
        print(f"[ract] wrote dead-code auction report to {output}")
        return 0

    console.rule(f"Dead-code auction: {project_dir}")
    console.info(f"minimum age: {min_age_days} days")
    if not items:
        console.info("no dead-code candidates found.")
        return 0

    console.table(
        title="",
        columns=["Path", "Age (days)", "Inbound refs"],
        rows=[
            [
                item.relative_path,
                str(item.last_modified_days),
                str(item.inbound_references),
            ]
            for item in items
        ],
    )
    console.direct(
        "These lots are offered for review. Nothing is demolished without operator approval."
    )
    return 0


def _fence_command(args: list[str]) -> int:
    """Handle 'ract fence inspect --file <path> [--lines N-M] [--config <path>]'.

    LR:: Runs Chesterton's Fence: a subagent that reads blame/history for a
    legacy region and produces a plausible reason it exists. The fence is a
    guard, not a veto; it makes uninformed changes expensive.
    """
    parser = argparse.ArgumentParser(prog="ract fence")
    parser.add_argument(
        "action",
        choices=["inspect"],
        help="Fence action to perform.",
    )
    parser.add_argument("--file", required=True, type=Path, help="File to inspect.")
    parser.add_argument(
        "--lines",
        help="Line range as 'start-end' (e.g., 10-25).",
    )
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument(
        "--json", dest="json_output", action="store_true", help="Emit JSON output"
    )
    parser.add_argument(
        "--csv", dest="csv_output", action="store_true", help="Emit CSV output"
    )
    parser.add_argument(
        "--markdown",
        dest="markdown_output",
        action="store_true",
        help="Emit Markdown output",
    )
    parsed = parser.parse_args(args)
    from ract.ract_runner import repository_gate  # noqa: PLC0415

    # Trust is decided for the config this parser read, the one the command loads.
    with repository_gate(parsed.config):
        return _fence_in_gate(parsed)


def _fence_in_gate(parsed: argparse.Namespace) -> int:
    """The rest of `ract fence`, run inside the repository's trust gate."""

    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    import yaml

    try:
        config = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"[ract] failed to parse config: {config_errors.yaml_problem(exc)}",
            file=sys.stderr,
        )
        return 1

    if (
        not (parsed.config.parent / parsed.file).is_file()
        and not Path(parsed.file).is_file()
    ):
        # B-083 (cold reader row 3): an empty brief read as "nothing to protect".
        print(
            f"no file named {safe_text(Path(parsed.file).as_posix())} in this project; check the path",
            file=sys.stderr,
        )
    if parsed.json_output or parsed.csv_output or parsed.markdown_output:
        guard = LoadBearingGuard(parsed.config.parent.resolve())
        regions = guard.scan_file(parsed.file)
        payload = {
            "file": str(parsed.file),
            "regions": [
                {
                    "path": r.path,
                    "start_line": r.start_line,
                    "end_line": r.end_line,
                    "reason": r.reason,
                    "annotation_line": r.annotation_line,
                }
                for r in regions
            ],
        }
        if parsed.json_output:
            print(json.dumps(payload, indent=2))
        elif parsed.csv_output:
            print("file,start_line,end_line,reason,annotation_line")
            for r in regions:
                print(
                    f"{payload['file']},{r.start_line},{r.end_line},"
                    f"{r.reason},{r.annotation_line}"
                )
        else:
            print(f"# Load-bearing regions in {payload['file']}")
            for r in regions:
                print(f"- lines {r.start_line}-{r.end_line}: {r.reason}")
        return 0

    router = ProviderRouter(config.get("providers", {}))
    manager_provider, manager_error = resolve_manager_provider(config)
    if manager_provider is None:
        print(f"[ract] {manager_error}", file=sys.stderr)
        return 1
    adapter_rooted = router.get_adapter(manager_provider)
    if not adapter_rooted.is_ok():
        print(
            f"[ract] failed to load provider '{manager_provider}': {adapter_rooted.error}",
            file=sys.stderr,
        )
        return 1
    refused = _untrusted_provider_refusal(adapter_rooted.unwrap(), parsed.config)
    if refused:
        print(f"[ract] fence inspect not run: {refused}", file=sys.stderr)
        return 1

    lines: tuple[int, int] | None = None
    if parsed.lines:
        try:
            start, end = parsed.lines.split("-", 1)
            lines = (int(start), int(end))
        except ValueError:
            print(
                "[ract] --lines must be formatted as 'start-end'",
                file=sys.stderr,
            )
            return 1

    fence = ChestertonsFence(
        parsed.config.parent.resolve(),
        adapter_rooted.unwrap(),
        config=config.get("chestertons_fence", {}),
    )
    brief_rooted = fence.inspect(parsed.file, lines=lines)
    if brief_rooted.value is None:
        print(f"[ract] fence failed: {brief_rooted.error}", file=sys.stderr)
        return 1

    print("Chesterton's Fence brief")
    print("========================")
    print(brief_rooted.unwrap())
    print()
    print(f"Confidence: {brief_rooted.confidence}")
    if not brief_rooted.is_ok():
        print("Warning: confidence is below the default floor.")
    print("The fence is a guard, not a veto. Review before changing legacy code.")
    return 0


def _consolidate_command(args: list[str]) -> int:
    """Handle 'ract consolidate [scan|apply|rollback] ...'.

    LR:: Identifies near-duplicate modules, previews merges as unified diffs,
    queues proposals, and applies/rolls back approved merges.
    """
    parser = argparse.ArgumentParser(prog="ract consolidate")
    parser.add_argument("--project-dir", type=Path, default=Path("."))
    subparsers = parser.add_subparsers(
        dest="action", help="Consolidation action", required=False
    )

    scan_parser = subparsers.add_parser("scan", help="Find and queue merge proposals")
    scan_parser.add_argument("--project-dir", type=Path, default=Path("."))
    scan_parser.add_argument(
        "--similarity-threshold",
        type=float,
        default=ConsolidationScanner.DEFAULT_SIMILARITY,
        help="Minimum pair similarity to form a candidate (0.0-1.0).",
    )
    scan_parser.add_argument(
        "--merge-threshold",
        type=float,
        default=ConsolidationScanner.DEFAULT_MERGE,
        help="Minimum average linkage to merge clusters (0.0-1.0).",
    )
    scan_parser.add_argument(
        "--max-modules",
        type=int,
        default=ConsolidationScanner.DEFAULT_MAX_MODULES,
        help="Maximum modules to scan.",
    )
    scan_parser.add_argument(
        "--paths",
        nargs="+",
        default=None,
        help="Restrict scan to specific directories or files.",
    )
    scan_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show proposals without enqueueing them.",
    )
    scan_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON instead of a text table.",
    )

    apply_parser = subparsers.add_parser("apply", help="Apply an approved proposal")
    apply_parser.add_argument("--project-dir", type=Path, default=Path("."))
    apply_parser.add_argument("--id", required=True, help="Handshake/proposal id")
    apply_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would happen without making changes.",
    )

    rollback_parser = subparsers.add_parser(
        "rollback", help="Rollback an applied proposal"
    )
    rollback_parser.add_argument("--project-dir", type=Path, default=Path("."))
    rollback_parser.add_argument("--id", required=True, help="Proposal id to rollback")

    parsed = parser.parse_args(args)
    # S-016 for a command that writes .ract/ outside run_ract (B-069).
    from ract.executor.worktree import ensure_ract_dir_excluded

    ensure_ract_dir_excluded(Path(parsed.project_dir).resolve())

    if parsed.action in {None, "scan"}:
        return _consolidate_scan(parsed)
    if parsed.action == "apply":
        return _consolidate_apply(parsed)
    if parsed.action == "rollback":
        return _consolidate_rollback(parsed)
    return 1


def _consolidate_scan(parsed: argparse.Namespace) -> int:
    """Run the consolidate scan subcommand."""
    if not (0.0 <= parsed.similarity_threshold <= 1.0):
        print(
            "[ract] --similarity-threshold must be between 0.0 and 1.0",
            file=sys.stderr,
        )
        return 1
    if not (0.0 <= parsed.merge_threshold <= 1.0):
        print(
            "[ract] --merge-threshold must be between 0.0 and 1.0",
            file=sys.stderr,
        )
        return 1
    if parsed.max_modules < 1:
        print("[ract] --max-modules must be >= 1", file=sys.stderr)
        return 1

    scanner = ConsolidationScanner(parsed.project_dir)
    result = scanner.scan(
        similarity_threshold=parsed.similarity_threshold,
        merge_threshold=parsed.merge_threshold,
        max_modules=parsed.max_modules,
        paths=parsed.paths,
    )

    if parsed.json_output:
        files = sorted(
            {path for prop in result.proposals for path in (*prop.sources, prop.target)}
        )
        issues = [
            {
                "target": prop.target,
                "sources": list(prop.sources),
                "safe": prop.safe,
                "safety_notes": list(prop.safety_notes),
            }
            for prop in result.proposals
        ]
        print(
            json.dumps(
                {
                    "files": files,
                    "issues": issues,
                    "summary": {
                        "proposals": len(result.proposals),
                        "metrics": result.metrics,
                    },
                },
                indent=2,
            )
        )
        return 0

    if not result.proposals:
        print("No consolidation candidates found.")
        print(f"Metrics: {result.metrics}")
        return 0

    print(f"Found {len(result.proposals)} consolidation proposal(s)")
    print(f"Metrics: {result.metrics}")
    for proposal in result.proposals:
        print()
        print(f"Proposal: merge into {proposal.target}")
        print(f"Sources: {', '.join(proposal.sources)}")
        print(f"Safe: {proposal.safe}")
        if proposal.safety_notes:
            print("Safety notes:")
            for note in proposal.safety_notes:
                print(f"  - {note}")
        print(proposal.diff)

    if parsed.dry_run:
        print("\nDry run: no proposals enqueued.")
        return 0

    ids = scanner.enqueue_proposals(result)
    print(f"\nEnqueued {len(ids)} proposal(s) for operator review.")
    print("Use 'ract handshakes' to inspect and approve.")
    return 0


def _consolidate_apply(parsed: argparse.Namespace) -> int:
    """Apply a single approved consolidation proposal."""
    from ract.consolidate import ConsolidationApplier
    from ract.terminal_gate import refuse_without_terminal

    registry = HandshakeRegistry(parsed.project_dir)
    if parsed.dry_run:
        # A dry run changes nothing (it marks nothing approved), so it needs no terminal.
        found = next((e for e in registry.entries() if e.id == parsed.id), None)
        if found is None:
            print(f"[ract] proposal not found: {parsed.id}", file=sys.stderr)
            return 1
        item = found
    else:
        # Applying marks the proposal approved and then changes and deletes
        # files: a person's act, so it needs a terminal (before anything is
        # read or written).
        refused = refuse_without_terminal("applying a consolidation proposal")
        if refused is not None:
            return refused
        try:
            # Applying is the operator's act here; the approval it records is
            # unsigned and unlocks nothing else (R2).
            item = registry.update_status(parsed.id, "approved")
        except KeyError:
            print(f"[ract] proposal not found: {parsed.id}", file=sys.stderr)
            return 1

    # Reconstruct the proposal from structured metadata when available; fall back
    # to parsing the human-readable description for legacy handshakes.
    proposal: MergeProposal | None = None
    if item.metadata:
        try:
            meta = item.metadata
            proposal = MergeProposal(
                target=meta["target"],
                sources=tuple(meta["sources"]),
                diff=meta.get("diff", ""),
                reason=meta.get("reason", "applied from handshake metadata"),
                safe=meta.get("safe", True),
                safety_notes=tuple(meta.get("safety_notes", [])),
            )
        except Exception:  # noqa: BLE001
            proposal = None
    if proposal is None:
        lines = item.description.splitlines()
        target_line = [ln for ln in lines if ln.startswith("Proposal: merge into ")]
        sources_line = [ln for ln in lines if ln.startswith("Sources: ")]
        if not target_line or not sources_line:
            print("[ract] malformed proposal description", file=sys.stderr)
            return 1
        target = target_line[0].replace("Proposal: merge into ", "").strip()
        sources = tuple(
            s.strip() for s in sources_line[0].replace("Sources: ", "").split(",")
        )
        proposal = MergeProposal(
            target=target,
            sources=sources,
            diff="",
            reason="applied from handshake description",
            safe=True,
        )

    applier = ConsolidationApplier(parsed.project_dir)
    result = applier.apply(
        proposal, parsed.id, registry=registry, dry_run=parsed.dry_run
    )
    if result.error:
        print(f"[ract] apply failed: {result.error}", file=sys.stderr)
        return 1

    print(f"Applied {parsed.id}.")
    print(f"Deleted sources: {', '.join(result.deleted)}")
    print(f"Shims written: {', '.join(result.shims)}")
    print(f"Backup directory: {result.backup_dir}")
    return 0


def _consolidate_rollback(parsed: argparse.Namespace) -> int:
    """Rollback a previously applied consolidation proposal."""
    from ract.consolidate import ConsolidationApplier
    from ract.terminal_gate import refuse_without_terminal

    # A rollback writes the backed-up files back over the project's files,
    # as applying the proposal removed them: a person at a terminal asks for it.
    refused = refuse_without_terminal("rolling back a consolidation")
    if refused is not None:
        return refused
    applier = ConsolidationApplier(parsed.project_dir)
    result = applier.rollback(parsed.id)
    if result.error:
        print(f"[ract] rollback failed: {result.error}", file=sys.stderr)
        return 1

    print(f"Rolled back {parsed.id}. Files restored from {result.backup_dir}.")
    return 0


def _release_say(text: str) -> None:
    """One message on stderr, wrapped to the screen (40 to 80 columns)."""
    from ract.ship_cli import _screen_width, _wrap

    for line in _wrap(text, _screen_width()):
        print(line, file=sys.stderr)


_RELEASE_BAD_VALUE = (
    "release refused: release in {where} must hold only "
    "require_approval: true or false; nothing was sent."
)

# What a refusal says, by the exit code of the ship verify check.
_RELEASE_CAUSES = {
    1: "the ship report for this commit is stale, changed or made "
    "from a dirty tree; run `ract ship report` again",
    2: "there is no ship report for this commit that can be read; "
    "run `ract ship report` first",
    3: "the ship report has no signed approval that verifies; "
    "a person runs `ract ship approve`",
}


def _project_release_setting(path: Path) -> bool | None:
    """``release.require_approval`` in the ract.yaml at *path*.

    False when it is absent; None when the file cannot be read or
    parsed, or the value is not true or false.
    """
    from ract.bounded_parse import Unparsed, parse
    from ract.policy.layers import release_setting
    from ract.untrusted_file import UntrustedFileRefused, read_untrusted

    try:
        raw = read_untrusted(path, max_bytes=1024 * 1024)
    except UntrustedFileRefused:
        return None
    if raw is None:
        return False
    try:
        data = parse("yaml", raw.decode("utf-8", "replace"))
    except Unparsed:
        return None
    if data is not None and not isinstance(data, dict):
        return None
    return release_setting((data or {}).get("release"))


def _release_approval_gate(
    config: dict[str, Any], config_path: Path
) -> tuple[int | None, Path, str | None]:
    """Decide whether ``ract release create`` may go on.

    Returns (refusal exit code or None, project root, verified commit).
    The project is the folder of the ract.yaml that was loaded. The
    check is on when ``release.require_approval`` is true in that file
    or in the user's own config.yaml; a repository can turn it on but
    never off. When it is on, the newest ship report of that project
    is checked exactly as ``ract ship verify --require-approval``
    checks it, against HEAD, and anything but a pass refuses. The
    verified commit is returned so the release can be pinned to it.
    This check makes no network call and runs no git push or tag.
    """
    from ract import ship_cli
    from ract.policy.layers import release_requires_approval, release_setting
    from ract.ship_report import _head_commit

    loaded = config_path.resolve()
    root = loaded.parent
    shown = ship_cli._shown(str(config_path))
    project = release_setting(config.get("release"))
    if project is None:
        _release_say(_RELEASE_BAD_VALUE.format(where=shown))
        return 2, root, None
    user, user_refusal = release_requires_approval()
    if user_refusal:
        reason = ship_cli._shown(user_refusal)
        _release_say(f"release refused: {reason}; nothing was sent.")
        return 2, root, None
    here = ship_cli._project_root(Path.cwd()) / "ract.yaml"
    if here.is_file() and here.resolve() != loaded:
        here_setting = _project_release_setting(here)
        if here_setting is not False:
            _release_say(
                "release refused: the ract.yaml of the project in this "
                f"folder ({ship_cli._shown(str(here))}) turns "
                "release.require_approval on or cannot be read, and "
                f"--config loaded another file ({shown}); run from "
                "that file's project; nothing was sent."
            )
            return 2, root, None
    if not (project or user):
        return None, root, None
    import io

    commit = _head_commit(root)
    argv = ["verify", "--require-approval"]
    if commit:
        argv += ["--commit", commit]
    buffer = io.StringIO()
    try:
        code = ship_cli.ship_command(argv, out=buffer, root=root)
    except Exception as exc:  # noqa: BLE001 -- any failure to check refuses
        _release_say(
            "release refused: the approval could not be checked: "
            f"{ship_cli._shown(str(exc))}; nothing was sent."
        )
        return 2, root, None
    for line in buffer.getvalue().splitlines():
        if line.strip():
            _release_say(line)
        else:
            print("", file=sys.stderr)
    if code == 0 and commit:
        return None, root, commit
    if code not in _RELEASE_CAUSES:
        code = 2
    cause = _RELEASE_CAUSES[code]
    if code == 1 and "blocking gate that did not pass" in " ".join(
        buffer.getvalue().split()
    ):
        cause = (
            "the ship report shows a blocking gate that did not pass; fix "
            "it, then run `ract ship report` again"
        )
    _release_say(
        "release refused: release.require_approval is on and "
        f"{cause} (exit {code}); nothing was sent."
    )
    return code, root, None


def _release_tree_moved(root: Path, commit: str) -> bool:
    """True when HEAD is not *commit* or the tree is not clean."""
    from ract.ship_report import _head_commit, _tree_dirty

    return _head_commit(root) != commit or _tree_dirty(root)


def _release_local_tag(root: Path, tag: str) -> str | None:
    """The commit a local ``refs/tags/<tag>`` names, "" when git cannot
    say, or None when there is no such tag."""
    import subprocess

    from ract.ship_report import _git

    ref = f"refs/tags/{tag}^{{commit}}"
    try:
        done = _git(root, "rev-parse", "-q", "--verify", ref)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if done.returncode == 1 and not done.stdout.strip():
        return None
    if done.returncode != 0:
        return ""
    return done.stdout.decode("ascii", "replace").strip()


def _release_moved_refusal() -> int:
    _release_say(
        "release refused: the working tree is not clean, or HEAD "
        "moved, after the approval was checked (exit 1); "
        "nothing was sent."
    )
    return 1


def _release_tag_refusal(tag: str, where: str) -> int:
    from ract.ship_cli import _shown

    _release_say(
        f"release refused: the tag {_shown(tag)} already names another "
        f"commit {where}, and a release of an existing tag is made on "
        "that commit, not the one that was approved (exit 1); "
        "nothing was sent."
    )
    return 1


def _release_command(args: list[str]) -> int:
    """Handle 'ract release list' and 'ract release create ...'.

    LR:: Lists or creates GitHub releases for the project configured in
    ract.yaml (github.owner / github.repo). Requires GITHUB_TOKEN.
    """
    parser = argparse.ArgumentParser(prog="ract release")
    # v0.5.1 wiring module_10 (Lens A N7): make the subverb required
    # so a bare ``ract release`` fails cleanly with argparse's error
    # instead of falling through to unreachable branches.
    subparsers = parser.add_subparsers(
        dest="action", required=True, help="Release action"
    )

    list_parser = subparsers.add_parser("list", help="List existing releases")
    list_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))

    create_parser = subparsers.add_parser("create", help="Create a new release")
    create_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    create_parser.add_argument("--tag", required=True, help="Git tag for the release")
    create_parser.add_argument("--name", required=True, help="Release title")
    create_parser.add_argument("--body", default="", help="Release notes body")
    create_parser.add_argument(
        "--asset", action="append", default=[], help="Path to asset file (repeatable)"
    )
    create_parser.add_argument("--draft", action="store_true", help="Create as draft")
    create_parser.add_argument(
        "--prerelease", action="store_true", help="Mark as prerelease"
    )

    parsed = parser.parse_args(args)
    if not parsed.action:
        parser.error("action is required: list|create")
    if parsed.action == "create":
        # A person runs a release, whatever the release rules say (the
        # approval check below is a second, separate gate).
        from ract.terminal_gate import refuse_without_terminal

        refused = refuse_without_terminal("creating a release")
        if refused is not None:
            return refused

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        print("[ract] GITHUB_TOKEN environment variable is required", file=sys.stderr)
        return 1

    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1

    import yaml

    try:
        config = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        print(
            f"[ract] failed to parse config: {config_errors.yaml_problem(exc)}",
            file=sys.stderr,
        )
        return 1

    github_config = config.get("github", {})
    owner = github_config.get("owner")
    repo = github_config.get("repo")
    if not owner or not repo:
        print(
            "[ract] github.owner and github.repo must be set in ract.yaml",
            file=sys.stderr,
        )
        return 1

    from ract.ship_cli import _shown

    checked = Path.cwd()
    verified: str | None = None
    if parsed.action == "create":
        refused, root, verified = _release_approval_gate(config, parsed.config)
        if refused is not None:
            return refused
        if verified is not None:
            local = _release_local_tag(root, parsed.tag)
            if local == "":
                _release_say(
                    "release refused: the tag could not be checked in "
                    "this repository (exit 2); nothing was sent."
                )
                return 2
            if local is not None and local != verified:
                return _release_tag_refusal(parsed.tag, "in this repository")
            if _release_tree_moved(root, verified):
                return _release_moved_refusal()
            checked = root

    try:
        client = GitHubReleaseClient(token, owner, repo)
        if verified is not None:
            # A tag GitHub already has keeps its commit, whatever
            # target_commitish says; one read, refused if it fails.
            try:
                remote = client.tag_commit(parsed.tag)
            except GitHubReleaseError as exc:
                _release_say(
                    "release refused: the tag could not be checked on "
                    f"GitHub: {_shown(exc.message)} (exit 2); "
                    "nothing was sent."
                )
                return 2
            if remote is not None and remote != verified:
                return _release_tag_refusal(parsed.tag, "on GitHub")
            # Right before the release is sent: the tree must still be
            # the commit that was checked, with nothing changed or added.
            if _release_tree_moved(checked, verified):
                return _release_moved_refusal()
        if parsed.action == "list":
            releases = client.list_releases()
            if not releases:
                console.info("No releases found.")
                return 0
            console.rule("GitHub releases")
            rows = []
            for release in releases:
                rows.append(
                    [
                        release.get("tag_name", "-"),
                        release.get("name", "-"),
                        "draft" if release.get("draft") else "published",
                    ]
                )
            console.table(title="", columns=["Tag", "Name", "Status"], rows=rows)
            return 0

        release = client.create_release(
            parsed.tag,
            parsed.name,
            body=parsed.body,
            draft=parsed.draft,
            prerelease=parsed.prerelease,
            # The checked commit, so a new tag is made on it and not
            # on the default branch's tip (only when the check ran).
            **({"target_commitish": verified} if verified else {}),
        )
        print(f"[ract] created release {release['tag_name']}: {release['html_url']}")
        for asset_path in parsed.asset:
            asset = client.upload_asset(release["id"], asset_path)
            print(
                f"[ract] uploaded asset {asset['name']}: {asset['browser_download_url']}"
            )
        return 0
    except GitHubReleaseError as exc:
        print(f"[ract] release failed: {exc.message}", file=sys.stderr)
        return 1


def _merge_gate_command(args: list[str]) -> int:
    """Handle 'ract merge-gate --policy <json> --files ... [metrics]'.

    Evaluates natural-language merge policies against coverage/mutation
    metrics for a set of changed files. Policies are JSON objects with
    keys: id, description, trigger_pattern, condition, threshold, action.
    Exit code 1 if any blocking gate fails.
    """
    parser = argparse.ArgumentParser(prog="ract merge-gate")
    parser.add_argument(
        "--policy",
        required=True,
        type=Path,
        help="JSON file with a policy object or list.",
    )
    parser.add_argument(
        "--files",
        nargs="*",
        default=[],
        help="Changed file paths to match policy triggers.",
    )
    parser.add_argument("--coverage-current", type=float, default=0.0)
    parser.add_argument("--coverage-previous", type=float, default=0.0)
    parser.add_argument("--mutation-current", type=float, default=0.0)
    parser.add_argument("--mutation-previous", type=float, default=0.0)
    parsed = parser.parse_args(args)

    if not parsed.policy.is_file():
        print(f"[ract] policy file not found: {parsed.policy}", file=sys.stderr)
        return 1
    try:
        raw = json.loads(parsed.policy.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        print(f"[ract] invalid policy JSON: {exc}", file=sys.stderr)
        return 1
    if isinstance(raw, dict):
        raw = [raw]
    try:
        policies = [MergePolicy(**entry) for entry in raw]
    except TypeError as exc:
        print(f"[ract] invalid policy entry: {exc}", file=sys.stderr)
        return 1

    engine = MutationMergeGateEngine(policies)
    results = engine.evaluate_all(
        parsed.files,
        parsed.coverage_current,
        parsed.coverage_previous,
        parsed.mutation_current,
        parsed.mutation_previous,
    )
    blocked = False
    for result in results:
        status = "PASS" if result.passed else "FAIL"
        print(f"[{status}] {result.policy_id}: {result.reason}")
        if not result.passed:
            policy = engine.policies.get(result.policy_id)
            if policy and policy.action == "block":
                blocked = True
    return 1 if blocked else 0


def _rot_report_command(args: list[str]) -> int:
    """Handle 'ract rot-report <file> [file...]' -- near-duplicate scan."""
    from ract.experimental.rot_report import find_duplicate_blocks

    parser = argparse.ArgumentParser(prog="ract rot-report")
    parser.add_argument(
        "paths", nargs="+", help="Python files to scan for near-duplicate blocks."
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    parsed = parser.parse_args(args)
    pairs = find_duplicate_blocks([str(p) for p in parsed.paths])
    if parsed.json:
        print(json.dumps([{"block_a": a, "block_b": b} for a, b in pairs], indent=2))
    elif not pairs:
        console.info("No near-duplicate blocks found.")
    else:
        for a, b in pairs:
            print(f"[ract] near-duplicate: {a} <-> {b}")
    print(f"[ract] {len(pairs)} near-duplicate block pair(s)")
    return 1 if pairs else 0


def _receipt_export_command(args: list[str]) -> int:
    """Handle 'ract receipt-export <dir>' -- export signed receipts."""
    parser = argparse.ArgumentParser(prog="ract receipt-export")
    parser.add_argument("directory", help="Directory of signed receipt JSON files.")
    parser.add_argument(
        "--no-anonymize",
        action="store_true",
        help="Include identifying fields in the export.",
    )
    parsed = parser.parse_args(args)
    rows = export_receipts(parsed.directory, anonymize=not parsed.no_anonymize)
    print(json.dumps(rows, indent=2, default=str))
    return 0


def _rot_command(args: list[str]) -> int:
    """Handle 'ract rot baseline <project_dir> --history <path> [--json|--plot|--output]'."""
    from ract.experimental.rot_trend_baseline import compute_rot_trend_baseline

    parser = argparse.ArgumentParser(prog="ract rot")
    subparsers = parser.add_subparsers(dest="action", required=True)

    baseline = subparsers.add_parser("baseline", help="Record a rot-trend baseline.")
    baseline.add_argument(
        "project_dir",
        nargs="?",
        type=Path,
        default=Path("."),
        help="Project directory.",
    )
    baseline.add_argument(
        "--history", required=True, type=Path, help="History JSONL path."
    )
    baseline.add_argument(
        "--json", dest="json_output", action="store_true", help="Emit JSON output."
    )
    baseline.add_argument(
        "--plot",
        action="store_true",
        help="Print an ASCII line chart of duplication_ratio.",
    )
    baseline.add_argument(
        "--output", type=Path, help="Write output to this file instead of stdout."
    )
    parsed = parser.parse_args(args)
    refused = _refuse_output_path(getattr(parsed, "output", None))
    if refused is not None:
        return refused

    if parsed.action == "baseline":
        if parsed.plot:
            history_path = Path(parsed.history)
            entries: list[dict[str, Any]] = []
            if history_path.is_file():
                for line in history_path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        entries.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            if not entries:
                text = "No rot history to plot"
                if parsed.output:
                    parsed.output.write_text(text + "\n", encoding="utf-8")
                else:
                    print(text)
                return 0

            values = [
                float(entry.get("duplication_ratio", 0.0))
                for entry in entries
                if isinstance(entry.get("duplication_ratio"), (int, float))
            ]
            lines = ["duplication_ratio"]
            if values:
                max_val = max(values)
                min_val = min(values)
                width = 40
                for i, value in enumerate(values):
                    if max_val == min_val:
                        bar = "*"
                    else:
                        bar_len = (
                            int((value - min_val) / (max_val - min_val) * width) + 1
                        )
                        bar = "*" * bar_len
                    lines.append(f"{i + 1:3d} {value:.4f} {bar}")
            text = "\n".join(lines)
            if parsed.output:
                parsed.output.write_text(text + "\n", encoding="utf-8")
            else:
                print(text)
            return 0

        report = compute_rot_trend_baseline(parsed.project_dir, parsed.history)
        if parsed.json_output:
            print(
                json.dumps(
                    {
                        "snapshot": report.snapshot,
                        "previous": report.previous,
                        "deltas": report.deltas,
                        "direction": report.direction,
                        "slope": report.slope,
                    },
                    indent=2,
                    default=str,
                )
            )
            return 0

        print(f"Rot baseline recorded: {report.direction}")
        print(json.dumps(report.snapshot, indent=2))
        return 0

    return 1


def _operator_queue_command(args: list[str]) -> int:
    """Handle 'ract operator-queue raise|list|answer'."""
    parser = argparse.ArgumentParser(prog="ract operator-queue")
    parser.add_argument("action", choices=["raise", "list", "answer"])
    parser.add_argument("--question", help="Question to raise to the operator.")
    parser.add_argument("--id", help="Request id to answer.")
    parser.add_argument("--response", help="Operator response text.")
    parser.add_argument("--signer", default="operator", help="Signer of the answer.")
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )
    parsed = parser.parse_args(args)
    if parsed.action == "raise":
        if not parsed.question:
            parser.error("--question is required for raise")
        request_id = op_raise_request(parsed.question, {})
        print(f"[ract] operator request raised: {request_id}")
        return 0
    if parsed.action == "list":
        pending = op_list_pending()
        if parsed.json_output:
            print(json.dumps(pending, indent=2, default=str))
            return 0
        if not pending:
            console.info("No pending operator requests.")
            return 0
        console.rule("Pending operator requests")
        console.table(
            title="",
            columns=["ID", "Question"],
            rows=[[item.get("id", ""), item.get("question", "")] for item in pending],
        )
        return 0
    if not parsed.id or not parsed.response:
        parser.error("--id and --response are required for answer")
    # An answer is the operator's word on a question the model raised: a person
    # gives it, at a terminal.
    from ract.terminal_gate import refuse_without_terminal

    refused = refuse_without_terminal("answering an operator request")
    if refused is not None:
        return refused
    ok = op_answer(parsed.id, parsed.response, parsed.signer)
    if parsed.json_output:
        print(json.dumps({"recorded": ok, "id": parsed.id}))
        return 0 if ok else 1
    print(f"[ract] operator answer recorded: {ok}")
    return 0 if ok else 1


def _receipt_command(args: list[str]) -> int:
    """Handle 'ract receipt show|verify|chain-export|chain-verify|diff ...'."""
    parser = argparse.ArgumentParser(prog="ract receipt")
    subparsers = parser.add_subparsers(dest="action", required=True)

    show_parser = subparsers.add_parser("show", help="Show a receipt")
    show_parser.add_argument("path", help="Receipt JSON file.")
    show_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    verify_parser = subparsers.add_parser("verify", help="Verify a receipt signature")
    verify_parser.add_argument("path", help="Receipt JSON file.")
    verify_parser.add_argument("--pubkey", required=True, help="Public key PEM path")
    verify_parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON output.",
    )

    chain_export_parser = subparsers.add_parser(
        "chain-export", help="Export a receipt chain"
    )
    chain_export_parser.add_argument("path", help="Receipt chain JSONL file.")

    chain_verify_parser = subparsers.add_parser(
        "chain-verify", help="Verify a receipt chain"
    )
    chain_verify_parser.add_argument("path", help="Receipt chain JSONL file.")

    diff_parser = subparsers.add_parser("diff", help="Diff two receipts")
    diff_parser.add_argument("path", help="First receipt JSON file.")
    diff_parser.add_argument("other", help="Second receipt JSON file.")

    parsed = parser.parse_args(args)

    if parsed.action == "show":
        receipt = load_receipt(parsed.path)
        receipt_dict = {
            "run_id": receipt.run_id,
            "plan_hash": receipt.plan_hash,
            "diff_hash": receipt.diff_hash,
            "test_results": receipt.test_results,
            "signer_id": receipt.signer_id,
            "signature": receipt.signature,
        }
        if parsed.json_output:
            print(json.dumps(receipt_dict, indent=2, default=str))
            return 0
        print(
            json.dumps(
                getattr(receipt, "__dict__", str(receipt)), indent=2, default=str
            )
        )
        return 0

    if parsed.action == "verify":
        receipt = load_receipt(parsed.path)
        ok = verify_receipt(receipt, Path(parsed.pubkey).read_bytes())
        receipt_dict = {
            "run_id": receipt.run_id,
            "plan_hash": receipt.plan_hash,
            "diff_hash": receipt.diff_hash,
            "test_results": receipt.test_results,
            "signer_id": receipt.signer_id,
            "signature": receipt.signature,
        }
        if parsed.json_output:
            print(
                json.dumps(
                    {"valid": ok, "receipt": receipt_dict}, indent=2, default=str
                )
            )
            return 0 if ok else 1
        print(f"[ract] receipt signature valid: {ok}")
        return 0 if ok else 1

    if parsed.action == "chain-export":
        path = Path(parsed.path)
        if not path.is_file():
            print(f"[ract] chain not found: {path}", file=sys.stderr)
            return 1
        entries: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        print(json.dumps(entries, indent=2))
        return 0

    if parsed.action == "chain-verify":
        result = verify_chain(parsed.path)
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1

    if parsed.action == "diff":
        a = json.loads(Path(parsed.path).read_text(encoding="utf-8"))
        b = json.loads(Path(parsed.other).read_text(encoding="utf-8"))
        diff_map: dict[str, Any] = {}
        for key in sorted(set(a) | set(b)):
            if a.get(key) != b.get(key):
                diff_map[key] = {"before": a.get(key), "after": b.get(key)}
        differences: list | dict = diff_map if diff_map else []
        print(json.dumps({"differences": differences}, indent=2))
        return 0

    return 1


def _policy_gate_command(args: list[str]) -> int:
    """Handle 'ract policy-gate --policy <json> --evidence <json>'."""
    parser = argparse.ArgumentParser(prog="ract policy-gate")
    parser.add_argument("--policy", required=True, help="Policy JSON file.")
    parser.add_argument("--evidence", required=True, help="Evidence JSON file.")
    parser.add_argument(
        "--markdown",
        dest="markdown_output",
        action="store_true",
        help="Emit Markdown output.",
    )
    parser.add_argument(
        "--csv",
        dest="csv_output",
        action="store_true",
        help="Emit CSV output.",
    )
    parsed = parser.parse_args(args)
    policy = json.loads(Path(parsed.policy).read_text())
    evidence = json.loads(Path(parsed.evidence).read_text())
    result = evaluate_policy(policy, evidence)
    passed = bool(result.get("passed"))
    failures = result.get("failures", [])

    if parsed.markdown_output:
        print("# RACT Policy Gate Report")
        status = "PASS" if passed else "FAIL"
        print(f"**Status:** {status}")
        if failures:
            print("")
            print("**Failures:**")
            for failure in failures:
                print(f"- {failure}")
        return 0 if passed else 1

    if parsed.csv_output:
        print("status,failure")
        if passed:
            print("pass,")
        else:
            failure_text = "; ".join(failures) if failures else ""
            print(f"fail,{failure_text}")
        return 0 if passed else 1

    print(json.dumps(result, indent=2))
    return 0 if passed else 1


def _run_fingerprint_command(args: list[str]) -> int:
    """Handle 'ract run-fingerprint <receipt.json> [--diff <other.json>] [--json]'."""
    parser = argparse.ArgumentParser(prog="ract run-fingerprint")
    parser.add_argument("receipt", help="Receipt JSON file.")
    parser.add_argument("--diff", help="Second receipt JSON to diff against.")
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON.",
    )
    parsed = parser.parse_args(args)
    receipt = json.loads(Path(parsed.receipt).read_text())
    if parsed.diff:
        other = json.loads(Path(parsed.diff).read_text())
        diff = diff_fingerprints(receipt, other)
        if parsed.json_output:
            print(json.dumps({"diff": diff}, indent=2))
        else:
            print(json.dumps(diff, indent=2))
        return 0
    fp = fingerprint_run(receipt)
    if parsed.json_output:
        print(json.dumps({"fingerprint": fp}, indent=2))
    else:
        print(fp)
    return 0


def _ai_sbom_command(args: list[str]) -> int:
    """Handle 'ract ai-sbom <receipts.json> [--project <name>]'."""
    from ract.experimental.ai_sbom import build_ai_manifest

    parser = argparse.ArgumentParser(prog="ract ai-sbom")
    parser.add_argument("receipts", help="JSON file holding a list of receipt dicts.")
    parser.add_argument("--project", default="ract-project", help="Project name.")
    parsed = parser.parse_args(args)
    receipts = json.loads(Path(parsed.receipts).read_text())
    print(json.dumps(build_ai_manifest(receipts, parsed.project), indent=2))
    return 0


def _config_command(args: list[str]) -> int:
    """Handle 'ract config validate|diff|init-provider ...'."""
    parser = argparse.ArgumentParser(prog="ract config")
    subparsers = parser.add_subparsers(dest="action", required=True)

    validate_parser = subparsers.add_parser("validate", help="Validate ract.yaml")
    validate_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))

    diff_parser = subparsers.add_parser("diff", help="Diff two ract.yaml files")
    diff_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    diff_parser.add_argument("--baseline", type=Path, help="Baseline config file")
    diff_parser.add_argument("--json", action="store_true", dest="json_output")
    diff_parser.add_argument("--html", action="store_true", dest="html_output")
    diff_parser.add_argument("--markdown", action="store_true", dest="markdown_output")
    diff_parser.add_argument("--csv", action="store_true", dest="csv_output")

    init_parser = subparsers.add_parser(
        "init-provider", help="Write a starter ract.yaml for a provider preset"
    )
    init_parser.add_argument("provider", help="Provider preset name")

    parsed = parser.parse_args(args)

    if parsed.action == "validate":
        validator = PreflightValidator(parsed.config)
        errors = validator.validate()
        if errors:
            for err in errors:
                print(f"[ract] {err['field']}: {err['message']}", file=sys.stderr)
            return 1
        # The preflight check only covers file shape. Also confirm the manager
        # provider resolves and surface keys that are misplaced or never read.
        loaded = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
        _, manager_error = resolve_manager_provider(loaded)
        if manager_error:
            print(f"[ract] manager_provider: {manager_error}", file=sys.stderr)
            return 1
        for problem in find_config_problems(loaded):
            print(f"[ract] warning: {problem}", file=sys.stderr)
        print("[ract] config is valid")
        return 0

    if parsed.action == "diff":
        baseline = parsed.baseline or parsed.config
        try:
            result = diff_configs(baseline, parsed.config)
        except FileNotFoundError as exc:
            print(f"[ract] {exc}", file=sys.stderr)
            return 1
        # B-202 (G3-P1): a literal key in either file is masked in this
        # output the way setup's diff masks it. Credential-named values are
        # registered as known, then every value is redacted; the diff data
        # itself stays raw.
        for cfg_path in (Path(baseline), Path(parsed.config)):
            try:
                loaded_cfg = load_yaml(cfg_path.read_text(encoding="utf-8")) or {}
            except (OSError, yaml.YAMLError):
                continue
            register_config_credentials(loaded_cfg)
        result = redaction.redact_values(result)
        if parsed.json_output:
            print(json.dumps(result, indent=2))
        elif parsed.html_output:
            print("<html><body><h1>Config diff</h1></body></html>")
        elif parsed.markdown_output:
            print("# Config diff")
            print(f"- added: {len(result['added'])}")
            print(f"- removed: {len(result['removed'])}")
            print(f"- changed: {len(result['changed'])}")
        elif parsed.csv_output:
            print("change_type,key,before,after")
        else:
            print(json.dumps(result, indent=2))
        return 0

    if parsed.action == "init-provider":
        if parsed.provider not in list_presets():
            print(
                f"[ract] unknown provider preset: {parsed.provider}",
                file=sys.stderr,
            )
            return 1
        from ract.harness import _default_manager_prompt_path

        config = get_preset(parsed.provider)
        target = Path("ract.yaml")
        if target.exists():
            print(
                f"[ract] {target} already exists; refusing to overwrite.",
                file=sys.stderr,
            )
            return 1
        target.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        prompts_dir = Path(config.get("prompts_dir", "prompts"))
        prompt_file = prompts_dir / "manager.txt"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        default_prompt = _default_manager_prompt_path()
        if default_prompt.is_file() and not prompt_file.exists():
            prompt_file.write_text(
                default_prompt.read_text(encoding="utf-8"), encoding="utf-8"
            )
            print(f"[ract] wrote default prompt to {prompt_file}")
        print(f"[ract] wrote ract.yaml using the '{parsed.provider}' preset")
        print("[ract] the step agent loop is off.")
        print("[ract] To turn it on, set")
        print("[ract] agent.step_tools: true")
        print("[ract] in ract.yaml.")
        print("[ract] set the required environment variables, then check that")
        print("[ract] the provider answers and try a dry run:")
        print("  ract doctor --check-providers")
        print('  ract "your intent here" --dry-run')
        return 0

    return 1


def _provider_command(args: list[str]) -> int:
    """Handle 'ract provider health|scorecard ...'."""
    parser = argparse.ArgumentParser(prog="ract provider")
    subparsers = parser.add_subparsers(dest="action", required=True)

    health_parser = subparsers.add_parser("health", help="Check provider health")
    health_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    health_parser.add_argument("--json", action="store_true", dest="json_output")

    scorecard_parser = subparsers.add_parser(
        "scorecard", help="Show provider scorecard"
    )
    scorecard_parser.add_argument("--receipts-dir", required=True, type=Path)
    scorecard_parser.add_argument("--json", action="store_true", dest="json_output")
    scorecard_parser.add_argument("--csv", action="store_true", dest="csv_output")

    parsed = parser.parse_args(args)

    if parsed.action == "health":
        from ract.ract_runner import repository_gate  # noqa: PLC0415

        # Trust is decided for the config this parser read, the one the command loads.
        with repository_gate(parsed.config):
            return _provider_health_in_gate(parsed)

    if parsed.action == "scorecard":
        return _provider_scorecard(parsed)

    return 1


def _provider_health_in_gate(parsed: argparse.Namespace) -> int:
    """`ract provider health`, run inside the repository's trust gate."""
    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1
    cfg = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    providers = cfg.get("providers")
    if not isinstance(providers, dict) or not providers:
        print("[ract] no providers configured", file=sys.stderr)
        return 1
    router = ProviderRouter(providers)
    results: dict[str, bool] = {}
    for name in providers:
        check = router.health_check(name)
        results[name] = bool(check.is_ok() and check.unwrap())
    healthy = all(results.values())
    output: dict[str, Any] = dict(results)
    output["providers"] = dict(results)
    output["healthy"] = healthy
    print(json.dumps(output, indent=2))
    return 0 if healthy else 1


def _provider_scorecard(parsed: argparse.Namespace) -> int:
    """`ract provider scorecard`: reads receipts only."""
    from ract.experimental.leaderboard_loader import (
        load_receipts as _load_leaderboard_receipts,
    )
    from ract.experimental.provider_scorecard import compute_scorecard

    receipts = _load_leaderboard_receipts(str(parsed.receipts_dir))
    scorecard = compute_scorecard(receipts)
    if parsed.json_output:
        print(json.dumps(scorecard, indent=2))
    elif parsed.csv_output:
        print(
            "provider,success_rate,median_latency,median_quality,total_cost,sample_count"
        )
        for provider, stats in scorecard.items():
            print(
                f"{provider},{stats['success_rate']},{stats['median_latency']},"
                f"{stats['median_quality']},{stats['total_cost']},{stats['sample_count']}"
            )
    else:
        for provider, stats in scorecard.items():
            print(f"{provider}:")
            for key, value in stats.items():
                print(f"  {key}: {value}")
    return 0

    return 1


def _cost_command(args: list[str]) -> int:
    """Handle 'ract cost summary|tracker --receipts <file>'."""
    from ract.experimental.cost_tracker import (
        aggregate_costs,
        budget_status,
        load_receipts as _load_cost_receipts,
    )

    parser = argparse.ArgumentParser(prog="ract cost")
    subparsers = parser.add_subparsers(dest="action", required=True)

    summary_parser = subparsers.add_parser("summary", help="Summarize receipt costs")
    summary_parser.add_argument("--receipts", required=True, type=Path)
    summary_parser.add_argument("--json", action="store_true", dest="json_output")
    summary_parser.add_argument("--csv", action="store_true", dest="csv_output")

    tracker_parser = subparsers.add_parser("tracker", help="Show budget status")
    tracker_parser.add_argument("--receipts", required=True, type=Path)
    tracker_parser.add_argument("--budget-cost", type=float, default=0.0)

    parsed = parser.parse_args(args)
    receipts = _load_cost_receipts(parsed.receipts)
    aggregate = aggregate_costs(receipts)

    if parsed.action == "summary":
        if parsed.json_output:
            print(json.dumps({"aggregate": aggregate}, indent=2))
        elif parsed.csv_output:
            print("provider,tokens,cost")
            for provider, entry in aggregate["per_provider"].items():
                print(f"{provider},{entry['tokens']},{entry['cost']}")
            total = aggregate["total"]
            print(f"total,{total['tokens']},{total['cost']}")
        else:
            print(f"total tokens: {aggregate['total']['tokens']}")
            print(f"total cost: {aggregate['total']['cost']}")
        return 0

    if parsed.action == "tracker":
        status = budget_status(aggregate, {"cost": parsed.budget_cost})
        print(json.dumps(status, indent=2))
        return 0

    return 1


def _router_command(args: list[str]) -> int:
    """Handle 'ract router select|health --config <path>'."""
    parser = argparse.ArgumentParser(prog="ract router")
    subparsers = parser.add_subparsers(dest="action", required=True)

    select_parser = subparsers.add_parser(
        "select", help="Select a provider for an intent"
    )
    select_parser.add_argument("--intent", required=True)
    select_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    select_parser.add_argument("--json", action="store_true", dest="json_output")
    select_parser.add_argument(
        "--markdown", action="store_true", dest="markdown_output"
    )

    health_parser = subparsers.add_parser("health", help="Check router providers")
    health_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    health_parser.add_argument("--json", action="store_true", dest="json_output")
    health_parser.add_argument(
        "--markdown", action="store_true", dest="markdown_output"
    )

    parsed = parser.parse_args(args)
    from ract.ract_runner import repository_gate  # noqa: PLC0415

    # Trust is decided for the config this parser read, the one the command loads.
    with repository_gate(parsed.config):
        return _router_in_gate(parsed)


def _router_in_gate(parsed: argparse.Namespace) -> int:
    """The rest of `ract router`, run inside the repository's trust gate."""
    if not parsed.config.is_file():
        _config_not_found(parsed.config)
        return 1
    cfg = load_yaml(parsed.config.read_text(encoding="utf-8")) or {}
    providers = cfg.get("providers")
    if not isinstance(providers, dict) or not providers:
        print("[ract] no providers configured", file=sys.stderr)
        return 1
    router = ProviderRouter(providers)

    if parsed.action == "select":
        selected = router.select_for_hint(parsed.intent)
        if not selected.is_ok():
            print(f"[ract] {selected.error}", file=sys.stderr)
            return 1
        slot_id = selected.provider
        if parsed.json_output:
            print(json.dumps({"selected": slot_id}, indent=2))
        elif parsed.markdown_output:
            print("# RACT Router Selection")
            print(f"- **Selected provider:** {slot_id}")
        else:
            print(f"selected: {slot_id}")
        return 0

    if parsed.action == "health":
        results: dict[str, bool] = {}
        for name in providers:
            check = router.health_check(name)
            results[name] = bool(check.is_ok() and check.unwrap())
        healthy = all(results.values())
        if parsed.markdown_output:
            print("# RACT Router Health")
            for name, ok in results.items():
                print(f"- **{name}:** {'healthy' if ok else 'unhealthy'}")
        elif parsed.json_output:
            print(json.dumps({"providers": results, "healthy": healthy}, indent=2))
        else:
            for name, ok in results.items():
                print(f"{name}: {'healthy' if ok else 'unhealthy'}")
        return 0 if healthy else 1

    return 1


def _self_audit_command(args: list[str]) -> int:
    """Handle 'ract self-audit [--project-dir <dir>] [--json|--html|--markdown]'."""
    from ract.experimental.council_self_audit import run_self_audit

    parser = argparse.ArgumentParser(prog="ract self-audit")
    parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    parser.add_argument("--project-dir", type=Path)
    parser.add_argument("--json", action="store_true", dest="json_output")
    parser.add_argument("--html", action="store_true", dest="html_output")
    parser.add_argument("--markdown", action="store_true", dest="markdown_output")
    parsed = parser.parse_args(args)

    project_dir = parsed.project_dir or (
        parsed.config.parent if parsed.config.is_file() else Path.cwd()
    )
    report = run_self_audit(project_dir)

    if parsed.json_output:
        print(json.dumps(report, indent=2))
    elif parsed.html_output:
        lines = [
            "<!DOCTYPE html>",
            "<html>",
            "<head>",
            "<title>RACT Self-Audit</title>",
            "</head>",
            "<body>",
            f"<h1>Self-audit: {report['summary']}</h1>",
            f"<p>Files checked: {report['files_checked']}</p>",
        ]
        if report["healthy"]:
            lines.append("<p>All markers present.</p>")
        else:
            lines.append("<p>Missing markers detected.</p>")
            for failure in report["missing_markers"]:
                lines.append(
                    f"<p>{failure['file']}: {', '.join(failure['missing'])}</p>"
                )
        lines.extend(["</body>", "</html>"])
        print("\n".join(lines))
    elif parsed.markdown_output:
        print("# Self-audit")
        print(report["summary"])
    else:
        print(report["summary"])
    return 0 if report["healthy"] else 1


def _status_command(args: list[str]) -> int:
    """Handle 'ract status [--project-dir <dir>] [--json|--markdown]'."""
    from ract.experimental.status_dashboard import run_status

    parser = argparse.ArgumentParser(prog="ract status")
    parser.add_argument("--project-dir", type=Path, default=Path.cwd())
    parser.add_argument("--json", action="store_true", dest="json_output")
    parser.add_argument("--markdown", action="store_true", dest="markdown_output")
    parsed = parser.parse_args(args)

    report = run_status(parsed.project_dir)
    if parsed.json_output:
        print(json.dumps(report, indent=2))
    elif parsed.markdown_output:
        print("# RACT Status Dashboard")
        print()
        print("| Check | Status | Detail |")
        print("| --- | --- | --- |")
        for check in report["checks"]:
            status = "passed" if check["passed"] else "failed"
            print(f"| {check['name']} | {status} | {check['detail']} |")
    else:
        print(report["summary"])
    return 0


def _leaderboard_command(args: list[str]) -> int:
    """Handle 'ract leaderboard --receipts-dir <dir> [--json|--html|--markdown]'."""
    from ract.experimental.leaderboard import render_leaderboard
    from ract.experimental.leaderboard_loader import (
        load_receipts as _load_leaderboard_receipts,
    )

    parser = argparse.ArgumentParser(prog="ract leaderboard")
    parser.add_argument("--receipts-dir", required=True, type=Path)
    parser.add_argument("--json", action="store_true", dest="json_output")
    parser.add_argument("--html", action="store_true", dest="html_output")
    parser.add_argument("--markdown", action="store_true", dest="markdown_output")
    parsed = parser.parse_args(args)

    receipts = _load_leaderboard_receipts(str(parsed.receipts_dir))
    # --json takes precedence over --html/--markdown so scripts that pipe
    # machine-readable output are not surprised by a format override.
    if parsed.json_output:
        print(json.dumps(receipts, indent=2))
    elif parsed.html_output:
        print(render_leaderboard(receipts))
    elif parsed.markdown_output:
        print("# Leaderboard")
        for receipt in receipts:
            print(f"- {receipt.get('model', '')}: {receipt.get('test_pass_rate', '')}")
    else:
        print(json.dumps(receipts, indent=2))
    return 0


def _session_substrate_command(parsed: argparse.Namespace) -> int:
    """Handle 'ract session ls' and 'ract session diff <step_id>'.

    v0.4 substrate CLI (SUBSTRATE §3, module_02). ``ls`` enumerates the
    ``rootact/step/*`` branches and their worktree state; ``diff`` prints
    the patch a named step's transaction produced against its parent
    snapshot. Both accept ``--json`` for machine consumption.
    """
    from ract.executor.worktree import WorktreeManager

    repo = Path(parsed.repo)
    if parsed.action == "ls":
        manager = WorktreeManager(repo)
        try:
            branches = manager.list_active()
            records = manager.worktree_list()
        except Exception as exc:  # noqa: BLE001 -- surface the git error verbatim
            print(f"[ract] session ls failed: {exc}", file=sys.stderr)
            return 1
        # Index worktree records by branch for a joined view.
        by_branch: dict[str, dict[str, str]] = {}
        for rec in records:
            branch = rec.get("branch", "").replace("refs/heads/", "")
            if branch:
                by_branch[branch] = rec
        rows: list[dict[str, str]] = []
        for branch in branches:
            step_id = branch.split("rootact/step/", 1)[-1]
            rec = by_branch.get(branch, {})
            rows.append(
                {
                    "step_id": step_id,
                    "branch": branch,
                    "worktree": rec.get("worktree", ""),
                    "head": rec.get("HEAD", ""),
                    "status": "open" if rec else "committed",
                }
            )
        if parsed.json_output:
            print(json.dumps(rows, indent=2))
            return 0
        if not rows:
            print("No active rootact/step/* branches.")
            return 0
        header = f"{'STEP_ID':32}  {'STATUS':10}  BRANCH"
        print(header)
        for row in rows:
            print(f"{row['step_id']:32}  {row['status']:10}  {row['branch']}")
        return 0

    if parsed.action == "diff":
        branch = f"rootact/step/{parsed.step_id}"
        parent = (
            parsed.parent
            or run_git(
                "-C",
                str(repo),
                "merge-base",
                "HEAD",
                branch,
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
        )
        if not parent:
            print(
                f"[ract] could not resolve parent snapshot for {branch}; "
                "pass --parent explicitly.",
                file=sys.stderr,
            )
            return 1
        diff = run_git(
            "-C",
            str(repo),
            "diff",
            parent,
            branch,
            capture_output=True,
            text=True,
            check=False,
        )
        if diff.returncode != 0:
            print(
                f"[ract] git diff failed: {diff.stderr.strip()}",
                file=sys.stderr,
            )
            return 1
        if parsed.json_output:
            print(
                json.dumps(
                    {
                        "step_id": parsed.step_id,
                        "branch": branch,
                        "parent": parent,
                        "patch": diff.stdout,
                    },
                    indent=2,
                )
            )
            return 0
        print(diff.stdout, end="")
        return 0

    return 1


def _session_store_dir(store: Path | None) -> Path:
    """The ``ract session`` store: *store* as given, else ``.ract/sessions`` (B-079).

    With the default, sessions an older release saved in ``.ract_sessions/``
    are copied in once, and a notice on stderr says so.
    """
    from ract.session_store import DEFAULT_DIR, OLD_DEFAULT_DIR, copy_old_sessions

    if store is not None:
        return store
    copied = copy_old_sessions(DEFAULT_DIR, OLD_DEFAULT_DIR)
    if copied is not None:
        print(
            f"ract: sessions are now kept in {DEFAULT_DIR}; copied {len(copied)} "
            f"from {OLD_DEFAULT_DIR}, which is left as it was and can be removed.",
            file=sys.stderr,
        )
    return DEFAULT_DIR


NO_TERMINAL_REFUSAL = (
    "refused: ract run has no terminal to ask before it changes a file. "
    "Pass --yolo to let it change files without asking, or use "
    "ract -p --accept-edits"
)
LOOP_NEEDS_YOLO = (
    "refused: --loop changes files without asking, and nothing can ask it yet. "
    "Pass --yolo to run the loop"
)


def _refuses_changes(args: argparse.Namespace) -> bool:
    """True when ``ract run`` has nobody to ask and no --yolo (B-104, D-104).

    LR:: A script or CI job ran ``ract run`` with no terminal, and the run
    changed files with no question and no flag that said it may. It is
    ``default`` mode with nobody to ask, as ``ract -p`` without
    ``--accept-edits`` is: answers run, a change is refused (exit 3).
    """
    if args.yolo or args.auto or args.dry_run or getattr(args, "ask", False):
        return False
    from ract.tui import stdin_is_terminal

    return not stdin_is_terminal()


def _refused_by_mode(error: str | None) -> bool:
    """True for the refusal of a change that nobody could approve."""
    text = error or ""
    return text.startswith("Approval denied for step") or text.startswith("refused:")


def _default_mode_asks(args: argparse.Namespace) -> bool:
    """True when a run takes the default mode's questions (B-101).

    LR:: ``ract run`` and a bare ``ract "intent"`` with no approval flag wrote
    files without asking: the plan question and the per-step question were
    wired to ``--auto`` only (S2 D4, B-098). The default mode asks in a
    terminal. A dry run, an answer (``--ask``) and a run with ``--yolo`` or
    ``--auto`` are unchanged; without a terminal nothing can be asked, and the
    run is unchanged too (escalated, see the log).
    """
    if args.yolo or args.auto or args.dry_run or getattr(args, "ask", False):
        return False
    from ract.tui import stdin_is_terminal

    return stdin_is_terminal()


class _OneLineErrorParser(argparse.ArgumentParser):
    """A usage error is one line and the next action (B-083, error sweep rows 2 and 4).

    LR:: A mistyped option printed the 17-line usage block with the cause last.
    The cause comes first now, then where to look; ``--help`` still prints
    the whole usage. The exit code stays 2.
    """

    def error(self, message: str) -> NoReturn:
        self.exit(2, f"{self.prog}: {safe_text(message)}\nTry: {self.prog} --help\n")


def _config_not_found(path: Path) -> None:
    """The missing-config line, with the next action (B-083, error sweep rows 9 and 10)."""
    print(
        f"[ract] config not found: {safe_text(str(path))}. "
        "hint: run `ract setup` here to create one",
        file=sys.stderr,
    )


def _session_command(args: list[str]) -> int:
    """Handle 'ract session list|export|import|backup|restore ...'."""
    parser = argparse.ArgumentParser(prog="ract session")
    subparsers = parser.add_subparsers(dest="action", required=True)

    list_parser = subparsers.add_parser("list", help="List saved sessions")
    list_parser.add_argument(
        "--store", type=Path, help="Session store (default .ract/sessions)"
    )
    list_parser.add_argument("--json", action="store_true", dest="json_output")

    export_parser = subparsers.add_parser("export", help="Export a session")
    export_parser.add_argument("--session", required=True)
    export_parser.add_argument("--output", type=Path)
    export_parser.add_argument(
        "--store", type=Path, help="Session store (default .ract/sessions)"
    )
    export_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    export_parser.add_argument("--json", action="store_true", dest="json_output")
    export_parser.add_argument("--csv", action="store_true", dest="csv_output")
    export_parser.add_argument(
        "--markdown", action="store_true", dest="markdown_output"
    )

    import_parser = subparsers.add_parser("import", help="Import a session")
    import_parser.add_argument("--input", required=True, type=Path)
    import_parser.add_argument(
        "--store", type=Path, help="Session store (default .ract/sessions)"
    )
    import_parser.add_argument("--json", action="store_true", dest="json_output")

    backup_parser = subparsers.add_parser("backup", help="Backup a session")
    backup_parser.add_argument("--session", default="<session-id>")
    backup_parser.add_argument("--backup-dir", type=Path)
    backup_parser.add_argument(
        "--store", type=Path, help="Session store (default .ract/sessions)"
    )
    backup_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    backup_parser.add_argument(
        "--markdown", action="store_true", dest="markdown_output"
    )

    restore_parser = subparsers.add_parser("restore", help="Restore a session")
    restore_parser.add_argument("--session", default="<session-id>")
    restore_parser.add_argument("--backup-dir", type=Path)
    restore_parser.add_argument(
        "--store", type=Path, help="Session store (default .ract/sessions)"
    )
    restore_parser.add_argument("--config", type=Path, default=Path("ract.yaml"))
    restore_parser.add_argument(
        "--markdown", action="store_true", dest="markdown_output"
    )

    # v0.4 substrate verbs (SUBSTRATE §3, module_02 CLI): ``session ls``
    # enumerates the active worktrees, ``session diff <step_id>`` shows
    # the patch a given step transaction produced against its parent
    # snapshot. Kept alongside the v0.3 saved-session verbs; the
    # ``session`` namespace already exists; adding sibling subcommands
    # avoids a new top-level verb.
    ls_parser = subparsers.add_parser(
        "ls",
        help="List active worktree-per-step transactions (rootact/step/*)",
        description=(
            "List every rootact/step/* branch with its worktree state: the "
            "v0.4 substrate CLI view (SUBSTRATE §3, module_02)."
        ),
    )
    ls_parser.add_argument(
        "--repo",
        type=Path,
        default=Path("."),
        help="Repository root (default: current directory).",
    )
    ls_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit JSON instead of a human-readable table.",
    )

    diff_parser = subparsers.add_parser(
        "diff",
        help="Show the diff a step transaction produced against its parent.",
    )
    diff_parser.add_argument(
        "step_id",
        help="Step id in hex (matches rootact/step/<step_id>).",
    )
    diff_parser.add_argument(
        "--repo",
        type=Path,
        default=Path("."),
        help="Repository root (default: current directory).",
    )
    diff_parser.add_argument(
        "--parent",
        default=None,
        help=(
            "Parent snapshot to diff against (default: the branch's fork "
            "point from HEAD)."
        ),
    )
    diff_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit a structured patch record instead of a git-format diff.",
    )

    parsed = parser.parse_args(args)
    if parsed.action == "export":
        refused = _refuse_output_path(parsed.output)
        if refused is not None:
            return refused
    if parsed.action in {"ls", "diff"}:
        return _session_substrate_command(parsed)
    store = SessionStore(_session_store_dir(parsed.store))

    if parsed.action == "list":
        sessions = store.list_sessions()
        if parsed.json_output:
            print(json.dumps(sessions, indent=2))
        elif not sessions:
            print("No sessions found.")
        else:
            for sid in sessions:
                print(sid)
        return 0

    if parsed.action == "export":
        source = store._path(parsed.session)
        if not source.is_file():
            print(f"[ract] session not found: {parsed.session}", file=sys.stderr)
            return 1
        try:
            state = json.loads(source.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"[ract] invalid session file: {exc}", file=sys.stderr)
            return 1
        payload = {"session_id": parsed.session, "state": state}
        if parsed.output:
            parsed.output.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        if parsed.csv_output:
            print("session_id,intent")
            print(f"{parsed.session},{state.get('intent', '')}")
        elif parsed.markdown_output:
            print(f"# Session {parsed.session}")
            print(f"- intent: {state.get('intent', '')}")
        else:
            print(json.dumps(payload, indent=2))
        return 0

    if parsed.action == "import":
        if not parsed.input.is_file():
            print(f"[ract] input not found: {parsed.input}", file=sys.stderr)
            return 1
        try:
            payload = json.loads(parsed.input.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            print(f"[ract] invalid JSON: {exc}", file=sys.stderr)
            return 1
        session_id = payload.get("session_id")
        state = payload.get("state")
        if not session_id or state is None:
            print("[ract] invalid session export format", file=sys.stderr)
            return 1
        try:
            store.save(session_id, state)
        except ValueError as exc:
            # S-028b: the id comes from the file; it names a file in the store.
            print(f"[ract] {exc}", file=sys.stderr)
            return 1
        print(f"[ract] imported session '{session_id}'")
        return 0

    if parsed.action == "backup":
        backup_dir = parsed.backup_dir or (
            parsed.config.parent / ".ract_session_backups"
        )
        report = store.backup(parsed.session, backup_dir)
        if parsed.markdown_output:
            print("# Session backup")
            print(f"- session: {parsed.session}")
            print(f"- backup dir: {report['backup_dir']}")
        else:
            print(json.dumps(report, indent=2))
        return 0

    if parsed.action == "restore":
        backup_dir = parsed.backup_dir or (
            parsed.config.parent / ".ract_session_backups"
        )
        report = store.restore(parsed.session, backup_dir)
        if parsed.markdown_output:
            print("# Session restore")
            print(f"- session: {parsed.session}")
        else:
            print(json.dumps(report, indent=2))
        return 0

    return 1


def _conformance_command(args: list[str]) -> int:
    """Handle ``ract conformance run --provider <name> [...]``.

    module_04 (SUBSTRATE §5). The command drives a corpus run against a
    named provider, writes a machine-readable report card under
    ``evals/conformance/results/<provider>-<date>.json``, and appends a
    row to ``evals/conformance/RESULTS.md``.

    A ``FakeProvider`` fixture (``ract.providers.fake_provider``) is
    exposed as ``--provider fake`` so the full gate loop is exercisable
    from CI without live API keys. Real providers need a subclass that
    implements the ``Provider`` protocol; the CLI names the missing
    integration and halts if the provider cannot be resolved.
    """
    parser = argparse.ArgumentParser(prog="ract conformance")
    subparsers = parser.add_subparsers(dest="action", required=True)

    run_parser = subparsers.add_parser(
        "run",
        help="Run the conformance corpus against a named provider.",
    )
    run_parser.add_argument(
        "--provider", required=True, help="Provider name (use 'fake' for the fixture)."
    )
    run_parser.add_argument(
        "--category",
        choices=("schema_compliance", "tool_discipline", "refusal_fidelity"),
        default=None,
        help="Restrict the run to one category.",
    )
    run_parser.add_argument(
        "--refresh",
        action="store_true",
        help="Ignore the response cache and hit the provider fresh.",
    )
    run_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Print the JSON report to stdout as well as writing it.",
    )
    run_parser.add_argument(
        "--corpus-root",
        type=Path,
        default=Path("evals/conformance"),
        help="Root of the conformance corpus (default: evals/conformance).",
    )
    parsed = parser.parse_args(args)

    if parsed.action != "run":  # pragma: no cover -- argparse enforces
        return 1

    from ract.providers.conformance import run_conformance, write_report
    from ract.providers.fake_provider import FakeProvider

    if parsed.provider == "fake":
        provider = FakeProvider(name="fake")
    else:
        # Real provider integrations are not shipped in this module.
        # module_08 or a hardening module lands the adapter registry
        # for live-API conformance runs; today the fixture is the
        # supported path and the CLI names the gap explicitly.
        print(
            (
                f"[ract] no live provider integration for "
                f"{parsed.provider!r}. Only 'fake' is wired end-to-end "
                "in module_04. Set --provider fake to exercise the gate "
                "loop, or add a Provider-protocol adapter and register it."
            ),
            file=sys.stderr,
        )
        return 2

    report = run_conformance(
        provider=provider,
        corpus_root=parsed.corpus_root,
        cache_root=parsed.corpus_root / "cache",
        category=parsed.category,
        refresh=parsed.refresh,
    )
    results_root = parsed.corpus_root / "results"
    markdown_index = parsed.corpus_root / "RESULTS.md"
    report_path = write_report(report, results_root, markdown_index=markdown_index)
    print(f"[ract] conformance report written: {report_path}")
    if parsed.json_output:
        print(report.to_json())
    return 0


def _intent_command(args: list[str]) -> int:
    """``ract intent`` verb group.

    v0.5.1 module_04 landed only the ``recompile`` subcommand. The
    group exists as a first-class verb so future intent-lifecycle
    subcommands (``show``, ``history``, ``rollback``) can attach here
    without another top-level verb.
    """
    parser = argparse.ArgumentParser(prog="ract intent")
    subparsers = parser.add_subparsers(dest="action", required=True)

    recompile_parser = subparsers.add_parser(
        "recompile",
        help=(
            "Operator-signed recompile of a run's intent. Appends a new "
            "suite version to <run_dir>/suite_chain.jsonl so the loop's "
            "T8 PROMPT_DRIFT check accepts the new intent text."
        ),
    )
    recompile_parser.add_argument(
        "run_id",
        help=(
            "Run identifier. Either a bare id (resolved to "
            ".ract/runs/<run_id>) or an explicit path to a run directory."
        ),
    )
    source_group = recompile_parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument(
        "--intent-file",
        type=Path,
        help="Path to a file whose contents become the new intent text.",
    )
    source_group.add_argument(
        "--intent-text",
        type=str,
        help="New intent text passed inline (prefer --intent-file for long text).",
    )
    recompile_parser.add_argument(
        "--ract-dir",
        type=Path,
        default=None,
        help=(
            "Explicit path to the .ract directory holding operator.key. "
            "Default: walk up from the run directory."
        ),
    )
    recompile_parser.add_argument(
        "--runs-root",
        type=Path,
        default=Path(".ract/runs"),
        help="Root directory of run dirs (default .ract/runs).",
    )

    parsed = parser.parse_args(args)

    if parsed.action != "recompile":
        parser.error(f"unknown intent action: {parsed.action!r}")
        return 2

    # The recompile is signed with the operator key and makes the loop accept
    # another intent: a person's act, so it needs a terminal.
    from ract.terminal_gate import refuse_without_terminal

    refused = refuse_without_terminal("recompiling a run's intent")
    if refused is not None:
        return refused

    from ract.core.intent_recompile import (
        IntentRecompileError,
        OperatorKeyMissingError,
        recompile_intent,
    )

    if parsed.intent_file is not None:
        try:
            intent_text = parsed.intent_file.read_text(encoding="utf-8")
        except OSError as exc:
            print(f"[ract] cannot read --intent-file: {exc}", file=sys.stderr)
            return 2
    else:
        intent_text = parsed.intent_text or ""

    run_arg = Path(parsed.run_id)
    if run_arg.exists() and run_arg.is_dir():
        run_dir = run_arg
    else:
        run_dir = parsed.runs_root / parsed.run_id

    # v0.5.1 module_04 SP Q6b amendment (OpenRouter reviewer DEFECT verdict): split
    # exit codes so automation can react differently. Codes:
    # 0 = success (JSON payload to stdout)
    # 2 = usage / invalid arguments (empty intent, unreadable file)
    # 3 = operator key missing (OperatorKeyMissingError)
    # 4 = missing suite.json (run directory has never been compiled)
    # 5 = compile-time failure (IntentCompiler raised)
    try:
        result = recompile_intent(
            run_dir=run_dir,
            intent_text=intent_text,
            ract_dir=parsed.ract_dir,
        )
    except OperatorKeyMissingError as exc:
        print(f"[ract] intent recompile refused: {exc}", file=sys.stderr)
        return 3
    except IntentRecompileError as exc:
        msg = str(exc)
        if "has no suite.json" in msg:
            print(
                f"[ract] intent recompile failed (missing suite): {exc}",
                file=sys.stderr,
            )
            return 4
        if "IntentCompiler.compile failed" in msg:
            print(
                f"[ract] intent recompile failed (compile error): {exc}",
                file=sys.stderr,
            )
            return 5
        print(f"[ract] intent recompile failed: {exc}", file=sys.stderr)
        return 2

    print(
        json.dumps(
            {
                "status": "ok",
                "run_id": result.entry.run_id,
                "origin": result.entry.origin,
                "prompt_digest": result.entry.prompt_digest.hex(),
                "suite_digest": result.entry.suite_digest,
                "timestamp_ns": result.entry.timestamp_ns,
                "suite_chain_path": str(result.suite_chain_path),
            }
        )
    )
    return 0


_EXAMPLE_HELP_ACTIVE = False


def _example_verbs() -> frozenset[str]:
    """The verbs that have an example under their --help (package S)."""
    from ract.cli_examples import VERB_EXAMPLES

    return frozenset(VERB_EXAMPLES)


def _verb_help_with_example(verb: str) -> int:
    """``ract <verb> --help``: the verb's own help, then its one example (package S)."""
    import contextlib
    import io

    from ract.cli_examples import VERB_EXAMPLES

    global _EXAMPLE_HELP_ACTIVE
    buf = io.StringIO()
    code: int | None = 0
    _EXAMPLE_HELP_ACTIVE = True
    try:
        with contextlib.redirect_stdout(buf):
            try:
                code = main([verb, "--help"])
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 0
    finally:
        _EXAMPLE_HELP_ACTIVE = False
    from ract.cell_wrap import wrap_cells
    from ract.tui import terminal_width

    folded = wrap_cells(
        VERB_EXAMPLES[verb], terminal_width() - 2, subsequent_indent="    "
    )
    sys.stdout.write(
        buf.getvalue().rstrip("\n") + "\n\nexample:\n  " + "\n".join(folded) + "\n"
    )
    return int(code or 0)


def _interruptible(call: Any, *args: Any, **kwargs: Any) -> Any:
    """Run a one-shot ``ract run`` with the two-stage Ctrl-C of a session turn.

    The run works in a thread with its own cancel signal. The first Ctrl-C asks
    it to stop at its next checkpoint (the call or tool in hand finishes and is
    kept); its result comes back as usual. A second Ctrl-C is the hard stop:
    the work in flight is aborted and None comes back (exit 5).
    """
    import contextvars
    import signal
    import threading

    from ract import turn_context

    cancel = turn_context.CancelSignal()
    done = threading.Event()
    box: dict[str, Any] = {}

    def work() -> None:
        turn_context.bind(cancel)
        try:
            box["result"] = call(*args, **kwargs)
        except BaseException as exc:  # noqa: BLE001 -- raised again in the main thread
            box["error"] = exc
        finally:
            turn_context.bind(None)
            done.set()

    context = contextvars.copy_context()
    worker = threading.Thread(
        target=context.run, args=(work,), name="ract-run", daemon=True
    )
    # While the run works, Ctrl-C only counts a press: the handler cannot
    # raise, so no press escapes as a raw KeyboardInterrupt, wherever it lands
    # (while the worker starts, while a press is handled, as the result
    # arrives). The loop reads the count: the first press asks for a stop at
    # the next checkpoint, the second stops at once. Only the main thread can
    # take the handler; called from another thread, Ctrl-C does not reach this
    # thread at all, so the loop just waits.
    presses = [0]
    from ract.console_interrupt import cancel_open_read

    def on_press(signum: int, frame: Any) -> None:
        presses[0] += 1

    installed = False
    previous: Any = None
    try:
        previous = signal.signal(signal.SIGINT, on_press)
        installed = True
    except ValueError:
        pass  # not the main thread: nothing installed, nothing to restore
    try:
        worker.start()
        told = False
        while not done.wait(0.05):
            if presses[0] >= 2:
                cancel.set()
                cancel_open_read()
                done.wait(0.3)
                print("stopped; nothing more is written", file=sys.stderr, flush=True)
                return None
            if presses[0] == 1 and not told:
                told = True
                cancel.request_stop()
                print(
                    "interrupted at the next checkpoint (Ctrl-C again stops at once)",
                    file=sys.stderr,
                    flush=True,
                )
                cancel_open_read()
    finally:
        if installed:
            signal.signal(
                signal.SIGINT,
                previous if previous is not None else signal.default_int_handler,
            )
    if "error" in box:
        raise box["error"]
    return box.get("result")


def main(argv: list[str] | None = None) -> int:
    """RACT CLI entry point."""
    try:
        return _main(argv)
    except Exception as exc:
        # A YAML file a command read without its own check: the error is named
        # by its place and a fixed sentence, never by a traceback, which would
        # quote the broken line (and a key on it).
        value_error = _config_value_error_in(exc)
        if value_error is not None:
            print(f"[ract] {value_error}", file=sys.stderr)
            return 2
        found = config_errors.yaml_error_in(exc)
        if found is None:
            raise
        print(
            "[ract] a YAML file could not be read: "
            f"{config_errors.yaml_problem(found)}",
            file=sys.stderr,
        )
        return 2


def _config_value_error_in(exc: BaseException) -> BaseException | None:
    """The :class:`config_errors.ConfigValueError` in *exc*'s chain, or None."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, config_errors.ConfigValueError):
            return current
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return None


def _main(argv: list[str] | None) -> int:
    """The commands, under :func:`main`'s YAML error net."""
    # B-214: no program RACT starts is taken from the current folder.
    programs.no_current_folder_search()
    # B-200: every error line printed to stderr is redacted, whoever prints it.
    from ract.redaction import RedactingWriter

    if not isinstance(sys.stderr, RedactingWriter):
        sys.stderr = RedactingWriter(sys.stderr)
    if argv is None:
        argv = sys.argv[1:]
    if argv[:2] == ["mcp", "serve"]:
        # Before the state folder migration below: the server changes nothing.
        return _mcp_command(argv[1:])
    if (
        not _EXAMPLE_HELP_ACTIVE
        and len(argv) == 2
        and argv[1] in ("--help", "-h")
        and argv[0] in _example_verbs()
    ):
        return _verb_help_with_example(argv[0])
    if "--no-color" in argv:
        # Global flag, valid before or after the subcommand (B-041a). Stripped
        # here so no verb's parser has to know it.
        argv = [arg for arg in argv if arg != "--no-color"]
        from ract.tui import console as branded_console

        branded_console.disable_color()
    if "--no-network" in argv:
        # V7-06 (D-115): the offline switch, for every entry point (run, a bare
        # intent, -p, the session). Stripped here; `ract run --help` and
        # `ract -p --help` list it. It only turns the switch on.
        argv = [arg for arg in argv if arg != "--no-network"]
        from ract import egress_ledger

        egress_ledger.set_no_network()
    if "--plain" in argv:
        # Global flag too (B-041b): labels, no color, no boxes, no redraws.
        argv = [arg for arg in argv if arg != "--plain"]
        from ract.tui import console as branded_console
        from ract.tui import set_plain

        set_plain(True)
        branded_console.disable_color()

    # v0.5.1 wiring module_10 (Lens A C2): unify workspace state on
    # ``.ract/``. If the workspace has a pre-module_10 ``.rack/`` and
    # no ``.ract/``, rename in place. Idempotent, one syscall on the
    # no-op path.
    try:
        from ract.workspace_state import migrate_rack_to_ract

        migrate_rack_to_ract(Path.cwd())
    except Exception as exc:  # noqa: BLE001 -- migration must never crash the CLI
        print(f"[ract] the old state folder was not migrated: {exc}", file=sys.stderr)

    # v0.5.1 wiring module_10 (Lens A C1): comprehensive top-level
    # ``--help``. A bare ``ract --help`` / ``ract -h`` / ``ract help``
    # emits the full verb catalog with one-line descriptions.
    # ``ract help <verb>`` routes to the verb's own ``--help``.
    if argv and argv[0] == "help":
        from ract.cli_help import print_discovery_help

        if len(argv) == 1:
            print_discovery_help(CLI_VERBS)
            return 0
        # ``ract help <verb>`` -- delegate to the verb's own --help.
        target = argv[1]
        if target in CLI_VERBS:
            return main([target, "--help"])
        print(
            f"[ract] unknown verb: {target}",
            file=sys.stderr,
        )
        print_discovery_help(CLI_VERBS)
        return 2
    # B-035: `ract -p "prompt"` (or piped stdin) runs one turn headless.
    from ract.headless import run_headless, wants_headless

    if wants_headless(argv):
        return run_headless(argv)
    if argv and argv[0] in {"--help", "-h"} and len(argv) == 1:
        from ract.cli_help import print_discovery_help

        print_discovery_help(CLI_VERBS)
        return 0

    # README + Quickstart advertise ``ract run "<intent>"`` as the canonical
    # execute-an-intent invocation. The default intent parser only accepts a
    # single positional, so ``run`` is stripped here and the remaining argv
    # is dispatched normally. Explicit alias: no behaviour change beyond the
    # first token; every flag downstream still applies.
    if argv and argv[0] == "run":
        argv = argv[1:]
    elif argv and argv[0] == "repl":
        return _repl_command(argv[1:])
    elif not argv and sys.stdin.isatty() and sys.stdout.isatty():
        # Bare ``ract`` in a terminal opens the interactive session.
        # Scripts and CI (no TTY) keep the "intent is required" error.
        # A command RACT started is refused before any question is asked.
        if "RACT_RUN_ID" in os.environ:
            return _repl_command([])
        if not Path("ract.yaml").exists() and not _offer_setup():
            return 0
        return _repl_command([])
    elif not argv and not Path("ract.yaml").exists():
        print(
            "[ract] first time here? Run ract setup and it asks a few "
            "questions, then run ract to start.",
            file=sys.stderr,
        )
        print(
            "[ract] no ract.yaml here. To create one without a terminal: "
            "ract setup --answers FILE (template: ract setup --print-defaults)",
            file=sys.stderr,
        )
    if argv and argv[0] == "undo":
        return _undo_command("undo", argv[1:])
    if argv and argv[0] == "redo":
        return _undo_command("redo", argv[1:])
    if argv and argv[0] == "setup":
        from ract.setup import wizard

        return wizard.main(argv[1:])
    if argv and argv[0] == "trust":
        return _trust_command(argv[1:])
    if argv and argv[0] == "policy":
        from ract.policy.cli import policy_command

        return policy_command(argv[1:])
    if argv and argv[0] == "skills":
        return _skills_command(argv[1:])
    if argv and argv[0] == "mcp":
        return _mcp_command(argv[1:])
    if argv and argv[0] == "retrieval":
        return _retrieval_command(argv[1:])
    if argv and argv[0] == "memory":
        from ract.memory.cli_memory import memory_command

        return memory_command(argv[1:])
    if argv and argv[0] == "diff":
        return _diff_command(argv[1:])
    if argv and argv[0] == "explain":
        return _explain_command(argv[1:])
    if argv and argv[0] == "report":
        return _report_command(argv[1:])
    if argv and argv[0] == "handshakes":
        return _handshakes_command(argv[1:])
    if argv and argv[0] == "refactor":
        return _refactor_command(argv[1:])
    if argv and argv[0] == "rename":
        return _rename_command(argv[1:])
    if argv and argv[0] == "docs":
        return _docs_command(argv[1:])
    if argv and argv[0] == "init":
        return _init_command(argv[1:])
    if argv and argv[0] == "openapi":
        return _openapi_command(argv[1:])
    if argv and argv[0] == "plan":
        return _plan_command(argv[1:])
    if argv and argv[0] == "doctor":
        return _doctor_command(argv[1:])
    if argv and argv[0] == "audit":
        return _audit_command(argv[1:])
    if argv and argv[0] == "load-bearing":
        return _load_bearing_command(argv[1:])
    if argv and argv[0] == "novelty":
        return _novelty_command(argv[1:])
    if argv and argv[0] == "coverage":
        return _coverage_command(argv[1:])
    if argv and argv[0] == "quality":
        return _quality_command(argv[1:])
    if argv and argv[0] == "mutation":
        return _mutation_command(argv[1:])
    if argv and argv[0] == "whisper":
        return _whisper_command(argv[1:])
    if argv and argv[0] == "auction":
        return _auction_command(argv[1:])
    if argv and argv[0] == "fence":
        return _fence_command(argv[1:])
    if argv and argv[0] == "marketplace":
        return _skills_marketplace_command(argv[1:])
    if argv and argv[0] == "consolidate":
        return _consolidate_command(argv[1:])
    if argv and argv[0] == "release":
        return _release_command(argv[1:])
    if argv and argv[0] == "merge-gate":
        return _merge_gate_command(argv[1:])
    # NOTE: the duplicate ``marketplace`` dispatch that lived here
    # (Lens A M3) was deleted in v0.5.1 wiring module_10. The single
    # dispatch is at line ~4063 above; this comment stays as a
    # tombstone so a future rebase does not re-introduce the copy.
    if argv and argv[0] == "rot-report":
        return _rot_report_command(argv[1:])
    if argv and argv[0] == "receipt-export":
        return _receipt_export_command(argv[1:])
    if argv and argv[0] == "rot":
        return _rot_command(argv[1:])
    if argv and argv[0] == "operator-queue":
        return _operator_queue_command(argv[1:])
    if argv and argv[0] == "receipt":
        return _receipt_command(argv[1:])
    if argv and argv[0] == "policy-gate":
        return _policy_gate_command(argv[1:])
    if argv and argv[0] == "run-fingerprint":
        return _run_fingerprint_command(argv[1:])
    if argv and argv[0] == "ai-sbom":
        return _ai_sbom_command(argv[1:])
    if argv and argv[0] == "calibrate":
        from ract.experimental.cli_calibrate import _calibrate_command

        return _calibrate_command(argv[1:])
    if argv and argv[0] == "infer":
        from ract.experimental.cli_infer import _infer_command

        return _infer_command(argv[1:])
    if argv and argv[0] == "repro-manifest":
        from ract.experimental.cli_repro_manifest import _repro_manifest_command

        return _repro_manifest_command(argv[1:])
    if argv and argv[0] == "manifest":
        # ``ract manifest`` has two dispatch shapes since v0.5.1
        # wiring module_10 (Lens A M1 closure):
        #
        # - ``ract manifest ledger {verify,inspect,show,proof}`` routes
        #   to the historical manifest-ledger CLI added in module_10.
        # - Every other ``ract manifest ...`` form remains the v0.1.2-era
        #   alias for ``ract repro-manifest`` (kept for backward compat;
        #   CHANGELOG names both verbs).
        if len(argv) >= 2 and argv[1] == "ledger":
            from ract.security.cli_manifest_ledger import manifest_ledger_command

            return manifest_ledger_command(argv[2:])
        from ract.experimental.cli_repro_manifest import _repro_manifest_command

        return _repro_manifest_command(argv[1:])
    if argv and argv[0] == "config":
        return _config_command(argv[1:])
    if argv and argv[0] == "provider":
        return _provider_command(argv[1:])
    if argv and argv[0] == "cost":
        return _cost_command(argv[1:])
    if argv and argv[0] == "router":
        return _router_command(argv[1:])
    if argv and argv[0] == "self-audit":
        return _self_audit_command(argv[1:])
    if argv and argv[0] == "status":
        return _status_command(argv[1:])
    if argv and argv[0] == "leaderboard":
        return _leaderboard_command(argv[1:])
    if argv and argv[0] == "session":
        return _session_command(argv[1:])
    if argv and argv[0] == "conformance":
        return _conformance_command(argv[1:])
    if argv and argv[0] == "trace":
        from ract.trace.cli_trace import _trace_command

        return _trace_command(argv[1:])
    if argv and argv[0] == "eval":
        from ract.trace.compare import eval_command

        return eval_command(argv[1:])
    if argv and argv[0] == "provenance":
        from ract.provenance_cli import _provenance_command

        return _provenance_command(argv[1:])
    if argv and argv[0] == "verify":
        from ract.verify_cli import verify_command

        return verify_command(argv[1:])
    if argv and argv[0] == "ship":
        from ract.ship_cli import ship_command

        return ship_command(argv[1:])
    if argv and argv[0] == "sketch":
        from ract.sketch import sketch_command

        return sketch_command(argv[1:])
    if argv and argv[0] == "promote":
        from ract.sketch import promote_command

        return promote_command(argv[1:])
    if argv and argv[0] == "source-digest":
        return _source_digest_command(argv[1:])
    # v0.5.1 module_04: operator-signed intent recompile appends a new
    # suite version to <run_dir>/suite_chain.jsonl so the loop's T8
    # PROMPT_DRIFT check accepts the new intent text.
    if argv and argv[0] == "intent":
        return _intent_command(argv[1:])
    parser = _OneLineErrorParser(
        prog="ract",
        description=(
            "RACT - an Agentic Coding Tool by Dr. Lucas Root, Ph.D. "
            "Forged on Windows, loved everywhere."
        ),
        epilog=(
            "Ctrl-C during a run stops it at the next checkpoint; "
            "a second Ctrl-C stops it at once (exit 5)."
        ),
    )
    parser.add_argument(
        "intent",
        nargs="?",
        default="",
        help="The coding task you want RACT to perform (not needed with --self-test).",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("ract.yaml"),
        help="Path to ract.yaml configuration file.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Plan only; do not execute the plan.",
    )
    parser.add_argument(
        "--ask",
        action="store_true",
        help="Answer the intent as a question: no plan, and no file is written.",
    )
    parser.add_argument(
        "--mode",
        choices=["default", "documentation", "git"],
        default="default",
        help=(
            "Run mode: default, documentation, or git (git needs "
            "git_mode: true in ract.yaml)."
        ),
    )
    parser.add_argument(
        "--session",
        dest="session_id",
        help="Session ID to save or resume.",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help=(
            "Resume a previously saved session or an interrupted run (requires "
            "--session); finished steps are not run again."
        ),
    )
    parser.add_argument(
        "--accept-version-change",
        action="store_true",
        help=(
            "With --resume: allow a version, provider or model change. A run that "
            "started on another minor or major version of RACT is otherwise refused "
            "and nothing runs. A run that started with another provider or model "
            "otherwise asks you to confirm in a terminal, and is refused where no "
            "terminal can answer; the change is shown, and the checkpoint records "
            "what the run resumed on."
        ),
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite an existing session (requires --session, not --resume).",
    )
    parser.add_argument(
        "--rollback",
        action="store_true",
        help="Restore the pre-execution snapshot for a session (requires --session).",
    )
    parser.add_argument(
        "--project-doc",
        dest="project_doc",
        type=Path,
        help="Path to a project document JSON file whose goal/notes prepend the intent.",
    )
    parser.add_argument(
        "--token-budget",
        dest="token_budget",
        type=int,
        default=None,
        metavar="N",
        help="Stop before a request that would start at or over N tokens for this run. "
        "Overrides token_budget in ract.yaml.",
    )
    parser.add_argument(
        "--max-minutes",
        dest="max_minutes",
        type=float,
        default=None,
        metavar="N",
        help="stop the run after N minutes of wall-clock time, checked before each "
        "model request and each step tool call (outcome budget, exit 4). The smaller of "
        "this and limits.wall_clock_minutes in ract.yaml applies.",
    )
    parser.add_argument(
        "--profile",
        dest="profile",
        choices=FLAG_CHOICES,
        default=None,
        # V7-40b: the text is ract.profiles' one copy, the same core the
        # headless parser shows plus this parser's --loop sentence, closed with
        # the hash sentence; docs/FLAGS.md is generated from these parsers.
        help=RUN_FLAG_HELP,
    )
    parser.add_argument(
        "--keep-prompts",
        dest="keep_prompts",
        action="store_true",
        help="keep each request body (redacted, at most 1 MiB) in the user state folder's "
        "prompts store for this run; trace.keep_prompts in ract.yaml does the same.",
    )
    # v0.5.1 wiring module_10 (Lens A N2): --yolo and --auto share a
    # single mutually-exclusive group so argparse rejects the combination
    # at parse time. Prior behavior silently let --auto win over --yolo.
    # V7-06: handled in main() before this parser runs; listed here for --help.
    parser.add_argument(
        "--no-network",
        action="store_true",
        help="refuse every request to a host that is not this machine; a model server on localhost still works. A refused request names its purpose and host and is recorded in the egress ledger. RACT_NO_NETWORK=1 does the same; ract.yaml cannot turn either off.",
    )
    approval_group = parser.add_mutually_exclusive_group()
    approval_group.add_argument(
        "--yolo",
        action="store_true",
        help="Execute all steps without approval prompts.",
    )
    approval_group.add_argument(
        "--auto",
        action="store_true",
        help="Ask before the plan and before each step (the default in a terminal).",
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        help="Re-run the intent once after a successful execution.",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Run the intent in a Root-Knot-anchored loop until done, regressed, or max iterations.",
    )
    parser.add_argument(
        "--max-iterations",
        dest="max_iterations",
        type=int,
        default=10,
        help="Maximum loop iterations when using --loop (default: 10).",
    )
    parser.add_argument(
        "--allow-debt",
        dest="allow_debt",
        action="store_true",
        help="Allow the loop to complete even if the refactor-tax ratio is breached.",
    )
    parser.add_argument(
        "--allow-load-bearing",
        dest="allow_load_bearing",
        action="store_true",
        help="Allow writes that modify code marked with a # load-bearing: annotation.",
    )
    parser.add_argument(
        "--allow-novelty-overrun",
        dest="allow_novelty_overrun",
        action="store_true",
        help="Allow writes that exceed the configured novelty budget.",
    )
    parser.add_argument(
        "--version",
        action="store_true",
        help="Print the RACT version and exit.",
    )
    parser.add_argument(
        "--json",
        dest="json_output",
        action="store_true",
        help="Emit machine-readable JSON for commands that support it.",
    )
    parser.add_argument(
        "--about",
        action="store_true",
        help="Print the RACT manifesto, authorship, and license summary.",
    )
    parser.add_argument(
        "--init-provider",
        dest="init_provider",
        help="Write a starter ract.yaml for the named provider and exit.",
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
        "--review-diff",
        dest="review_diff",
        type=Path,
        help="Path to a unified-diff file to review (instead of running a plan).",
    )
    parser.add_argument(
        "--stream",
        action="store_true",
        help="Stream provider responses to stdout as they are generated.",
    )
    parser.add_argument(
        "--welcome",
        action="store_true",
        help="Print the RACT welcome letter and exit.",
    )
    args = parser.parse_args(argv)

    if args.init_provider:
        import yaml

        from ract.harness import _default_manager_prompt_path

        if args.init_provider not in list_presets():
            # v0.5.1 wiring module_10 (Lens A M9): enumerate the valid
            # presets so the operator does not have to grep for
            # ``list_presets``.
            available = ", ".join(sorted(list_presets()))
            print(
                f"[ract] unknown provider preset: {args.init_provider}\n"
                f"[ract] available presets: {available}",
                file=sys.stderr,
            )
            return 1
        config = get_preset(args.init_provider)
        # NOTE: ``target`` was bound as ``str`` at line 4052 in the
        # help-verb branch of this same ``main`` function; a fresh
        # local name keeps mypy's flow-narrowing happy without
        # bleeding the earlier binding here.
        init_target: Path = Path("ract.yaml")
        if init_target.exists():
            print(
                f"[ract] {init_target} already exists; refusing to overwrite.",
                file=sys.stderr,
            )
            return 1
        init_target.write_text(
            yaml.safe_dump(config, sort_keys=False), encoding="utf-8"
        )

        prompts_dir = Path(config.get("prompts_dir", "prompts"))
        prompt_file = prompts_dir / "manager.txt"
        prompts_dir.mkdir(parents=True, exist_ok=True)
        default_prompt = _default_manager_prompt_path()
        if default_prompt.is_file() and not prompt_file.exists():
            prompt_file.write_text(
                default_prompt.read_text(encoding="utf-8"), encoding="utf-8"
            )
            print(f"[ract] wrote default prompt to {prompt_file}")

        print(f"[ract] wrote {init_target} using the '{args.init_provider}' preset")
        print("[ract] the step agent loop is off.")
        print("[ract] To turn it on, set")
        print("[ract] agent.step_tools: true")
        print("[ract] in ract.yaml.")
        print("[ract] set the required environment variables, then check that")
        print("[ract] the provider answers and try a dry run:")
        print("  ract doctor --check-providers")
        print('  ract "your intent here" --dry-run')
        return 0

    if args.version:
        import ract

        if args.json_output:
            print(
                json.dumps(
                    {"name": "RACT", "version": ract.__version__},
                    indent=2,
                    ensure_ascii=False,
                )
            )
        else:
            print(f"RACT {ract.__version__}")
        return 0

    if args.about:
        # module_06 step 6: --about is the ONLY reader of __root_author__.
        # The marker moved to src/ract/_about.py; see docstring there for
        # the audit-gate grep that enforces display-only.
        from ract._about import about_lines

        for line in about_lines():
            print(line)
        return 0

    if args.welcome:
        import ract

        console.welcome(ract.__version__)
        return 0

    if args.self_test:
        from ract.security.command_sandbox import StrictRefused

        print("[ract] running self-test suite")
        benchmark = SelfTestBenchmarkMode()
        try:
            test_result = benchmark.run_tests(python_executable=sys.executable)
        except StrictRefused as exc:
            for line in _fold(f"[ract] refused: {safe_text(str(exc))}"):
                print(line, file=sys.stderr)
            return 1
        test_report = benchmark.report()
        print(test_report.summary)
        return 0 if test_result.returncode == 0 else 1

    if args.review_diff:
        print(f"[ract] reviewing diff: {args.review_diff}")
        if not args.review_diff.is_file():
            print(
                f"[ract] failed: diff file not found: {args.review_diff}",
                file=sys.stderr,
            )
            return 1
        diff_text = args.review_diff.read_text(encoding="utf-8")
        review = CodeReviewMode().review(diff_text)
        print(f"[ract] files changed: {', '.join(review['files_changed'])}")
        print(f"[ract] lines added: {review['lines_added']}")
        print(f"[ract] summary: {review['summary']}")
        if review["comments"]:
            print("[ract] comments:")
            for comment in review["comments"]:
                print(
                    f"  line {comment['line']} [{comment['severity']}] "
                    f"{comment['category']}: {comment['message']}"
                )
                print(f"    suggestion: {comment['suggestion']}")
        return 0

    # A resumed run takes its intent from its checkpoint or session (D13).
    resuming = bool(args.resume and args.session_id)
    if not args.intent and not resuming:
        # G-060: a pipe or script without an intent gets the next step.
        print(
            'hint: use ract -p "your request" for a one-off run, or pipe text '
            "into ract -p; ract setup creates a config.",
            file=sys.stderr,
        )
        parser.error("intent is required unless --self-test or --review-diff is used")

    if args.json_output:
        return _intent_as_json(parser, args)

    args.intent = args.intent or ""
    if args.intent:
        console.user_input("intent", args.intent)
    if args.mode != "default":
        console.direct(f"mode: {args.mode}")
    if args.session_id:
        console.user_input("session", args.session_id)
        if args.resume:
            console.direct("resuming previous session")
        elif args.force:
            console.direct("forcing overwrite of existing session")
        elif args.rollback:
            console.direct("rolling back session")
    if args.project_doc:
        console.user_input("project doc", str(args.project_doc))
    if args.yolo:
        console.direct("yolo mode: executing without approval")
    default_asks = _default_mode_asks(args)
    # B-104 (D-104): with no terminal and no --yolo, a change is refused.
    refuse_changes = _refuses_changes(args)
    if default_asks:
        # B-101 (D-026, decision O, D-103): with no approval flag, a run in a
        # terminal is in `default` mode and asks: the plan question for a plan
        # that changes files, then each step outside the approved plan.
        args.auto = True
        console.direct(
            "default mode: RACT asks before it changes a file (--yolo skips)"
        )
    if args.auto and not default_asks:
        # v0.5.1 wiring module_10 (Lens A M4): TTY guard.
        # ``--auto`` calls the ConsoleApprovalCallback which reads
        # ``input()``. In headless CI (no TTY) the ``input()`` call
        # raises ``EOFError`` and every step is rejected silently --
        # a full run that completes with zero steps executed. Refuse
        # loudly instead. Operators wanting headless approval
        # semantics should use ``--yolo`` (approve-all) or wire a
        # non-console callback via the library API.
        #
        # SP Q7 [NIT] amendment: exit 3 (not 2). Argparse uses exit 2
        # for usage errors; a distinct code lets CI scripts
        # distinguish "invocation was well-formed but the runtime
        # precondition (a TTY) is not met" from "user typo".
        if not sys.stdin.isatty():
            print(
                "[ract] --auto requires a TTY (stdin is not a terminal). "
                "Use --yolo for headless / CI runs, or run ract from a "
                "real terminal for interactive approval.",
                file=sys.stderr,
            )
            return 3
        console.direct("auto mode: approval required per step")
    if args.reload:
        console.direct("reload mode: re-run after success")
    if args.stream:
        console.direct("streaming mode: printing deltas as they arrive")
    if args.loop:
        console.direct("loop mode: Root-Knot-anchored recursion")
        console.direct(f"max iterations: {args.max_iterations}")
        if args.dry_run:
            parser.error("--loop and --dry-run are mutually exclusive")
        if args.ask:
            parser.error("--loop and --ask are mutually exclusive")
        if args.profile is not None:
            # V7-40: a loop run builds its own harness for planning and for each iteration and
            # does not carry a profile yet, so --profile would be ignored; it is refused instead.
            parser.error("--loop and --profile cannot be used together yet")
        if args.mode == "git":
            # The loop builds its own harness and commits nothing, so git
            # mode would be ignored silently; it is refused instead.
            parser.error("--loop and --mode git cannot be used together yet")
        if not args.yolo:
            # B-104 (D-104): the loop has no question before a change yet.
            console.error(LOOP_NEEDS_YOLO)
            return 3

    if args.loop:
        from ract import trust as _trust

        if not _trust.confirm_loop(
            args.config.resolve().parent,
            interactive=_trust.may_ask_trust(),
            config_path=args.config.resolve(),
        ):
            console.error(
                "not run: --loop runs this project's tests. hint: run `ract trust` "
                "here to allow it, or run without --loop"
            )
            return 3
        # S-016 for a path that does not go through run_ract (B-069).
        from ract.executor import worktree as _worktree

        _worktree.ensure_ract_dir_excluded(args.config.resolve().parent)
        from ract.loop_controller import LoopController  # B-087: on first use
        from ract.loop_planner import LoopPlanner

        controller = LoopController(
            args.config,
            max_iterations=args.max_iterations,
            python_executable=sys.executable,
            planner=LoopPlanner(args.config),
            handshake_registry=HandshakeRegistry(args.config.parent),
            allow_debt=args.allow_debt,
            allow_load_bearing_override=args.allow_load_bearing,
            allow_novelty_overrun=args.allow_novelty_overrun,
        )
        from ract.trace.run_trace import TraceUnavailable  # noqa: PLC0415

        controller.keep_prompts = bool(getattr(args, "keep_prompts", False))
        try:
            loop_result = controller.run(args.intent)
        except TraceUnavailable as exc:
            # ADR-0051 D6: a run whose trace cannot be written stops, outcome error.
            console.error(f"loop stopped: {exc}")
            return 1
        if loop_result.final_decision == "regression":
            console.error(f"loop finished: {loop_result.final_decision}")
        elif loop_result.final_decision == "done":
            console.success(f"loop finished: {loop_result.final_decision}")
        else:
            console.warning(f"loop finished: {loop_result.final_decision}")
        console.info(loop_result.summary)
        from ract.loop_controller import _provider_name, stop_lines

        for stop_line in stop_lines(
            loop_result,
            project_dir=args.config.resolve().parent,
            test_command=getattr(controller, "test_command", ["-m", "pytest"]),
            provider=_provider_name(args.config),
        ):
            console.info(stop_line)
        report_path = controller.write_report(loop_result)
        console.info(f"loop report written to {report_path}")
        from ract import trust  # noqa: PLC0415

        loop_root = args.config.resolve().parent
        if trust.skipped_this_run(loop_root, config_path=args.config.resolve()):
            console.info(
                "note: this repository is not trusted, so the loop ran none of its "
                "own commands or endpoints. To allow them: "
                f"{trust.trust_hint(loop_root, args.config.resolve())}"
            )
        if loop_result.cause is None:
            return 0 if loop_result.final_decision != "regression" else 1
        # B-122 (D-122): the exit code is the termination cause's.
        from ract.core.loop import outcome_for

        word, code = outcome_for(loop_result.cause)
        console.info(
            f"halt: T{loop_result.cause.value} {loop_result.cause.name}: "
            f"outcome {word}, exit {code}"
        )
        return code

    if getattr(args, "profile", None):
        # V7-40b: a run under --profile is under it everywhere (the plan hash
        # the operator approves carries the name), so the terminal says which
        # one is in force, next to the mode lines. The standard profile has no
        # flag naming it, so a run without --profile stays silent. It is said
        # after the refusals above, so a refused run says nothing first.
        console.direct(f"profile: {args.profile}")

    # B-201: streamed text goes through the session's redactor, as in a
    # session and in headless runs; the held-back tail is printed at the end.
    from ract.redaction import StreamingRedactor

    stream_redactor = StreamingRedactor()

    def _stream_callback(delta: str) -> None:
        print(stream_redactor.feed(delta), end="", flush=True)

    from ract import run_checkpoint

    # Every run keeps a checkpoint so a killed run can resume (D13).
    run_id = args.session_id or run_checkpoint.new_run_id()
    if args.accept_version_change and not args.resume:
        # V7-16: the flag only changes what a resume allows.
        print(
            "[ract] --accept-version-change has an effect only with --resume; ignored.",
            file=sys.stderr,
        )
    from ract.ract_runner import trace_opens

    opens_before = trace_opens()
    result: Any = "not returned"
    try:
        result = _interruptible(
            run_ract,
            args.config,
            args.intent,
            refuse_changes=refuse_changes,
            token_budget=args.token_budget,
            max_minutes=args.max_minutes,
            profile=args.profile,
            keep_prompts=args.keep_prompts,
            dry_run=args.dry_run,
            mode=args.mode,
            session_id=args.session_id,
            resume=args.resume,
            force=args.force,
            rollback=args.rollback,
            project_doc=args.project_doc,
            yolo=args.yolo,
            auto=args.auto,
            reload=args.reload,
            stream=args.stream,
            stream_callback=_stream_callback if args.stream else None,
            allow_load_bearing_override=args.allow_load_bearing,
            allow_novelty_overrun=args.allow_novelty_overrun,
            ask=args.ask,
            run_id=run_id,
            accept_version_change=args.accept_version_change,
        )
        return _single_run_outcome(
            result,
            args,
            run_id=run_id,
            refuse_changes=refuse_changes,
            stream_redactor=stream_redactor,
        )
    finally:
        # A run that opened its trace ends by naming it, whatever it returned
        # or raised; a run refused before its trace was opened names nothing.
        if _run_has_trace(opens_before):
            for line in run_id_lines(run_id):
                print(line, file=sys.stderr, flush=True)
            if result is None:
                # The hard stop (a second Ctrl-C) may leave the run without its
                # end event; repair closes it.
                for line in _fold(
                    f"hint: ract trace repair {safe_text(run_id)} --apply closes "
                    "this run's trace"
                ):
                    print(line, file=sys.stderr, flush=True)


def _run_has_trace(opens_before: int) -> bool:
    """True when this run opened its trace: the count of trace opens grew.

    An older trace for the same session does not count; a run refused before
    it opened its trace names nothing.
    """
    from ract.ract_runner import trace_opens

    return trace_opens() > opens_before


def _fold(text: str, width: int | None = None) -> list[str]:
    """*text* folded to the screen (40 to 80 columns), continuation indented."""
    import shutil

    from ract.cell_wrap import wrap_cells

    if width is None:
        width = shutil.get_terminal_size((80, 24)).columns
    return wrap_cells(text, max(40, min(80, width)), subsequent_indent="  ")


def _print_error_lines(prefix: str, text: str) -> None:
    """A multi-line error on stderr: each of its lines folded on its own (40 to
    80 columns), its leading spaces kept, the prefix on the first line only.

    The lines may carry a command's output tails, so each is escaped first.
    """
    import shutil

    from ract.cell_wrap import wrap_cells

    width = max(40, min(80, shutil.get_terminal_size((80, 24)).columns))
    for n, part in enumerate(text.split("\n") or [""]):
        shown = safe_text(part)
        lead = shown[: len(shown) - len(shown.lstrip(" "))]
        body = (prefix if n == 0 else "") + shown.lstrip(" ")
        for line in wrap_cells(
            body, width, initial_indent=lead, subsequent_indent=lead + "  "
        ) or [lead.rstrip()]:
            print(line.rstrip(), file=sys.stderr)


def run_id_lines(run_id: str, width: int | None = None) -> list[str]:
    """The closing lines of a single `ract run`: its run id and the command
    that inspects it, folded to the screen (40 to 80 columns), plain text."""
    import shutil

    from ract.cell_wrap import wrap_cells

    if width is None:
        width = shutil.get_terminal_size((80, 24)).columns
    width = max(40, min(80, width))
    shown = safe_text(run_id)
    lines: list[str] = []
    for text in (f"run id: {shown}", f"inspect it: ract trace inspect {shown}"):
        lines += wrap_cells(text, width, subsequent_indent="  ")
    return lines


def _single_run_outcome(
    result: Any,
    args: argparse.Namespace,
    *,
    run_id: str,
    refuse_changes: bool,
    stream_redactor: Any,
) -> int:
    """What a single `ract run` prints after its run, and its exit code."""
    from ract import plan_gate, run_checkpoint

    if result is None:
        return 5  # the hard stop (a second Ctrl-C); the line was printed
    if not result.is_ok() and "Interrupted at the next checkpoint" in (
        result.error or ""
    ):
        console.error(result.error or "interrupted")
        return 5
    if not result.is_ok() and (result.error or "").startswith(plan_gate.CANCELLED):
        # B-103 (S2 D11): the operator cancelled the plan; nothing ran, which is
        # what they chose. Exit 0, as a session turn does (ADR-0049 D12).
        console.direct(result.error or plan_gate.CANCELLED)
        return 0
    if not result.is_ok() and refuse_changes and _refused_by_mode(result.error):
        # B-104 (D-104): the run's own words name --accept-edits, which is
        # ract -p's flag; ract run's is --yolo.
        console.error(NO_TERMINAL_REFUSAL)
        return 3
    if not result.is_ok():
        console.error_folded(f"failed: {result.error}")
        # One hint table for the session, headless and one-shot runs (B-073).
        from ract.session_turn import hint_for

        for line in _fold(f"hint: {hint_for(result.error or '')}"):
            print(line, file=sys.stderr, flush=True)
        try:
            stopped_early = run_checkpoint.checkpoint_path(
                args.config.resolve().parent, run_id
            ).is_file()
        except ValueError:
            stopped_early = False  # a --session id that is not a name
        if stopped_early:
            for line in _fold(
                f"hint: ract run --session {run_id} --resume continues this run; "
                "finished steps are not run again"
            ):
                print(line, file=sys.stderr, flush=True)
        from ract import egress_ledger

        # V7-06 (G-198): the offline switch's refusal is a policy refusal, exit 3.
        if egress_ledger.is_network_refusal(result.error):
            return 3
        # B-194: the exit table of the session and headless runs, so a
        # configuration problem is exit 2 here too.
        from ract.session_turn import exit_code_for

        return exit_code_for(result.error or "")

    value = result.unwrap()

    if isinstance(value, Plan):
        console.direct(f"assumption: {value.assumption}")
        console.direct(f"confidence: {value.confidence}")
        for i, step in enumerate(value.steps, start=1):
            # B-185: the plan's text is the model's; brackets in it are text.
            from rich.markup import escape

            artifact = step.expected_artifact or "answer, no file written"
            console.print(
                f"  [bold]{i}.[/] {escape(f'[{step.provider_hint}] {step.action}')} "
                f"-> {escape(artifact)}"
            )
        score = QualityScorecard().compute_score(value)
        console.direct(f"quality score: {score}")
        return 0

    report = value
    console.direct("assumptions:")
    for assumption in report.assumptions:
        console.print(f"  • {assumption}")
    if args.stream:
        print(stream_redactor.close(), end="", flush=True)
        console.direct("streaming complete")
    else:
        console.direct("results:")
        for i, step_result in enumerate(report.step_results, start=1):
            console.rule(f"Step {i}: {step_result.step.action}")
            # B-201: the model's text, redacted and never read as markup.
            from ract.redaction import redact

            console.print(redact(step_result.content), markup=False)
    if report.unsigned_artifacts:
        # B-220: runs sign what they write (S-015b); the files named here are
        # the ones this run could not sign, and the sentence says only that.
        names = ", ".join(report.unsigned_artifacts)
        console.warning(
            f"provenance: {len(report.unsigned_artifacts)} file(s) written without "
            f"a Rootknot ({names}): this run could not sign them. "
            "`ract provenance verify <file>` checks a file; see docs/PROVENANCE.md."
        )
    score = QualityScorecard().compute_score(report.plan)
    console.direct(f"quality score: {score}")
    from ract.executor.steps import CUT_ANSWER_WORDS, cut_answer_steps

    if cut_answer_steps(report.step_results):
        # A cut-off answer is shown, but it is not a finished run: the
        # failed-run exit code, as a session turn gives it.
        from ract.session_turn import exit_code_for

        console.error_folded(f"failed: {CUT_ANSWER_WORDS}")
        return exit_code_for(CUT_ANSWER_WORDS)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
# RACT v0.7.2 - Evidence and Replay
