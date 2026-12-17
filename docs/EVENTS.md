---
schema_version: "12"
---

# RACT event schema

**Status in this build (v0.7, ADR-0051).** A real run (`ract run`,
`ract -p` and each turn of the interactive session) keeps one hash-chained
trace at `<state>/runs/<repository key>/<run id>/events.jsonl`, in the user
state folder, never in the workspace. One writer per run redacts every
string before the event is hashed, stops the run when the trace cannot be
written or would pass 64 MiB, and never deletes a trace. Each model request
is recorded as `context.assembled`, `model.request` and `model.response`
(digests and counts, never prompt or response text; schema_version 12).
`ract trace` and `ract verify --run` find a run's trace by its id. A
`--loop` run keeps one trace for the whole loop, its planning step and
every iteration included. A process holds one run writer at a time: a run
started inside another run writes into the outer run's trace, and one that asks
to keep bodies turns the body store on for the rest of the outer run.
`ract verify --run` also checks each kept body against the body digest in the
trace (`body_digest`, the digest of the body as stored; a body it cannot
check is listed under `could not check`), and, for a trace in
the user state folder, that every event of the trace belongs to the run it is
filed under. `ract trace anchor` writes a record of a trace's head to a
file the operator names, and `ract trace verify --anchor` fails a trace
cut short or rewritten since (see "Trace anchor" below). The egress
ledger, the signed sidecars
and the rootknot store keep their records, and `--output-format
stream-json` still gives the session events
([`EVENTS_SESSION.md`](EVENTS_SESSION.md)). A 0.6.0 run wrote no trace.

**Origin.** SUBSTRATE spec §6 (Substrate Layer 5: The Trace is the
Product) and §11 signals 9, 10, 11. Every load-bearing decision a run
makes lands as one event in the hash-chained JSONL log at
`evals/runs/<run_id>/events.jsonl`. The log is the source of truth;
`RunReporter` is a projection over it (module_05 migration).

The vocabulary is **closed**. Adding a new event kind requires:

1. Adding the string literal to `EventKind` in
   `src/ract/trace/events.py`.
2. Adding the kind's payload schema and one canonical example to this
   document.
3. Bumping the `schema_version` in this document's frontmatter.
4. Naming the emit site in the module that introduced it.

Reference sources:

- SUBSTRATE §6, §11.
- OpenTelemetry GenAI Semantic Conventions SIG:
  `https://github.com/open-telemetry/semantic-conventions`, the kinds
  mirror the conventions' multi-agent vocabulary (tasks, actions,
  memory, agent teams, artifact tracking).
- Temporal durable-execution model:
  `https://docs.temporal.io/`, the workflow-history-as-source-of-truth
  pattern that motivates the projection-based reporter.
- JSON Schema Draft 2020-12: `https://json-schema.org/`, canonical
  payload form.
- ADR-0015, the OpenTelemetry runtime dep + this schema.

## Common event envelope

Every event carries the following fields regardless of kind:

- `id`: 16-byte UUID, hex-encoded.
- `run_id`: 16-byte UUID identifying the run.
- `step_id`: 16-byte UUID or `null`; set for step-scoped events.
- `parent_id`: 16-byte UUID or `null`; set for causality chains.
- `timestamp_ns`: integer nanoseconds since the Unix epoch.
- `kind`: one of the closed `EventKind` literals below.
- `payload`: kind-specific structured dict (schemas below).
- `hash`: SHA-256 of the canonical serialisation of every field
  above plus `prev_hash` (32 bytes, hex-encoded).
- `prev_hash`: SHA-256 of the previous event's `hash` (32 bytes,
  hex-encoded). The chain's genesis is 32 zero bytes.

The canonical serialisation is RFC 8785 (`ract.canonical.dumps_jcs`), with
two differences from the RFC, both stated here. First, dictionary keys are
ordered by Unicode code point, not UTF-16 code unit, and a key with a code
point above U+FFFF is refused; the two orders agree on every key RACT
accepts. Second, for an integer-valued float in [2**53, 1e16), RACT keeps
Python's `.0` tail (`9500000000000000.0`), unlike RFC 8785, which writes no
tail. This never changes, because logs are hashed with this form: changing
it would break every log that holds such a number.
`tests/test_v7_r16_jcs_vectors.py` pins the current bytes.

`EventReader.load(path)` reads the log line-by-line and re-hashes each
event; a mismatched `prev_hash` or a re-hash disagreement raises
`ChainBrokenError` at load time.

## Determinism contract for `ract trace replay`

Replay requires that the tool layer be deterministic given the same
inputs. The event log records the model's `response.received` payloads,
so the model layer is trivially replayable; the tool layer's
determinism depends on the sandbox (module_03) and worktree (module_02)
already being deterministic given the same inputs. `ract trace replay`
emits a warning when the workspace's HEAD does not match the run's
initial snapshot; a mismatch means the replay may diverge on the first
worktree-shaped operation.

## Closed EventKind vocabulary

Every kind's payload is a JSON dict; keys with no value are omitted.

### Run lifecycle

#### `run.started`

Emitted by `IntentCompiler.compile` after the frozen `AcceptanceSuite`
is built.

Every run that is not inside another run writes exactly one
`run.started` and one end event per invocation: `ract run`, `ract -p`,
`ract run --json` and each turn of an interactive session (all go
through `run_ract`), so a resumed run, which appends to the same trace,
pairs each end with its own start. A run that executes compiles its
intent, and that compile writes the start with the fields below. A plan
(`--dry-run`) or a question (`--ask`) compiles nothing and writes a start
with no fields first. When the intent compile does not run (signing is
off, there is no executor, or the run stopped before the compile), the
start with no fields is written just before the end event. A run inside
a `--loop` run writes neither its own start nor its own end.

One exception: a session turn started while a turn stopped by a second
Ctrl-C is still finishing writes no start and no end of its own; its
events are written into the stopped turn's trace.

Fields:

- `intent_id` (string, hex UUID), the suite's intent id.
- `suite_digest` (string), deterministic digest of the compiled suite.
- `compiler_version` (string).
- `predicate_count` (int).
- `required_count` (int).
- `coverage_gate` (float).

Example payload:

```json
{
  "intent_id": "d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6",
  "suite_digest": "sha256:…",
  "compiler_version": "0.4.0",
  "predicate_count": 4,
  "required_count": 4,
  "coverage_gate": 0.85
}
```

#### `run.completed`

Emitted at run close when the acceptance gate is satisfied.

Fields: `final_decision` (string), `duration_ns` (int), `event_count`
(int).

A run that is not inside another run (see `run.started`) emits it at
the end when it finished, with `final_decision` and `reason` both `done`, `duration_ns`
and `event_count` (the events before it). The loop's T8 and T9 halts
emit it with their `reason`.

A replay (`ract eval replay`) writes these two kinds into its own trace:
`run.started` with `reason` (`"replay"`) and `run_id` (the recorded run's
id), and, when the replay's trace has not failed, `run.completed` with
the outcome in its `final_decision` and `reason`, with or without a
divergence (a replay never writes `run.aborted`). Its fields:
`reason` (`"replay: no divergence"` or `"replay: divergence"`, the halt
cause `ract eval compare` shows), `run_id`, `final_decision`
(`"no divergence"` or `"divergence"`), `duration_ns` and `event_count`.

#### `run.aborted`

Emitted at run close when the loop halts before the gate is satisfied.

Fields: `termination_cause` (string; one of `TerminationCause` names),
`reason` (string), `duration_ns` (int).

A run that is not inside another run and did not finish emits it at the
end with `termination_cause` and `reason` both the outcome word a session
turn gives: `refused`, `budget`, `interrupted` or `failed`. The error
text is not recorded. A run stopped at once by a second Ctrl-C may end
before this is written; `ract run` then prints the `ract trace repair
<run_id> --apply` command, which closes the run's open `run.started`
(a plan or a question has one from its first event; a run that executes
has one once its intent is compiled).

### Step transactions (module_02)

#### `step.started`

Emitted by `open_transaction` in `ract.core.transaction`.

Fields:

- `parent_snapshot` (string, git sha).
- `branch` (string, `rootact/step/<step_id_hex>`).
- `postcondition_count` (int).
- `manifest_digest` (string or null).
- `timeout_seconds` (int).

#### `step.committed`

Emitted by `SubstrateLoop._finalize` when the worktree commit lands.

Fields: `outcome` (`"COMMITTED"`), `parent_snapshot_before` (string),
`parent_snapshot_after` (string), `branch` (string), `reason` (string).

#### `step.rolled_back`

Emitted for `ROLLED_BACK` and `BLOCKED_ON_HANDSHAKE` outcomes.

Fields: same as `step.committed`, with `reason` naming the block or
failure.

### Provider I/O (module_04)

#### `prompt.sent`

Emitted by `send_with_trace` in `ract.providers.provider` before the
provider call.

Fields: `provider` (string), `response_shape` (string), `intent_id`
(string), `prompt_chars` (int).

#### `response.received`

Emitted after the provider call returns; carries a preview of the
response type and up to 200 characters of the payload.

Fields: `provider` (string), `intent_id` (string), `response_type`
(string), `preview` (string).

#### `response.validated`

Emitted by `ResponseValidator.parse` on success.

Fields: `step_id` (string), `kind` (string; one of the closed
`ActionKind` literals).

#### `response.rejected`

Emitted by `ResponseValidator.parse` on failure.

Fields: `step_id` (string), `error` (string), `attempt` (int),
`should_halt` (bool).

### Tool dispatch

#### `tool.called`

Emitted at the tool dispatch site (invocation of a `PlannedStep`'s
action against the workspace).

Fields: `tool` (string), `arguments` (dict, redacted per profile).

#### `tool.result`

Emitted when a tool call returns.

Fields: `tool` (string), `ok` (bool), `duration_ns` (int).

#### `tool.refused`

Emitted when a tool call is refused (sandbox, policy, handshake, or
manifest).

Fields: `tool` (string), `reason` (string), `refused_by` (string;
`"sandbox"` / `"policy"` / `"handshake"` / `"manifest"`).

### Sandbox (module_03)

#### `sandbox.granted`

Emitted by `LinuxSandbox` / `MacosSandbox` on successful `enter`.

Fields: `manifest_digest` (string), `reason` (string), `details` (dict).

#### `sandbox.denied`

Emitted when `enter` refuses the manifest.

Fields: `manifest_digest` (string), `reason` (string), `details` (dict).

#### `sandbox.unenforced`

Emitted by `UnenforcedSandbox` on each `enter`, loud in the log by
design (see ADR-0012).

Fields: `manifest_digest` (string), `reason` (string), `details` (dict).

#### `sandbox.env_scrubbed`

**Added in v0.5.1 wiring module_04 (Lens C C-02 + C-10 closure).**

Emitted by every sandbox backend, `LinuxSandbox`, `MacosSandbox`, and
the Windows `UnenforcedSandbox` stub, on every `enter`. Payload
carries the environment-allowlist audit for the invocation:

- `backend` (string; one of `"linux-bwrap"`, `"macos-sandbox-exec"`,
  `"stub"`), which backend rendered the env scrub.
- `allowlist_source` (string; one of `"manifest"`, `"file"`,
  `"default"`), which source contributed the largest set of surviving
  names.
- `scrubbed_count` (int), count of environment variables present on
  the harness process that were NOT allowlisted and therefore never
  reached the sandboxed child. Count-only; the substrate never logs the
  scrubbed names or values.
- `never_passthrough_denied` (int), count of allowlist entries that
  WERE declared (in `manifest.env.passthrough` or the
  `.ract/sandbox_env.allowlist` file) but were refused by the
  `NEVER_PASSTHROUGH` deny surface. **A non-zero value on a production
  run means the manifest declared a credential-shaped name**, the
  operator should audit the manifest and remove the entry (the child
  env will not carry it either way; the counter is the audit signal).
- `credential_shaped_unblocked_count` (int), SP Q6 amendment: count
  of allowlist entries whose SHAPE looks like a credential (suffix
  match on `_TOKEN` / `_KEY` / `_SECRET` / `_PASSWORD` / `_API` /
  `_AUTH` / etc.) but that the deny surface did NOT catch. These
  names ARE passed through (backward-compat: some legitimate build
  systems declare names like `BUILD_SIGNING_KEY_PATH`), but a
  non-zero count means the deny surface has a gap the operator
  should close by extending `NEVER_PASSTHROUGH` upstream or by
  adding the name to `.ract/never_passthrough_extra.allowlist`
  (planned v0.6). Distinct from `never_passthrough_denied`:
  denied-count means the deny surface CAUGHT the name; unblocked-
  count means the deny surface SHOULD HAVE caught the name and did
  not.

