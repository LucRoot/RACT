# V7-01: trace and ledger inventory (v0.7 WP1)

Status: review note. No code under src/ract changed. Four gaps, each with one strict expected failure in tests/test_v7_01_trace_inventory.py. The gate stays green while the gaps are open, and each mark comes off when its gap closes.

Cut from the feature tip of the first landing group (a commit this clone does not carry).

## What was checked

1. **Who writes hash-chained events.** `ract.trace.sink` holds one module-level writer. `emit` drops events when none is registered (`_null_sink`). Searching src/ract for `set_writer(` finds no call outside the sink module, and `JsonlEventWriter(` is constructed only in `ract/trace/cli_trace.py` (the repair path). No production entry path registers a writer: one-shot run, loop, interactive session and headless were all read, and none installs one. The dynamic check: a one-shot run `ract -p --accept-edits` on a fake-server repository (rc 0, one file changed) left a state directory with `egress.jsonl` and `undo/` and no `events.jsonl`. The loop, the interactive session and headless were not run dynamically; they are covered by the reading above, not by a run.

2. **Whether a trace-writer failure halts a run.** Not confirmed, and cannot be observed in production today, because no run has a writer (gap 1). The sink does propagate a writer's exception to its caller (checked by a passing test). Whether the caller halts is untested. With the state directory replaced by a file, the one-shot run exits 1 for a reason that does not name the trace (the failure is about a file the run cannot create, not about the trace). The halt test is strict-xfail until a trace writer exists and the run is shown to stop when it fails.

3. **Whether stdio MCP calls are recorded.** No. `StdioMcpClient` (src/ract/mcp_adapter.py) makes a `subprocess.run` call and writes neither an egress ledger record nor a trace event. HTTP MCP calls reach the ledger through `egress_ledger.client("mcp")`. This matches C10 in the spec, which V7-19 closes.

4. **What ledger records carry.** `LedgerTransport` writes `t`, `pid`, `purpose`, `kind`, `host`, `port`, `bytes_out`, the scheme and address, and tokens where reported. No `run`, `step` or `role`. V7-08 adds them.

## The tests

| Gap | Test | State |
|---|---|---|
| 1. One-shot run writes no hash-chained trace | test_one_shot_run_writes_a_hash_chained_trace | passes since V7-11 (ADR-0051 D1) |
| 2. A trace location that cannot be written does not halt a run | test_a_trace_writer_failure_halts_the_one_shot_run | passes since V7-11 (ADR-0051 D6); the assertion names the trace, not the undo backup |
| 3. Stdio MCP call not recorded | test_a_stdio_mcp_call_is_recorded | xfail (strict) |
| 4. Ledger records lack run, step, role | test_ledger_records_carry_run_step_and_role | xfail (strict) |

One test passes: test_a_trace_writer_error_reaches_the_caller_of_emit. It shows the sink does not swallow a writer error. It does not show that a run halts.

## Open questions

- Gap 2 may need a card of its own: a writer has to be installed in every entry path (gap 1) before a halt on writer failure can be tested end to end.
- Invariant 10 (trace-writer failure halts the run) is listed as checked first in V7-01 in the spec. It is not confirmed by this inventory.
