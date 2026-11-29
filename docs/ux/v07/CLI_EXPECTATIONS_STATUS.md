# CLI expectations: status of each row

Rows were first checked 2026-11-04 on the tip `06ba7af2` (CI round 7 of 0.6.0). Rows 1, 2 and 14 were re-checked 2026-11-22 on `release/0.7.0`. Each row of the 2026-11-03 audit
(the CLI expectations audit, which is not in this repository) is given a verdict from the code and the docs on this tip, not from
memory. A row marked landed names the commit by its message, because the 0.6.0 history was rewritten and
hashes from before 2026-11-04 are stale.

Verdicts: **landed** (the audit's gap is closed on the tip and the claim was read in the code or docs),
**open** (the gap remains and a card will fix it), **design** (the operator decides; see V7-X1).

| Row | Expectation (short) | Verdict on the tip | Evidence on the tip | Commit that landed it |
|---|---|---|---|---|
| 1 | Approve, allow for this session, deny for a model step | landed | the tier-2 prompt reads `y allows it once, s for this session (this exact path only), N refuses`; the tier-3 prompt reads `y runs it once, s for this session (this exact command only), N refuses` (`src/ract/approval_callback.py`, lines 199 and 356; the session allowance is an exact match, `src/ract/policy/allowlist.py`) | 31e2860 Session allowance: the prompt says this exact path or command only |
| 2 | Running your own shell command from the prompt | landed for the command and its record; the output question open | `!<command>` is handled before a turn starts (`src/ract/repl.py`); each escape leaves one record through `record_shell_escape` (`src/ract/repl.py`, the call near line 546); `/help` lists it; QUICKSTART names it. Whether the output reaches the model is not checked in this pass and stays a design question (V7-X1) | c062635 Shell escape hardening: each shell escape leaves one shell_escape record in the command file |
| 3 | Running the tests and feeding a failure back | meets (unchanged) | not re-run in this card | none needed |
| 4 | Asking a question about the code | meets (unchanged) | not re-run in this card | none needed |
| 5 | Editing and seeing a diff | meets (unchanged) | not re-run in this card | none needed |
| 6 | Undo and how far back | meets (unchanged) | not re-run in this card | none needed |
| 7 | Resuming the last session | meets (unchanged) | not re-run in this card | none needed |
| 8 | Headless piped input and JSON | meets (unchanged) | not re-run in this card | none needed |
| 9 | Naming a file in a request | meets (unchanged) | not re-run in this card | none needed |
| 10 | Switching the model mid-session | meets (unchanged) | not re-run in this card | none needed |
| 11 | Which project instruction files RACT reads | landed | QUICKSTART names `AGENTS.md`, `CLAUDE.md` or `ract.md`; the write path's guidance-file set is `ract.md`, `agents.md`, `claude.md` (`src/ract/tools/write.py`) | "Batch: B-audit cheap fixes" (feeedabe) |
| 12 | Git mode: the toggle and the error that names it | landed | the message reads `Git mode is not enabled: add \`git_mode: true\` to ract.yaml` (`src/ract/config_errors.py`); `ract run --mode git` without it, or outside a git repository, is refused before the run starts (no trace, no model request, no file written), exit 2, with a hint that names the fix (`src/ract/ract_runner.py`, `src/ract/git_mode.py`); no `check-providers` hint remains on the git path | "Batch: B-audit cheap fixes" |
| 13 | Context length and cost display | exceeds (unchanged) | not re-run in this card | none needed |
| 14 | Interrupt during a running turn | landed | the first Ctrl-C prints `interrupted at the next checkpoint` (`src/ract/cli.py`, the line near 4945); QUICKSTART states the limit (lines 114 to 117, read against the code) | b5d4c98 Interrupt hardening: the first Ctrl-C stops the turn at its next checkpoint; the second is the hard stop |
| 15 | A clear first run | meets (unchanged) | not re-run in this card | none needed |
| 16 | Colour that helps and obeys NO_COLOR | landed, with a note | Verified on a pseudo-console (`docs/ux/v07/colour_probe.md`): the interactive session writes colour (4 codes) and writes none with `NO_COLOR` (0); the one-shot `-p` answer is plain in both. NO_COLOR is documented (`docs/FLAGS.md`). A physical console window was not seen. | this card (the probe and its record) |
| 17 | A hanging server reported as a timeout | landed | `did not answer within N s` (`src/ract/providers/openai_provider.py`, `src/ract/providers/capability_probe.py`), not "connection refused" | "Batch: B-audit cheap fixes" (a loopback connect timeout is no longer called a refusal) |
| 18 | web_fetch gating note | landed | QUICKSTART says fetching is a tier-3 tool that asks before every fetch, and points to `docs/TIER3.md` | "Batch: B-audit cheap fixes" |
| 19 | Dead endpoint with a configured provider | meets (unchanged) | not re-run in this card | none needed |
| 20a | Version line | landed (the line exists; its value is set at release preparation) | `__version__ = "0.6.0"` on this branch (`src/ract/__init__.py`) | the 0.6.0 release commits |
| 20b | Headless refusal hint names the right flag per entry point | landed | the refusal for `ract run` names `--yolo`; the `ract -p` path names `--accept-edits` (`src/ract/cli.py`, `NO_TERMINAL_REFUSAL`) | the 0.6.0 CLI commits |
| 20c | "unstaged, review with git diff" in a folder that is not git | landed | in a folder without git the change line reads `review with /diff (no git repository here, so nothing is staged)` (`src/ract/session_render.py`); the git wording stays in a repository | "Batch: B-audit cheap fixes" (the change line stops speaking of staging outside a repository) |
| 20d | QUICKSTART refers to a guide that is absent | landed | `docs/SESSION_GUIDE.md` exists and QUICKSTART links it | the 0.6.0 documentation commits |
| 20e | `/queue` and `/permissions` in the help | landed | `/queue [drop <n>]` and `/permissions` are rows of the help table (`src/ract/repl.py`); `/queue` joined `/help` | "Batch: B-audit cheap fixes" (`/queue` joins `/help`) |

## What is still open under this card

1. **Row 16, colour on a physical console.** The pseudo-console probe is recorded (`docs/ux/v07/colour_probe.md`); a physical Windows Terminal window was not seen. The one-shot `-p` answer is plain: confirm that is intended.
2. **Row 2, the output of `!`.** The command and its record are landed (row 2). Whether the output reaches the model is a design question (V7-X1); the operator decides.
3. **Row 14 is landed** (see the table); the physical-console check is not run here.

## Notes for the reader

- A "landed" verdict means the claim was read in the code or the docs on the tip. It does not mean a test of the
  behaviour was run for this table. Rows that need a terminal run are marked open.
- B-179's named colour styles were deliberately removed on the tip (the commit that drops the colour stub says the
  styles were never adopted); colour on screens therefore rests on NO_COLOR and the plain words only.
