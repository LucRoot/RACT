# CLI expectations: status of each row

Rows were first checked 2026-11-04 on the 0.6.0 tip at its seventh CI round. Rows 1, 2 and 14 were re-checked 2026-11-22 on `release/0.7.0`. Rows 1, 2, 11, 12, 14, 16, 17, 18 and 20a to 20e were re-checked 2026-11-29 on this branch, based on `release/0.7.0`; rows 12, 16, 17 and 20a were also run, as each row says. Each row of the 2026-11-03 audit
(the CLI expectations audit, which is not in this repository) is given a verdict from the code and the docs on this tip, not from
memory. A row marked landed names the commit by its message, because the 0.6.0 history was rewritten and
hashes from before 2026-11-04 are stale.

Verdicts: **landed** (the audit's gap is closed on the tip and the claim was read in the code or docs),
**open** (the gap remains and a card will fix it), **design** (the operator decides; see the design questions list).

| Row | Expectation (short) | Verdict on the tip | Evidence on the tip | Commit that landed it |
|---|---|---|---|---|
| 1 | Approve, allow for this session, deny for a model step | landed | the tier-2 prompt reads `y allows it once, s for this session (this exact path only), N refuses`; the tier-3 prompt reads `y runs it once, s for this session (this exact command only), N refuses` (`src/ract/approval_callback.py`; the session allowance is an exact match, `src/ract/policy/allowlist.py`) | "Session allowance: the prompt says this exact path or command only; /permissions and the session screens checked by four tests" |
| 2 | Running your own shell command from the prompt | landed for the command and its record; the output question open | `!<command>` is handled before a turn starts (`src/ract/repl.py`); each escape leaves one record through `record_shell_escape` (`src/ract/repl.py`); `/help` lists it; QUICKSTART names it. Whether the output reaches the model is not checked in this pass and stays a design question (the design questions list) | "Shell escape hardening: each shell escape leaves one shell_escape record in the command file" |
| 3 | Running the tests and feeding a failure back | meets (unchanged) | not re-run in this card | none needed |
| 4 | Asking a question about the code | meets (unchanged) | not re-run in this card | none needed |
| 5 | Editing and seeing a diff | meets (unchanged) | not re-run in this card | none needed |
| 6 | Undo and how far back | meets (unchanged) | not re-run in this card | none needed |
| 7 | Resuming the last session | meets (unchanged) | not re-run in this card | none needed |
| 8 | Headless piped input and JSON | meets (unchanged) | not re-run in this card | none needed |
| 9 | Naming a file in a request | meets (unchanged) | not re-run in this card | none needed |
| 10 | Switching the model mid-session | meets (unchanged) | not re-run in this card | none needed |
| 11 | Which project instruction files RACT reads | landed | QUICKSTART names `AGENTS.md`, `CLAUDE.md` or `ract.md` and now says what the request context takes: the readable file kinds, under 100 KB, at any depth, as many as fit `context_budget_tokens`, instruction files with no extra weight (`src/ract/harness.py`, `_curate_context`; checked by `tests/docs/test_cli_expectations_rows.py`). The earlier sentence said README first and top-level files only, which the code does not do. The instruction-file set is `INSTRUCTION_FILES` (`src/ract/workspace_path.py`) | "The B-audit cheap fixes: git mode names its toggle, ..."; "State in the QUICKSTART which files the request context takes, how many fit, and that instruction files get no extra weight, checked against the context code" |
| 12 | Git mode: the toggle and the error that names it | landed | the message reads `Git mode is not enabled: add \`git_mode: true\` to ract.yaml` (`src/ract/git_mode.py`, run 2026-11-29); the `ract run --mode` help and `docs/FLAGS.md` now name `git_mode: true` too, at 80, 60 and 40 columns; no `check-providers` hint remains on the git path | "The B-audit cheap fixes: git mode names its toggle, ..."; "Name the git_mode toggle in the ract run --mode help and the flags table, so the help, the docs and the error all say how to turn git mode on" |
| 13 | Context length and cost display | exceeds (unchanged) | not re-run in this card | none needed |
| 14 | Interrupt during a running turn | landed | the first Ctrl-C prints `interrupted at the next checkpoint` (`src/ract/cli.py`); QUICKSTART states the limit in its "Known limits in this release" paragraph, read against the code | "Interrupt hardening: the first Ctrl-C stops the turn at its next checkpoint; the second is the hard stop" |
| 15 | A clear first run | meets (unchanged) | not re-run in this card | none needed |
| 16 | Colour that helps and obeys NO_COLOR | landed, with a note | Verified on a pseudo-console (`docs/ux/v07/colour_probe.md`): the interactive session writes colour (4 codes) and writes none with `NO_COLOR` (0); the one-shot `-p` answer is plain in both. NO_COLOR is documented (`docs/FLAGS.md`). Run 2026-11-29 in a new Windows console host on Windows 11: the console reports virtual terminal processing on, the session console picks truecolor, and with `NO_COLOR=1` it picks no colour. The rendered colour was not looked at. The colour choice in `src/ract/tui.py` rests on the console's own report; a console with virtual terminal processing off was not tried. | "Colour on a pseudo-console: the interactive session writes colour and obeys NO_COLOR; the one-shot answer is plain" |
| 17 | A hanging server reported as a timeout | landed | `did not answer within N s` (`src/ract/providers/openai_provider.py`, `src/ract/providers/capability_probe.py`), not "connection refused". Run 2026-11-29 against a loopback listener that takes the connection and never answers: `did not answer within 2 s` after 2.6 s. `docs/troubleshooting.md` now quotes each wording and what it means | "The B-audit cheap fixes: git mode names its toggle, a loopback connect timeout is no longer called a refusal, ..."; "Quote each connection failure wording in the troubleshooting guide and say what it means, so a hung server is told apart from a refused one, checked against the provider's own text" |
| 18 | web_fetch gating note | landed | QUICKSTART says fetching is a tier-3 tool that asks before every fetch, only over https, only to granted domains, and now that headless runs and `--yolo` never fetch (`src/ract/tools/web_tools.py`); points to `docs/TIER3.md` | "The B-audit cheap fixes: ... QUICKSTART says the shell escape, instruction files, git mode and web_fetch plainly"; "Say in the QUICKSTART web_fetch note that headless runs and --yolo never fetch, in the tool's own refusal words" |
| 19 | Dead endpoint with a configured provider | meets (unchanged) | not re-run in this card | none needed |
| 20a | Version line | landed (the line exists; its value is set at release preparation) | `ract --version` prints `RACT 0.6.0` on this branch (run 2026-11-29); `__version__ = "0.6.0"` (`src/ract/__init__.py`); `VERSION` is left for release preparation | the 0.6.0 release commits |
| 20b | Headless refusal hint names the right flag per entry point | landed | the refusal for `ract run` names `--yolo`; the `ract -p` path names `--accept-edits` (`src/ract/cli.py`, `NO_TERMINAL_REFUSAL`) | the 0.6.0 CLI commits |
| 20c | "unstaged, review with git diff" in a folder that is not git | landed | in a folder without git the change line reads `review with /diff (no git repository here, so nothing is staged)` (`src/ract/session_render.py`); the git wording stays in a repository | "The B-audit cheap fixes: ... the change line stops speaking of staging outside a repository, ..." |
| 20d | QUICKSTART refers to a guide that is absent | landed | `docs/SESSION_GUIDE.md` exists and QUICKSTART links it | the 0.6.0 documentation commits |
| 20e | `/queue` and `/permissions` in the help | landed | `/queue [drop <n>]` and `/permissions` are rows of the help table (`src/ract/repl.py`); `/queue` joined `/help` | "The B-audit cheap fixes: ... /queue joins /help, ..." |

## What is still open under this card

1. **Row 16, colour seen by eye.** The pseudo-console probe is recorded (`docs/ux/v07/colour_probe.md`), and a new console host reported colour on and `NO_COLOR` obeyed (row 16); nobody has looked at the colour in a window, and a console with virtual terminal processing off was not tried. The one-shot `-p` answer is plain: confirm that is intended.
2. **Row 2, the output of `!`.** The command and its record are landed (row 2). Whether the output reaches the model is a design question (the design questions list); the operator decides.
3. **Row 12, when the git mode error appears.** The error names the toggle, but a `ract run --mode git` without `git_mode: true` reaches it only after the run has written its files (`src/ract/harness.py`). Refusing before the run starts is a behaviour change, not a string, and is left to a code change.
4. **Row 14 is landed** (see the table); the physical-console check is not run here.

## Notes for the reader

- A "landed" verdict means the claim was read in the code or the docs on the tip. It does not mean a test of the
  behaviour was run for this table, unless the row says it was run.
- The named colour styles were deliberately removed on the tip (the commit that drops the colour stub says the
  styles were never adopted); colour on screens therefore rests on NO_COLOR and the plain words only.
