# Screen spec: `ract ship check`, `report`, `approve` and `verify` (V7-25)

Status: spec written early, as the card asks; built after V7-22 lands. Written 2026-11-04 on `next` `06ba7af2`.
The meaning of each gate and exit code is set by the v0.7 design, which is not in this repository. This file sets the words,
the layout at 60 columns, and the plain and `NO_COLOR` rules. The captures in `golden/ship_*_60.txt` are the target.

## What a pass means (the sentence every report ends with)

Every report ends with one of two fixed sentences, exactly. A report whose blocking gates all passed ends with `These checks passed. This is a record of the checks listed, not a security audit.` Any other report ends with `These checks did not all pass. This is a record of the checks listed, not a security audit.` A report never says "passed" when a blocking gate failed or did not run.
A screen never says "secure", "safe" or "audited". A `pass` is a gate that ran and found nothing it checks for;
a gate that could not run is `not_run`, and a blocking `not_run` fails the check. A pass is never inferred.

## `ract ship check`

- One line per gate, in the spec's phase order, each with its word: `pass`, `fail`, `not_run` or `warn` (for an
  unsigned provenance result). A failure names the file and the line, never the value of a secret.
- The last lines give the result and the exit code: `result: fail (exit 1)`, `result: pass (exit 0)`,
  `manifest: invalid (exit 2)`.
- Plain text. `NO_COLOR` gives the same bytes. Colour, where a terminal allows it, marks only the result word.

## `ract ship report`

- A summary block: git commit (and `tree: clean` or `tree: dirty`), RACT version, the manifest hash, the number of
  gates by result, the number of findings by severity, and `signature: unsigned` (the report is identified by its digest, ADR-0052 D5).
- The report digest, in full, on its own line, so it can be copied.
- Then the path line: with `--out`, `report copied to:` and the path it was written to; without it, or when
  the copy cannot be written, `report file:` and the path under the state folder.
- Then the closing sentence, the last text of the screen.

## `ract ship approve <report>`

- Terminal only. It shows the summary and the gate list, then asks for a reason on one line. A refusal names the
  reason it refused in one plain sentence: a blocking failure, a commit that is not HEAD, or a dirty tree.
- On success with an operator key: `approval signed for report <first twelve characters of the digest>...`.
  With no operator key: `approval recorded as a note for report <first twelve characters of the digest>...; unsigned;
  verify --require-approval will not accept it`. The report itself is always `signature: unsigned` (ADR-0052 D5).

## `ract ship verify <report> [--require-approval]`

- Three checks, each on a line: the report digest, the commit (HEAD or `--commit`), and the approval (`present`,
  `missing`, or `unsigned`: a note with no operator signature). The result line gives the exit code: `0` all present, `1` a
  check failed, `3` the approval is missing or unsigned under `--require-approval`.
- An unsigned note is never proof. Under `--require-approval` the screen says why it is refused, in one line:
  `a note is not proof; --require-approval does not accept it` (ADR-0052 D5).
- An approval is never read from a report the model wrote, and CI cannot approve: the screen says so when the
  approval is missing.

## Layout at 60 columns

- No line is wider than 60 columns. A digest is shown in full on its own line (64 characters is too wide, so it
  is shown as 32 characters followed by a line with the rest, indented by two spaces).
- Labels are at the left margin; values follow after a colon, wrapped under the value with two spaces of indent.
- No box drawing. No table: gates are one line each.

## Plain, `NO_COLOR` and piped

Plain text is the reference. `NO_COLOR` set to any non-empty value gives the same bytes. Piped output has no
colour codes. Words carry the meaning in every mode.

## Golden captures

`golden/ship_check_60.txt`, `ship_report_60.txt`, `ship_approve_60.txt`, `ship_verify_60.txt` and `ship_verify_unsigned_60.txt` show one sample
project (invented, no real name), a check that fails on one blocking gate.

## Tests the screen card adds

- Each golden equals the output at 60 columns, with colour off and with `NO_COLOR` set.
- The closing sentence is the last text of every report, with its words in order. On a 60-column screen it wraps; the words and their order do not change.
- A line is at most 60 columns wide.
- A gate that cannot run prints `not_run`, and a blocking `not_run` gives exit 1.
- The approval screen never writes a record when the reason is empty.
