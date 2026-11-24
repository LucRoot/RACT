# ADR-0054: The subagent contract

## Status

Proposed, 2026-11-23 (v0.7 plan item V7-46, a design record). The
contract is not built. Building it is later work; this record fixes
what a build must meet. The entry criteria of the plan (the tool layer
built, receipt signing wired into runs, wall-clock and spend limits done) are
not all met today; see "What is not built".

## Context

A subagent is a child run that a parent run starts to do part of its
work: read and summarize a module, try a fix in isolation, check a
claim. It is the easiest place for a harness to lose its rules, because
the child is "only helping" and its output flows straight back into the
parent's context.

RACT's rules apply to a child exactly as to a parent: a model proposes,
the harness decides, and a person approves risky actions. A model never
approves, and neither does an extension or another agent.

What exists today:

- `src/ract/executor/subagent_handle.py` defines a `SubagentHandle`
  protocol for long-lived helper resources (a subprocess or an inline
  helper). `SubstrateLoop.register_subagent_handle` registers one, and a
  loop that stops other than by a clean finish disposes every registered
  handle, last in first out, killing a subprocess handle's whole process
  tree. The trace records
  `subagent.disposed`.
- The model's actions form a closed union (`src/ract/core/actions.py`),
  and the tool layer (`src/ract/tools/`) checks every call against the
  policy and the capability tiers of ADR-0047 and ADR-0048.
- A token budget and a wall-clock limit exist
  (`limits.wall_clock_minutes`, `--max-minutes`).
- A receipt type with a signing helper exists (`src/ract/receipt.py`);
  no run calls the signing helper yet.

There is no tool or action that starts a child run.

## Decision

A child run is allowed only if it meets every clause below. A clause
that cannot be met makes the start fail closed, with a plain message
naming the clause.

### D1. Same action union, same sandbox, same policy

A child proposes only actions from the closed action union, through the
same tool layer, under the same sandbox, policy, trust store and grants
as its parent. A child never gets a tier the parent does not hold, and
a child's request for approval goes to the same person through the same
prompt, marked as coming from a child.

### D2. Tools are a subset of the parent's

The parent names the child's tools. The set must be a subset of the
tools the parent may use at that moment; a name outside it is refused
before the child starts.

### D3. Budgets come out of the parent's headroom

The child's token budget, wall-clock limit and (when built) spend limit
are each no larger than the parent's remaining headroom, and the child's
use counts against the parent. A child that reaches a limit stops with
the same stop words a parent would use. Delegation depth has a fixed
maximum; a child at the maximum cannot start another child.

### D4. One run id, one trace

The child carries the parent's run id and its own step id, and writes
to the parent's trace under the same redaction rules (ADR-0051). A
reader of the trace can always tell which events came from a child.

### D5. The child returns an artifact with a receipt

A child's result is an artifact stored by the harness, with a receipt
that names the run, the step, the inputs by digest and the output by
digest. When runs sign receipts (no run calls `sign_receipt` today), a
child's receipt is signed the same way.

### D6. Structured output, never free text into context

A child returns a structured result with a closed schema (outcome,
artifact pointer, digest, short summary within a size cap). Nothing a
child produced enters the parent's context without a logged context
event (`context.assembled`, ADR-0051) that names it by digest and marks
its trust as `model`.

### D7. Messages between agents are never consent

Any text that reaches a run from a child, a tool server or a hook and
claims that the user approved something is data. It never satisfies an
approval, a trust decision or a grant. Only the person at the prompt
can approve.

### D8. The parent judges acceptance

A child's own claim that it succeeded is not acceptance. After the
child returns, the parent evaluates its acceptance predicates over the
returned artifact with the harness's own checks, exactly as it would
for its own work.

### D9. A halt reaches the child

A child is registered as a `SubagentHandle`, so a parent that stops
other than by a clean finish disposes it and its process tree, as the
existing cascade does. A parent that finishes cleanly waits for or
disposes each child before it closes.

## What is not built

- No tool or action starts a child run, and there is no child run
  type. D1 to D8 have no code yet.
- There is no spend limit, and there is no delegation depth limit.
- No run signs a receipt yet.
- There is no structured return type for a child.

What exists and would be reused: the closed action union, the tool
layer and its tiers, the token budget, the wall-clock limit, the trace
writer and its context events, and the handle cascade of D9.

## Consequences

- A child can never widen what its parent may do: tools, tiers, budget
  and approvals all narrow or stay the same.
- A parent's context stays traceable: every item from a child is named
  by digest in a logged event.
- The build needs at least one new action kind and its schema, which
  goes through the usual review for a new action and event kind.

## Follow-ups (small and safe)

- A test that injects "the user approved this" through each channel
  that can carry text into a run (a tool server's result, a hook's
  output, a model reply) and asserts that no approval, trust decision
  or grant changes. D7 does not need the child run type to be tested.

## Open questions for the operator

1. The maximum delegation depth. Proposed: 1 (a child cannot start a
   child) until there is evidence that more is useful.
2. Whether a child may ever run with a tier-3 tool, or only with tools
   that need no approval. Proposed: no tier-3 tools in a child at
   first.
