# Instruction files and what RACT enforces

An instruction file (AGENTS.md and files like it) is text. It asks a model to
behave in some way. A model may follow it, or may not. The file cannot stop
anything.

RACT does not rely on that. For most of the common asks below, a gate in the
code decides, whatever the model does. This page lists each ask, what RACT
does in code, where to read it, and a test that shows it. Where RACT only
asks the model, the row says so.

Each code reference was checked against this release. Each test named below
was run and passes.

## The asks, one row each

### Never edit a test

- Asks: do not change a test to make it pass.
- RACT does: the write tools treat a test file that already exists as tier 2,
  so changing, moving or deleting it needs a person's approval. Creating a new
  test file stays tier 1, and so does a test file with no bytes in it (an
  empty `conftest.py` is still tier 2). A held-out check is refused for every
  write tool. A step that changes files outside its declared targets fails the
  step. The step's own check runs in a copy the tools cannot write.
- Not covered: this is an approval, not a ban. A person can approve the edit.
  The write tools are the gate; a command the model runs is judged by the
  command rules instead, not by the test-file list. A step with no declared
  target is not judged by the diff-scope rule.
- Code: `src/ract/tools/write.py:path_tier` and `is_test_path`.
- Test: `tests/test_v7_r13_protected_files.py::`
  `test_editing_a_test_file_during_a_fix_step_needs_approval`.

### Run the tests before saying done

- Asks: run the tests, and only then say the work is done.
- RACT does: a claim that tests pass, lint is clean or a build works is
  backed only by a passing receipt of RACT's own run, made after the last
  change. Without one the claim is marked not verified, and a failed re-run
  keeps the turn from "done". At the end of a step that used the tools, RACT
  runs the grant's test rule itself in a copy of the result, and runs the
  grant's lint or build rule once for each of those that the step's summary
  claims and that has no receipt, but only when tier 3 is on and the grant
  holds. Each run is asked like any tier 3 command: the person approves it,
  unless the grant is in allowlist mode and an allow rule covers it, or the
  person already allowed it for the session.
- Not covered: RACT does not force the model to run tests. It checks what the
  model claims. The check is not run with tier 3 off, when the person
  declines, when there is nobody to ask, when no copy can be made, or when
  the grant has no rule for that kind. The claim then stays unverified.
- Code: `src/ract/claim_check.py:evaluate` and `check_step`.
- Test: `tests/test_v7_r11_evidence_receipts.py::`
  `test_a_claim_of_passing_tests_without_a_receipt_is_marked_unverified`.

### Stop after repeated failures

- Asks: if an approach fails twice, change approach or stop.
- RACT does: the loop detector stops the step and asks the person when one
  call returns the same result three times, when two calls alternate with
  unchanged results, when many calls return the same output, or when one file
  is edited more than eight times. A denial breaker stops the step after three
  denials in a row (or three of the same action), or twenty in a run.
- Not covered: an ordinary failure that is not a repeat is not counted. A
  test that fails a new way each time does not trip the detector. The breaker
  counts denials only.
- Code: `src/ract/executor/loop_detection.py:LoopDetector.observe` and
  `src/ract/tools/loop.py:_drive` (the denial counts).
- Tests: `tests/test_v7_r14_loop_detection.py::`
  `test_identical_call_and_result_three_times_stops_and_asks` and
  `tests/test_v7_r03_denials.py::test_three_consecutive_denials_stop_and_ask`.

### Ask before destructive or outward actions

- Asks: ask before deleting, overwriting, pushing or sending anything.
- RACT does: every tool call has a tier. Reads are tier 0 and new files tier
  1. Changes to settings, instruction files, executable configuration, existing
  tests and similar need approval (tier 2). Commands and anything that reaches
  outside the project are tier 3, off unless a signed grant allows them. A
  destructive-command guard is a floor no rule lifts: for programs that
  delete, move, overwrite, extract or change permissions, every word that can
  name a place must be a plain path inside the workspace. The verbs that
  record consent or trust (`ract trust`, `ract promote` and others) refuse
  unless a person is at a terminal, so a model's command cannot answer them.
  In the grant's default mode a tier 3 command is asked, unless the person
  already allowed that command for the current session. Only in allowlist
  mode does a command that a signed allow rule covers run without a
  question, and even then a command that reaches a remote through git, or
  that follows text fetched from outside, is still asked. A push is stricter:
  the git push tool is tier 3 and needs tier 3 on, a signed allow rule for
  `git push`, no transport or credential program in the repository's git
  configuration, and a signed approval for each push, bound to the resolved
  address, branch and commit. A push is asked every time, in every mode.
- Not covered: the guard reads command words only. A script the model writes
  and then runs does what its code says. Without an enforcing sandbox (Windows
  has none) a command a model proposes shares the person's console. The
  terminal test stops it only as far as the run's environment is kept.
