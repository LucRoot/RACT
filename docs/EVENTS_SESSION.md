---
session_events_version: 2
---

# RACT session events

The session event stream is what a running session tells the outside world.
The terminal renderer draws it, `--output-format stream-json` prints it, and
editors and scripts read it through the SDK. All three see the same events
in the same order.

This is a different stream from the trace log described in
[`EVENTS.md`](EVENTS.md). The trace log is the hash-chained audit record of
what happened in a run. Session events are the live view of a session for a
person or a program. Some facts appear in both: a tool call is a
`tool.invocation.*` trace event and a `tool.call.*` session event.

Status: version 2, proposed with ADR-0047 D7. The kinds for tool calls,
diffs and approvals are emitted by real sessions (the plan, step and tool
events) as well as by the fake model server in tests. The headless result object
`ract.result/1` is defined at the end of this document, so the session
schema and the headless schema live in one place.

## Changes from version 1

Version 1 was reviewed (BOARD G-019) before any consumer existed and never
shipped. Version 2 adds:

- plan and step events (`plan.proposed`, `step.started`, `step.finished`),
  so a renderer can draw the step tracker with the plan's assumption and
  confidence;
- `channel` on `agent.text.delta` (`answer` or `artifact`);
- structured `verification` and `provenance` on `turn.finished`, and a
  one-line `workspace` state;
- `session.ended`, `agent.retry`, `turn.interrupting`, `input.queued`,
  `input.withdrawn` and `session.rewound`;
- the first-event facts for headless runs on `session.started`;
- `rule` on approvals, for the headless denial record;
- the streaming redaction rule, the direction rule, reserved kind names,
  exit code 143, the stdout and stderr rule, and `ract.result/1`.

Nothing from version 1 was removed or renamed.

## The envelope

Every event is one JSON object:

| Field | Type | Meaning |
|---|---|---|
| `v` | integer | Schema version of this document. Currently `2`. |
| `seq` | integer | Position in the session stream, starting at 1, no gaps. |
| `t` | string | UTC time, RFC 3339 with milliseconds, for example `2026-10-21T18:02:11.482Z`. |
| `session` | string | Session id. |
| `turn` | integer or null | Turn number within the session, starting at 1. Null for events outside a turn. |
| `kind` | string | One of the kinds below. |
| `data` | object | Fields for the kind. |

## Rules

- **Order.** `seq` is the order. Consumers never reorder by `t`.
- **Direction.** The stream is output only. Nothing a consumer writes back
  reaches the session through it. Approvals from an editor or the SDK need
  a separate, authenticated channel with its own ADR. This keeps ADR-0048
  Invariant A-1: no model output and no stream consumer can approve.
- **Additive.** Within a version, new kinds, new optional fields and new
  values of an enumerated field may be added. A consumer ignores kinds and
  fields it does not know, and treats an unknown enumerated value as the
  field's most cautious meaning (an unknown `outcome` is a failure).
  Removing or renaming anything is a new version.
- **No secrets.** An event never carries an API key, a token, a passphrase
  or the value of an environment variable. Every text field passes through
  the redactor before the event is created.
- **Streaming redaction.** A secret can be split across two deltas, so the
  redactor on a delta stream releases text up to the last whitespace and
  holds only the trailing incomplete token, at most 128 characters of it,
  until the next chunk arrives or the message ends. Key and token formats
  contain no whitespace, so ordinary prose lags by about one word. Two
  shapes span whitespace and get their own rule: `Bearer` and
  `Authorization:` are held together with the token after them, and a
  private-key block is replaced at its BEGIN line, with everything up to
  its END line dropped. A release never falls inside a match. The rule
  applies to `agent.text.delta`, `agent.reasoning.delta`, operator input
  and every other streamed text. Tests split known keys at every offset
  and check that no event contains any 8 or more consecutive characters of
  them, and that prose fed in 4-character chunks never has more than 20
  characters withheld.
- **No tracebacks.** Errors carry a sentence, a hint and a log path. The
  traceback goes to the log file named in the event.
- **Text is safe to print.** Text fields are valid UTF-8, split only at
  character boundaries. Control characters other than newline and tab are
  replaced, so an event can be printed to a terminal without risk.
- **Paths** are relative to the workspace root, with forward slashes.
- **Sizes** are bounded: a text delta is at most 4 KiB, a tool result
  summary at most 200 characters, a list of paths at most 200 entries
  followed by a count of the rest. Full results live in the trace.
