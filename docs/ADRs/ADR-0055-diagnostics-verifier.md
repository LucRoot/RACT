# ADR-0055: The language-server diagnostics verifier

## Status

Proposed, 2026-11-23 (v0.7 plan item V7-47, a design record). The
verifier is not built. Building it is later work, behind a flag whose
exact name the operator approves first.

## Context

After a model edits a file, RACT learns whether the edit broke
something only when a test, a build, a lint or a type check runs. A
language server the user already installed can report errors in the
touched files within seconds, and it often catches what the tests do
not reach.

What exists today:

- The verifier tools `run_build`, `run_lint`, `run_typecheck` and
  `run_format` (`src/ract/tools/verifier_tools.py`). Each is a tier-3
  tool that runs a command under a grant rule, asks the operator, and
  returns a structured result; a failed run keeps the turn from done
  (ADR-0048, ADR-0049).
- A language-server client for the graph index
  (`src/ract/memory/lsp.py`). It starts one server per language, asks
  for references, and has a bounded probe (`bounded_probe`) that runs
  in a child process under a time budget. It does not ask for
  diagnostics.
- The `SubagentHandle` cascade, which disposes long-lived helpers and
  their process trees when a loop stops other than by a clean finish
  (`src/ract/executor/subagent_handle.py`).

## Decision

### D1. What it checks

After an edit step, the verifier asks a language server for the
diagnostics of each touched file. It compares them with the diagnostics
the same server gave for the same files before the edit. **A new
diagnostic of error severity fails the step.** Warnings and hints are
reported, never counted as a failure. Diagnostics that existed before
the edit do not fail the step.

### D2. A pass is never inferred

The result is one word: `pass`, `fail` or `unverified`.

- `pass` means the server answered for every touched file and reported
  no new error.
- A time-out, a server that will not start, a crash, a file the server
  does not handle, or a language with no configured server is
  `unverified`, never `pass`. The step's summary says which.
- `unverified` does not fail the step on its own, and it never counts
  as a verifier pass for the turn's done check.

### D3. The server is a command, under the same rules as any command

A language server is a long-lived subprocess. It is started only from
an argv the operator configured (never from a repository file unless
it is trusted and the run has `--allow-commands`), under a grant rule,
with the scrubbed environment and the process-tree handling of
ADR-0048. RACT never installs or downloads a
language server; a server that is not installed makes the verifier
`unverified`. The existing client is reused only where it starts an
installed server and does nothing else; any path in it that could
fetch a server is refused for this use.

### D4. Lifetime and cost

One server per language per run, started on first use, registered as a
`SubagentHandle` so a halt disposes it, and stopped at run close. Each
request has a time budget; reaching it is D2's `unverified`.

### D5. Output is hostile evidence

Diagnostic text is capped, cleaned of control and direction characters,
and cut to a fixed length before a screen or the trace holds it. A
diagnostic's file is kept only when it is a path inside the project.

### D6. No predictive gate yet

A check that predicts failure before an edit, from the model's stated
assumptions, stays out. It waits until recorded real-model runs show
that false assumptions are a measurable cause of failed steps.

## What is not built

- No code asks a language server for diagnostics.
- There is no before-and-after comparison, no `unverified` word for
  this verifier, and no flag, configuration key or event kind for it.
- The client is built on multilspy, which the module notes bundles
  downloads for some servers; D3 requires those paths to be found and
  refused before the build.

## Consequences

- An edit that introduces an error a server can see fails at once,
  with the file and line, instead of waiting for the test run.
- A missing or slow server costs nothing but an `unverified` word; it
  can never turn into a silent pass.
- The build needs a flag and an event kind whose exact text the
  operator approves first, as for any new flag or event kind.

## Follow-ups (small and safe)

- A test that the existing client's probe and start paths never reach
  the network or write outside the user state folder, written before
  the client is reused for diagnostics.

## Open questions for the operator

1. The flag's name and default. Proposed: off by default in v0.7.
2. The per-request time budget. Proposed: the same order as the
   existing probe budget, with a test that pins it.
3. Whether a new warning should ever fail a step. Proposed: no.