Producer sites: `src/ract/security/sandbox_linux.py::LinuxSandbox.enter`,
`src/ract/security/sandbox_macos.py::MacosSandbox.enter`,
`src/ract/security/sandbox.py::UnenforcedSandbox.enter`.

### Process group reap (v0.5.1 wiring module_05)

#### `process.reaped`

**Added in v0.5.1 wiring module_05 (Lens C C-03 closure).**

Emitted by `SubstrateLoop._reap_active_processes` once per handle SIGKILL'd.
The wire turns the process-group tree-kill from a silent WARN into a
first-class trace signal an auditor can `grep process.reaped` to reconstruct
which descendant trees each rollback path terminated.

Payload:

- `pid` (int), the parent PID of the reaped tree (as returned by
  `subprocess.Popen.pid`). `-1` when the handle's `pid` attribute was
  unreadable (defensive; should never fire in production).
- `argv0` (string), the command name (`argv[0]`) as spawned. NOT the whole
  argv (log-line width discipline). Empty string when the handle carries no
  argv (defensive).
- `argv_len` (int), number of tokens in the spawn argv, so an auditor can
  correlate against known command shapes without the full argv leaking
  into the log.
- `reason` (string), the rollback path that fired the reap. One of
  `"postcondition_failed"` (a required predicate returned `ok=False`),
  `"commit_failed"` (`WorktreeManager.commit` raised), `"run_step_exception"`
  (an uncaught exception unwound `run_step`), `"dispose_unsuccessful"`
  (`SubstrateLoop.dispose(success=False)` fired), or a caller-supplied
  string when the reaper is invoked from a test / custom path.
- `reap_latency_ms` (int), monotonic delta from `ProcessGroupHandle.spawned_at`
  to reap in milliseconds. `0` when the spawn timestamp was unreadable.

**Audit interpretation.** A `reason="dispose_unsuccessful"` event with
`reap_latency_ms > 0` and `argv0` matching a background test process is
the fingerprint of a step_runner that spawned a long-running child and
failed to await it before the rollback. A cluster of `process.reaped`
events in a single run is not a red flag on its own, the substrate reaps
every registered handle on rollback; the operational signal is whether the
argv0 pattern points at a step_runner bug (spawn-and-forget) or a normal
rollback of a long-running test suite.

Producer site: `src/ract/executor/loop.py::_emit_process_reaped`, called
per-handle inside `SubstrateLoop._reap_active_processes`. The primitive
that actually SIGKILL'd the tree lives at
`src/ract/executor/process_group.py::kill_tree`.

### Predicates (module_01)

#### `predicate.evaluated`

Emitted by `AcceptancePredicate.evaluate` after every evaluation.

Fields: `predicate_id` (string), `kind` (string; one of `test` / `type`
/ `property` / `invariant` / `artifact`), `required` (bool), `ok`
(bool), `reason` (string), `duration_ns` (int).

### Handshakes

#### `handshake.requested`

Emitted by `HandshakeRegistry.add`.

Fields: `milestone_id` (string), `status` (string; always `"pending"`
at request time), `description` (string), `reason` (string).

#### `handshake.resolved`

Emitted by `HandshakeRegistry.update_status`.

Fields: same shape; `status` is one of `approved` / `rejected` /
`deferred`.

### Rootknot / provenance (module_06 extends)

#### `rootknot.created`

Emitted by `ProvenanceIndex.save`.

Fields: `workspace_path` (string), `plan_id` (string, hex UUID),
`step_id_ref` (string, hex UUID), `artifact_digest` (string),
`assumption_digest` (string).

#### `rootknot.verified`

Emitted by `verify_workspace` per-verified knot.

Fields: `workspace_path` (string), `artifact_digest` (string).

### Assumptions

#### `assumption.proposed`

Emitted by `AssumptionRegistry.propose`.

Fields: `assumption_id` (string, hex UUID), `digest` (string), `text`
(string).

#### `assumption.discharged`

Emitted by `AssumptionRegistry.discharge`.

Fields: `assumption_id` (string, hex UUID), `digest` (string).

#### `assumption.violated`

Emitted by `AssumptionRegistry.violate` for the primary and every
propagated dependent.

Fields: `assumption_id` (string, hex UUID), `root_id` (string; the
originating assumption id).

### Contracts (module_06)

#### `auction.proposal`

Emitted by `AuctionSweep.run`, one event per staged
`DeletionProposal`. The Auction is a scheduled between-iteration
sweep (SUBSTRATE §8); nothing is deleted without operator sign-off.

Fields: `workspace_path` (string; workspace-relative path of the
proposed deletion), `last_modified_days` (integer; file age at scan
time), `inbound_references` (integer; count of graph edges into the
target from other modules), `reason` (string; short human-readable
justification).

## Redaction profile

The optional `RedactionProfile` in `ract.trace.writer` scrubs listed
regex patterns and fully-redacts named payload fields before write. It
is off by default; enable it in `ract.yaml`:

```yaml
trace:
  redaction:
    patterns:
      - "sk-[A-Za-z0-9]{20,}"
    fields:
      - api_key
    replacement: "[REDACTED]"
```

The profile is intentionally shallow, a first line of defence for
shared logs, not a data-loss-prevention layer. Deeper redaction is v0.5
hardening (per ADR-0015).

## Memory discipline (module_09, v0.5.0)

The seven kinds below extend the closed vocabulary per master spec
§Signals items 11-13. Producers live in `src/ract/memory/events.py`
(the module_01-08 helpers). Payload keys reflect the retrieve / budget
/ probe surfaces landed in modules 01-08.

### `budget.declared`

Emitted when a memory-discipline function declares its per-invocation
budget. Fields: `function` (string; intake/research/plan/edit),
`declaration` (dict; `BudgetDeclaration.asdict`), `narrowing_log`
(list of `BudgetNarrowing` dicts), `source` (composition | runtime |
cli | default).

### `budget.exceeded`

Emitted by `refuse_over_ceiling` before the paired
`BudgetExceededError` raise. Fields: `function` (string),
`section_name` (string), `delta` (integer), `boundary` (`input_max`
or `hard_ceiling`).

### `retrieval.requested`

Emitted by `retrieve()` at cascade entry. Fields:
`canonical_query` (dict; `canonical_query_payload` output),
`budget` (integer; retrieve-local sub-budget), `call_id` (hex).

### `retrieval.satisfied`

Emitted by `retrieve()` on a returned bundle. Fields: `call_id` (hex
string), `total_tokens` (integer), `budget_used_pct` (float). The loop
records no retrieval event of its own, so each request has one outcome.

### `retrieval.cascaded`

Emitted when the four-level retrieve cascade downgrades a level.
Fields: `call_id` (hex), `from_level` (integer 1-4), `to_level`
(integer 1-4), `reason` (string).

### `retrieval.refused`

Emitted when the retrieve cascade exhausts every level and returns
an empty bundle. Fields: `call_id` (hex), `reason` (string).

### `probe.evaluated`

Emitted by the self-adjustment probe scheduler on each probe
completion. Fields: `probe` (needle | coherence | adherence),
`score` (float 0.0-1.0), `repo_fingerprint` (hex), `note` (string).

## v0.5.1 External Review Response (schema_version 4)

The seven kinds below extend the closed vocabulary under
schema_version 4. Producers:

- `assumption.accepted`: `ract.core.assumptions.AssumptionRegistry.accept`
  (module_01 -- WAL crash-consistency layer).
- `tool.invocation.pre|post|refused`, 
  `ract.executor.tool_gate.ToolInvocationGate._emit` /
  `_refuse` (module_05 -- SubstrateLoop shim closure). The three
  strings are emitted directly by the gate; the
  `src/ract/trace/events.py::EventKind` Literal folds them into
  the closed vocabulary at the write-time gate.
- `manifest.ledger.appended|refused`, 
  `ract.security.manifest_ledger.ManifestLedger.append` /
  observer refusal path (module_07 -- Historical Manifest
  Ledger).
- `whisperer.contract_violation`, 
  `ract.antilazy.sycophancy_v2.SycophancyClassification.emit_event`
  (module_09 -- Sycophancy classifier upgrade).

### `assumption.accepted`

Emitted by `AssumptionRegistry.accept` when a proposed assumption
is durably persisted to the WAL at `.ract/assumptions.wal`. Fields:
`run_id` (string, hex; ambient or empty), `assumption_id` (string,
hex UUID), `evidence_digest` (string; SHA-256 of the evidence bytes
that justified acceptance, canonicalised via
`ract.canonical.dumps_jcs`).

Example payload:

```json
{
  "run_id": "4a1c0f9e6b3d2a5c8f9e1b4d2a7c6f3e",
  "assumption_id": "d1e2f3a4b5c6d7e8f9a0b1c2d3e4f5a6",
  "evidence_digest": "sha256:9f8e7d6c5b4a39281706f5e4d3c2b1a0…"
}
```

> **Registered in schema_version 11 (v0.6, board S-002).** The three
> `tool.invocation.pre|post|refused` kinds below were emitted by
> `src/ract/executor/tool_gate.py` for several releases without being
> in the closed `EventKind` Literal, so a live trace writer dropped
> them. They are now registered with the payloads documented here.

### `tool.invocation.pre`

Emitted by `ToolInvocationGate.invoke` before the tool callable
runs, after all four gates (manifest / registry / args / budget)
have accepted. Fields: `run_id` (string, hex; ambient), `tool_id`
(string), `args_repr` (string; bounded / privacy-safe repr of the
call arguments), `budget_used` (int; invocations already consumed
this step), `budget_max` (int; per-step ceiling from
`InvocationBudget.max_invocations`).

### `tool.invocation.post`

Emitted by `ToolInvocationGate.invoke` after the tool callable
returns (success) or raises (failure). Fields: `run_id` (string,
hex), `tool_id` (string), `ok` (bool), `latency_ms` (float);
on success: `result_size_bytes` (int; approximate serialised
size of the return value); on failure: `exception` (string;
`type(exc).__name__` of the raised exception).

### `tool.invocation.refused`

Emitted by `ToolInvocationGate._refuse` when any of the four
gates rejects a call. Fields: `run_id` (string, hex), `tool_id`
(string), `gate` (string; one of `manifest` / `registry` /
`args` / `budget`, or `snapshot` for an MCP tool whose turn was
stopped while it waited for the turn's snapshot of the tree,
before it used any budget), `reason` (string; short
human-readable diagnostic), `details` (dict; gate-specific structured payload
carrying e.g. the missing schema field name for `args`, the
ceiling / used counts for `budget`, or the declared-set diff for
`manifest` / `registry`).

### `manifest.ledger.appended`

Emitted by `ManifestLedger.append` on every successful entry
write. Fields: `entry_index` (int; the 0-based ledger position
of the appended entry), `manifest_digest` (string; hex of the
observed manifest's canonical digest), `prev_ledger_hash`
(string; hex of the previous entry's chain hash, or GENESIS
sentinel for the first entry), `tool_ids_invoked_count` (int;
number of distinct tool ids invoked in the substrate step at
ledger-append time).

### `manifest.ledger.refused`

Emitted by the ledger observer when a ledger IS bound (an ambient
ledger accessor returns a live instance) but the append fails
(disk full, permission change, lock contention, malformed
payload). Fields: `entry_index` (int; the attempted position;
`-1` when the position could not be resolved), `reason` (string;
one of `lock_contended` / `disk_full` / `permission_denied` /
`malformed_payload` / `chain_mismatch`), `details` (dict;
free-form structured diagnostic carrying `exception_name`
+ `exception_message` fields plus a `manifest_digest_hex` when
the ledger reached the entry-shape validation step).
`ract verify` uses this event to distinguish "ledger was never
bound" (no event) from "ledger was bound but refused" (this
event) -- the two failure modes get different exit codes.

### `whisperer.contract_violation`

