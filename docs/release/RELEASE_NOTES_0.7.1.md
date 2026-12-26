# Release notes for RACT 0.7.1

RACT v0.7.1 - Evidence and Replay. A patch release on 0.7.0.

## What changed

This release fixes small faults found after 0.7.0. It adds no code feature and
changes no command, flag, config key or file format. Nothing needs migrating:
see `docs/UPGRADING.md`.

- **The doctor's provider check waits the provider's timeout.** It waits the
  `timeout` set for that provider in `ract.yaml` (60 seconds when not set), not a
  fixed 15 seconds, so a slow server gets longer to answer. A very high
  `timeout` makes `ract doctor` wait that long. An unknown answer is still shown
  as unknown, not as a failure. The provider's model is on its own line.
- **The install text leads with the released wheel.** RACT is not on PyPI yet,
  so the README and QUICKSTART say so, give the wheel line, then the source
  install. Tests check that the install lines say only what works today.
- **The advisory review request escapes `&` and `<`** in each field, so no
  field can close its tag early.
- **An answer step is not taken for a cycle.** It writes no file, so a plan is
  no longer refused because of it.
- **A resumed run shows your own request as the step title,** in the plan list,
  the checklist, the step line and the approval line. The model still gets the
  whole action.
- **The `--no-network` help was wrong.** The short help (`ract --help`) and the
  row in `docs/FLAGS.md` said "send nothing over the network". The switch
  refuses every host that is not this machine. A model server on localhost
  still works. The wording now says that.
- **Setup's "Next:" line works from a script.** When stdin is not a terminal,
  the suggested command is `ract -p --no-stdin --ask ...`. At a terminal the
  line is unchanged.
- **Unsure chat replies read the same way.** When setup's chat check gets a
  reply it cannot count as an answer, the health line says "the model replied,
  but ..." and what the reply was.
- **`ract report` with no choice says what to pass:** `--last` or
  `--session <id>`.
- **The preset record has a status column.** `docs/PRESET_MODELS.md` gives each
  cloud preset a status and a date. The Anthropic default is unconfirmed: nobody
  has made a live call for it yet. A row more than 90 days old fails a test.
- **First-run troubleshooting.** `docs/FIRST_RUN_TROUBLESHOOTING.md` gives, for
  each first-run message it lists, the one command that moves you on.
- **Lock errors are reported honestly.** Only real lock contention reads as
  busy. Other lock faults show their own reason on the main run paths; a few
  rare paths still show the raw error and are for the next release.

## Known limits and departures

These are the 0.7.0 limits, unchanged in 0.7.1.

- `ract run --loop` plans a goal into milestones, saves the plan, resumes at
  the first open milestone, applies changes you can undo, and stops in plain
  words; finishing a large goal with a real model is not yet reliable: it
  depends on the model, on its provider timeout (raise `timeout` in the
  provider block for a model that thinks), and on whether a plan edits
  existing test files, which an unattended run cannot approve.
- A loop changes an untracked file only while it holds exactly what a loop
  left, as RACT's undo record says. A file a loop made in an older version of
  RACT, or one whose turn was pruned from the record, stops the loop at its
  first change; the stop says which file and where the change is saved.
  `git add` the files RACT made, then run again.
- A provider's `timeout` (60 s by default, 600 s for a `local` provider) is how
  long a loop step waits for a whole reply. A model that thinks for longer is
  cut off; raise `timeout` in that provider's block in `ract.yaml`. Setup does
  not yet write a longer one for such a model.
- In a loop nobody is watching, a plan that changes an existing test file is
  held by the plan guard and the loop stops (exit 8). The loop does not yet ask
  the model for a new plan after that hold.
- A trace is capped at 64 MiB, and a trace made of very short lines took 25 to
  113 seconds to load at that size on the ARM64 test machine. Loading caps the
  file at 64 MiB and each line at 1 MiB, but not the number of lines, and has no
  time limit.
- Three environment variables can widen a control: `RACT_EMBED_ONLINE=1`,
  `RACT_KEY_HOSTS` and `RACT_PRESET_BASE_URL`. The two other security
  variables, `RACT_NO_NETWORK` and `RACT_FAKE_RUNNER`, only tighten.

## Not in this release

These are planned for 0.8.0 and are not in 0.7.1: the effort ladder, the spend
limit and price-cliff guard, the unattended profile, the cost-per-pass audit, an
intent record before tier-2 and tier-3 actions, cache counts, an SBOM, a
vulnerability-scanner verifier, and `ship verify --public-key`.
