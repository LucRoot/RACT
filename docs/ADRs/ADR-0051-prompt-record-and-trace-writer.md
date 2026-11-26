# ADR-0051: The record of what the model saw, and one trace writer for real runs

## Status

Accepted, 2026-11-06, as amended (the operator's ruling of 2026-11-06). Proposed 2026-11-04, card V7-10 (v0.7 WP1); built by V7-11. It reverses the 0.6.0 decision for 0.7: 0.6.0 real runs write no hash-chained trace, and the record of what the model saw cannot exist without one. The open questions below were answered with their defaults.

**Amendment (the operator's ruling of 2026-11-06).** (a) Each run's `events.jsonl` has a size cap; the number is set by V7-11 with its reasoning, and reaching the cap is the same stop as a trace that cannot be written (D6), with a message that names the cap. (b) RACT never deletes a trace on its own, and `ract doctor` reports the size of the runs folder. D1 below already states both; the cap's number is the constant V7-11 adds.

## Context

The inventory of V7-01 (on the 0.6.0 tree) found:

- No entry path writes a hash-chained trace: the one-shot run, the run with `--json`, the loop, the headless stream and the interactive session all leave no `events.jsonl`. `set_writer` (`trace/sink.py`) has no caller in a run; `emit` drops every event while no writer is registered. The only `JsonlEventWriter` a command builds is the repair path of `ract trace`.
- Whether a run stops when its trace cannot be written is untested, because no run has a writer.
- Stdio MCP calls leave no record; HTTP MCP calls reach the egress ledger only.
- Egress ledger records already carry `run`, `step` and `role` (V7-08).

Today `prompt.sent` carries a provider name, a response shape, an intent id and a character count, and `response.received` a 200-character preview. Nothing shows what was in a request.

Two facts constrain the design. The trace document `docs/EVENTS.md` is already at `schema_version: 11` (0.6.0 registered seven emitted kinds as 11, S-002), so the one bump v0.7 makes is **11 to 12**, not the 10 to 11 the plan was written with. And `JsonlEventWriter` redacts only through an optional regex profile: a writer built without one writes payloads as they are. Every new event is a new place a secret could be written (the audit found six such sinks once).

## Decision

### D1. One writer per real run, always on

Every real run (one-shot, loop, headless, interactive session) registers one `JsonlEventWriter` at run entry and clears it at run close. Its file is `<state>/runs/<repository key>/<run id>/events.jsonl`, in the user state folder, never in the workspace, read later under the hostile-input rules (checked name, no link, size cap, closed schema). The trace is on by default because it holds digests, counts and decisions, never prompt or response text (D3). `ract trace verify <run>` and `ract verify --run <run>` then find a trace for every run made after 0.7.

The trace is on by default, so the runs folder grows without anyone choosing it. Each run's `events.jsonl` has a size cap (proposed: 64 MiB, a constant with a test, unless the operator sets another number); at the cap the writer stops the run under D6 with the plain message "trace size cap reached" rather than drop events. `ract doctor` reports the size of the runs folder and of the prompts folder, and the count of runs in each. RACT never deletes a trace on its own, at run close, at start or anywhere else; deleting is the operator's, by hand, and a deleted run simply has no trace to verify.

### D2. Redaction on every event, not by choice

The writer applies RACT's redactor to every string in every payload before the event is hashed and written: the secret-shaped patterns of `redaction.py` and the registered known values of V7-05 (a provider key, its URL-encoded and base64 forms). A writer cannot be built without it. A test sends a throwaway key through a full turn and asserts it appears in no event and no kept body.

### D3. Three new kinds, digests not text

- `context.assembled`: step id; a manifest of items, each with `source`
  (file, retrieval, plan, history, system, tool_result, role), `pointer` (a
  workspace-relative path or an artifact pointer, never an absolute path),
  `sha256`, `bytes`, `trust` (owned, external, model) and `attestation` (ok,
  unattested); `template_digest`; `prefix_digest` (the digest of the system
  text and the tool schemas, each part length-prefixed; added after this
  record, absent from older logs); `total_bytes`.
- `model.request`: `provider`, `model`, `adapter` (name and version), `request_digest`, `context_digest` (of the manifest), `tool_schema_digest`, `purpose`, `attempt`, `body_kept`, `body_ref`.
- `model.response`: `finish_reason` (stop, length, tool_calls, content_filter, error, unknown), `usage` (input tokens, output tokens, `reported` true or false), `response_digest`.

**Which bytes a digest covers.** `request_digest` is SHA-256 of the request body bytes exactly as sent, after the outbound secret scan of S-022. `response_digest` is SHA-256 of the response body bytes exactly as received. The normalized reply of V7-13 keeps its own `raw_digest` (over the canonical encoding of the parsed body) inside the adapter; it is not the trace's record and is not compared with it. The words "prompt digest" keep their one meaning (the intent text, ADR-0040); the new names are `request_digest` and `context_digest` (spec section 4, K3).

**Later note: keyed digests (supersedes the two SHA-256 sentences above for new logs).** A plain SHA-256 of a short text confirms a guess at it, and for the internal provider the request body is the user's last message. The recorder now writes each message item's `sha256`, `template_digest`, `prefix_digest`, `request_digest`, `body_digest` and `response_digest`, and the two digests of `model.hook`, as an HMAC-SHA256 under a key kept for each project in the user state folder, each marked `hmac-sha256/v1` (an item's `alg`, else a `<field>_alg` field); `model.request` carries the key's `key_id`. The bytes each digest covers are unchanged. `context_digest` and `tool_schema_digest` stay plain SHA-256. A field with no mark is a plain SHA-256, so older logs verify as before. A kept body whose key is missing or not the run's, or that is not on this machine, is not checked: `ract verify --run` lists it under "could not check" and the replay checklist says `unavailable`. docs/EVENTS.md ("Keyed and plain digests") is the reference.

### D4. The body store, opt-in

Off by default. On with `trace.keep_prompts: true`, with `--keep-prompts`, and always in `ract eval` runs. A body is stored at `<state>/prompts/<run id>/<request_digest>.json`, in the user state folder, never in the workspace, after the outbound secret scan and the redactor of D2. At most 1 MiB: a larger body sets `body_kept: false` with the reason `over_cap`. The store is read as untrusted data (a checked name, no link, the size cap, a closed schema). It is removed with its run.

### D5. One schema bump, old logs unchanged

`docs/EVENTS.md` moves from `schema_version` 11 to 12 once, in V7-11, for the three kinds of D3 (and nothing else in wave 1 bumps it again; the MCP kinds of V7-19 are the reserved `mcp.server.*` names already listed). The event envelope is frozen (spec K4): no field is added to it, so every hash in an old log is unchanged. A log written before 12 verifies as before and shows `MODEL_VIEW_UNAVAILABLE` for its requests.

### D6. A trace that cannot be written stops the run

If the writer cannot write (the folder is not writable, the disk is full), the run stops before its next model request or tool call, with a plain error naming the trace folder, outcome `error`; it never goes on without a record. Starting a run with a trace folder that cannot be created is refused before anything runs. Nothing is retried silently.

### D7. What the record does not claim

The record says what RACT sent and received. It does not prove what a hosted model did with it, and it does not prove the provider's identity beyond the address RACT connected to. Commands keep their own record in `.ract/commands.jsonl` (ADR-0048 D10, ADR-0050 D2); this ADR does not chain or sign it.

## Alternatives Considered

- **Trace off by default, on with a flag:** rejected. The point of the record is that it exists when a run goes wrong; digests and counts carry no prompt text, and the body store, which does, stays opt-in.
- **Keep the 10-to-11 numbering of the plan:** not possible; 11 is taken by the 0.6.0 registration. The bump is 11 to 12 (the operator confirms the number with this ADR).
- **Digest the normalized reply:** rejected for the trace. A digest of what RACT parsed cannot show that the bytes on the wire were what was recorded; the wire bytes can.
- **Continue a run whose trace fails, with a warning:** rejected. A run that claims a record must have one.

## Consequences

- V7-11 gets its acceptance: the wiring of D1, the redaction of D2, the kinds of D3 with the bump of D5, the store of D4, the halt of D6, and the tests of WP1 (every model request in a session turn has a request event; the request digest covers the body as sent after the secret scan; a tampered kept body gives a mismatch and a non-zero exit; a log without model events still verifies; no key in any new event or kept body; the store refuses linked, oversized and foreign files).
- V7-12 (`ract trace inspect --model-view`), V7-14 (the replay checklist) and V7-19 (MCP calls recorded) build on the trace this ADR turns on.
- The documents stop saying that a real run writes no trace only when V7-11 lands.

## Open questions for the operator

1. **D1:** the trace on by default for every real run (digests and decisions only)? Default: yes.
2. **D5:** the one bump is 11 to 12 (the plan's 10 to 11 is taken)? Default: yes.
3. **D6:** a trace that cannot be written stops the run, outcome `error`? Default: yes.
4. **D4:** the body store is opt-in, 1 MiB per body, always on in `ract eval` (spec Q3)? Default: yes.
5. **D1:** the per-run cap on `events.jsonl`? Default: 64 MiB (a proposal; RACT never deletes a trace).