Emitted by
`ract.antilazy.sycophancy_v2.SycophancyClassification.emit_event`
whenever `is_sycophantic` is True (SP Q4a lifted the emit gate
to the composed verdict, not the commitment-floor branch alone).
Fields: `run_id` (string, hex; ambient or empty), `commitment_count`
(int; sum of AST commitments + factual claims), `floor` (int;
`MIN_COMMITMENT_FLOOR` at classify time, default 3),
`response_excerpt_hash` (string; HMAC-SHA256 over the first 256
bytes of the response, under the item key of the project the trace
is filed under), `response_excerpt_hash_alg` (string,
`hmac-sha256/v1`), `response_full_hash` (string; HMAC-SHA256 over
the entire response body under the same key, which tells apart two
replies with the same first 256 bytes), `response_full_hash_alg`
(string, `hmac-sha256/v1`), `key_id` (string, the item key's id),
`response_hash_error` (string, at most 300 characters, else empty;
when no run trace is open at classify time or no item key can be
made or read, both digests, their forms and `key_id` are empty and
this says why; a plain digest is never written; traces written
before this carry plain SHA-256 values and none of the new fields),
`null_op_score` (float 0.0-1.0),
`null_op_threshold` (float; the `NULL_OP_SCORE_THRESHOLD` in
effect at classify time, default 0.7 -- SP Q3 exposes runtime
overrides that land on this payload), `trigger` (string; one of
`null_op` / `commitment_floor` / `both` -- SP Q4a; names which
signal fired), `used_regex_fallback` (bool; True when
grammar-parse failed and the classifier degraded to the
regex-only fallback path).

See `docs/ADRs/ADR-0042-sycophancy-v2-tuning-band.md` for the
tuning-band provenance behind the `floor` and `null_op_threshold`
defaults.

<!-- schema_version: 4, v0.5.1 External Review Response (added assumption.accepted, tool.invocation.pre|post|refused, manifest.ledger.appended|refused, whisperer.contract_violation) -->

## v0.5.1 spec-completeness module_02 (schema_version 6)

The kind below extends the closed vocabulary under schema_version 6.
Producer:

- `state.budget_capped`: `ract.memory.functions.provider_adapter.seat_state_section`
  (module_02 -- 15%-of-input_target sub-budget cap on the state
  section, closes Lens 1A CRITICAL A-2).

### `state.budget_capped`

Emitted by
`ract.memory.functions.provider_adapter.seat_state_section` when the
proposed `state_context` section's token cost exceeds
`floor(0.15 * declaration.input_target)` -- the master spec's
sub-budget cap
(`docs/RACT_v0.5.0_MEMORY_DISCIPLINE_SPEC.md` §Context Composition
line 71: "state_context bounded at 15% of input budget"). The
truncation strategy is `truncate_tail`: the helper drops trailing
lines one at a time and appends a one-line
`[TRUNCATED: state_context capped at N tokens; K lines dropped from
tail]` marker; the marker counts toward the seated size so the seated
total is `<= cap_tokens`. Future strategies may report entry drops or
summarization; the `strategy` field names which one fired.

Fields:

- `function` (string; `intake` / `research` / `plan` / `edit`).
- `cap_tokens` (int; `floor(0.15 * input_target)`).
- `requested_tokens` (int; pre-truncate seated size).
- `seated_tokens` (int; post-truncate seated size, always `<=
  cap_tokens`).
- `dropped_entry_count` (int; lines dropped by the truncation walk
  under strategy `truncate_tail`).
- `strategy` (string; currently only `truncate_tail`).
- `requested_hash` (string; SHA-256 hex of the pre-truncate content
  so the audit trail can reconstruct what was requested vs seated).

Example payload:

```json
{
  "function": "plan",
  "cap_tokens": 600,
  "requested_tokens": 872,
  "seated_tokens": 599,
  "dropped_entry_count": 14,
  "strategy": "truncate_tail",
  "requested_hash": "3f5e…"
}
```

<!-- schema_version: 6, v0.5.1 spec-completeness module_02 (added state.budget_capped) -->

## v0.5.1 spec-completeness module_03 -- repair-synthesized close events (schema_version 6, no new kind)

Module_03 (Lens 2 Delta 1) adds :mod:`ract.trace.repair`, which
synthesizes close events for open handles in a possibly-truncated
event log. Repair uses the EXISTING closed EventKind vocabulary
(no new kind, no schema bump). Synthesized close events carry
three payload-shape additions on top of the base close event's
schema:

- `synthesized` (boolean; always `true` when present) -- flag
  distinguishing a synthesized close from a real one.
- `reason` (string; `"interrupted"` today; future values may name
  a different repair cause).
- `source_event_id` (string; hex of the open event's id). The
  by-id pairing rule that makes ``repair(repair(x)) == repair(x))``
  idempotent.

Additional per-close-kind fields:

- `run.aborted` (synth): base payload keys only.
- `step.rolled_back` (synth): base payload keys only.
- `tool.result` (synth): adds `status: "unknown"`, signals to
  downstream consumers that the tool's outcome cannot be
  reconstructed from the log.
- `response.received` (synth): adds `status: "timed_out"`, signals
  that the LLM request never received a response before the log
  was truncated.
- `handshake.resolved` (synth): adds `resolution: "interrupted"`.

Example synthesized `run.aborted`:

```json
{
  "kind": "run.aborted",
  "payload": {
    "synthesized": true,
    "reason": "interrupted",
    "source_event_id": "3fa85f6417174562b3fc2c963f66afa6"
  }
}
```

Consumers filtering for real closes MUST check
``payload.get("synthesized")`` -- a synth close is a repair
projection, not an authoritative run terminator. See
:func:`ract.trace.repair.repair` docstring for the full open->close
map and determinism contract.

Fiber-lifecycle event kinds (``fiber.activated`` / ``fiber.disposed``
/ ``fiber.failed``) are NOT part of the closed vocabulary in v0.5.1
per the audit's Delta 1 recommendation (§5.2 loops-as-fibers not
adopted); their addition would be a schema_version bump.

## v0.5.1 spec-completeness module_04 -- cross-function grouping (schema_version 7)

Module_04 (Lens 1C HIGH C-1 closure) adds :mod:`ract.memory.grouping`
and wires it into :func:`ract.memory.retrieve.retrieve` at bundle-
assembly time. The retrieve primitive emits one
``retrieval.grouping.applied`` event per grouping rule that fired
against a primary symbol seated at the cascade's final level.
Producers:

- `retrieval.grouping.applied`: `ract.memory.retrieve._extend_with_grouping`
  (called from `_build_and_emit` after the four-level cascade
  packs its primaries).

### `retrieval.grouping.applied`

Emitted when one of the four grouping rules
(``dataclass_methods`` / ``trait_impls`` / ``test_subject`` /
``function_type_aliases``) fires for a primary symbol seated in the
bundle. One event per (primary, rule) pair; a primary that matched
no rule emits no event. The event carries the count of companions
actually seated at this format cascade level AND the count of
companions the rule identified but the budget floor dropped, so an
auditor can distinguish "no rule fired" from "rule fired but budget
starved every companion".

Fields:

- `call_id` (string; hex), parity with the other `retrieval.*`
  kinds; identifies the retrieve call the grouping ran under.
- `primary_symbol_id` (int), id of the primary symbol; `-1` when
  the primary had no id (test fixtures).
- `companion_count` (int), number of companions seated into the
  bundle at this format cascade level.
- `rule_fired` (string), one of `dataclass_methods` /
  `trait_impls` / `test_subject` / `function_type_aliases`
  (see :data:`ract.memory.grouping.LEGAL_RULES`).
- `companion_format` (string), the `ChunkFormat` value the
  companions were rendered under (`full` / `body` / `sig` /
  `summary`). Empty string when `companion_count == 0`.
- `dropped_companion_count` (int), companions the rule identified
  but the budget floor dropped (even at SIGNATURE).

Example payload:

```json
{
  "call_id": "b13a4c0f9e6b3d2a5c8f9e1b4d2a7c6f",
  "primary_symbol_id": 4712,
  "companion_count": 3,
  "rule_fired": "dataclass_methods",
  "companion_format": "full",
  "dropped_companion_count": 0
}
```

Budget cascade for companions (bundle-level, not the four-level
primary cascade): grouping runs AFTER the primary cascade has
packed its winners. Each companion is tried at the caller's
`format` first; on non-fit, downgraded to `sig`; on further
non-fit, added to :attr:`RetrievalBundle.dropped_companions` and
counted in `dropped_companion_count`. The primary is never
downgraded to seat a companion.

Backward compatibility: :attr:`RetrievalQuery.grouping_enabled`
defaults to `True`; a caller who sets it to `False` gets today's
pre-module_04 behavior (no grouping, no events). The event kind
extends the closed vocabulary under schema_version 7.

<!-- schema_version: 7, v0.5.1 spec-completeness module_04 (added retrieval.grouping.applied) -->

## v0.5.1 spec-completeness module_07 -- subagent cascade (schema_version 8)

The kind below extends the closed vocabulary under schema_version 8.
Producer:
:meth:`ract.executor.loop.SubstrateLoop._reap_subagent_handles`
(module `src/ract/executor/loop.py`). Fires once per subagent handle
disposed on a non-T1 halt (or from the ``run_step`` exception path).

### `subagent.disposed`

Emitted per subagent handle disposed during a non-T1 cascade. Covers
long-lived helper resources -- Legacy Whisperer, Chesterton's Fence,
LSP language servers, embedding sidecars -- registered via
:meth:`SubstrateLoop.register_subagent_handle` that the loop OWNS
the disposal contract for on any non-success halt path.

Payload:

```json
{
  "kind": "subprocess",
  "descriptor": {
    "role": "whisperer",
    "label": "legacy_whisperer[intent=refactor_extract]"
  },
  "reason": "dispose_unsuccessful",
  "ok": true
}
```

Fields:

- `kind`: short role string. Not a closed enum: the concrete
  ship classes default to `"subprocess"` (`SubprocessSubagentHandle`)
  and `"inline"` (`InlineSubagentHandle`), and any caller-supplied
  handle implementation MAY set an arbitrary string on its
  ``kind`` attribute (e.g. `"lsp"`, `"embedding_sidecar"`,
  `"whisperer_provider_session"`). Consumers writing dashboards
  or greps should treat `kind` as an open vocabulary keyed by the
  handle's registered `descriptor.role` for canonical grouping.
- `descriptor`: free-form dict the caller attached at registration.
  Typically names the specific subagent role + a per-instance
  label so the audit trail can distinguish two Whisperers running
  in parallel.
- `reason`: the cascade cause. Common values: `"dispose_unsuccessful"`
  (from `SubstrateLoop.dispose(success=False)`),
  `"run_step_exception"` (from the ``run_step`` exception unwind),
  or a caller-supplied string.
- `ok`: `true` on successful dispose (either an idempotent
  no-op on an already-disposed handle or the handle's `dispose`
  returned `True`), `false` when the handle's `dispose` returned
  `False` or raised.

Backward compatibility: the event kind is additive. The prior
schema_version 7 stays valid for readers that need not surface
subagent cascades; readers at schema_version 8 gain the new kind.

<!-- schema_version: 8, v0.5.1 spec-completeness module_07 (added subagent.disposed) -->

## v0.5.2 hardening pipeline -- ten additive kinds (schema_version 9)

The v0.5.2 Deep-Audit Hardening pipeline extends the closed
vocabulary under `schema_version 9` with ten additive kinds.
Producers cited per kind. Payloads are informal (documented here;
the LEGAL_EVENT_KINDS frozenset in
`src/ract/trace/events.py` is the load-bearing gate). Backward
compatibility: every kind is ADDITIVE; readers at
schema_version 8 that ignore unknown kinds continue to work.

### `substrate.subagent.tree_kill_invoked`

Emitted every time
:meth:`SubprocessSubagentHandle.dispose` calls into
:func:`process_group.kill_tree`, regardless of whether the
parent Popen has already exited. The `poll_exited` path is the
load-bearing DA-A F-4 fix: pre-hardening the short-circuit
skipped tree-kill in that case and grandchildren leaked; now
it fires unconditionally.

Payload: `pid`, `creation_time_ns`, `path` (one of
`"poll_exited"` / `"timeout"` / `"explicit"` / `"error"`).

### `substrate.subagent.pid_reuse_detected`

Emitted when
:func:`process_identity.same_process` refuses a signal because
the pid's live `creation_time_ns` no longer matches the value
captured at spawn. The event MUST cause the caller to skip the
signal -- killing the wrong tenant would be worse than a leaked
descendant.

Payload: `stored_pid`, `stored_ctime` (creation_time_ns from
spawn), `current_ctime` (creation_time_ns of the pid RIGHT NOW).

### `substrate.subagent.orphan_reaped`

Emitted when tree-kill actually terminated live descendants
after the parent Popen exited. Distinct from
`tree_kill_invoked` because that fires unconditionally on every
dispose while `orphan_reaped` only fires when the substrate
ACTUALLY caught reparented descendants -- the audit signal an
operator uses to confirm the DA-A F-4 defense is doing real
work.

Payload: `count` (int), `pids` (list of ints, capped at 32).

