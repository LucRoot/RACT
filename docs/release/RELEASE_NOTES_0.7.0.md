# Release notes for RACT 0.7.0

These notes were checked against the code at the release tip. Re-check them if
a feature changes before the release is cut.

## What is new

- **Ship checks.** `ract ship check` runs the gates listed in `ract.ship.yaml`
  at the project root (the folder with `ract.yaml`). The built-in gates are
  `workflow-pins`, `lockfile`, `hidden-text`, `secrets`, `trust-inventory`,
  `provenance`, `unverified`, `coverage` and `mutation`. Each gate ends `pass`,
  `fail`, `warn` or `not_run`.
  A gate that could not run is never a pass. `ract ship check` exits 0 when
  every blocking gate passes. It exits 1 when a blocking gate fails, does not
  run or warns, and 2 when the manifest is invalid, missing or untrusted.
  `ract ship init` writes a starter `ract.ship.yaml` of built-in gates. It
  never writes over a file and never trusts what it wrote; you read the
  file, then run `ract trust`.
- **Verifier adapters.** A ship gate of kind `adapter` runs an outside
  checking tool from a data-only definition. A repository's adapter runs
  only with `--allow-commands`. RACT never installs the tool: when it is not
  on `PATH`, the gate is `not_run`. A definition records the tool's own
  licence as a label, and RACT does not check it.
  The bundled definitions were tested only on output samples built by hand
  from each tool's documented format, never against the real tools. Two
  tool definitions and a contract-test fixture are bundled.
- **Ship report, approval and verify.** `ract ship report` writes a report with
  the commit, the gate results and a digest. `ract ship approve` records a
  person's approval at a terminal. `ract ship verify` checks the report against
  its commit. See "Reading a ship report" below.
- **Command gates.** A gate can run a command from the manifest, given as an
  argument list. It runs only with `--allow-commands`. It starts in the project
  folder and is not put in a sandbox. It has a five-minute limit and a 1 MiB
  output cap. It does not run when the network is switched off.
- **A trace for every run.** Each run writes a trace of its events under your
  user state folder. The trace holds digests and counts of the model requests
  and replies, not their text. Request text is kept only when you pass
  `--keep-prompts` or set `trace.keep_prompts`; the kept body is redacted and
  sits in the user state folder, not in the trace. `ract verify --run <run_id>`
  checks a trace. See "Where a run's trace is kept" below.
- **Stopping a turn with Ctrl-C.** The first Ctrl-C stops a session turn,
  `ract -p` or a plain `ract run` at its next checkpoint, and the screen says
  so at once. The model call or tool
  already running finishes and its result is kept. The second Ctrl-C stops
  writing now, and a model reply still on its way is discarded. A question
  open at the first Ctrl-C is asked again when the question is read at a
  terminal, and the second Ctrl-C ends it as no. The key never answers it.
- **Shell escape records.** Each `!<command>` that a session starts leaves one
  record in the project's command file, in your user state folder. The record
  holds the command as typed with known secrets masked, the folder, the exit
  code and the start time and duration. It does not hold the output. If the
  file cannot be written, RACT prints a note and writes no record.
- **Session approvals say what they cover.** `s` for this session covers the
  exact path or the exact command asked, and nothing longer. `/permissions`
  lists the session's choices, and `/permissions drop <n>` removes one.
- **Repository extensions.** A hook file under `.ract/hooks` can declare what
  it needs. `ract doctor --extensions` lists each extension and what this
  machine can enforce. Beyond a safe base and RACT's own context, only the
  declared environment names are passed to an extension. A hook or MCP
  server with no declaration is not run. RACT does not put a declared hook or
  server in a sandbox. A command RACT runs under a signed grant is confined
  only where a sandbox backend proves that it confines (on Linux, the
  bubblewrap tool); on Windows nothing confines a command.
- **Trace tools.** `ract trace replay`, `fork`, `diff`, `to-test`, `repair` and
  `verify` work on a run's trace. Each prints one JSON document with `--json`.
  `ract trace repair` shows what it would change, and `--apply` makes the
  change. `ract trace inspect` prints one run's timeline; `--model-view`
  checks a kept request body against its digest.