- **Harness facts.** `verdict`, `verification`, `provenance` and
  `workspace` are written by the harness from what it measured. Model text
  never fills them.

## Kinds

### Session

| Kind | `data` fields |
|---|---|
| `session.started` | `workspace` (string, display name only), `model` (string, or null when no config names one), `provider` (string or null, the same), `branch` (string or null), `mode` (`default`, `plan`, `auto-accept`, `unrestricted`), `tier3` (`off`, `ask`, `allowlist`, `unrestricted`, `suspended`), `tier3_status` (string, the status line's words for it from the project's grant: `T3 off (no grant)`, `T3 off (grant expired <date>)`, `T3 ask`, `T3 allowlist`, `UNRESTRICTED (signed grant)`, `T3 suspended: policy changed`), `context_limit` (integer or null: the probe's measured usable window when `.ract/probes/capability.json` exists, else the provider's `context_window` in `ract.yaml`, else null), `session_id` (string or null: the id `--resume` takes; null when the session is not saved), `profile` (string or null: the run's profile as `--profile` names it; null is the standard profile, the one no flag names), `provider_reachable` (boolean or null when not checked), `tool_calling` (`native`, `fallback`, `none`, `unknown`), `extensions` (object: `loaded`, a list of `{kind, name}`, and `skipped`, a list of `{kind, name, reason}`; `kind` is `hook`, `mcp`, `skill`, `policy`, `guidance`, `command` (a provider the repository runs as a program) or `network` (a model host only the repository names)) |
| `session.resumed` | the same fields as `session.started` except `profile` (only the interactive session resumes, and it has no profile), plus `resumed_from` (session id) and `turns` (integer, turns already in the session) |
| `session.ended` | `reason` (`exit`, `eof`, `interrupted`, `terminated`, `error`), `turns` (integer), `duration_ms` (integer), `cleanup` (object, present only when an interrupted turn was still cleaning up at exit: `waited_ms` (integer), `finished` (boolean)) |
| `session.rewound` | `to_turn` (integer), `scope` (`conversation`, `code`, `both`, `summary`), `restored` (integer), `skipped` (list of `{path, reason}`), and from a whole-tree rewind, where `skipped` also names each file kept because nothing could give it back and, first, `(the tree)` when nothing was changed: `removed` (integer, files made after the snapshot), `not_covered` (list of strings: what the rewind could not undo, at most 200), `reproposed` (boolean: the person sent the snapshot's request again) |
| `mode.changed` | `mode`, `tier3`, `by` (`operator`, or `policy` when tier 3 is suspended because `.ract/policy.yaml` or its signature changed during the session) |

`session.started` is always the first event and `session.ended` the last.
In a headless run the first event is how a script learns whether the
provider answered, how tool calls will be read, the context limit, and
which repository-supplied extensions loaded or were skipped (for example
`{"kind": "hook", "name": "pre-step", "reason": "untrusted project"}`).

The `profile` field is a headless-run fact: `ract -p` and `ract run --json`
name the run's profile (`null` for the standard one, the profile no flag
names). The interactive session has no profile flag and does not emit the
field; a plan it approves hashes the standard way.

### Input

| Kind | `data` fields |
|---|---|
| `input.queued` | `text` (string, redacted), `position` (integer, 1 is the next to be sent) |
| `input.withdrawn` | `position` (integer). The operator took a queued item back for editing. |

`input.queued` is emitted when the operator presses Enter during a turn, so
a renderer can show the line as queued at once. The queued text reaches the
model at the next model-request boundary of the running turn, or starts the
next turn (`turn.started` with `queued: true`).

### Turn

| Kind | `data` fields |
|---|---|
| `turn.started` | `input` (string, what the operator typed, redacted), `queued` (boolean, true when it was typed during the previous turn) |
| `turn.interrupting` | `elapsed_ms` (integer, since the interrupt was received), `cancellable` (boolean, false when a model call cannot be stopped and will finish without writing), `detail` (string, one line), `stage` (optional; `checkpoint` on the first Ctrl-C, which stops the turn at its next checkpoint; absent on the hard stop) |
| `turn.finished` | `outcome` (`done`, `failed`, `interrupted`, `budget`, `refused`), `duration_ms` (integer), `verdict` (string, one sentence), `workspace` (string, one line, for example `"2 files changed; nothing else touched"`), `changed` (list of paths), `diffstat` (object: per changed path `{added, removed}`, `{new: lines}`, `{deleted: true}` or `{binary: true}`, counting only this turn's change: the turn's backup holds each replaced file's previous bytes), `undo` (string or null: the folder holding the previous versions of the files this turn replaced), `backup_id` (string or null: that folder's name, for `undo_backup.previous_version`; a name, never a path, so a renderer does not take a path apart; absent from an interrupted turn's event), `checkpoint` (string or null), `verification` (object, below), `provenance` (object, below), `review` (list or null: null when no step was reviewed; otherwise each step's `review.finished` data), `citations` (object or null: null when the turn had no answer; otherwise `verified`, `unverified` and `not_checked` counts of the file and line citations in the answer, checked against the repository, and `items`, at most 60, each `{path, lines, status, reason}`) |

`verification`:

| Field | Type | Meaning |
|---|---|---|
| `status` | `verified`, `failed`, `stale`, `no-tests`, `not-run` | `verified`: tests ran after the last change and passed. `failed`: a check ran after the last change and failed. `stale`: they passed before a later change. `no-tests`: the project has none RACT can find. `not-run`: tests exist and did not run. |
| `runs` | list of `{command, exit_code, duration_ms, started, test_counts}` | Each test or check command the harness ran itself in its read-only check copy in this turn, in order; a run the model asked for is progress only and is not listed or counted. `started` (ISO 8601 UTC, from the wall clock) and `test_counts` (`{passed, failed, skipped}`, read from the last summary line of the run's output, with or without its border of `=`; absent when there is none or the run is not a test run) are present only when known. The counts are for display: code the run executes can print a line of its own, so the status and every claim check read the exit code, never the counts. |
| `steps_not_checked` | list of `{step, why}`, present only when not empty | Steps whose acceptance check (the harness's own run of the grant's test rule in its check copy) did not run: tier 3 off, no test rule, declined, nobody to ask, no copy, the scripted runner, or a pytest run that collected no tests (the turn's `status` is then `no-tests`). Each such step was applied unverified, and the turn's `status` is then never `verified` (it reads `not-run` where it would have read `verified`). A step whose acceptance check failed is not here: it failed and nothing of it was applied. |
| `no_project_code` | list of paths, present only when not empty | Test files the turn created or rewrote that import no module of the project and start no process, so they cannot exercise project code (for example a test that defines the value it checks). A warning shown next to the verified line; it never makes a turn verified. |
| `claims` | list of strings | Claims in the turn's answer text or a step summary that a verifier run would have to back (`tests pass`, `tested`, `lint clean`, `build works`, `checks pass`, `verified`) and that no receipt backs. Instructions, conditions, negations and questions are not claims: a word such as "check", "if", "until", "not" or "no" among the three words just before the phrase in the same clause, a sentence whose first clause starts with "if", "when" or "once" ("If you rerun, tests pass."; a "when" or "once" clause with a subject and a past-tense verb reports instead: "When I ran it, the tests passed." is a claim), a sentence that starts "none of" or ends with "?", or a phrase that does not end its clause ("the build passes a release flag to cargo"; "in CI", "with -x", "only on Linux", "under" and a short phrase, or a note in brackets may follow). "All tests pass except the slow ones" is not a claim: it says some do not. "It compiles." is a claim that the build works, so it can lead RACT to ask to run the build. At most 50 matches of each kind are read from one reply. |
| `claim_checks` | list, present only when the turn made a claim | Each claim as the harness checked it: `{claim, kind, text, source, backed, reason, why, receipt}`, the same fields as `claim.unverified`. `backed` is true only when the last run the harness made itself in its read-only check copy (never a run the model asked for) of the claim's kind (`tests`, `lint`, `build`; `any` for `verified` and `checks pass`, which a test, lint or build run backs, never another command) that saw every change passed; `receipt` is that run's command. A passing run of another kind does not back a claim, and a run by the scripted runner never does. A file a harness command changed (a test hook, a lint tool that fixes files) counts as a change after that run: in a git repository a tracked file wherever it is, or an untracked file git does not ignore; elsewhere any file, new ones included; each compared by content within caps. An untracked file in a cache, an environment (`.venv`, `node_modules`, `.tox`) or build output (`build`, `dist`, `target`), and a coverage file, is a run's own output and does not count. Where RACT cannot tell what a run changed (more than 20,000 files outside git, or git status failed), that run backs no claim and the reason says so, and so does a file changed during the turn that RACT did not write; the verdict then ends with "files changed that RACT did not write". |
| `test_named` | `true`, present only with `not-run` | True when the request names a test (a test file, a test function, a node id) or says a test fails. RACT cannot run tests yet (slice c), so such a turn is not verified: the summary says `verified: no` and ends with "not verified: RACT cannot run tests yet (slice c)". |

`provenance`:

| Field | Type | Meaning |
|---|---|---|
| `signed` | boolean | True only when every changed file has a signed Rootknot record; a run that could not sign reports false. |
| `unsigned_files` | list of paths | Changed files without a signed record. |
| `sidecars` | list of paths | The signed record beside each signed file (`src/.calc.py.rootknot.json`); commit it with the file to keep the record (D-143). |

`turn.interrupting` is emitted within 200 ms of Ctrl-C. A renderer prints
the acknowledgement from it; the time until `turn.finished` with outcome
`interrupted` is the time to return to the prompt.

The first Ctrl-C in a turn (and in `ract -p`) emits it with `stage: checkpoint`:
nothing in flight is aborted, the model call or tool in hand finishes and its
result is kept, and the turn stops at its next checkpoint (before a step
starts, before a model request in the step loop, before a tool call). The
step cut there finishes with outcome `interrupted`, the turn finishes with
outcome `interrupted` and exits 5. A step cut inside its tool loop applies
nothing of its own (as for any unfinished step); the steps that finished
before the press keep their changes. A turn whose last model call was in hand
when the key was pressed, with no checkpoint after it, finishes with its own
outcome. A second Ctrl-C is the hard stop: `turn.interrupting` again without
`stage`, the work in flight is aborted, and an unfinished step is `skipped`.

### Claims

| Kind | `data` fields |
|---|---|
| `claim.unverified` | `claim` (`tests pass`, `tested`, `lint clean`, `build works`, `checks pass` or `verified`), `kind` (`tests`, `lint`, `build` or `any`), `text` (string: the sentence that makes the claim, redacted and then cut to at most 160 characters, control characters escaped), `source` (`answer`, or `step <n>` for a step's summary, including the summary of a step that writes one file, which is not shown), `backed` (always false here), `reason` (`no_receipt`: no run of that kind backs it; `stale`: one passed before a later change; `failed`: the run after the last change failed), `why` (string: the reason in plain words, and why the harness did not run the check when it could not), `receipt` (null) |
| `check.not_run` | `step` (`step <n>`), `why` (string, at most 300 characters, control characters escaped: why the step's acceptance check did not run). Emitted once for each step that worked with the tools and whose acceptance check (the grant's test rule, run by the harness in its read-only check copy) did not run; the step is applied unverified and listed in `verification.steps_not_checked`. |

Emitted before `turn.finished`, once per claim that no receipt backs. A
receipt is a command the harness ran and recorded, never the model's text.
When a step's summary claims a check passes and no receipt backs it, the
harness runs the grant's rule for that kind itself (the test rule, or the
`lint` or `build` rule) through the same tier-3 path as any command: the
grant must hold, the operator is asked in `ask` mode, and with nobody to ask
or no rule nothing runs. Each step that makes a claim can ask once per kind,
and a kind whose run after the last change already failed is not run again.
The turn's answer gets the same at the turn's end. That run is the receipt,
and it counts in the verdict like any other run.

### Plan and steps

| Kind | `data` fields |
|---|---|
| `plan.proposed` | `assumption` (string), `confidence` (number from 0 to 1), `planned` (boolean: false when the model went straight to tools or answered in prose twice, and the request runs as the one step through the step agent loop, B-137), `steps` (list of `{n, action, target}`; `target` is a path or null) |
| `step.started` | `n` (integer), `action` (string), `target` (string or null) |
| `step.finished` | `n`, `outcome` (`done`, `failed`, `skipped`, `refused`, `interrupted`), `artifact` (path or null), `confidence` (number or null), `duration_ms` (integer), `hint` (string or null: the next step in words, when `outcome` is not `done` and the step knows one; the turn's `error.surfaced` always has one) |

The plan's assumption and confidence come from the planner's Rooted plan
and are shown with the step list. A step's `confidence` is the executor's
for that step.

### Model output

| Kind | `data` fields |
|---|---|
| `agent.text.delta` | `text` (string), `channel` (`answer` or `artifact`), `path` (string, present when `channel` is `artifact`) |
| `agent.reasoning.delta` | `text` (string). Renderers show it dimmed and collapsed. It never becomes answer text. |
| `agent.heartbeat` | `waiting_on` (`model`, `connection`, `tool`, `approval`, `workspace`), `elapsed_ms` (integer), `detail` (string, short, for example `"first token not yet received"`; for `connection`, the address being connected to) |
| `agent.retry` | `attempt` (integer, starting at 1), `max` (integer), `reason` (string, one line, for example `"connection reset"`), `wait_ms` (integer, delay before the next attempt) |

`channel` keeps a chat answer apart from the content of a file being
generated: in today's single-shot step the model's text is the file, and a
renderer draws it under the file's name, separate from any answer text.

`agent.heartbeat` comes from a timer, every 2 seconds while the session waits
on anything. It is how a renderer keeps a sign of life on screen when a slow
local model has not produced a token yet.

### Tools

| Kind | `data` fields |
|---|---|
| `tool.call.started` | `id` (string), `tool` (string), `tier` (`T0` to `T3`), `summary` (string, one line, for example `read_file src/app.py:1-60`), `repairs` (list of strings, for example `["repaired: path -> file_path"]`), `rung` (string, how the call was read: `native`, `tag`, `envelope`, ...) |
| `tool.call.finished` | `id`, `ok` (boolean), `duration_ms` (integer), `summary` (string), `truncated` (boolean), `hint` (string or null, set when `ok` is false) |

### Changes

| Kind | `data` fields |
|---|---|
| `diff.proposed` | `path` (string), `hunks` (list of `{id, header, added, removed, text}`), `tier` (`T1` or `T2`) |
| `diff.reviewed` | `path`, `hunk` (id), `decision` (`accepted`, `rejected`, `edited`) |
| `change.applied` | `paths` (list), `checkpoint` (string), `skipped` (list of `{path, reason}`) |
| `checkpoint.created` | Before a turn that can write, a snapshot of the whole tree: `checkpoint` (string, the snapshot's id, or null when none was taken), `taken` (boolean), `files` (integer), `bytes` (integer), `skipped` (list of `{path, reason}`, at most 200: files left out, such as a secret-shaped file, a link or a file over 8 MiB), `skipped_more` (integer, the rest), `reason` (string or null: why no snapshot was taken, such as a tree over 256 MiB or 20000 files, or the turn was stopped). No digest of any file is in the event. The snapshot runs beside the turn, so this event can arrive at any point in the turn, after `turn.started` and before `turn.finished`; no write RACT makes, and no tool that can write or run a command, hook, MCP server call, test gate or provider command it runs, starts before it. A model request waits for it only when a before-request hook runs, the provider is the internal command, or the repository's stdio MCP servers are started (their tool listing runs before the first request). The reason "the turn was stopped" is seen only as the note printed outside a session: once a turn is cancelled its events are dropped, so no `checkpoint.created` reaches a session for it. |

### Approvals

| Kind | `data` fields |
|---|---|
| `approval.requested` | `id` (string), `tier` (`T2` or `T3`), `rule` (string, id of the policy rule that requires the approval), `action` (string, the exact command or change; for a denial nobody could answer, control and hidden characters escaped, then secrets masked, then cut to 200 characters), `reason` (string, labeled as the model's), `facts` (object: `cwd`, `network`, `sandbox_enforced`, `env_names`, `limits`), `choices` (list of `once`, `session`, `always`, `deny`) |
| `approval.resolved` | `id`, `choice` (one of `choices`, or `denied` when nobody could answer), `by` (`operator-tty`, `signed-record` or `unattended`) |
| `review.started` | `n` (number, the step), `reviewer` (string: "reviewed by the same model" or a provider name), `path` (string) |
| `review.finished` | `n`, `reviewer`, `path`, `status` (`done`, `skipped`, `stopped` or `failed`), `note` (string, when not `done`: why, such as "review stopped: token budget"), `shown`, `downgraded` (numbers), `dropped` (object: reason to count), `claims_cut` (number), `findings` (list of `{path, line, severity, claim}`, each checked against the repository; advice only, never a verdict) |
| `plan.approval_requested` | `plan_hash` (string, sha256 of the canonical JSON of each step's `n`, `action` and `target`, computed over the plan's own text before control characters are replaced; under a run with a profile that is not the standard one the hash is over `{"profile": ..., "steps": [...]}` with the same step entries, so the operator approves the plan under that profile, and the standard profile's bytes are unchanged), `steps` (as in `plan.proposed`) |
| `plan.approval_answered` | `plan_hash`, `answer` (`approve`, `skip`, `edit` or `cancel`), `kept` (step numbers), `skipped` (list of `{n, reason}`; reason is `user` or `depends on step <k>`), `edited` (step number or null) |

No model output can produce `approval.resolved` (ADR-0048 Invariant A-1).
No prompt resolves on a timer: an unanswered approval waits. In a headless
run every approval resolves at once as `denied` with `by: unattended`, and
the denial is recorded in the result (`denials`).

In the interactive session, with a person at its terminal, every
question is asked there: the plan, step, tier and review questions, and
also a policy hook's ask, a before-request hook's ask, the allow-once
question after an extension failed, an MCP tool call, MCP tool
definitions not yet approved, and a resume after a provider or model
change. The turn reads the answer at the session's terminal. For the
yes or no questions only `y` or `yes` approves; the MCP definitions
question approves on `a` or `approve` and skips on `s` or `skip`.

These last six are not session events: `approval.requested` and
`approval.resolved` are emitted for them only when nobody could answer.
Each answer is recorded in the run's trace instead (docs/EVENTS.md). A
yes or a no to a policy hook's ask, a before-request ask, the allow-once
question, an MCP tool call or a resume writes `policy.decided` with
layer `operator`, the question kind as its rule, and for an MCP tool
call the tool's name and the byte length of its arguments, never the
arguments. When the trace cannot take that event the answer counts as
no, so the action does not run. An answer to the MCP definitions
question writes `mcp.tool_definitions.decided`. A turn already stopped
by a second Ctrl-C (the hard stop) asks none of these, nor the step
question: each is denied at once. The five yes or no questions above
record that deny as `policy.decided` with layer `harness` and reason
`cancelled` (the step question records none); the MCP definitions are
refused with `by: cancelled` and asked again at the next listing.

### Cost and context

| Kind | `data` fields |
|---|---|
| `cost.updated` | After each model request, from the egress ledger, totals for the turn so far: `tokens_in` (integer, or null when no request in the turn reported token counts), `tokens_out` (integer or null), `by_purpose` (tokens per purpose, for example `{"plan": 900, "step 1": 1036}`), `requests` (integer, model requests so far in the turn), `total_usd` (number or null when unknown), `context_used` (integer or null), `context_limit` (integer or null) |

### Errors and notices

| Kind | `data` fields |
|---|---|
| `error.surfaced` | `message` (string, one or two sentences), `hint` (string, never empty: the next action or the exact command), `workspace` (string, one line, for example `"no files were changed"`), `log` (string or null, path of the log with details) |
| `notice` | `level` (`info` or `warning`), `text` (string) |

### Reserved names

These kinds will be added later, as additive changes. Nothing else may use
the names:

| Kind | Planned meaning |
|---|---|
| `context.compacted` | the conversation was summarized; `before` and `after` token counts (R-165) |
| `verification.started`, `verification.finished` | a test or check command run, live, ahead of the summary in `turn.finished` |
| `mcp.server.started`, `mcp.server.failed` | an MCP server's startup result |

## Headless mode

### Output formats

- `--output-format stream-json` prints every event, one JSON object per
  line, in `seq` order, on stdout.
- `--output-format json` prints one `ract.result/1` object on stdout at the
  end.
- `--output-format text` (the default) prints the answer text only.

stdout carries only the result or the event lines. Progress, notices and
warnings go to stderr. When stdout is not a terminal it carries no ANSI
sequences, so `ract -p "..." > out.txt` gives a clean file.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | done |
| 1 | the task or its tests failed, or an answer was cut off (output limit) |
| 2 | usage or configuration error; also stdin stalled: piped stdin stayed open and sent nothing for 30 s (`RACT_STDIN_IDLE_TIMEOUT` changes it; `--no-stdin` skips the read) |
| 3 | refused by policy or tier; also the first denial when `--fail-on-denial` is set |
| 4 | the run's token budget or its wall-clock limit was used up; cost is not measured, and a turn limit does not end a run with this code |
| 5 | interrupted (SIGINT, Ctrl-C) |
| 6 | the provider was unavailable |
| 7 | `ract run --loop` only: planning failed (the model's plan was unusable); nothing was changed |
| 8 | `ract run --loop` only: RACT refused the model's reply (see `docs/EVENTS.md`, "Halt causes and exit codes") |
| 143 | terminated by SIGTERM (Ctrl-Break on Windows) |

An exit code 0 means the run finished, not that the work is correct. The
result says what was checked (`verification`) and what was refused
(`denials`); a script that needs the work checked reads those.

### Nobody is asked

A headless run never waits for an answer. Every action that would ask a
person for approval resolves at once as `denied` (`by: unattended`) and
is listed in the result's `denials`. The rules, beside the tier rules
(`tier-2 write`, a tier-3 rule id):

| Rule | The question nobody could answer |
|---|---|
| `default-mode plan` | run a plan that changes files |
| `default-mode change` | run a step that changes a file |
| `policy-hook ask` | a policy hook asked before a step or a model request |
| `extension allow-once` | allow an action once although an extension failed |
| `mcp tool call` | run an MCP tool call |
| `mcp tool definitions` | offer MCP tools whose definitions are not approved |
| `resume after a change` | resume a run after its provider or model changed |
| `untrusted extension` | load an extension of a repository not trusted |

Each of these is tier `T2`. An extension left out with `--bare` is the
operator's choice and is not listed. The action text has control and
hidden characters escaped, then secrets masked, then is cut to 200
characters.

`--no-prompt` states this mode. It cannot be combined with
`--accept-edits` or `--trust-project`, which approve in advance what a
person would be asked: the run ends before any turn with exit code 2
(`error.kind` `usage`). Without those two flags `ract -p` already works
this way. `--fail-on-denial` ends the run at the first denial of any
rule above with exit code 3, an untrusted extension included.

### The result object: `ract.result/1`

| Field | Type | Meaning |
|---|---|---|
| `schema` | string | Always `"ract.result/1"`. A breaking change gets a new name. |
| `outcome` | string | The last turn's `outcome`. |
| `exit_code` | integer | The process exit code, from the table above. |
| `error` | object or null | Null when the exit code is 0. Otherwise exactly four keys: `kind` (below), `message` (text, at most 300 characters, control characters and direction marks shown as escapes), `hint` (the next action, at most 300 characters, empty when there is none) and `exit_code` (equal to the top-level `exit_code`). |
| `session` | string | Session id. |
| `turns` | integer | Turns run. |
| `verdict` | string | The last turn's verdict sentence. |
| `planned` | boolean or null | False when the model went straight to tools and the request ran as one step (B-137); null when no plan was proposed. |
| `final_text` | string | The answer text of the last turn (`channel: answer` only). |
| `changed` | list of paths | Files changed across the run. |
| `verification` | object | As in `turn.finished`, for the run as a whole. |
| `provenance` | object | As in `turn.finished`, for every changed file. |
| `cost` | object | From the egress ledger (docs/EGRESS.md) for this turn: `tokens_in`, `tokens_out` (integers, or null when the provider reported no token counts), `by_purpose` (tokens per purpose, for example `{"plan": 900, "step 1": 1036}`), `total_usd` (number or null; prices are not configured in this release), `requests`, `unreported` (model requests that reported no tokens), `bytes_out`, `bytes_in`. |
| `denials` | list of `{rule, action, tier}` | Every action that would have asked for approval and was denied. |
| `notices` | list of strings | The text of every `notice` event, so a log of stdout alone shows them (for example a question answered instead of written). |
| `plan` | list of objects | The steps of the run, in order. Each object has `step` (integer, one-based), `title` (text), `state` (pending, running, done, failed, refused, skipped or interrupted), `file` (text or null) and `verdict` (passed, failed, refused, skipped or interrupted; null before the harness has spoken). An ask-mode run has an empty list. |
| `events_path` | string or null | Path of the full event stream, when it was written to a file. |
| `structured_output` | any | Not emitted in this release. `--json-schema` is not supported: giving it ends the run before any turn with exit code 2 (a usage error), so the key never appears. |

`error.kind` and the exit code it comes with:

| `kind` | Exit code | When |
|---|---|---|
| `usage` | 2 | The arguments could not be read, a flag is not supported, or there is no prompt. |
| `config` | 2 | `ract.yaml` is missing or cannot be used (for example a key the provider rejects). |
| `stdin_stall` | 2 | Piped stdin stayed open and sent nothing (`RACT_STDIN_IDLE_TIMEOUT`). |
| `refused` | 3 | Refused by policy or tier, including a change the `default` mode had nobody to approve. |
| `budget` | 4 | A budget was exhausted. |
| `cancelled` | 5 or 143 | Interrupted (Ctrl-C) or terminated (SIGTERM, Ctrl-Break). |
| `provider` | 6 | The provider was unavailable. |
| `internal` | 1 | The task failed for a reason RACT does not classify. When the run surfaced no error, `message` is the turn's verdict and `hint` is empty. |

The errors found before the turn starts (`usage`, `config` with no file,
`stdin_stall`) print the same one line on stderr as before, and with
`--output-format json` also a result: `outcome` `failed`, `turns` 0 and
`session` empty. `error` was added within `ract.result/1` under the
additive rule above: a reader that ignores unknown keys is unchanged.

The result carries no secrets and no tracebacks, under the same rules as
events.

## Example

```json
{"v":2,"seq":1,"t":"2026-10-21T18:02:10.001Z","session":"s-0192","turn":null,"kind":"session.started","data":{"workspace":"calc","model":"fake-coder","provider":"local","branch":"main","mode":"default","tier3":"off","context_limit":32768,"session_id":"s-0192","provider_reachable":true,"tool_calling":"fallback","extensions":{"loaded":[],"skipped":[]}}}
{"v":2,"seq":2,"t":"2026-10-21T18:02:11.482Z","session":"s-0192","turn":1,"kind":"turn.started","data":{"input":"fix add so the test passes","queued":false}}
{"v":2,"seq":3,"t":"2026-10-21T18:02:13.483Z","session":"s-0192","turn":1,"kind":"agent.heartbeat","data":{"waiting_on":"model","elapsed_ms":2001,"detail":"first token not yet received"}}
{"v":2,"seq":4,"t":"2026-10-21T18:02:14.020Z","session":"s-0192","turn":1,"kind":"plan.proposed","data":{"assumption":"add subtracts instead of adding","confidence":0.9,"steps":[{"n":1,"action":"Make add return a + b","target":"src/calc.py"}]}}
{"v":2,"seq":5,"t":"2026-10-21T18:02:14.021Z","session":"s-0192","turn":1,"kind":"step.started","data":{"n":1,"action":"Make add return a + b","target":"src/calc.py"}}
{"v":2,"seq":6,"t":"2026-10-21T18:02:14.610Z","session":"s-0192","turn":1,"kind":"agent.text.delta","data":{"text":"def add(a, b):\n    return a + b\n","channel":"artifact","path":"src/calc.py"}}
{"v":2,"seq":7,"t":"2026-10-21T18:02:14.902Z","session":"s-0192","turn":1,"kind":"step.finished","data":{"n":1,"outcome":"done","artifact":"src/calc.py","confidence":0.9,"duration_ms":881,"hint":null}}
{"v":2,"seq":8,"t":"2026-10-21T18:02:16.300Z","session":"s-0192","turn":1,"kind":"turn.finished","data":{"outcome":"done","duration_ms":4818,"verdict":"Changed 1 file; tests passed after the change.","workspace":"1 file changed; nothing else touched","changed":["src/calc.py"],"checkpoint":null,"verification":{"status":"verified","runs":[{"command":"pytest -q","exit_code":0,"duration_ms":1290}]},"provenance":{"signed":false,"unsigned_files":["src/calc.py"]}}}
{"v":2,"seq":9,"t":"2026-10-21T18:02:20.115Z","session":"s-0192","turn":null,"kind":"session.ended","data":{"reason":"exit","turns":1,"duration_ms":10114}}
```

The `ract.result/1` object for the same run:

```json
{"schema":"ract.result/1","outcome":"done","exit_code":0,"session":"s-0192","turns":1,"verdict":"Changed 1 file; tests passed after the change.","final_text":"","changed":["src/calc.py"],"verification":{"status":"verified","runs":[{"command":"pytest -q","exit_code":0,"duration_ms":1290}]},"provenance":{"signed":false,"unsigned_files":["src/calc.py"]},"cost":{"tokens_in":1840,"tokens_out":96,"by_purpose":{"turn":1936},"total_usd":null},"denials":[],"events_path":null}
```