### `runtime.run_id.env_injected`

Emitted when
:meth:`SubstrateLoop.spawn_step_subprocess` has plumbed
`RACT_RUN_ID` into a spawned child (parent had an ambient
bound), OR when
:func:`ract.runtime.bootstrap_ambient_from_env` at subagent
boot binds an ambient from `RACT_RUN_ID` env.

Payload: `run_id`, `child_pid`, `source` (one of
`"spawn_step_subprocess"` / `"env"`).

### `runtime.run_id.env_rejected`

v0.5.2 module_06 (m04 C-6 fold). Emitted when
:func:`ract.runtime.bootstrap_ambient_from_env` discards a
`RACT_RUN_ID` env value that fails the
`^[A-Za-z0-9_-]{1,240}$` format regex (path-shape poisoning
defense). The subagent falls through to
`orphan_generated` after the reject.

Payload: `reason` (truncated to ≤80 chars), `child_pid`,
`source` (typically `"env"`).

### `runtime.run_id.env_stripped_from_parent`

Emitted when
:func:`_inject_ract_run_id_env` discards a caller-supplied
`RACT_RUN_ID` (attacker sneak-vector: shell sets
`RACT_RUN_ID=victim_run` before invoking `ract`). Raw
poisoned value NEVER logged.

Payload: `stripped_key`, `stripped_value_hash` (16-hex prefix
of sha256).

### `runtime.run_id.orphan_generated`

Emitted when a subagent is invoked WITHOUT `RACT_RUN_ID`
(legitimate: operator debug, external orchestrator).
:func:`bootstrap_ambient_from_env` generates a synthetic
`RUN-ORPHAN-{uuid}` and binds it.

Payload: `synthetic_run_id`, `reason`, `child_pid`.

### `sidecar.header.written`

Emitted each time a sidecar writer emits a header via
:func:`ract.sidecar_header.write_json_sidecar_with_header` (or
an equivalent header-first path).

Payload: `path`, `sidecar_type`, `schema_version`, `run_id`.

### `sidecar.header.missing_refused`

Emitted when
:func:`ract.sidecar_header.read_sidecar_header` refuses a
sidecar in strict mode (headerless), OR when the header is
present but violates schema-allowlist / downgrade policy.

Payload: `path`, `reason` (one of `"headerless"` /
`"unknown_schema"` / `"downgrade"`).

### `sidecar.header.mismatch_refused`

Emitted when the header `run_id` differs from the verifier's
`expected_run_id`.

Payload: `path`, `header_run_id`, `expected_run_id`.

<!-- schema_version: 9, v0.5.2 hardening pipeline modules 03/04/06 (added 10 kinds) -->

### `budget.clamp_refused`

Emitted by :func:`ract.memory.budget_registry.request_budget`
when a probe-informed clamp would drop the input target below
the caller's declared floor. The registry refuses the clamp and
returns the original target unchanged.

Payload: `call_id`, `declared_target`, `proposed_target`,
`floor`, `reason`.

### `budget.adjusted_by_probes`

Emitted by :func:`ract.memory.budget_registry.request_budget`
when a probe-informed clamp is applied; the reduced input target
replaces the caller's declared value.

Payload: `call_id`, `declared_target`, `adjusted_target`,
`probe_signal`.

### `tool.invocation.bypassed`

Emitted by the executor just before it calls an MCP tool without
the tool-invocation gate (an executor built without the substrate
loop). The tool then runs with no gate decision recorded for it.
The replay checklist's "gate decision before every tool execution"
check fails on a log that has one, and `ract eval compare` counts
it as a tool call.

Payload: `tool_id` (`mcp:`-prefixed), `reason`, `step_index`,
`args_repr`.

### `laziness.violated`

Emitted by the anti-laziness gates when one finds a violation; `kind`
names the gate's finding. The patch differentiation gate
(`ract.antilazy.pre_commit.enforce_g3`) emits it with `kind`
`semantic_noop` or `solution_leakage` and these fields: `step_id`,
`branch`, `patch_digest` (string, HMAC-SHA256 of each hunk's path and
added or changed content, framed, under the item key of the project the
trace is filed under), `patch_digest_alg` (string, `hmac-sha256/v1`),
`key_id` (string, the item key's id), `patch_digest_error` (string, at
most 300 characters, else empty), `baseline_kind`, `generated_tests`,
`tests_that_distinguish`, `leakage_matches`, `leakage_below_floor` and
`retrieval_index_absent`. When no run trace is open or no item key can
be made or read, `patch_digest`, `patch_digest_alg` and `key_id` are
empty and `patch_digest_error` says why; a plain digest is never
written. Traces written before this carry a plain SHA-256 in
`patch_digest`; no reader recomputes it.

### `laziness.skipped`

Emitted by :func:`ract.antilazy.pre_commit` when the pre-commit
gate elects NOT to run for the current diff (small edit,
docs-only, or explicit operator opt-out). Distinct from
`laziness.violated` (gate ran and found a violation).

Payload: `reason`, `diff_summary`.

### `whisperer.classifier_error`

Emitted by the loop controller when the sycophancy classifier
raises; the controller downgrades to a WARN log so the run
continues.

Payload: `error_kind`, `message`.

### `laziness.gate_error`

Emitted by the loop controller when the anti-laziness gate
raises; the controller downgrades to a WARN log.

Payload: `error_kind`, `message`.

### `memory.probe_scheduler_error`

Emitted by the loop controller when the probe scheduler raises;
probes are best-effort telemetry, never load-bearing on the run.

Payload: `error_kind`, `message`.

### `memory.composition_runner_error`

Emitted by the loop controller when the context-composition
runner raises; the controller downgrades to a WARN log.

Payload: `error_kind`, `message`.

### `memory.cascade_error`

Emitted by :meth:`ract.memory.watcher.MemoryWatcher` when one
index in the memory cascade (semantic / symbol / lexical) fails
to attach; the watcher records that the cascade continued with
the survivors.

Payload: `index`, `error_kind`, `message`.

### `memory.freshness_gap`

Emitted by :meth:`ract.memory.watcher.MemoryWatcher` when an
index's freshness is trailing the workspace clock beyond the
policy threshold.

Payload: `index`, `gap_ms`, `threshold_ms`.

## v0.6 -- seven emitted kinds registered (schema_version 11)

These kinds were emitted before this version but were missing from
`EventKind`, so `Event.__post_init__` refused them and a live writer
dropped them. Registering them changes no payload. A test
(`tests/trace/test_every_emitted_kind_is_registered.py`) now fails when
source code emits a kind literal that `EventKind` does not contain.

- `tool.invocation.pre`, `tool.invocation.post`,
  `tool.invocation.refused`: payloads above.

### `compensator.installed`

Emitted by `CompensatorStack.install` when a commit that moved HEAD gets
a compensator. Fields: `branch` (string), `sha_before` (string),
`sha_after` (string), `mode` (`"soft"` or `"hard"`), `pushed` (bool).

### `compensator.discarded`

Emitted by `CompensatorStack.discard` on a successful (T1) disposal.
Fields: `reason` (string, default `"T1_SUCCESS"`), `count` (int).

### `compensator.applied` and `compensator.refused`

Emitted by `CompensatorStack.drain` for each compensator, LIFO, on a
non-T1 exit: `applied` when the reset ran, `refused` otherwise. Fields:
`branch`, `sha_before`, `sha_after`, `mode`, `status` (`"applied"`,
`"soft_refused"`, `"refused_pushed"`, `"already_applied"` or
`"failed"`), `drain_reason` (string).

```json
{"kind": "compensator.refused", "branch": "main", "sha_before": "4f0a...",
 "sha_after": "9b1c...", "mode": "soft", "status": "refused_pushed",
 "drain_reason": "T3_REGRESSION"}
```

<!-- schema_version: 10, v0.5.2 CI-fix closure (added 10 kinds already emitted in src/) -->

## v0.7 -- the record of what the model saw (schema_version 12)

ADR-0051 D3 and D5 (V7-11). Every real run keeps one trace (D1), and these
three kinds say what each model request carried and what came back, as
digests and counts; no prompt or response text is written. The writer
redacts every string before the event is hashed (D2). This is the one bump
of v0.7; the event envelope is unchanged, so every hash in an older log is
unchanged, and a log written before 12 shows `MODEL_VIEW_UNAVAILABLE` for
its requests. Producer: `src/ract/trace/model_record.py`.

### Keyed and plain digests

A plain SHA-256 of a short text confirms a guess at it to anyone holding
the trace: the plan request, a tool result, a reply, or the whole body the
internal provider sends, which is the user's last message. So the
recorder writes these digests as an HMAC-SHA256 under the project's item
key, each marked `hmac-sha256/v1`:

- each message item's `sha256` (marked by the item's `alg`);
- `template_digest` and `prefix_digest` of `context.assembled`
  (`template_digest_alg`, `prefix_digest_alg`);
- `request_digest` and `body_digest` of `model.request`
  (`request_digest_alg`, `body_digest_alg`);
- `response_digest` of `model.response` (`response_digest_alg`);
- `request_digest` and `response_digest` of `model.hook`
  (`request_digest_alg`, `response_digest_alg`), the same values a
  model-request hook is given;