- **A minimal profile.** `--profile minimal` on `ract run` and `ract -p` loads
  no hook, no MCP server and no retrieval adapter. The safety checks stay on.
- **A wall-clock limit.** `--max-minutes N`, or `limits.wall_clock_minutes` in
  `ract.yaml`, stops a run when its time is up. The time is checked before each
  model request and each tool call of the step agent, not between them. A
  running subprocess is not interrupted when the limit is reached.
- **Resumed runs check what they started on.** A resumed run is refused when the
  RACT minor or major version changed, unless you pass
  `--accept-version-change`. A patch version change resumes with a notice. A
  changed provider or model is asked about first.
- **Policy hooks.** A pre-step hook marked `"can_block": true` can deny a
  step or ask you about it. It cannot approve a step.

## First run: what changed after the field tests

These came from running the release as a new user would, against a real
cloud model and a small local one.

In the last of those runs, `ract run --loop` with one cloud model and an
empty project built a calculator with a command line and 17 passing
tests, across 5 loop runs and 5 of 6 milestones; each run resumed at the
first open milestone. The loop stopped on replies the model's route cut
off and on the novelty budget of the last milestone. An earlier run had
stopped on a plan whose steps named each other's files; such a plan now
runs in the order listed (below), and did in that last run.

- A second request in the same interactive session now reaches the
  planner; since 0.6.0 it repeated the first.
- **The step agent loop is on for a model that can call tools.** After its
  health check, `ract setup` sends one tool-calling request. A model that
  thinks first may have its check reply cut at the check's small token
  limit; setup sends the request then too, with a limit of its own, and
  waits up to 2 minutes for it. When the model answers with a tool call,
  setup writes `agent: {step_tools: true}` and says so. After the health
  check setup prints one line about the loop: on, off because the model did
  not call the tool, or off because the tool check could not run (with the
  reason), and then how to turn it on. No request is sent after an empty
  reply, a reply not in the chat format, or a failed request.
  `ract setup --add-provider` sends no such request and says the loop
  setting is unchanged. This is a changed default: before, the loop
  was off unless you turned it on.
- **A model the provider does not know is named plainly.** Setup says "the
  provider does not know the model" with the next step, instead of a raw
  HTTP error. With a cloud key set, setup reads the provider's model list
  once and, if the default is not in it, offers the nearest listed model;
  only a yes from a person at a terminal changes `ract.yaml`.
- **A plan that needs an approval nobody can give stops before it writes.**
  When a step names a test file that already exists, or a CI, build or
  control file, and nobody can answer (headless, `--yolo`), the turn stops
  before step 1 writes, naming the step and the file. A new test file, or
  one with no bytes in it, is an ordinary write. A step
  that writes through tools is still asked when it writes, so earlier steps
  may have applied; the verdict then says the turn was partly done.
- **A loop says why it stopped.** A loop whose plan was unusable ends with
  "planning failed" (exit 7), and that includes a plan reply cut at
  the output limit, which says the
  model hit its limit while thinking and whose limit it was (the
  provider's own unless `max_tokens` is set, RACT's own only at
  api.anthropic.com); one whose reply a check in RACT refused (an
  empty or malformed reply, or one a guard blocked) ends with "reply
  refused" (exit 8), and so does a plan the plan guard holds because a step
  would change an existing test or control file that nobody can approve
  there (it names the step and the file, and says to use a new test file
  or a terminal), and so does an iteration whose step ended without
  changing its file (it says the step changed no file and to ask again
  naming the file, whatever the tests say; a step that answers without
  writing its file is first reminded once to write it, and the stop
  then quotes what the model said); a step the novelty guard blocks ends
  as a budget stop (exit 4) that says what the step adds and what is
  left. None of these three reads as a regression any more. Exits 7
  and 8 are used by `ract run --loop` only.
- **A plan whose steps name each other's files still runs.** A step
  depends on every file of the plan its action names, so a plan whose
  steps name each other's files has a circle. RACT asks the model once
  for a plan without one, naming the steps in the circle; if the second
  plan has one too, its steps run in the order listed, as steps always
  do, with one line on screen and a note in `.ract/loop_report.json`.
  Every gate, tier and write hold applies to each step as usual. When a
  loop stops after earlier iterations applied files, a planning failure
  says "this iteration changed nothing" instead of "nothing was
  changed".