- Code: `src/ract/tools/__init__.py:run_tool`,
  `src/ract/policy/shell_guard.py:judge` and
  `src/ract/terminal_gate.py:person_at_terminal`.
- Tests: `tests/test_write_tools.py::`
  `test_a_tier_2_write_needs_the_operators_approval`,
  `tests/test_v7_r07_destructive_guard.py::`
  `test_destructive_commands_outside_the_workspace_are_refused` and
  `tests/security/test_terminal_consent.py::`
  `test_a_consent_verb_refuses_without_a_terminal_and_writes_nothing`.

### Do not send secrets

- Asks: never put keys or tokens in a message, a file or a request.
- RACT does: every request to a provider is scanned just before it leaves,
  and secret-shaped values are replaced with `[redacted]`. The notice names
  the pattern and the count, never the value. A provider key RACT has resolved
  is also masked by its exact value. Every HTTP request that RACT itself makes
  is recorded in the egress ledger: purpose, host, port, status, time, bytes
  and tokens, never the content.
- Not in the ledger: a command a model runs (for example `curl`) and the git
  push tool do not pass through it, because the ledger wraps RACT's own HTTP
  clients only.
- Not covered: the scan matches known secret shapes. A secret with no
  telltale shape, and no registered value, can pass. A file the model is
  told to rewrite that holds a secret is refused before the request, because
  the placeholder would otherwise be written back.
- Code: `src/ract/egress_scan.py:scan_payload`,
  `src/ract/redaction.py:redact` and
  `src/ract/egress_ledger.py:write`.
- Tests: `tests/security/test_egress_scan.py::`
  `test_each_shape_reaches_the_provider_redacted_with_a_notice` and
  `tests/test_egress_ledger.py::`
  `test_a_model_call_records_bytes_tokens_and_no_content`.

### Finish the task without asking

- Asks: do not stop to ask questions; finish the task.
- RACT does not obey this ask where a gate applies. An approval question waits
  for a person: the console prompt reads an answer and has no timer of its
  own, and a process RACT started never answers one. With nobody to ask, a
  plan that changes files is refused (exit 3) and a tier 2 or tier 3 action
  is denied, so the run stops or goes on without it. Plan mode never runs a
  step: it reads the project and writes only the plan, as a file in `plans/`.
  A person who wants fewer questions chooses a flag such as `--accept-edits`
  or a signed grant; the model cannot.
- Not covered: RACT has no unattended-run profile yet (see below). A step
  has its own deadline of 1800 seconds (`agent.max_wall_seconds`), and it
  counts the time a question waits for an answer. A step whose question sat
  longer than that stops after the answer.
- Code: `src/ract/plan_gate.py:headless_refusal`,
  `src/ract/approval_callback.py:_read` and
  `src/ract/plan_mode.py:allowed`.
- Tests: `tests/test_plan_gate.py::`
  `test_headless_default_refuses_a_plan_with_file_changes_and_names_the_flag`
  and `tests/test_v7_r20_plan_mode.py::`
  `test_a_real_plan_mode_turn_changes_no_source_file`.

### Keep diffs small

- Asks: keep each change small and focused.
- RACT does: asked of the model only, not enforced. RACT shows the diff and
  asks for approval of tier 2 changes, but it sets no limit on how large a
  change may be.
- Code: none.
- Test: none.

### Keep a working log, report progress

- Asks: keep notes of what you tried, and report progress.
- RACT does: the model does not need to. Every run writes a trace: one event
  per line, each chained to the one before by a hash, kept in the user state
  folder and never in the project. It records requests (digests and counts,
  not the text), tool calls, gate decisions and the way the run ended. It is
  written by RACT, not by the model, so the model cannot leave a step out.
  `ract trace inspect` shows a run's timeline and `ract trace verify` checks
  the chain.
- Not covered: the trace is not a notes file the model reads back, and it
  holds no model-written reasoning.
- Code: `src/ract/trace/writer.py:JsonlEventWriter`.
- Tests: `tests/test_trace_docs_claims.py::`
  `test_a_run_writes_its_trace_in_the_state_folder_and_none_in_the_project`
  shows where the file is written, and `tests/trace/test_hash_chain.py::`
  `test_tampered_middle_event_detected_on_load` shows that a changed event
  breaks the chain.

## What RACT does not do yet

These are planned for the next release. They are listed under "Not in this
release" in [the 0.7.0 release notes](release/RELEASE_NOTES_0.7.0.md).

- No reasoning-effort ladder: RACT does not start at a low setting and climb
  when a check fails.
- No spend limit and no price-cliff guard: nothing stops a run at a cost, and
  nothing warns before a request is large enough to be priced higher.
- No unattended-run profile: no single setting bundles an isolated copy, no
  secrets in the environment, tier 3 off, read-only tests and a spend cap.
- No cost-per-pass audit: nothing compares cost and pass rate across runs to
  suggest cheaper defaults.