- `output_digest` of `context.masked` and `original_digest` and
  `summary_digest` of `context.compacted` (each with its `_alg` and the
  event's `key_id`);
- `argv_digest` of a tier-3 command's `policy.decided`
  (`argv_digest_alg`, `key_id`);
- `response_excerpt_hash` and `response_full_hash` of
  `whisperer.contract_violation` (each with its `_alg`, and `key_id`);
- `patch_digest` of the patch differentiation gate's
  `laziness.violated` (`patch_digest_alg`, `key_id`).

Two digests of the model records stay plain SHA-256. `context_digest` covers the item list,
whose message digests are keyed, so it confirms only a guess at that whole
list, keyed digests included. `tool_schema_digest` covers the tool schemas
sent, RACT's own and those of configured MCP servers; it confirms a guess
at which tools, with which descriptions, a request offered. No field of
these events is signed or checked away from this machine: `ract verify
--run`, `ract trace inspect`, `ract trace diff` and the model-request hooks
read them here, and `ract mcp serve` passes them on as recorded. The
OpenTelemetry export sends none of them (see "OpenTelemetry export"
below).

These other events still record plain SHA-256 digests of user content:
`expected_prompt_digest` and `actual_prompt_digest` of `run.completed`
(prompt drift), `tree_digest` of `check.copied`, `requested_hash` of
`state.budget_capped`, and `artifact_digest` of `rootknot.created` and
`rootknot.verified`.

The key is 32 random bytes kept in the user state folder under
`keys/<project digest>/trace/items.key`, where `<project digest>` is the
name of the project's trace folder (`runs/<project digest>/<run id>`). It
is made on first use: written to a temporary file in that folder, flushed
to disk, then linked into place without replacing a key already there
(where a hard link fails, by a rename that refuses to replace: Windows'
own rename, or the C library's on Linux and macOS; with neither, no key
is made), so a key file is whole or absent and two runs that start
together share one key. On POSIX the folder is readable by its owner
only (`0700`, the file `0600`); on Windows the folder gets a protected
access list for the user of the running process only, and when that
cannot be set RACT says so on stderr and goes on with the folder's
inherited rights. A key folder an older build left without this is given
it the first time a process reads the key, as a best effort. The key is never in
the project, never written to a trace and never shown. `model.request`
carries `key_id`, the first 16 hex characters of an HMAC of a fixed label
under the key, which names the key without revealing it; message items
carry it too.

A reader finds the key from the folder the trace is filed under, never
from the current folder or a config path, and never makes one. A trace
kept anywhere else names no project, so its keyed digests are not
checked. A key that cannot be made or read stops the request before
anything is kept or written. Every key error names the key's path, or
the trace's when no key can be found for it. A key file shorter than 32
bytes is read again for half a second, then refused with its path and
the advice that deleting it starts a new key, after which traces keyed
with the old key show `unavailable`.

A project folder that moves gets a new project digest, so its new runs get
a new trace folder and a new key; its old traces stay under the old
digest with the old key and still check. A trace folder moved by hand to
the new digest needs `keys/<old digest>/trace` moved to
`keys/<new digest>/trace` with it. `ract policy migrate-keys` does not
carry it: it moves keys out of `.ract/`, and the item key was never there.

A field with no `_alg` mark (an item with no `alg`) is a plain SHA-256, as
every digest was before these marks: such a log reads and verifies as it
did, and its digests can confirm a guess at the text they cover.

### `context.assembled`

One per model request, before it. Fields: `step_id` (string or null),
`items` (list; each item has `source` (one of `file`, `retrieval`, `plan`,
`history`, `system`, `tool_result`, `role`), `pointer` (a workspace-relative
path or an artifact pointer, never an absolute path), `sha256` (hex),
`bytes` (int), `trust` (`owned`, `external` or `model`) and `attestation`
(`ok` or `unattested`), and on a keyed item `alg` and `key_id`),
`template_digest` (hex; of the system text), `template_digest_alg`,
`prefix_digest` (hex), `prefix_digest_alg`, `total_bytes` (int).

Every item RACT writes is a message, with the pointer `messages/<n>`. Its
`sha256` field holds the keyed digest of the message (text as UTF-8, any
other content as canonical JSON), and the item carries
`"alg": "hmac-sha256/v1"` and `key_id`. Two runs in different projects
digest the same message differently, so `ract trace diff` shows them as
different.

`ract trace inspect --model-view` compares the message items of the
request with its kept body: `pass`, `fail` (exit 1), or `unavailable`
with the reason, which is never a pass. The items must name each message
of the body exactly once, `messages/0` to the last: a missing, extra or
repeated item is a `fail`. It is `unavailable` when no body was kept, the
body was redacted when kept, the body holds no message list, the request
went to the internal provider (whose body is the raw text of the last
user message), an item names a form this version does not know, a keyed
item's key is missing, unreadable or not the one the run used, or the
trace's hash chain does not verify. `--against-workspace` compares only
items that name a file inside the workspace; no producer records one, so
it says that no workspace items were recorded and nothing was compared.

`prefix_digest` is the keyed digest of the request's static prefix: an 8-byte
big-endian count of system messages, then each system message's content
and then the encoded tool schemas, in the order given, each written as an
8-byte big-endian length followed by its bytes. A content that is text is
the byte `s` and its UTF-8 text; any other content (a list of blocks, for
example) is the byte `j` and its canonical JSON, so any change to it
changes the digest. A system content the canonical encoder refuses (a
number that is not finite, a nesting too deep) refuses the whole model
request: nothing is kept, no event is written, and the provider adapters
return the refusal in words instead of sending it. A conversation that only
appends messages keeps it; a changed system text or a reordered tool list
changes it. Logs written before the field was added do not carry it. No
request puts the user's own text into a system message; the tool
descriptions of configured MCP servers (text from those servers) do reach
the plan request's system message, so they are in this digest.

```json
{
  "step_id": null,
  "items": [{"source": "system", "pointer": "messages/0", "sha256": "3f4c...", "alg": "hmac-sha256/v1", "key_id": "8d2e...", "bytes": 2048, "trust": "owned", "attestation": "unattested"}],
  "template_digest": "9a1e...", "template_digest_alg": "hmac-sha256/v1",
  "prefix_digest": "5d07...", "prefix_digest_alg": "hmac-sha256/v1",
  "total_bytes": 2048
}
```

### `model.request`

One per request, as sent. Fields: `provider` (string), `model` (string),
`adapter` (object: `name`, `version`), `request_digest` (hex; the keyed
digest of the request body bytes exactly as sent, after the outbound
secret scan), `request_digest_alg`, `key_id` (16 hex characters; names
the key), `context_digest` (hex; plain SHA-256 of the `context.assembled`
manifest), `tool_schema_digest` (hex or null; plain SHA-256), `purpose`
(string), `attempt` (int, from 1), `body_kept` (bool), `body_ref` (string
or null; the kept body's name in the body store, D4), `body_reason`
(string or null; why a body the run asked to keep was not kept:
`over_cap` past 1 MiB, or `link`), `body_digest` (hex or null; the keyed
digest of the kept body exactly as stored, after the redactor, which
`ract verify --run` compares the stored file with), `body_digest_alg`
(null when no body was kept). `ract verify --run` and `trace inspect`
check a keyed body digest under the key of the project the trace is filed
under. A body that does not match fails the run. A body that cannot be
checked, because its key is missing, unreadable or not the one named by
`key_id`, its digest form is not known, or no body file is on this
machine (a trace copied away from its state folder), is never a match and
never a failure: `trace inspect` says `MODEL_VIEW_UNAVAILABLE`, the replay
checklist says `unavailable` with the reason, `ract trace verify` lists
it as not checked, and `ract verify --run` lists it under `could not
check`. The chain's verdict stands on its own, and the exit code follows
the rule of `ract verify`: it is 0 only when everything that could be
checked holds, and the report names what could not be checked, which
does not change the exit code.

```json
{
  "provider": "local", "model": "fake-coder",
  "adapter": {"name": "openai_compatible", "version": "1"},
  "request_digest": "c0ffee...", "request_digest_alg": "hmac-sha256/v1",
  "key_id": "8d2e...", "context_digest": "beef...",
  "tool_schema_digest": null, "purpose": "plan", "attempt": 1,
  "body_kept": false, "body_ref": null, "body_reason": null,
  "body_digest": null, "body_digest_alg": null
}
```

### `model.response`

One per reply, as received. Fields: `finish_reason` (one of `stop`,
`length`, `tool_calls`, `content_filter`, `error`, `unknown`), `usage`
(object: `input_tokens` (int or null), `output_tokens` (int or null),
`reported` (bool; false when the provider sent no usage, and then both
counts are null, never zero)), `response_digest` (hex; the keyed digest,
under the key of its request, of the response body bytes as the HTTP
client hands them over: after it removes a `gzip` or `deflate` transfer
encoding, so the digest covers the decoded reply, not the compressed bytes
on the wire), `response_digest_alg`. A run that keeps its request bodies
keeps each reply too, in the same body store folder, as
`<request event id>.reply.json` (schema `ract.reply_body/1`: the reply
text, masked by the redactor as a kept body is, whether it was masked,
the HTTP status, null when no reply came, the name of the exception
that ended the attempt, or null, `retry_after`, the seconds the reply's
`Retry-After` header asked for, or null, `omitted`, `over_cap` when the
reply was over the 1 MiB cap and its text is not kept, else null, and
`mac`, the keyed digest under the run's item key of the canonical JSON of
the run id, the id of the `model.request` event the reply answers, the
status, the failure, `retry_after`, `omitted` and this
`response_digest`). The file is named by the id of the `model.request`
event it answers, never by a digest. No event changes: `ract eval replay`
uses a kept reply only when its `mac` holds and its text digests to this
`response_digest`, so a reply masked when kept, one whose text, status,
failure or asked wait changed since, and one moved to another request or
copied to another run, are refused; so is one whose status disagrees
with this `finish_reason` (a failure, no reply or a status of 400 or more
is recorded as `error`). A replay serves a kept `retry_after` as the
reply's `Retry-After` header and waits for nothing: a wait at or under
the retry cap is retried at once and one over it stops the retries, as
it did when recorded.

`ract eval compare` makes no model request. `ract eval replay` makes
none either: it builds a recorded run's requests again with the current
provider code and answers them from the recording, in a run trace of its
own that always keeps its bodies and replies; its `model.*` events are
recorded as a live run's are.

```json
{
  "finish_reason": "stop",
  "usage": {"input_tokens": 812, "output_tokens": 64, "reported": true},
  "response_digest": "a11ce...", "response_digest_alg": "hmac-sha256/v1"
}
```

### `policy.decided`

Added in schema_version 12 (V7-R01). Emitted by the tier-3 run path
(`src/ract/tools/tests_tool.py`) for each decision on a command. Fields:
`verdict` (string: `deny` or `allow`), `layer` (string: `user`, `project`,
`session`, `operator` for an answer at the terminal, `harness` for a
question not asked because its turn was stopped, or `none` when a
built-in check refused it), `rule` (string, at most 200 characters: the
rule that decided, or empty), `reason` (string, at most 300 characters),
`argv_digest` (string, HMAC-SHA256 of the command's canonical JSON under
the item key of the project the trace is filed under, the key the run's
model records use (`src/ract/trace/item_key.py`); the command itself is in
the command record, not here), `argv_digest_alg` (string, `hmac-sha256/v1`),
`key_id` (string, the item key's id) and `argv_digest_error` (string, at
most 300 characters, else empty). The rule and the reason are masked
(`ract.redaction`) before they are cut. When there is no command (a user
file that turns tier 3 off), no run trace is open, or no item key can be
made or read, `argv_digest`, `argv_digest_alg` and `key_id` are empty and
`argv_digest_error` says why (the key's path, never the key); a plain
digest is never written. Traces written before this carry a plain SHA-256
in `argv_digest` and none of the three new fields; no reader recomputes
the value, so they verify as before.

The rule value `external_content` marks a decision on an action
labelled `write_external` that asked because the session holds external
content (`src/ract/external_content.py`; see TIER3.md). The tier-3 run
path writes it on the command's decision, in place of the grant rule's id
(the reason names that id): `allow` with layer `operator` after a yes,
`deny` with layer `operator` after a no, `deny` with layer `none` when
nobody can answer. `web_fetch` writes one more through the tool gate's
helper (`tool` `web_fetch`, `tier` `T3`, `args_bytes` 0) with the same
verdicts and layers. No new event kind is added.

The tool gate (`run_tool` in `src/ract/tools/__init__.py`) also writes one
for each call it decides on, before the tool runs: an allow just before the
run, or a deny when plan mode refuses the call (V7-R20), a tier-3 call
has no grant in its step, a tier-2 call has no yes from the operator, or
the turn was stopped while a call that can write or run a command waited
for the turn's snapshot of the tree. A call refused for its name, its
arguments or by the tool's own prepare writes none. Its `layer` is
`tool_gate` (the tool's tier decided), `plan_mode` (plan mode denied it),
`operator` (the operator answered a tier-2 question), `harness` (the turn
was stopped during the snapshot wait) or `none` (nobody could answer);
its `rule` is `tier 0` to `tier 3`, `plan mode`, `tier-2 approval` or
`snapshot`; its rule and reason are masked and cut to 200 and 300
characters as above; its `argv_digest`, `argv_digest_alg`, `key_id` and
`argv_digest_error` are empty, and it adds `tool` (string,
the tool's name), `tier` (string, `T0` to `T3`, the call's tier after the
paths it touches raised it), `args_bytes` (int, the byte length of the
validated arguments' canonical JSON, or -1 when they cannot be
serialised) and `args_error` (string, at most 300 characters: why they
could not be serialised, else empty). The arguments are recorded by
length only, never as text or digest: an unkeyed digest of arguments
that are not yet masked would confirm a guessed path or a short secret.
A tier-3 tool that the gate allowed then writes its own decision on its
command, as above.

A person's answer to a question a run asks, at a terminal or in a
session, writes one too, through the same helper
(`hook_system.record_operator_answer`): a policy hook's ask, a
before-request hook's ask, the allow-once question after an extension
failed, an MCP tool call asked before it runs (when no step approval
covered it, or, as `external_content`, when the session holds external
content), and a resume after a provider or model change. Its
`verdict` is `allow` for `y` or `yes` and `deny` for anything else, a
closed console or Ctrl-C; `layer` is `operator`; `rule` is the question
kind (`policy_ask`, `model_request_ask`, `allow_once`, `mcp_tool_call`,
`external_content` or `resume`); `reason` says which way the person answered; `tier` is
`T2`; `tool` is the MCP tool's qualified name, escaped, or empty;
`args_bytes` is the byte length of the call's arguments' canonical JSON,
or 0 for a question with no arguments. When the trace cannot take it,
for any reason, the answer counts as no and the action does not run. A
question not asked because its turn was already hard stopped writes one
with `verdict` `deny`, `layer` `harness`, the question kind as `rule` and
`reason` `cancelled`; if that write fails, the deny stands. A question
nobody could answer writes none.

Volume: each tool call through `run_tool` adds one trace event
(`policy.decided`), and a tier-3 call one more; a call refused for its
name, its arguments or by the tool's prepare adds none. Each answer to
one of the questions above adds one. The executor's own tier-2 file
writes write no tool-gate decision, and neither does an MCP tool call
that a step approval or `--yolo` covered.

### `review.disagreed`

Added in schema_version 12. Emitted by the review stage
(`src/ract/review/stage.py`) once for a step review whose kept findings
include at least one `defect`: the REVIEWER says the step the editor
finished breaks its goal or its checks. It is written beside the step's
result and changes nothing; the step's own result and the turn's
verification still decide whether the step is done. Fields: `n` (int, the
step as shown), `reviewer` (string), `path` (string, the reviewed file),
`defects` (list of objects: `path` (string), `line` (int)). Nothing taken
from the claim is in the trace, not even a digest, which would confirm a
guess at a claim that quotes a secret. The claim is shown in the session
event `review.finished`
(`EVENTS_SESSION.md`), which is not part of the trace. If the trace
cannot be written, the review stage prints why and carries on; the run
then stops at its next model request or tool call.

```json
{
  "n": 1,
  "reviewer": "reviewed by the same model",
  "path": "src/calc.py",
  "defects": [{"path": "src/calc.py", "line": 2}]
}
```

### `check.copied`

Added in schema_version 12. Emitted by `src/ract/check_copy.py` once for
each check the harness runs itself (a step's acceptance check at the end of
every step that worked with the tools, a claim that a lint or build check
passes, a claim in the turn's answer, or the tests a request names), after
the check ends. The check runs in a read-only copy of the step's result
outside the folder the tools work in. Fields: `source` (string, at most 200
characters: `step acceptance`, `claim: tests`, `claim: lint`, `claim: build`
or `named tests`), `outcome` (string: `copied`, or `not_run` when no copy
could be made and so nothing ran), `reason` (string, at most 300
characters, control characters escaped; empty when copied), `files` (int,
project files copied), `bytes` (int, their size), `dep_files` (int, files
copied from dependency folders: `node_modules` and virtual environments),
`dep_bytes` (int, their size), `skipped` (int: links, `.git`, `.ract` and
cache folders left out), `tree_digest` (hex, SHA-256 over each copied
project file's path and content digest; dependency files are not in it;
empty when not copied), `removed` (string: `removed`, `not removed`, or
empty when no folder was made), `git` (string: `fresh` when the copy was
given its own git repository, else empty).

The command record (`commands.jsonl`, not a trace event) gains
`checked_copy` (bool): true for a run the harness made in this copy. Only
such a run is a receipt for a claim or counts for the turn's
verification. It also gains `outlived` (string): why a process the command
started was still running after RACT stopped its Job Object or process
group, empty when none was; a model command with it set fails its step.

### `loop.stopped`

Added in schema_version 12 (V7-R14). Emitted by the agent loops
(`src/ract/tools/loop.py`) when the loop detector stops one: the same tool
call with the same result three times in the loop, two calls alternating
with unchanged results, five different calls with one output, or one file
changed more than eight times. Fields: `reason` (string: `identical_repeat`,
`alternation`, `stagnation` or `file_edits`), `tool_id` (string, the call
that tripped it), `text` (string, what the operator was told), `action`
(string: `step_stopped` when the step agent loop stopped the step,
`tools_withdrawn` when the read-only answer loop was given one turn without
tools). The harness writes it; nothing a model says can.

It is also emitted (V7-R17) when a loop stops because the first report after
a compaction is at the hard edge of the model's window: `reason`
`context_filled`, `tool_id` empty, `text` the stop the operator was shown,
`action` `step_stopped` for the step agent loop or `answer_stopped` for the
read-only answer loop. `ract trace inspect` notes it.

### `context.masked`

Added in schema_version 12 (V7-R17). Emitted by the agent loops
(`src/ract/context_keeper.py`) when a stale tool output is replaced in the
conversation by a placeholder. This happens only when a known window is set
(`ract.context_window`) and the last request's reported input tokens reached
the threshold: the edit budget's `input_target / input_max` share of the
window (two thirds with the shipped defaults). An output is stale when it is
not in one of the last two tool-result replies, and it is masked only when its
block is over 1 KiB and its call succeeded with data (never a refusal, a
denial or RACT's own message). The output is kept whole in the run's offload store
(`offload/` beside the trace, in the user state folder) and read again by its
handle with `read_masked`. Fields: `tool_id` (string, the call's id, such as
`t3`), `tool` (string, at most 64 characters), `action` (string, at most 200
characters: the call as the person was shown it, masked like other
recorded text), `handle` (string,
`artifact:<loop id>/<message>/<call id>`), `output_digest` (hex, keyed),
`output_digest_alg` (`hmac-sha256/v1`), `key_id` (string, the item key's
id), `output_bytes` (int), `input_tokens` (int, as reported), `window`
(int), `threshold` (int), `prefix_changed` (bool, always false: the system
text and the tool schemas do not change). The output's text is not in the
event.

### `context.compacted`

Added in schema_version 12 (V7-R17). Emitted by
`src/ract/context_keeper.py` for each compaction an agent loop tried: when
the report after a masking is still at the threshold (or nothing was left to
mask), at most once per crossing of the threshold, never while a request of
RACT's own waits for its answer, and never after two vetoed or refused
attempts in one loop. A model writes a summary in four sections (`goal`,
`decisions`, `open_problems`, `next_step`); it is model output,
schema-checked and kept inside a data region whose start and end lines
carry a fresh nonce announced before it, every line inside behind `| `.
The conversation between the task and the model's last reply is replaced by
RACT's own copies of the task and the approved plan, the files the step
touched (kept by RACT from the tool calls), the actions denied in the step,
then the region with the summary, the to-do calls and the handles of the
masked outputs; the model's last reply and its tool results follow as they
were; the system message is RACT's copy, the same bytes. The summary
request's `model.request` has the purpose `compaction`. A `pre-compact` hook
may veto it; a hook that fails, prints anything but an allow, or asks,
vetoes it, and a veto or a refused summary leaves the conversation
unchanged. Fields:
`outcome` (`compacted`, `vetoed` or `refused`), `reason` (string, at most 300
characters, written by RACT and masked; empty when compacted),
`original_digest` (hex, keyed: the replaced messages as RFC 8785 canonical
JSON, UTF-8 with sorted keys), `original_digest_alg`, `original_bytes` (int:
the length of those canonical bytes), `summary_digest` (hex, keyed:
the summary reply's text; null when no reply came), `summary_digest_alg`
(null with it), `summary_bytes` (int or null), `summary_untrusted` (bool,
always true), `key_id`, `input_tokens` (int or null), `window`, `threshold`,
`messages_before`, `messages_after` (ints), `files_indexed`,
`masked_outputs` (ints), `prefix_changed` (bool: true only when the system
message differed from RACT's copy and was put back), `hooks` (list of at most
16 objects: `hook` (its name), `verdict` (`allow`, `deny`, `ask`,
`observed` or `refused`), `failure` (RACT's words, masked; empty when none)).
A hook's own words are never recorded.

```json
{
  "outcome": "compacted", "reason": "", "original_digest": "9f2c...",
  "original_digest_alg": "hmac-sha256/v1", "original_bytes": 48211,
  "summary_digest": "41ad...", "summary_digest_alg": "hmac-sha256/v1",
  "summary_bytes": 612, "summary_untrusted": true, "key_id": "a1b2c3d4e5f60718",
  "input_tokens": 21950, "window": 32768, "threshold": 21845,
  "messages_before": 23, "messages_after": 4, "files_indexed": 4,
  "masked_outputs": 7, "prefix_changed": false, "hooks": []
}
```

### `extension.denied`

Added in schema_version 12 (V7-R02). Emitted when an extension failed and
so denied the action it guarded: a policy hook before a step or a
before-request model hook (`src/ract/extension_failure.py`), or an MCP
server on a tool call (`src/ract/mcp_adapter.py`,
`McpToolRegistry.call_tool`). A failure is a crash or any other non-zero
exit, a timeout, a command that could not start, output past the cap, an
answer that is not one JSON object or has no known decision, an MCP server
that cannot be reached, and an MCP answer that is malformed or larger than
8 MiB, or answers another JSON-RPC request id (an id of 1.0 or true is not
the id 1), and a hook or stdio server
stopped because its turn was interrupted (that is a denial with no
override question), and an MCP call whose `mcp.server.*` event the trace
could not take. A clean deny from a hook is a verdict, not a failure,
and is not recorded here. Fields: `extension_kind` (string: `policy_hook`,
`model_hook` or `mcp_server`), `extension` (string, at most 64 characters:
the hook or server name), `failure` (string, at most 300 characters,
redacted), `action` (string, at most 200 characters: `step <n>`,
`model request <id> (attempt <n>)` or `tool call <tool>`).

### `extension.allowed_once`

Added in schema_version 12 (V7-R02). Emitted when an operator at a real
terminal answered yes to "allow it this once" after a policy hook or a
before-request hook failed. The question is never put in a headless run
or a run that reports to a caller, `--yolo` never answers it, and the
answer covers that one action only. A failed MCP server is never offered:
it gave no usable answer to allow. Fields: as `extension.denied`, plus
`by` (string, always `operator`).

### `model.hook`

Added in schema_version 12 (V7-R22). One per hook that ran (or was refused)
before or after a model request (`src/ract/model_hooks.py`); nothing is
emitted when no such hook exists. Nothing the hook printed is recorded,
its stated reason included: every text field is written by RACT.
Fields: `phase` (`before-request` or `after-request`), `hook` (string, its
name), `request_id` (string, 16 hex characters, made by the harness for
the request; the after-request event carries the id of the request it
answers), `attempt` (int), `request_digest` (hex, as in `model.request`),
`request_digest_alg`, `response_digest` (hex, or null before the request,
as in `model.response`), `response_digest_alg` (null with it), `verdict` (`allow`,
`deny` or `ask` for a before-request policy hook; `observed` for any other
hook that ran, whose output and exit are ignored; `refused` for a hook that
was not run), `reason` (string, at most 300 characters: `the hook denied
the request`, `the hook asked for approval`, the failure, or why RACT
refused the hook file; empty otherwise), `failure` (string, at most 300
characters; empty unless the hook failed: for a policy hook that is a
denial, for an observer it is recorded and changes nothing; an observer
that runs past 5 seconds is stopped and recorded as timed out),
`body_given` (bool; true only when the hook declared `model_body: true`
and was given the request or reply text). A denied request writes no
`model.request` (nothing was sent); its `model.hook` carries the digest it
would have had. A request made on a thread that carries no run's binding
while a run is open is denied and recorded as one `model.hook` with an
empty `hook`, `verdict` `deny` and `failure` "the model request was made
outside its run's context". A policy hook's own reason is shown to the
operator in the denial with hidden characters escaped, cut short and
marked as its words; it is never written to the trace.

### `approval.reviewed`

Added in schema_version 12. One per approval question the advisory
reviewer looked at (`src/ract/advisory_reviewer.py`), written just before
the question is asked; nothing is emitted while the reviewer is off, or
for a question a session asks after its run's trace is closed (the named
test, a claimed check). It
records a verdict beside the question and never answers it: the question
is asked either way, and only the person's answer decides.
Fields: `question` (the kind of question: `step`, `review` (a proposed
file change), `tier2`, `tier3` or `plan`), `provider` (string, at most 64
characters, escaped: the provider slot
named in `advisory_reviewer.provider`; empty when the setting itself could
not be used), `verdict` (`flagged`, `not_flagged`, `failed` or `skipped`),
`reason` (string, at most 200 characters, escaped and masked before it
is cut: the
reviewer's own reason for `flagged` and `not_flagged`, why the review
failed for `failed`, why it did not run for `skipped`), `seconds` (number,
how long the review took). No digest of the request or of the user's
message is recorded.

Example:

```json
{"question": "tier2", "provider": "checker", "verdict": "flagged",
 "reason": "the user asked to read the file, not to change it",
 "seconds": 1.204}
```

### `tool.invocation.pre`: `repairs` (schema_version 12)

When the agent loop made deterministic repairs to a tier-0 read tool's
arguments before the call (V7-R21: exact number or true/false text turned
into its value), the pre-event carries `repairs` (list of strings, at most
16, each at most 200 characters), and `args_repr` shows the repaired
arguments. A call with no repair has no `repairs` key.

### `mcp.tool_definitions.decided`

Added in schema_version 12. Emitted by `src/ract/mcp_tool_pins.py` when a
listing of a trusted MCP server's tools holds tools whose definition (name,
description, input schema and annotations, in canonical JSON) the operator has
not approved: the first listing of a server, a changed tool, or a new tool. The
operator approves or refuses them at a terminal, or they are refused because
nobody can be asked or the review is too long to show. An unapproved tool is
neither offered to the model nor callable. Outside a run (`ract mcp list`)
nothing is written. Fields: `server` (string, at most 128 characters, the
server's name in the config), `decision` (string: `approved` or `refused`),
`by` (string: `operator` for an answer at a terminal or in a session,
`no_terminal` when nobody could be asked, `cancelled` when the turn was
already stopped so nobody was asked, or `too_long` when the review was past
its line limit), `count`
(integer, the number of tools the decision covers), `tools` (list of at most 64
objects, each with `name` (string, at most 128 characters), `change` (string:
`first`, `changed` or `new`), `digest` (string, SHA-256 of the definition's
canonical JSON) and `previous_digest` (string, SHA-256 of the approved
definition, empty when there was none)). The definitions themselves are not in
the event.

### `mcp.server.started`, `mcp.server.call` and `mcp.server.failed`

Added in schema_version 12. Emitted by `src/ract/mcp_adapter.py` for
each `tools/list` and `tools/call` request the stdio and HTTP clients
send. Outside a run nothing is written.

- `mcp.server.started`: RACT started a stdio server's process for one
  request (each request runs the server once). It is written once the
  process has run, so a program that could not be started has none. An
  HTTP server is not started by RACT and has none.
- `mcp.server.call`: the request got a usable answer.
- `mcp.server.failed`: it did not. For `tools/call` the call is
  denied, and `extension.denied` records that too; a failed
  `tools/list` writes no `extension.denied`.

Fields of all three: `server` (string: the server's name in the config,
cut to 128 characters, hidden characters escaped; empty for a client
used outside the registry), `transport` (`stdio` or `http`), `method`
(`tools/list` or `tools/call`), `tool` (string, the tool's name cut to
128 characters and escaped, or null for `tools/list`), `request_id`
(int, the JSON-RPC id RACT sent).

`mcp.server.call` and `mcp.server.failed` add `reply_bytes` (int:
bytes of the reply read, or null when none was read), `outcome` (`ok`,
`tool_error` for an answer with `isError`, or `failed`) and `ms` (int,
the time taken). `mcp.server.failed` adds `reason`, a code RACT
writes, never the server's words: `not_started`, `timeout`,
`interrupted`, `exit_code`, `output_over_cap` (past 8 MiB),
`errors_over_cap`, `no_message`, `server_request`, `other_id`,
`error_answer`, `not_object`, `input_required`, `unknown_result_type`,
`no_response`, `not_sent` (an HTTP header rule refused the call),
`unreachable`, `redirect`, `authorization`, `http_status`,
`refused_no_network`, `client_error` or `malformed_result` (a result
that is not a tool list or tool result). `interrupted` also covers an
interrupt (Ctrl-C) after the request was sent: for stdio once the
server's process exists, for HTTP once the request is handed to the
transport. The interrupt is then raised as before. An interrupt before
that records nothing.

The arguments, the result and the server's text are never in these
events, nor is any digest of the request: most of its fields are known,
so a digest would let a reader of the trace test guesses at the
arguments.

If the trace cannot take one of these events, the request fails
closed. A `tools/call` is denied with the failure "the call ran, but
recording it failed" (or "the call could not be recorded" when the
request was not sent: a stdio program that could not be started, an
HTTP request the offline switch refused or that could not connect),
and `extension.denied` records that failure. When the listing a pinned
call needs first cannot be recorded, the call is denied the same way
with "the listing ran, but recording it failed". In a listing of every
server's tools, a server whose listing cannot be recorded is left out
and one line on stderr says why; the other servers' tools are listed.

An HTTP request is also in the egress ledger as kind `mcp` (EGRESS.md);
a stdio request goes to a local process and is not.

```json
{
  "server": "files", "transport": "stdio", "method": "tools/call",
  "tool": "read", "request_id": 1, "reply_bytes": 84,
  "outcome": "failed", "ms": 12, "reason": "other_id"
}
```

## Audit round 2 documentation closure (schema_version 11, no new kind)

The round-2 audit (seam 1, events and schemas) found eight kinds that were
in the closed ``EventKind`` Literal and had live producers but no entry in
this document, so an auditor reading the schema doc could not learn their
payload shapes. The payloads below describe what the producers actually
emit. No new kind is registered, so the schema version does not change; a
test (``tests/docs/test_every_legal_kind_is_documented.py``) now fails when
a registered kind drifts out of this document again.

### `reversal.suspicious`

Emitted by `ract.antilazy.sycophancy.emit_reversal_suspicious_event` after
the reversal scanner (`scan_trace`, same module) surfaces a reversal pair
between two primary assistant turns: the turns' classified positions differ,
no accepted evidence landed between them, and the chain holds no
`investigator.report` (investigator-driven position changes are legitimate
by design, the pre-completion contract exists to change the model's mind
with evidence).

Payload:

- `position_1_event_id` (string, hex), id of the earlier assistant turn.
- `position_2_event_id` (string, hex), id of the later assistant turn.
- `position_1_label` (string; one of `affirm` / `deny` / `reconsider` /
  `unknown`), classified position of the first turn.
- `position_2_label` (string, same vocabulary), classified position of the
  second turn.
- `intervening_evidence_events` (list of string, hex), ids of the evidence
  events that landed between the turns (kinds `predicate.evaluated`,
  `tool.result`, `response.received` from a companion provider, and
  `investigator.report`). Empty when the scanner found nothing between the
  turns.
- `is_suspicious` (bool), the scanner verdict. `false` marks a reversal an
  evidence event or an investigator chain absorbed.

### `investigator.report`

Emitted by `ract.antilazy.investigator.run_investigator` (via
`_emit_investigator_report`) at the end of the pre-completion contract
sweep: the investigator opened every candidate file, probed each against
the intent, and publishes what it found before the run may complete.

Payload:

- `run_id` (string, hex), the run under investigation.
- `files_read` (list of string), every file path the investigator opened,
  including files it could not read (an unreadable file is not evidence;
  it counts here and in `no_finding_explicit`).
- `findings` (list of dict), one entry per probe hit:
  - `file` (string), path of the file the finding is anchored to.
  - `line` (int), 1-based line number of the evidence.
  - `kind` (string; one of `missed_bug` / `missed_call_site_update` /
    `missed_test`), the finding kind, closed at the type level.
  - `evidence` (string), short human-readable evidence text (one or two
    sentences) the operator reads at review time.
- `no_finding_explicit` (list of string), paths the investigator opened
  where the probe returned nothing, so the audit trail can distinguish
  "checked, clean" from "not checked". The invariant:
  `files_read` equals the union of `findings`' files and
  `no_finding_explicit`.

### `plan.rewritten`

Emitted by `LoopController._maybe_emit_plan_rewritten`
(`src/ract/loop_controller.py`, cluster 2 finding 4) when an iteration's
plan differs from the previous iteration's plan. The diff is content-keyed
and position-insensitive: a pure reordering of identical steps emits
nothing. The first iteration has no prior plan, so the emit starts on the
second.

Payload: `added_step_ids` (list of string), `removed_step_ids` (list of
string), `modified_step_ids` (list of string). The step ids are synthetic
content keys (`<sha256-of-step-content>-<occurrence>`) because the
manager's `Plan` type carries no persistent per-step identity: a content
mutation surfaces as removed + added, and `modified_step_ids` stays empty
on this producer. The three lists are pairwise disjoint and sorted
(`PlanDiff.to_payload` in `src/ract/core/plan.py`).

### `plan.risk_assessed`

Emitted by `IntentCompiler.compile` (`src/ract/core/compile.py`, cluster 2
finding 3) when the compile call supplies `plan_for_risk`: a static,
deterministic advisory over the plan's steps, computed before anything runs
(never a model-graded opinion).

Payload:

- `plan_id` (string, hex; empty when the compiler had no id), the id the
  report was analysed under.
- `risk_score` (float, 0.0-1.0), the sum of per-step scores divided by the
  step count, capped at 1.0; 0.0 when nothing was flagged.
- `high_risk_steps` (list of dict), one entry per flagged step:
  - `step_id` (string), position-derived step id.
  - `risk_kind` (string; one of `destructive` / `irreversible` /
    `high_capability_tier` / `external_state`).
  - `score` (float), the step's contribution to the total.
  - `rationale` (string), short human-readable reason.
- `suggestions` (list of string), operator-facing mitigations.

The `ract plan analyze` CLI verb reads this event out of
`evals/runs/<run_id>/events.jsonl` and prints the report.

### `sidecar.header.legacy_fallback`

Emitted by `ract.sidecar_header.read_sidecar_header` when a headerless
(v0.5.1-and-earlier) sidecar is accepted in non-strict mode with a synthetic
`RUN-LEGACY-{sha256(path)[:16]}` run stamp and `schema_version` 3 (the last
pre-header schema). Strict mode raises `SidecarHeaderMissing` instead of
emitting.

Payload: `path` (string), the sidecar file; `synthetic_run_id` (string),
the stamp the fallback bound. The reader also logs a WARN naming the path
and telling the operator to re-write the sidecar with a v0.5.2+ writer.

### `trace.torn_tail_detected`

Emitted by `ract.trace.verify._emit_torn_tail_event` when
`EventReader.iter_events` or the verify walker (`_walk_verify`) drops a
torn-write last line: a SIGKILL between the newline write and the fsync, or
a partial multi-byte UTF-8 sequence at file end. Middle-line corruption is
NOT covered here; that surface raises `ChainBrokenError` as a hard failure.

Payload: `path` (string), the events file; `offset` (int), byte position
where the torn line began; `raw_repr` (string, at most 200 chars), preview
of the partial bytes.

### `trace.incremental_verify_resumed`

Not emitted in this version: `verify_trace` walks the whole chain from
GENESIS on every verify and never replays only the delta past a
checkpoint, so a verify says VALID only for events it re-checked. The
kind stays registered, so a log that holds it keeps verifying. Older
versions emitted it when a verify resumed past `last_verified_offset`.

Payload: `run_id` (string, hex), `last_offset` (int),
`file_size` (int), `new_bytes` (int; `file_size - last_offset`, floored
at 0).

### `trace.verify_completed`

Emitted by `ract.trace.verify._emit_verify_completed_event` at the end of
every verify pass, cold and warm, regardless of status. The
`spot_check_refused` mode fires BEFORE the follow-up cold verify runs, so
an auditor sees the refuse-then-cold sequence in the log.

Payload: `run_id` (string, hex; empty when not warm-known), `mode`
(string; one of `cold` / `warm` / `spot_check_refused`; `warm` means a
checkpoint was present and passed its tail cross-check, and the whole
chain was still walked), `status` (string;
one of `VALID` / `INVALID` / `TORN_TAIL` / `TAMPERED`),
`events_verified` (int), `events_torn` (int), `events_tampered` (int),
`verified_offset` (int).

## Trace anchor (no new kind)

The anchor is not an event, and the event envelope is unchanged: old
logs verify as before. `ract trace anchor <run_id> <file>` checks the
whole chain of a run's trace, from the first event, and writes one JSON
object to a new file the operator names. An existing file is never
replaced. A trace whose chain does not hold is not anchored (exit 2),
and a torn last line is left out and said. The fields:

- `format`: `ract-trace-anchor/1`;
- `run_id`: the run's 32 hex id, from the trace;
- `head`: the `hash` of the last event, as the trace holds it;
- `events`: how many events the trace held;
- `time`: when the anchor was written, in UTC;
- `signed`, `key_id`, `signature`: with an operator key, `true`, its
  key id and an Ed25519 signature over the label
  `ract-trace-anchor/1`, a newline and the canonical JSON of `format`,
  `run_id`, `head`, `events`, `time` and `key_id`. Without one,
  `false`, null, null and a `note` that says it is unsigned. A key that
  exists and cannot be unlocked at a terminal writes nothing (exit 1).

`ract trace verify <run_id> --anchor <file>` reads the file as
untrusted input (at most 4096 bytes, no link, these fields only, each
checked) and then checks the trace from its first event. It exits 2
when the trace holds fewer events than the anchor counted (cut short),
when the event at that position is not the anchored head (rewritten),
and when the event log is gone ("the anchor counted N events; the
trace is gone"). It exits 1 when the file is refused or names another
run (also when that run's trace is missing), when it is unsigned while
an operator key is pinned (a signed anchor is required then; the count
and head are still checked, so a cut trace still exits 2), when the
user config cannot be read or its `operator_key` entry is damaged, and
when it is signed by a key other than the pinned one or its signature
does not hold. A signed anchor with no
key pinned still has its count and head checked: a cut or rewritten
trace exits 2, and a matching one exits 1, saying the signature was
not checked. A trace that grew after the anchor still passes; the
events added after the anchored head are not covered by it. `--json`
adds an `anchor` object: `matches`, `tampered`, `signed`, `key_id`,
`events` and `lines`. `ract trace anchor` warns when the key it signs
with is not the pinned one, when no key is pinned, and when it writes
an unsigned anchor while a key is pinned.

The record holds no payload, no prompt and no secret. RACT never sends
it anywhere; copying it to another disk or machine is the operator's
step. An unsigned anchor on this machine can be rewritten together with
the trace by anyone who can write both.

<!-- audit round 2 seam 1 (documented 8 kinds already in the Literal: reversal.suspicious, investigator.report, plan.rewritten, plan.risk_assessed, sidecar.header.legacy_fallback, trace.torn_tail_detected, trace.incremental_verify_resumed, trace.verify_completed) -->

## OpenTelemetry export

No new kind and no schema change: the export reads the trace and
writes nothing to it. `ract trace export <run> --otel <file>` writes a
new local file in the OTLP JSON form and opens no connection. Only a
trace whose hash chain holds is exported; a broken chain or an empty
trace is refused in words (exit 2 or 1).

The file is refused (exit 2), each with its own reason, when it is:

- a name holding a NUL character;
- a device or long path (`\\?\...`, `\\.\...`);
- on a network share (`\\host\share`, `//host/share`, or on Windows a
  mapped network drive);
- relative to a drive or to the root of the current drive (`C:out.json`,
  `\out.json`);
- a colon in any part after the drive (`events.jsonl:otel`), which on
  NTFS names a data stream attached to the file or folder before it;
- a reserved device name, with any extension (CON, PRN, AUX, NUL,
  CONIN$, CONOUT$, COM1 to COM9, LPT1 to LPT9; on Windows in any part
  of the path);
- the trace being read;
- inside the runs root, the user state folder, the user config folder
  or the workspace (the nearest folder above the current one with a
  `ract.yaml` or `.git`; with neither above the current folder there
  is no workspace refusal);
- a link or junction, or a folder;
- a file that already exists: the export never replaces one, and there
  is no flag to make it; remove the old file first;
- in a folder that does not exist: the folder is not made.

The attribute names live in one module, `src/ract/trace/otel_genai.py`,
because the generative-AI convention is still in development. These
fields, and only these, are written:

- the resource attribute `service.name`, always `ract`;
- the scope name `ract.trace`;
- for each span: `traceId`, `spanId`, `name`, `kind`,
  `startTimeUnixNano`, `endTimeUnixNano` and `attributes`.

`traceId` is 16 random bytes made for each export and shared by its
spans; it is not the run id, so two exports of one run carry different
ids. `spanId` is the first 8 bytes of a SHA-256 of that trace id and the
event id.

One span per `model.request`, kind client (3), named `chat <model>`,
from the request to the reply that answers it (the latest request
still waiting, as `ract trace inspect` pairs them):

| Attribute | From |
|---|---|
| `gen_ai.operation.name` | always `chat` |
| `gen_ai.provider.name` | `model.request` `provider` |
| `gen_ai.request.model` | `model.request` `model` |
| `gen_ai.response.finish_reasons` | `model.response` `finish_reason`, as a list of one |
| `gen_ai.usage.input_tokens` | `model.response` `usage.input_tokens` |
| `gen_ai.usage.output_tokens` | `model.response` `usage.output_tokens` |

The two counts are written only when `usage.reported` is true; an
unreported count is left out, never written as zero.

One span per `tool.invocation.post`, kind internal (1), named
`execute_tool <tool>`, from the latest `tool.invocation.pre` of the
same tool:

| Attribute | From |
|---|---|
| `gen_ai.operation.name` | always `execute_tool` |
| `gen_ai.tool.name` | `tool.invocation.post` `tool_id` |

Nothing else from the trace is written: no digest, no key id, no
`args_repr` or other tool argument, no body reference, no purpose, no
other event. Prompt bodies are never exported, and no switch adds them.
A value of the wrong type, a count below zero or a text over 256
characters is left out, and the command says so on stderr
(`not exported (<count>): <what>`), as it does for a reply with no
request, a request with no reply and a torn last line the reader
dropped. In every text written (the span name and each text
attribute) a C0 or C1 control character, or a bidirectional control,
is replaced by U+FFFD, with a note. Every attribute value goes through
the egress secret scan first; each value it redacts is a note naming
the pattern (`a secret-shaped value was redacted (<pattern>)`), and the
span name is made from the scanned values.

When the last event is neither `run.completed` nor `run.aborted`, the
command says `the trace ends without a run end event; it may be cut`.
That is all it can say: a trace cut cleanly at an event boundary still
verifies, and with no anchor (a head hash kept elsewhere) a prefix of a
run is not told apart from a run that stopped there.

`OtlpExporter` in `src/ract/trace/otel.py` sends the same attributes to
an OTLP/HTTP endpoint, as protobuf, cleaned and scanned the same way;
its trace and span ids are the ones the OpenTelemetry SDK makes.
Nothing in RACT installs it: no `ract.yaml` key and no flag names an
endpoint. When a caller installs it, every request goes through the
egress ledger (EGRESS.md).

## Stage to event kind

Each stage of a turn emits the kinds in its row. The session kinds are the closed set in `src/ract/session_events.py` (`KINDS`), documented in `docs/EVENTS_SESSION.md`. The trace kinds are the closed `EventKind` vocabulary in this file, emitted by the run path (`ract run`, `ract trace`).

| Stage | Session kinds | Trace kinds |
|-------|---------------|-------------|
| Session | `session.started`, `session.resumed`, `session.ended`, `session.rewound`, `mode.changed`, `turn.started`, `turn.interrupting` | `run.started`, `run.completed`, `run.aborted` |
| Input | `input.queued`, `input.withdrawn` | none |
| Plan | `plan.proposed` | `predicate.evaluated` |
| Approval | `plan.approval_requested`, `plan.approval_answered`, `approval.requested`, `approval.resolved` | `handshake.requested`, `handshake.resolved`, `approval.reviewed` |
| Model | `agent.text.delta`, `agent.reasoning.delta`, `agent.heartbeat`, `agent.retry` | `prompt.sent`, `response.received`, `response.validated`, `response.rejected`, `model.hook`, `context.masked`, `context.compacted` |
| Tool | `tool.call.started`, `tool.call.finished` | `tool.called`, `tool.result`, `tool.refused`, `policy.decided`, `extension.denied`, `extension.allowed_once`, `mcp.tool_definitions.decided`, `mcp.server.started`, `mcp.server.call`, `mcp.server.failed` |
| Sandbox | none | `sandbox.granted`, `sandbox.denied`, `sandbox.unenforced`, `sandbox.env_scrubbed`, `process.reaped` |
| Step | `step.started`, `step.finished` | `step.started`, `step.committed`, `step.rolled_back`, `loop.stopped` |
| Write | `checkpoint.created`, `diff.proposed`, `diff.reviewed`, `change.applied` | `rootknot.created`, `rootknot.verified` |
| Verify | `review.started`, `review.finished`, `claim.unverified`, `check.not_run` | `review.disagreed`, `check.copied`; `verification.started` and `verification.finished` are reserved, not emitted |
| Assumptions | none | `assumption.proposed`, `assumption.discharged`, `assumption.violated` |
| Summary | `turn.finished`, `cost.updated`, `error.surfaced`, `notice` | `auction.proposal` |
| Trace | none | the trace file itself; `ract trace replay` reads it |
| Ledger | none | none: the egress ledger is a file, not an event kind |

Notes:

- The session envelope is frozen. New kinds carry `actor` and `stage` in their payload; kinds that already exist do not change.
- `RESERVED_KINDS` (session) and the reserved names in `docs/EVENTS_SESSION.md` are not emitted and `emit` refuses them.
- A kind that appears in this table is checked against the code by `tests/docs/test_v7_03_tables.py`, which also checks that every session kind is in it.

## Halt causes and exit codes

A turn ends with one outcome word on `turn.finished` and one process exit code. The exit code comes from `exit_code_for` in `src/ract/session_turn.py` (checked in order) and from the cancel and budget branches of the same function. The hint is the first matching line of `_HINTS` in that file, or the default.

| Halt cause | Outcome word | Exit code | Hint line (or where it comes from) |
|------------|--------------|-----------|-----------------------------------|
| Done: every step ran and the verdict was produced | `done` | 0 | none |
| Plan cancelled by the operator (ADR-0049 D12) | `refused` | 0 | the turn says nothing was run; no hint |
| Unclassified failure | `failed` | 1 | the default hint: `ract doctor --check-providers` |
| Answer cut off at the output limit | `failed` | 1 | `Not done: ... cut off.` |
| Configuration: no config file, HTTP 401 or 403, an api key problem | `failed` | 2 | the hint for the matched configuration line |
| Stdin stall: piped stdin open and silent past the idle timeout (B-093, D-102) | `failed` (no `turn.finished` is emitted today: a gap for the BUILDER) | 2 | `pass --no-stdin when nothing is piped, or close stdin` |
| Refused by policy: a path refused, a preflight refusal, an approval the run cannot ask for | `failed` | 3 | names `--accept-edits` in `ract -p`, `--yolo` in `ract run` |
| `ract run` with no terminal and no `--yolo` (B-104, D-104) | none (no turn started) | 3 | names `--yolo` |
| Token budget used up (B-065) | `budget` | 4 | `Stopped: the run used its token budget.` |
| Provider unavailable: connection refused, timeout, HTTP 5xx or 429 | `failed` | 6 | start the model server, or fix the provider url |
| Interrupted by the operator (Ctrl-C during a turn: the first stops at the next checkpoint, a second at once) | `interrupted` | 5 | none |
| Loop termination T1 (complete) | `done` | 0 | `halt: T1 COMPLETE` |
| Loop termination T2 (tests got worse, failed or could not run, generated tests that failed their checks, the refactor tax, or a failed step) | `failed` | 1 | `halt: T2 REGRESSED` |
| Loop termination T3 (provenance failure) | `refused` | 3 | `halt: T3 PROVENANCE_FAILURE` |
| Loop termination T4 (assumption burst) | `failed` | 1 | `halt: T4 ASSUMPTION_BURST` |
| Loop termination T5 (iteration or wall-time budget exhausted) | `budget` | 4 | `halt: T5 BUDGET_EXHAUSTED` |
| Loop termination T6 (unresolved blocking handshake) | `refused` | 3 | `halt: T6 HANDSHAKE_BLOCKED` |
| Loop termination T7 (provider timeout twice) | `failed` | 6 | `halt: T7 PROVIDER_TIMEOUT` |
| Loop termination T8 (`T8_PROMPT_DRIFT`: the intent text changed mid-run) | `refused` | 3 | `halt: T8 PROMPT_DRIFT` |
| Loop termination T9 (`T9_PROMPT_DIGEST_MISSING`: strict mode and no prompt digest) | `refused` | 3 | `halt: T9 PROMPT_DIGEST_MISSING` |
| Loop termination T10 (`PLANNING_FAILED`: planning failed, so nothing was changed) | `planning failed` | 7 | `halt: T10 PLANNING_FAILED` |
| Loop termination T11 (`REPLY_REFUSED`: RACT refused the model's reply, a malformed one or one a guard such as safety, duplication or load-bearing blocked; nothing that step proposed was applied, though earlier steps of the iteration may have been) | `reply refused` | 8 | `halt: T11 REPLY_REFUSED` |

Reading the table:

- The T1 to T11 rows are the loop's `TerminationCause` values (`src/ract/core/loop.py`), with the outcome word and exit code the code assigns, from `OUTCOMES` and `outcome_for` in the same file (a test reads this table against it). `ract run --loop --yolo` exits with the code and prints the `halt:` line; the T8 and T9 reasons also go to `run.completed`. The legacy `--loop` controller stops with T1 (done), T2 (a regression, a preflight it cannot repair, a refactor-ledger refusal, an oracle failure or stop), T3 (a milestone verdict without its sentinel), T5 (the iteration limit or stagnation), T7 (an iteration whose provider call timed out), T8, T9, T10 (planning failed; the summary says `planning failed: <reason>; nothing was changed`) and T11 (a reply that the empty-output, patch, guardrail, duplication, load-bearing or write checks refused, named by `REPLY_REFUSED_HINTS` in `src/ract/executor/steps.py`; the summary says `reply refused by the safety guard: <reason>; nothing that step proposed was applied`, naming the guard that refused; exit 3 stays a refused action: policy, approval or handshake). A cut answer is still T2 and the novelty guard is still T5; T4 and T6 come from the substrate loop. After the summary the loop prints `stopped: <reason>` and one `next: <step>` line for each cause (`stop_lines` in `src/ract/loop_controller.py`); the `halt:` line and the exit code are unchanged.
- Exit 4 is the budget stop of the turn path, not of the loop's T5.
- Exit 5 is the interrupted outcome, which the turn returns as the process exit code.
- A row with outcome `none` writes no `turn.finished`; the only record is the error line on stderr.
