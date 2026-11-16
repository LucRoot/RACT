"""The run's profiles (V7-40, V7-40b): the one copy of their names and of the
plan-hash recipe that wraps a plan with the profile's name.

``standard`` is what a run with no ``--profile`` is; every other name is a
profile the operator chose with that flag. The harness, the flag's parsers and
the plan's hash all read the names from here, so no other module spells them.
Nothing but the flag sets a profile: not the model, not a repository file, not
the environment.
"""

from __future__ import annotations

import hashlib

from ract.canonical import dumps_jcs

STANDARD = "standard"
MINIMAL = "minimal"
# Every profile a run can be under. Standard first: it is the default.
PROFILES = (STANDARD, MINIMAL)
# What ``--profile`` offers; standard is the default, so it is no choice.
FLAG_CHOICES = (MINIMAL,)

# One core for the flag's help, shared by the run parser and the headless one
# (docs/FLAGS.md is generated from those parsers): each closes the parenthetical
# with its own tail (the run parser names --loop, which `ract -p` does not take)
# and both end with the hash sentence. The whole help fits on the one line the
# flags table takes from each help text (argparse wraps at COLUMNS minus two,
# and the table pins two hundred), so the hash sentence is one short sentence,
# not the longer one that would be cut.
FLAG_HELP_CORE = (
    "the profile: minimal starts no hooks, MCP servers or retrieval adapter; "
    "every safety check stays on"
)
# V7-40b: what about the run the profile changes beyond the harness: the hash
# the operator approves is of the plan under the profile, and the status line
# names the profile when it is not the standard one.
FLAG_HELP_HASH = "It is in the plan hash."
# The --profile help of `ract -p` (the headless parser).
FLAG_HELP = FLAG_HELP_CORE + " (a flag only; not the model). " + FLAG_HELP_HASH
# The --profile help of `ract run`, which also names the flag's one refusal.
RUN_FLAG_HELP = FLAG_HELP_CORE + (
    " (a flag only; not the model; not with --loop). " + FLAG_HELP_HASH
)


def is_standard(profile: str | None) -> bool:
    """True when *profile* is None or ``standard``, the run with no flag."""
    return not profile or profile == STANDARD


def plan_digest(entries: list[dict], profile: str | None) -> str:
    """sha256 of the canonical JSON of a plan's steps, wrapped with the profile (V7-40b).

    *entries* are the plan-hash entries of D12 (each step's ``n``, ``action``
    and ``target``), already in the caller's shape. Under the standard profile
    (or a run with no ``--profile``) the hashed bytes are exactly the old
    formula's, so a plan approved before profiles still verifies and an
    approval remembered then still answers. Under any other profile the name
    travels with the plan in the hashed object, so the operator approves the
    plan under that profile and an approval remembered for one profile never
    answers for another.
    """
    if is_standard(profile):
        canonical = dumps_jcs(entries)
    else:
        canonical = dumps_jcs({"profile": profile, "steps": entries})
    return hashlib.sha256(canonical).hexdigest()
