# Journeys J12 to J15 (0.7): the protocol for each walkthrough

These journeys extend the operator's walkthrough bar. Each is run in a real terminal (a pseudo-console on Windows), with the fake
model server for repeatable runs, following the walkthrough protocol the operator keeps. A journey is not run until
its verb has landed; this page says what each run must show.

## J12: inspect what the model saw (`ract trace inspect`)

- **Steps:** run a session turn with two requests; list the run; inspect it; inspect one step with `--model-view`.
- **Done looks like:** the timeline names each step and request; the model view shows `MODEL_VIEW_OK` for a kept
  body, `MODEL_VIEW_UNAVAILABLE` (plainly, not as a failure) when the body was not kept, and `MODEL_VIEW_MISMATCH` (exit 1 from
  `ract trace verify`) only when a kept body was changed. Colour, if any, only marks the word; the word is always written in full.
- **Fails if:** a request is missing from the timeline; a key appears in any output; a result word is not one of
  the three words; a line is wider than the terminal.
- **Record:** `docs/ux/v07/J12/` with the raw transcript and a colour-stripped copy; time to first output.

## J13: compare two runs (`ract eval compare`)

- **Steps:** make two runs (one passing, one with a failing request digest); compare them.
- **Done looks like:** one table; one checklist line per run, each `pass`, `fail` or `unavailable` with the counts of
  `fail` and `unavailable`; the result line says both runs pass (exit 0), or names the failing run (exit 1).
- **Fails if:** `unavailable` is printed as `pass`; the exit code does not match the checklist; the table is wider
  than the terminal at 60 columns.
- **Record:** `docs/ux/v07/J13/`.

## J14: ship the project (`ract ship check`, `report`, `approve`, `verify`)

- **Steps:** write a manifest; run check (it fails once, then passes after a fix); write a report; approve it at
  the terminal with a reason; verify it.
- **Done looks like:** each gate prints its word; the report ends with the fixed sentence; approval is refused for
  a blocking failure and for a dirty tree; verify exits 3 when the approval is missing.
- **Fails if:** a pass is inferred for a `not_run` gate; the approval is recorded without a reason; a secret value
  is printed; CI is able to approve (it is not).
- **Record:** `docs/ux/v07/J14/`.

## J15: the minimal profile (`--profile minimal`)

- **Steps:** run one task with the default profile and one with `--profile minimal`; compare which tools were offered.
- **Done looks like:** the minimal run offers the smaller tool set and keeps every spine check on (path jail,
  policy, approvals, the ledger, the budgets); a tier-2 action still asks.
- **Fails if:** the model can choose the profile; a minimal run skips an approval; the status line does not name the
  profile.
- **Record:** `docs/ux/v07/J15/`.

## Rules for every run

- The walker gets the repository's documents and the QUICKSTART, never the working notes of any lane.
- Keys are throwaway values in a temporary folder; no real key is used.
- Transcripts keep their raw form beside a colour-stripped copy.
