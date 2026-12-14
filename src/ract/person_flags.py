"""The flags only a person may choose.

A model proposes commands; a person approves. A flag that trusts a
repository, allows the repository's own commands, skips or settles an
approval or a confirmation, overwrites what a person kept, or opens a wider
capability is a person's choice, so it is one set, here, and the command
matcher (``ract.policy.matcher``) refuses any model command that names RACT
and then one of these flags (or an unambiguous start of one: argparse takes
``--trust-pro`` for ``--trust-project``).

The set was judged flag by flag from the parsers. ``tests/security/
test_person_only_flags.py`` walks every real parser and fails when a flag
whose name or help text says it trusts, allows, skips an approval or is
terminal-only is neither in this set nor reviewed there as narrowing. Add a
new person-only flag here, with its reason.
"""

from __future__ import annotations

PERSON_ONLY_FLAGS: dict[str, str] = {
    "--trust-project": "runs the repository's own commands as if it were trusted",
    "--allow-commands": "runs commands the repository chose (gates, adapters)",
    "--yolo": "skips the approval prompts and the per-hunk review",
    # --auto only narrows: it asks before the plan and before each step, and a
    # headless run refuses it (exit 3). It stays here so that a model's command
    # is refused up front rather than started to wait for an answer nobody gives.
    "--auto": "starts a run that waits for a person's answer at every step; it asks more, never less",
    "--accept-unverified": "applies a change whose gates did not pass",
    "--accept-version-change": "lets a resumed run continue on another version, provider or model",
    "--accept-edits": "lets a headless run change files that would otherwise be refused",
    "--allow-network": "lets a verifier adapter use the network",
    "--allow-debt": "lets a loop finish although the refactor-tax limit is breached",
    "--allow-load-bearing": "allows writes to code marked load-bearing",
    "--allow-novelty-overrun": "allows writes past the novelty budget",
    "--force": "overwrites a saved session, or files a person changed after RACT wrote them",
    "--no-anonymize": "puts identifying fields into an export",
    "--lock": "rewrites the pinned source digest that guards the installed code",
    "--rotate": "replaces the operator key",
    "--guided": "proposes, explains and signs a first grant",
    "--prune-step-branches": "deletes RACT's step branches, which record what a step committed",
    "--drop": "discards a held change (promote) and any claim on it",
    "--apply": "rewrites the on-disk trace log (trace repair); the default is a dry run, "
    "and no other command has this flag",
    "--answers": "writes ract.yaml from a file of answers",
    "--add-provider": "adds a provider to ract.yaml",
    "--reconfigure": "writes a new ract.yaml draft over the setup",
    "--init-provider": "writes a starter ract.yaml",
    "--output": "writes a file at a path the caller names",
    "--out": "writes a copy of a report or a test file at a path the caller names",
    "--otel": "writes a trace export at a path the caller names",
    "--output-dir": "writes generated files into a folder the caller names",
    "--backup-dir": "reads or writes session backups in a folder the caller names",
    "--catalog": "fetches a skill catalog from an address the caller names",
    "--rollback": "restores a saved snapshot over the files of a session",
}