- **A loop shows its progress and says what to do next.** `ract run --loop`
  prints `iteration N of M: <milestone>` when each iteration starts, prints
  the same `waiting on model` line a single run prints while a model call
  runs long, and ends with `stopped: <reason>` and one `next:` step before
  the report path. When it stops for any reason but done, the block also
  says what the loop already applied: a few file names and `and N more`, or
  `nothing was applied`. Only the loop's own turns are listed, and RACT's
  own record files are left out. `ract undo` takes back one turn and each
  iteration is one turn, so the block says to run it once per turn; if
  another session recorded a newer turn, it says to check `/undo list`
  first instead. Exit codes are unchanged. A step that only answered now
  ends `done` in the checklist, not `passed`, since no check ran for it.
- **A loop stops for quality only when its tests get worse.** The loop
  ended as regressed when the quality score dipped, or when the refactor
  tax was over its limit at the last iteration, even though every test
  passed. Now only fewer passing tests than the iteration before, or a
  test that passed and now fails, ends it as "the tests failed" (or "the
  tests got worse" when none are collected now). While a
  loop runs the milestones of its own plan, the refactor tax is
  allowed, as `--allow-debt` allows it, and a breach is a note in the
  iteration's reflection and in `loop_report.json`. A plan counts as its
  own when this run made it, or when it was resumed from a
  `.ract/backlog.json` that git does not track; a file the repository
  ships keeps the tax, and so does a plan git cannot be asked about. The
  loop prints one line saying which. A loop without a
  plan keeps the tax, and its stop block says `refactor tax: added 8
  lines, kept 2 (more than 3 to 1)` with `--allow-debt` or refactoring as
  the next step, not "the tests failed". When the block lists applied
  files it no longer says that nothing was applied; it names the step
  that did not apply its change.
- **A loop on a project with no tests yet does not fail.** On an empty
  project the first milestone often writes only package files, and
  pytest then collects no tests and exits 5. The loop read that as
  "the tests failed", ended as regressed, and left the milestone open, so
  the next run did it again. Now exit 5 from pytest means no tests yet:
  the loop prints `tests: none yet`, makes no repair attempt, judges the
  milestone on its own acceptance and marks it done when that holds. The
  reflection and `loop_report.json` say none yet too. A milestone that
  is about tests is not done until tests pass, and a loop whose goal or
  plan is about tests does not end as complete while none are
  collected. Tests that were passing and are no longer collected still
  end the loop as worse. A failed test (exit 1) or an error (exit 2, 3
  or 4) is a failure as before, and so is exit 5 from a test command
  that is not pytest. A milestone finished in the last iteration of a
  run is now judged and saved instead of lost.
- **A loop saves and shows its plan first.** The milestones are written to
  `.ract/backlog.json` and listed before iteration 1. A backlog file that
  cannot be read is moved aside as `backlog.json.unread` when it is a plain
  file, and the loop starts without it. The plan is read from a reply
  that has a sentence or reasoning around the JSON, or from a reply in
  plan shape (one milestone per file step). The request sends no output
  cap (a host whose API needs one gets 4096), so a model that thinks
  first is not cut. A reply that
  cannot be read, or was cut, is kept as `.ract/plan_reply.txt`, and
  the message says where.
- **A new test is not blocked as a copy.** The duplication guard leaves
  Python test files alone; for a source file it says to reuse or extend
  the existing code. A step that would change an existing test, CI or
  build file that nobody can approve now says a person must approve it at
  a terminal, or that new tests go in a new test file.
- **A clean install check.** `scripts/clean_install_check.py` builds the
  wheel, installs it offline into a fresh environment and runs the
  installed `ract`. It needs the build backend and every dependency as local
  wheels; without them it says it could not run (exit 2), never a pass.
- **The model key line fits your shell.** When the key's variable is not
  set, `ract setup` and `ract setup --add-provider` print the command that
  sets it: both the PowerShell and the cmd form on Windows (with `setx` to
  keep it), and the shell's own form for Git Bash, bash, zsh, fish, csh and
  tcsh (with the profile file to keep it). The `setx` line says the key is
  then plain text in your user settings; the profile line says to make
  that file readable only by you. Setup only checks whether the variable
  is set; it never prints or stores the key.
- **A test claim RACT could not check says why.** When tier 3 is off and a
  turn claims its tests pass, the verdict says how to let RACT run them:
  `ract policy init --guided` at a terminal when there is no grant, or
  `ract doctor --tier3` when a grant exists but does not hold. A headless
  setup prints the same line when the project has a test runner.
- **A grant file over 1 MB is refused.** A `.ract/policy.yaml` or its
  signature larger than 1 MB is an invalid grant before it is read, hashed
  or parsed, and the session pin never reads it either.
- **The model reply check is plainer.** Setup and `ract doctor
  --check-providers` judge a reply with one rule. An empty reply that was
  not cut fails, with a next step; a reply with only reasoning text, or one
  cut by the check's small token limit, passes with a note; a reply with
  only a tool call counts as an answer.
- **A slow machine no longer fails the config read.** A `ract.yaml` parse
  now waits 30 s, not 5 s, before it is refused.
- **The first-run documents match the code**: what setup does when no
  server answers, the clone address and activate lines, and what
  `--self-test` runs.

## Where a run's trace is kept

A trace is kept in the user state folder: `%LOCALAPPDATA%\ract\` on Windows, and
`$XDG_STATE_HOME/ract/` (or `~/.local/state/ract/`) elsewhere. It is never kept
in the project folder. A trace can grow to 64 MiB. When it would pass that size,
the run stops with an error that names the limit. RACT does not delete traces.
`ract doctor` reports how many runs and kept prompts there are, and their size.

## Reading a ship report

A ship report is unsigned. Its digest identifies it. An approval is the signed
object: it is signed with the operator's key when that key is set up. Without
the key, an approval is a note, and a note is not proof. `ract ship verify
--require-approval` accepts only a signed approval that verifies against the
operator's public key. It exits 3 when the report holds but no signed approval
exists, or the approval does not verify. It exits 1 first when the report's
digest changed, the report is stale, the tree was dirty when the checks ran, or
a blocking gate did not pass.

## What the terminal test does and does not do

Verbs that record consent (trust, approvals, installs, signing, applying a
held change) check that a person is at a terminal. Their passphrase and
y/N reads and the repository trust prompts go through the same console
check. The session's approvals use the session's own terminal test (the
run marker plus a bound reporter), not that console check. A session never
opens for a command RACT started.

Output paths are read the way Windows reads them, on every system: a name
ending in a dot or a space is judged without it, so `AGENTS.md.` is refused.
A colon in any part of an output path is refused for a person and for none
(on Windows it names a stream). `ract trace anchor FILE` and the badge file
of `ract coverage badge` go through the same output check, the badge on
the one path it then writes. Without a person at a terminal, `ract docs
generate` checks each file it would write and writes nothing if one is
refused. `ract ship report --out` stays inside the project or its own ship
folder in the state folder, never its approvals. `ract refactor` and
`ract rename` need a new name that is one plain identifier, and without a
person at a terminal a refactor that would change a protected file is refused.

A command a model proposes carries a run marker and runs with its
input closed, so it is refused. This is a safety net for commands a model
proposes while RACT has no enforcing sandbox; it is not a sandbox. On
Windows a model's command shares your console and can type into it, so the
real boundary is you watching the console. On Linux and macOS the test is
a terminal check plus the run marker, and a program running as the same
user can open a terminal of its own. The planned fix is a detached console
together with an enforcing sandbox.

## What is declared but not enforced

- A repository extension's declared permissions are enforced for the
  environment and for model request text only. Files, hosts and programs are
  not confined.
- A wall-clock limit does not interrupt a running subprocess.
- The executor's write-run tool gate and MCP `tool_call` steps are not covered
  by the wall-clock limit yet.
- `--profile minimal` cannot be combined with `--loop` yet.

## Known limits and departures

- `ract run --loop` plans a goal into milestones, saves the plan,
  resumes at the first open milestone, applies changes you can undo,
  and stops in plain words; finishing a large goal with a real model is
  not yet reliable: it depends on the model, on its provider timeout
  (raise timeout in the provider block for a model that thinks), and on
  whether a plan edits existing test files, which an unattended run
  cannot approve.
- A loop changes an untracked file only while it holds exactly what a
  loop left, as RACT's undo record says. A file a loop made in an older
  version of RACT, or one whose turn was pruned from the record, stops
  the loop at its first change; the stop says which file and where the
  change is saved. `git add` the files RACT made, then run again.
- A provider's `timeout` (60 s by default, 600 s for a `local` provider)
  is how long a loop step waits for a whole reply. A model that thinks
  for longer is cut off; raise `timeout`
  in that provider's block in `ract.yaml`. Setup does not yet write a
  longer one for such a model.
- Three environment variables can widen a control, where the design says a
  security variable may only tighten one. `RACT_EMBED_ONLINE=1` allows an
  embedding model download, `RACT_KEY_HOSTS` names more hosts an environment
  key may reach, and `RACT_PRESET_BASE_URL` replaces a preset's address in what
  setup writes. The test for the rule is a recorded, expected failure:
  `test_a_security_variable_cannot_relax_a_control` in
  `tests/test_v7_0g_security_class.py`. The other two security variables,
  `RACT_NO_NETWORK` and `RACT_FAKE_RUNNER`, only tighten.
- On a project with no tests, a milestone that is about tests but writes
  none (for example "set up pytest configuration") is held open, so the
  loop keeps it open until a later milestone adds a test or the iteration
  limit ends the run.
- A loop judges that tests got worse by the passed count in pytest's summary
  line; a test that newly fails stops the loop through the failing test run.
- A milestone is marked done only by the iteration that runs it. One
  whose files an earlier iteration already wrote stays open and runs
  again; milestones are plain sentences, so RACT does not guess which
  files they name.
- In a loop nobody is watching, a plan that changes an existing test file is
  held by the plan guard and the loop stops (exit 8). The loop does not yet
  ask the model for a new plan after that hold, though the hold names a new
  test file as the way forward.
- A trace is capped at 64 MiB, and a trace made of very short lines took 25
  to 113 seconds to load at that size on the ARM64 test machine. Loading caps
  the file at 64 MiB and each line at 1 MiB, but not the number of lines, and
  has no time limit.
- The test of a cut tool-call reply
  (`test_a_cut_tool_call_turn_is_void_and_never_shown_as_an_answer`) does not
  assert how many requests were sent; the tests in
  `tests/test_cut_reply_runs_no_call.py` do.
- A diff in a model reply is applied only when every hunk changes the step's
  own file. A diff with a hunk for any other file, or with no hunk at all, is
  refused whole and nothing is applied, even when the step's own hunks are
  good. A hunk that does not match the file fails the step, but the hunks
  that matched stay written, those after the failing one included. A step
  whose own file is a `.patch` or `.diff` gets the reply's text as that file.
- On a streamed reply, once the server reports a cut-off finish, a later
  finish word does not change it: the reply stays cut and is never used as
  complete.
- `ract eval replay` of a call that RACT itself stopped reading (the soft
  stop for a very long reply) reports that the call was recorded with
  another finish reason. Nothing else reads that result.
- The cloud presets' default model ids have not been checked against the
  providers with a live call; `docs/PRESET_MODELS.md` marks each one
  unconfirmed with the date it was written.
- The novelty guard judges each step's new files, public names and
  dependencies alone against the budget. The budget is fresh for each run;
  a loop's iterations are runs, so each milestone and each retry starts
  fresh (40 in a loop, 15 otherwise; a positive `novelty_budget` in
  `ract.yaml` wins). No spending is carried from one run to the next.
- A server that sends a reply's content as a list of parts fails the reply
  check in setup and doctor, since planning reads string content only.
- The field tests behind these changes used a cloud model and a small
  local model; a local GP3 server was not tried.

## Not in this release

- RACT has no reasoning-effort ladder, no spend limit or price-cliff guard, no
  unattended-run profile and no cost-per-pass audit. They are planned for the
  next release. What RACT enforces today, and what an instruction file such as
  AGENTS.md can only ask, is in
  [docs/INSTRUCTION_FILES.md](../INSTRUCTION_FILES.md).
- `ract ship report` does not build a bill of materials or a provenance
  statement. Its report says that no build artifacts are collected.
- The third recommended verifier adapter, a vulnerability scanner that reads a
  local database snapshot, is not built.
- `/cost` and the status line show no provider cache hits and no cost
  estimate, because the trace holds no cache counts.
- `ract ship verify` has no `--public-key <file>` option. It uses the operator
  public key set up on this machine.
- Before a tier-2 or tier-3 action RACT records no intent line. If a run stops
  in the middle of a command and is resumed, the step that was in progress is
  reset and runs again, and a command that the grant's allowlist mode lets run
  without asking can run a second time. This is planned for the next release.

## Platforms, licence and the release

- Continuous integration runs the full suite on Linux, macOS and Windows,
  each with Python 3.11 and 3.12. A run on the source before the last fixes
  failed on all three. Every failure is explained. Four were faults in the
  product, each now fixed with a test that failed before the fix; the rest
  were assumptions in the tests about the machine they ran on.
- On macOS with Python 3.12, a stopped turn could keep its run open until
  the read timeout, so the model requests that came after it in the same
  process were refused. The cause, the cancel closing a socket that was
  still being read, is fixed, and a test with a real socket passes on
  Windows and on Linux. It was not reproduced on a Mac.
- The first run of the whole matrix on this release's source is the
  continuous integration run on the public branch. Its release tag check
  needs the tags that only the public repository has.
- The full suite ran here in two shards. On Linux (Ubuntu 24.04, arm64,
  Python 3.12, as a user without admin rights), on commit 7bac9d0a, 13,517
  passed and 5 failed. On Windows ARM64, on commit 80df67f0, 13,457 passed
  and 11 failed. On both, one is the release tag check, which waits for the
  tag, and one is the source digest check, which waits for the lock. The
  others passed when their files were run again alone: on Linux the two
  shards shared one home folder and one memory limit, and on Windows they
  were timing checks under load.
- On Windows ARM64 the semantic index is off: lancedb and pyarrow, which it
  needs, have no wheels there, so they are left out of the install.
- RACT is licensed under the PolyForm Noncommercial License 1.0.0. Commercial
  use needs a separate agreement; see `COMMERCIAL.md`.
- No step of a run, a ship or a session publishes, pushes, tags, deploys or
  merges on its own, and no step of the release checklist does. Any command a
  run runs that does is tier 3, off by default, and runs only under a rule the
  owner signed that names it. A push is asked every time, and through the git
  push tool it also needs a signed approval for that push. `ract release
  create` and the owner's release scripts (`scripts/github_release.py` and
  the older `scripts/release_060.py`) refuse unless a person is at a terminal;
  each script's `--dry-run` publishes nothing and needs none. Programs RACT
  starts on the owner's say, such as the hooks, MCP servers and ship gates
  of a repository the owner trusted, the checks of a `--loop` run, and any
  program a signed rule names, are the repository's or the owner's own
  code: they run with the owner's rights, and RACT does not check what they
  do.
- Nothing in this release needs the owner's signing key. An approval is signed
  where an operator key exists, and an unsigned one is labelled unsigned.

## Upgrade notes

- Traces are new. A run from an earlier version has no trace.
- A resumed run from an earlier version still resumes. It gets a notice that
  there is nothing to compare.
- Adding or changing `ract.ship.yaml` makes the repository untrusted until you
  run `ract trust` again.
- RACT's own ship code never deploys, publishes, pushes, tags or merges. A
  command gate or a repository's adapter runs a program the repository
  names, only with `--allow-commands`, and RACT does not check what it does.
- A hook or MCP server that declares no `permissions` no longer runs. Add a
  declaration to keep it. A notify hook in `.ract/hooks/notify_notes.json`
  that reads Markdown files and runs a program looks like this (a notify
  hook's file is named `notify_<name>.json`, where `<name>` is the `name` inside
  the file):

  ```json
  {"phase": "notify", "name": "notes", "on": "approval.requested",
   "command": ["python", "scripts/notes.py"],
   "permissions": {"read": ["**/*.md"], "executes": true}}
  ```
