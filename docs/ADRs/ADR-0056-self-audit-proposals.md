# ADR-0056: Self-audit proposals from recorded runs

## Status

Proposed, 2026-11-23 (v0.7 plan item V7-48, a design record). The
self-audit described here is not built. Its entry criteria are not met
today: the set of recorded real-model runs it needs is not recorded,
and `ract eval compare` is not built at this tip.

## Context

RACT records what happened in each run: the trace, the stop reason, the
failure records of ADR-0038, the token use and the time. Those records
could show that a limit is too loose or too tight, or that a setting
makes runs halt more often. A harness that changes its own settings
from that evidence, without a person, would break its first rule: the
model proposes, the harness decides, a person approves.

What exists today:

- ADR-0038 built probes and a failure-record aggregator
  (`src/ract/memory/failure_records.py`). `aggregate` turns repeated
  failures into `NarrowingProposal` records that only ever narrow a
  budget; nothing applies them on its own.
- The verb `ract self-audit` exists. Today it counts the Python files
  under `src/` and `tests/` of a project and always reports healthy
  (`src/ract/experimental/council_self_audit.py`). It reads no run
  records and proposes nothing.
- Run records and the trace writer (ADR-0051), and the operator key
  with its signing path (ADR-0052).

## Decision

### D1. Offline only, over recorded runs

The self-audit reads recorded runs from the user state folder, under
the hostile-input rules (checked names, no links, size caps, closed
schemas). It runs no model, starts no run and opens no network
connection. A record it cannot read is reported as unread, never
skipped.

### D2. It produces proposals as data

Its output is a list of proposals with a closed schema: the setting,
its current value, the proposed value, the runs that support it by id
and digest, and the reason in one plain sentence. A proposal changes
nothing. It is written to the user state folder, never into the
workspace.

### D3. A proposal is applied only after a replay and a signature

Before a proposal can be applied, a dry-run replay over the same
recorded runs prints the change it would make to the halt rate and to
spend (when spend is recorded), beside the current values. A proposal
is applied only with the operator's signature, made with the operator
key through the existing signing path at a terminal. No model turn, no
extension and no unattended run can apply one, and an unsigned
proposal is never applied.

### D4. Narrowing first

A proposal that tightens a limit follows ADR-0038's rule and may be
offered alone. A proposal that loosens a limit or relaxes a control is
shown with a plain warning that it widens what runs may do. A control
that may only tighten is never proposed in the loosening direction.

### D5. One verb

The self-audit starts from ADR-0038 and reuses the existing
`ract self-audit` verb instead of adding a new one. Its current
file-count behavior is replaced, not kept beside it.

## What is not built

- No code reads run records for a self-audit, writes proposals, replays
  them, or signs and applies them.
- `ract eval compare`, which the replay would share its comparison with,
  is not built at this tip.
- The recorded real-model runs that the entry criteria require are not
  recorded.

## Consequences

- RACT can say from its own records where a setting costs runs, and a
  person decides each change with the evidence in front of them.
- Settings never drift by themselves: every change is a signed,
  recorded decision with the runs that support it.

## Follow-ups (small and safe)

- The README and the verb's help line say `ract self-audit` audits RACT's
  own code against audit findings. The code counts Python files and
  always reports healthy. The wording should be corrected to say only
  what the code does until this ADR is built.

## Open questions for the operator

1. The minimum number of recorded runs before a proposal may be made.
   Proposed: a fixed number, set when the evidence set is recorded.
2. Whether the self-audit may ever propose loosening a limit, or only
   tightening one. Proposed: tightening only at first.
