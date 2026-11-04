# Screen spec: `ract eval compare` and the replay checklist (V7-15S, with the V7-14 lines)

Status: spec for V7-15 and V7-14 to build to. Written 2026-11-04 on `next` `06ba7af2`. The golden captures
beside it (`golden/compare_*.txt`) are the exact target at each width, with colour off. The meaning of each
check is set by the v0.7 design, which is not in this repository; this file sets the words and the layout.

## The replay checklist (V7-14)

`ract trace verify <run>` and `ract trace replay <run>` print one line per check. Each line says `pass`,
`fail` or `unavailable`, and a failure says what failed in one plain sentence.

- hash chain
- Rootknot receipts (signed, unsigned, or invalid, as in S-015a)
- request digests (the WP1 check of each kept body)
- retrieval attestations
- a gate decision before every tool execution
- a termination cause present

Rules:

- Any `fail` makes the command exit 1.
- `unavailable` is shown as written and is never counted as a pass. A check with nothing to check (no
  retrieval in the run) is `unavailable`, with the reason, not a silent pass.
- `--json` gives the same lines as an object.

## `ract eval compare <run_a> <run_b>` (V7-15)

Reads two run folders and their ledger records. The screen has three parts, in this order:

1. **The table.** One row per metric, one column per run: tool calls; requests by purpose (plan, edit, and
   so on); tokens in and out; gate denials; halt cause; step verdicts; verification (`verified` or
   `not verified`); wall time.
2. **The checklist,** one result line per run, using the words above: `pass` or `fail`, with the count of
   `fail` and `unavailable` lines.
3. **The result line:** either both runs pass the checklist (exit 0), or the failing run is named (exit 1).

Exit codes: 0 when neither run has a `fail`; 1 when either run has one. `unavailable` never causes exit 1.

## Layout

- **At 80 columns:** a table with a label column of 24 and two value columns of 13 (twelve characters and a gap), right aligned. The table is 50 columns wide.
- **At 60 columns:** the same table at the same widths (50 columns). The value columns stay at 13: a verdict word
  is up to twelve characters (`not verified`, `done, failed`), so a column of 9 would split words. A metric whose
  name does not fit the label column keeps its full name on its own line above its values.
- **At 40 columns:** no table. Each metric is one line per run: the metric name, then `r-0041:` and the
  value, then `r-0042:` and the value, each on its own indented line.
- Numbers use thousands separators. Times are written with their unit (`s`).
- Verdict words in a column are written in full (`done, failed`), never as an icon.

## Colour, plain text and pipes

Plain text is the reference. `NO_COLOR` set to any non-empty value gives the same bytes. Colour, where a
terminal allows it, marks only `pass` (green) and `fail` (red) in the checklist lines; the words stay. A
piped output has no colour codes at all.

## Golden captures

`golden/` holds the same two runs at each width: `compare_80.txt`, `compare_60.txt` and `compare_40.txt`. The
runs are `r-0041` (all checks pass or `unavailable`) and `r-0042` (the request digests check fails, and the
retrieval check is `unavailable`). The sample is invented and names no model.

## Tests for the V7-15 and V7-14 build

- Each golden equals the output at its width, with colour off and with `NO_COLOR` set.
- A run with a `fail` line makes the command exit 1; a run with only `pass` and `unavailable` exits 0.
- `unavailable` is never printed as `pass`.
- The piped output has no escape sequence.
- No line is wider than its width.
