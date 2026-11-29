# Screen spec: `ract trace inspect` and `--model-view` (V7-12S)

Status: spec for V7-12 to build to. Written 2026-11-04 on `next` `06ba7af2`. The golden captures beside it
(`golden/`) are the exact target. A screen is right when its output matches a golden byte for byte at its
width, with colour off. The spec sets the words; the v0.7 design, which is not in this repository, sets the
meaning.

## Commands

- `ract trace inspect <run>` prints a timeline of one run: its steps, the requests by purpose with token
  counts, the gate decisions, the verdicts, and the halt cause. `--json` gives the same facts as an object.
- `ract trace inspect <run> --model-view <step>` prints one step's model request: the manifest, the stored body
  when one was kept, and the check of the body against the recorded digest. `--against-workspace` also lists
  each manifest source that changed since the run, as information.

## Words (fixed; a test compares them)

- `MODEL_VIEW_OK`: the body was kept and its digest matches the record.
- `MODEL_VIEW_MISMATCH`: the body was kept and does not match the record. It means the body was changed or
  damaged. `ract trace verify` then reports the run as not verified and exits 1.
- When the trace's own hash chain does not verify, a body that matches its record is still
  `MODEL_VIEW_MISMATCH`: the screen says the chain is not verified, so the record cannot vouch for the
  body, and `ract trace verify` reports the run as tampered (exit 2).
- `MODEL_VIEW_UNAVAILABLE`: the body was not kept (or the run was written before the record existed). This is
  shown plainly and is not a failure. The screen says so in those words.
- Replay checklist lines (V7-14): `pass`, `fail`, `unavailable`. `unavailable` is shown, never passed silently.

## Layout

- Width is 80, 60 or 40 columns. No line is wider than the width. Nothing is cut with an ellipsis: a long
  value wraps under its label, indented by two spaces.
- At 80 columns the steps and the requests are rows. At 60 columns the same rows lose their last column
  (tokens go on the line below). At 40 columns each fact is one labelled line.
- Headings are the words `steps`, `requests by purpose`, `prompt prefix`, `gate decisions`, `halt cause`. No
  box drawing.
- `prompt prefix` (V7-R18) has one row per request: its number, its step, its purpose, the first twelve
  characters of the `prefix_digest` recorded in the `context.assembled` just before it (a digest left waiting
  is dropped at any step or run event), and one of `first for this model`, `system and tools unchanged`,
  `system and tools changed` or `not recorded` (no digest: a log written before the field). The digest covers
  only the system text and the tool schemas, so the words name only those. The comparison is with the last
  request to the same provider and model. A note under the rows says what the digest covers and that the
  trace holds no provider cache counts, so a cache hit is not shown; the screen never says `cached`.
  `--json` gives each request `prefix_digest` (the full digest, or null) and `prefix`
  (`first_for_this_model`, `system_and_tools_unchanged`, `system_and_tools_changed` or `not_recorded`).
- Context notes (V7-R17): a `note:` line under the run line for each `context.masked` group of a step
  (`step 2: 3 tool outputs masked, kept by handle; system and tools unchanged`) and for each
  `context.compacted` (`context compacted, summary is model output`, `compaction vetoed, context
  unchanged` or `compaction refused, context unchanged`). The prefix words read the event's
  `prefix_changed`; only `true` gives `system and tools changed`. A `loop.stopped` with reason
  `context_filled` gives `stopped, the model's window is full after a compaction`. At most 32 such
  notes are shown.
  A request recorded with the purpose `compaction` (the summary request) shows `summary request, not
  compared` in `prompt prefix` (`--json`: `summary_request`) and is left out of the comparison, so the
  next request is compared with the one before it.
- Numbers use thousands separators and the unit is always written (`tokens`, `KiB`, `s`).
- Digests show their first twelve hexadecimal characters and the word `digest`. The full digest is in
  `--json` only.

## Colour, plain text and pipes

- Plain text is the reference. `NO_COLOR` set to any non-empty value gives the same bytes as plain.
- Colour, where a terminal allows it, marks only the result word (`MODEL_VIEW_OK` and `pass` in green;
  `MODEL_VIEW_MISMATCH` and `fail` in red). Each coloured word is also written in full, so colour is never the
  only signal.
- A piped output has no colour codes at all, whatever the environment says.
- No model-written text is shown raw. Control characters show as escapes (`\x1b`), as in the approval screens.

## Golden captures

`golden/` holds the same sample run at each width:

| File | What it shows |
|---|---|
| `trace_inspect_80.txt`, `_60.txt`, `_40.txt` | the timeline of the sample run |
| `model_view_ok_80.txt`, `_40.txt` | a kept body that matches |
| `model_view_mismatch_80.txt`, `_40.txt` | a kept body that does not match |
| `model_view_unavailable_80.txt`, `_40.txt` | a body that was not kept (a plain statement, not a failure) |

The sample run is `r-0042`. It has two steps: step 1 is a plan request, and step 2 has two edit requests (the
second is a retry). The halt cause is `T5 budget` (exit 4). The sample is invented; it names no model.

## Tests for the V7-12 build

- The inspect output at 80, 60 and 40 equals the golden files, with colour off and with `NO_COLOR` set.
- The piped output has no escape sequence and equals the plain output.
- A line in any golden is at most as wide as its width.
- `MODEL_VIEW_UNAVAILABLE` is never counted as a failure in the exit code.
- A one-byte change to a kept body gives `MODEL_VIEW_MISMATCH` and exit 1 from `ract trace verify`.
