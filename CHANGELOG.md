:warning: This file is project documentation, not part of the source code.

# Changelog

All notable changes to RACT (Root Agentic Coding Tool) are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.7.2] - 2026-12-29

RACT v0.7.2 - Evidence and Replay.

A patch release with two security fixes. It adds no command, flag, config key or
file format. Two commands can now exit 1 where they printed an empty brief, a
loop at a terminal in an untrusted repository asks a new question, a loop that
ran without the repository's commands ends with one more line, and a number
field holding `true` or `false` is refused; each is listed under Changed.
Nothing to migrate: see `docs/UPGRADING.md`. The release notes are
`docs/release/RELEASE_NOTES_0.7.2.md`.

### Security

- `ract run --loop`, `ract whisper`, `ract fence inspect`,
  `ract provider health`, `ract router health`, `ract retrieval search` and
  `ract doctor --check-providers` read the repository's settings before the
  folder-trust check. In a repository you had not trusted, `--loop` could
  start its configured MCP server; `--loop`, `whisper` and `fence inspect`
  could run its provider command; and each could send a request to a model or
  search host the repository names. They now decide trust first, for the
  config they read. Affected: 0.6.0, 0.7.0 and 0.7.1. Upgrade, and until then
  avoid these commands in a repository you have not trusted.
- When `ract.yaml`, the user config or another YAML file RACT read did not
  parse, RACT showed the parser's own words. Those words quote the broken line,
  or, when a value was written as an alias (`*...`), a tag (`!...`) or a tag
  handle, the value itself; a value its tag could not convert (`!!int ...`)
  stopped most commands with a traceback that quoted it; and a few commands
  (`ract infer`, `ract coverage status`, `ract config diff`) stopped with a
  traceback that showed the line. A setting RACT could not use did the same: a
  key written in a number field (a provider's `timeout`,
  `coverage_gate.min_percent`, `context_budget_tokens` and others) or in a
  provider's `adapter` field was shown in the error. So a key in that file could
  be shown on the terminal, and `ract run --loop` also wrote it into
  `.ract/loop_report.json` in the project folder. Each such error now names the
  line, column and a fixed description of the problem, or the field, never text
  or a value from the file; one no command caught ends with that line and exit
  code 2, not a traceback; and the loop report's error, reflection and summary
  are redacted before they are written, which hides the key shapes RACT knows
  and the keys it read in that run. Fields that hold a name or a path (a
  provider, a skill, a project, a model, an owner, a repository, a channel, a
  path, a URL) are shown by design, so do not write a key there.

  Tested versions, with a key in `ract.yaml`: on 0.4.1, 0.5.0, 0.5.1, 0.5.2,
  0.6.0, 0.7.0 and 0.7.1, each shape tested showed the key on the terminal: an
  alias, a tag, a tag handle, a merge (`<<: *...`), a value its tag could not
  convert (`!!int ...`) and a key in a provider's `timeout`. The first four also
  wrote it to `.ract/loop_report.json` on each of those versions; the `timeout`
  shape wrote it there on 0.6.0, 0.7.0 and 0.7.1, and the `!!int` shape on none.
  Earlier versions were not all tested.

  If you ran one of these versions on such a file, revoke that key at the
  provider and make a new one: deleting the report does not remove a key already
  shown in terminal scrollback, logs or CI output, so check those too. Then
  delete `.ract/loop_report.json` in that project. In a git repository, `ract
  run` (with or without `--loop`) adds `.ract/` to `.git/info/exclude`, a local
  file git reads, not to `.gitignore`; a folder that is not a git repository, a
  fresh clone or a copy of the project has no such entry, so check `git status`
  before you commit, and do not commit `.ract/`.

By design, `ract mutation run`, `ract coverage --run`, `ract --self-test`, a
loop's test step and a run's verification tests still run the repository's own
tests and scripts, as running them yourself would; see `docs/SECURITY.md`.

### Changed

- In a trusted repository, the loop's planning request now meets the
  repository's before-request and after-request hooks, as every other model
  request does, so a policy hook can refuse it.
- At a terminal, `--loop` in an untrusted repository asks one question for its
  tests and the repository's own commands, and a loop that ran without them
  ends by repeating the `ract trust` hint.
- In a repository not trusted, when the manager provider is the repository's
  own command or a model host only the repository names, `ract whisper` and
  `ract fence inspect` stop with exit 1 and one line naming the `ract trust`
  command to run, instead of an empty brief. With a model on this machine or a
  host you chose, they run as before.
- A model host whose name ends in `.localhost` now needs trust, like any other
  host a repository names; `localhost` and loopback addresses still do not.
- A number field in `ract.yaml` that holds `true` or `false` (a provider's
  `timeout`, `context_budget_tokens` and the like) was read as 1 or 0; it is now
  refused, naming the field. Write the number instead. An empty or `null` number
  field is still read as before where 0.7.1 read it, and is refused, naming the
  field, where 0.7.1 stopped with a traceback or refused it.

## [0.7.1] - 2026-12-26

RACT v0.7.1 - Evidence and Replay.

A patch release. It fixes small faults found after 0.7.0 and changes no
command, flag or file format. Nothing to migrate: see
`docs/UPGRADING.md`. The release notes are
`docs/release/RELEASE_NOTES_0.7.1.md`.

### Fixed

- The provider check in `ract doctor` waits for the provider's own timeout
  from `ract.yaml` (60 seconds when not set) instead of a fixed 15 seconds. An unknown answer is still shown as unknown,
  not as a failure. The provider's model is on its own line.
- The install text leads with the released wheel, because RACT is not on
  PyPI yet. The source install follows. Tests check that the install
  lines say only what works today.
- The advisory review request escapes `&` and `<` in each field, so no field
  can close its tag early.
- An answer step writes no file, so a plan is no longer refused as a cycle
  because of it.
- A resumed run shows the person's own request as the step title, in the plan
  list, the checklist, the step line and the approval line. The model still
  gets the whole action.
- The short `--no-network` help (`ract --help`) and the row in
  `docs/FLAGS.md` said "send nothing over the network". The switch refuses
  every host that is not this machine; a model server on localhost still
  works. The wording now says that.
- Setup's "Next:" line suggests `ract -p --no-stdin --ask ...` when stdin is
  not a terminal, so the suggestion works from a script. At a terminal the
  line is unchanged.
- When setup's chat check gets a reply it cannot count as an answer (reasoning
  text only, or a reply cut off by the check's token limit), the health line
  now reads "the model replied, but ..." and says what the reply was. It used
  to say "the model answered", which suggested an answer had come.
- A reply cut off before any text says plainly what happened.
- `ract report` with no choice says it needs `--last` or `--session <id>`.
- Only real lock contention reads as busy. Other lock faults show their own
  reason on the main run paths; a few rare paths still show the raw error and
  are for the next release. The replay test accepts an honest reset.

### Documentation

- `docs/PRESET_MODELS.md` has a status column for each cloud preset. The
  Anthropic default is unconfirmed: nobody has made a live call for it yet.
  A row whose date is more than 90 days old fails `tests/test_preset_models_doc.py`.
- `docs/FIRST_RUN_TROUBLESHOOTING.md` gives, for each first-run message it
  lists, the one command that moves you on.

## [0.7.0] - 2026-12-14

RACT v0.7.0 - Evidence and Replay.

The record of what the model saw, replay and comparison of runs, ship
gates with outside verifiers, the extension seam and a round of
hardening. The release notes are `docs/release/RELEASE_NOTES_0.7.0.md`.

### Security

- A verb that records consent, or changes what RACT will run or
  allow without asking again, now needs a person at a terminal
  itself: both stdin and stdout must be a terminal, the test
  `ract ship approve` already used, and it is now one shared
  check. Without one the verb prints one plain line, exits 2 and
  changes nothing. A model's command runs with its input closed, so
  this holds however the command is spelled and is the safety net
  under the command matcher, which only reads how a command is
  written. It covers `ract trust` (not `--list` or `--remove`),
  `ract setup --add-provider`, `ract skills install` and
  `install-all`, `ract skills marketplace install`,
  `ract consolidate apply`, `ract promote` (with or without
  `--yolo`; `--drop` only discards), `ract operator-queue answer`
  and `ract intent recompile`. One gate covers the passphrase
  reads and the typed y/N answers of `ract handshakes approve`,
  `ract policy keygen`, `init --guided`, `add-rule` and `sign`,
  `ract trace anchor` and `ract mcp import`, and the repository
  trust prompts of a run, `--loop` and the MCP start: they refuse
  when the run marker is set and when stdin or the stream the
  question is shown on is not a console. The policy-hook and
  tool-pin questions use the same test, a step approval is never
  read with the marker set, and `ract repl` (or bare `ract`)
  refuses to open a session for a command RACT started, so no
  question inside a session reaches one either. `ract promote`
  uses the shared test as well.
  On Windows the null device counts as no terminal. `ract release
  create` joins the guarded verbs, and `ract consolidate apply
  --dry-run` needs no terminal because it changes nothing.
  `ract source-digest --lock`, which rewrites the pinned source
  digest, and `ract consolidate rollback`, which writes backed-up
  files over the project's, need a person at a terminal too. Every
  command a model proposes, and the repository's code RACT starts
  (ship gates, hooks, tool servers), now carries `RACT_RUN_ID`,
  and the terminal test answers no whenever that variable is set,
  so a command that shares the person's console is refused too. A
  person who set the variable by hand is told to unset it. The
  test stops commands a model proposes, and code a model writes,
  only as far as it keeps the run's environment: code under a
  granted runner can still open the console or write the trust
  store directly until an enforcing sandbox exists (Windows has
  none), the same boundary as before. On Windows a model's command
  shares the person's console and can type into it, so a line it
  types can be read as the person's: the terminal test stops
  commands a model proposes while no sandbox exists, but the real
  boundary is the person watching the console, and the planned fix
  is a detached console with an enforcing sandbox. On POSIX the test
  is `isatty` plus the run marker, and a child running as the same
  user can open a pty. Git filters, `textconv` programs and
  credential helpers run without the marker (the git environment
  drops it), and the session's `!` escape refuses a person's own
  `ract trust` because its output is a pipe (it fails closed).
  The per-run consent flags (`--trust-project`,
  `--allow-commands`, `--accept-edits`, `--yolo`,
  `--accept-unverified`) are honoured without a terminal
  by design, for CI, and are stopped only by the command
  classifier. Without a terminal, `ract setup` with an answers file
  refuses a local address that is not a loopback address.
- `--output` joins the flags only a person may choose, and the
  `--output` of `report`, `openapi`, `plan export`, `coverage badge`,
  `auction html-report`, `rot baseline`, `session export`,
  `calibrate` and `repro-manifest`, and `trace to-test --out`, never
  write into `.git` or `.ract`, over the settings, through a hard
  link or to a stream or device name, nor into a place the write
  tools protect (one shared list: `AGENTS.md` and the other agent
  instruction files, the agent configuration folders,
  `.githooks`, `.github`, `.vscode`, `.envrc`,
  `.pre-commit-config.yaml`, `conftest.py`, `pyproject.toml` and
  the like), for a person at a terminal as well. Without a person
  at a terminal they also stay inside the current folder; a person at
  a terminal may name a file anywhere else. `ship report --out` now allows only
  this repository's ship folder in the state folder, writes by a
  temporary file and a rename, and checks the target again before
  writing.
- Every part of an output path is read the way Windows reads it, on every
  system: trailing dots and spaces are dropped, so `AGENTS.md.` and
  `conftest.py ` are refused like the plain names. A colon in any part
  of an output path is refused for a person and for none (on Windows it
  names a stream), and so is a path with a drive letter and no folder
  after it, like `d:x`.
- `ract trace anchor FILE` goes through the same output check, so
  without a person it stays in the current folder and is refused for a
  protected name or a colon.
- `ract docs generate` checks every file it would write against the
  project folder when no person is at a terminal, and one refusal stops
  it before anything is written. A project whose modules include one
  inside a protected folder (such as `.venv` or `.github`) is refused
  whole there; run it yourself at a terminal.
- `ract refactor` and `ract rename` need a new name that is one plain
  identifier (not a keyword, unchanged by compatibility
  normalisation), and without a person at a terminal a refactor that
  would change a protected file is refused and writes nothing.
- `ract coverage badge` checks the badge file with the same output
  check, on the one path it then writes (resolved against the folder of
  the configuration): a configured badge path stays inside the project
  folder and is refused for a protected name.
- The session's approvals use the session's own terminal test (the run
  marker plus a bound reporter, `person_at_terminal`), not the
  console test the passphrase and y/N reads use.
- `ract ship report --out PATH` writes its copy only inside the
  project folder or this repository's own ship folder in the user state
  folder (not its approvals, and not the current folder), and never into
  `.git`, `.ract`, or over `ract.yaml`, `ract.ship.yaml` or `policy.yaml`;
  any other path is refused in plain words with exit 2 before the
  gates run.
- The flags `--out`, `--otel`, `--output-dir`, `--backup-dir`,
  `--catalog` and `--rollback` join the flags only a person may
  choose, since each writes, fetches or restores at a place the
  caller names. Only the command check stops `session backup
  --backup-dir` and `--catalog`: the code does not confine them.
  `trace export --otel` writes only a new local file outside the
  project and RACT's own folders, but is not kept to the current
  folder (`docs generate --output-dir` is confined when no person
  is at a terminal). The reason
  given for `--auto` is corrected: it only asks more, and stays
  in the set so that a model's command is refused instead of
  started to wait for an answer.
- An allow rule that is RACT with no verb (`[ract]`, `[ract, run]`,
  the same through `python -m ract.cli` or a script path) is refused
  when the policy loads, since it would let the model run every verb
  RACT has. A launcher followed only by options and no program
  (`[uv, tool]`, `[uv, --quiet]`, `[python, -B]`,
  `[python, -X, utf8]`, `[coverage, --rcfile=x]`) is refused too.
  Both give a hint that names the fix.
- A single word that holds a space or a quote (`go test -exec "ract
  trust"`, `wsl "ract trust"`) is not split by the matcher. Such a
  command is stopped by the terminal test above, not by the matcher,
  and only for the verbs that test guards.
- The trust list for `ract.ship.yaml` now shows what the manifest
  does: each gate with its phase and "blocking" or "not blocking",
  a count of the gates that cannot fail a check, and the argv of
  every command gate, repository adapter, and coverage or mutation
  command that ract.yaml enables. A manifest that cannot be loaded
  is shown as not readable. The lines are escaped and fit 40
  columns, and words with a space or a quote are shown in double
  quotes. A manifest with more than 40 gates, or an argv over 240
  characters, is refused instead of being cut. The trust digest
  is unchanged, so earlier trust records stay valid.
- A command the model proposes is refused when any word of it
  names `ract` and any later word is a step only a person takes,
  whatever words stand between them. The check reads the command's
  separate words, not its shape, so it does not depend on which wrapper,
  launcher or option comes between (`env`, `nohup`, `uv run`,
  `coverage run`, `dotenv run`, `pdm run`, `conda run`, `npx`,
  `python -m cProfile`, a `py` launcher tag such as
  `-3.12-arm64`, a runner option or its value). A word names
  `ract` after quotes, case, the folder, a suffix (`.exe`,
  `.cmd`, `.bat`, `.com`, `.py`, `.whl`, `.zip`, `.tar.gz`,
  `.git`) and a version, extras or marker (`ract@1.0`,
  `ract==0.7`, `ract[x]`) are taken off; `ract.cli`,
  `ract.__main__`, and a URL, path, wheel, archive or `git+`
  spec that ends in that name count too. The later words that
  refuse the command are the verbs `trust`, `release`, `policy`,
  `handshakes`, `intent`, `operator-queue`, `config` and
  `provider`, the word `approve` after `ship`, and the flags a
  person alone chooses: `--trust-project`, `--allow-commands`,
  `--yolo`, `--auto`, `--accept-unverified`,
  `--accept-version-change`, `--accept-edits`, `--allow-network`,
  `--allow-debt`, `--allow-load-bearing`,
  `--allow-novelty-overrun`, `--force`, `--no-anonymize`,
  `--guided`, `--prune-step-branches`, `--drop`, `--apply`,
  `--answers`, `--add-provider`, `--reconfigure`,
  `--init-provider`, `--lock`, `--rotate`, `--out`, `--otel`,
  `--output-dir`, `--backup-dir`, `--catalog` and `--rollback`.
  A script path that starts RACT (`ract-script`, `ract/cli.py`, `ract/__main__.py`)
  counts as `ract`. A flag with an equals sign
  and a value, or the start of one that the parser would take, is
  refused too. The flags are one list in the code, and
  a test walks every parser and fails when a flag that trusts,
  allows, skips an approval or works only in a terminal is not
  in it. The py launcher tags `-3`, `-3.12`, `-3-64`,
  `-3.12-arm64`, `-V:Company/Tag` and the others are read as
  tags, and `pypy`, `pypy3`, `pyw`, `pythonw` and `pythonw3` are
  read as interpreters. A repository's allow rule cannot lift
  the refusal. A very long command is read in one pass.
- An allow rule that names only a program that starts any other
  program is refused when the policy loads: an interpreter, a
  shell, a launcher or a runner alone (`python`, `uv`, `npx`,
  `coverage`, `dotenv`, `pdm`, `conda`, `tox` and the like), or a
  launcher followed only by its own run word (`uv run`,
  `coverage run`, `dotenv run`, `pdm run`, `conda run`,
  `npm exec`, `pnpm dlx`), or `python -m` with a module that runs
  code (`cProfile`, `runpy`, `timeit`, `pip`). A rule that names
  a fixed module or program, such as `python -m pytest`,
  `coverage run -m pytest` or `dotenv run -- pytest`, still
  loads. A signed grant that holds a rule now judged too broad
  (a bare `make`, `tox`, `npm`, `coverage run`, `python3.12` and
  the like) stops loading as invalid, with the line, the rule and
  the reason; change the rule to name what it runs, for example
  `[make, test]` or `[poetry, run, pytest]`, and sign again. The
  hint fits the head.
- The request context no longer sends git-ignored files or
  credentials files. In a git repository git lists the
  files (`git ls-files --cached --others
  --exclude-standard`); outside git the folder is walked,
  and links and junctions are never followed. A file whose
  identity changed after it was listed is not read. Every
  name the `/rewind` snapshot's secret rule covers is left
  out; `secrets.py` and other source are still sent. If
  git cannot list the files in a repository, the walk is
  used with the same rules and a note says once that
  `.gitignore` was not applied; a git timeout is
  remembered and later requests walk at once. When the
  enclosing repository ignores the project folder, no file
  is sent and a note says so once. Ignored folders match
  in any letter case, and they and the `src` and `tests`
  ranking read the path inside the project, so a project
  under a folder named `_BUILD`, `.venv`, `node_modules`
  or `src` keeps its context. On Windows a path with a
  part of 8.3 short-name shape is not sent. Keyword
  retrieval lists files the same way: git lists them in a
  repository, so a git-ignored file is never offered, links
  are not followed, and the secret rule below applies; its
  note that `.gitignore` was not applied is printed on each
  search.
- New secret-shaped names: `*api_key`, `*apikey`,
  `*secret_key`, `*private_key` and `*access_token`, each
  with `.txt`, `.json`, `.yaml`, `.yml`, `.toml`, `.ini`
  or `.env`. The read and write tools refuse them, git
  staging refuses them, and step worktrees and `/rewind`
  snapshots leave them out. Edit such a file yourself.
- One secret rule decides what a `/rewind` snapshot never
  copies and what the request context and keyword retrieval
  never send. It names secret-shaped files; the folders
  `.ssh`, `.aws`, `.gnupg`, `.docker`, `.kube`, `.azure` and
  `.config/gcloud`; `credentials`, `credentials.json`,
  `.npmrc`, `.htpasswd`, `.pgpass`, `kubeconfig`,
  `ract.yaml`, `ract.yml`, `.yarnrc`, `.yarnrc.*`,
  `*.tfvars`, `*.tfvars.json`, `*.tfstate`,
  `*.tfstate.backup`, `*.ovpn`, `*.p8`, `secrets.json` (and
  `.yaml`, `.yml`, `.toml`, `.ini`, `.env`, `.txt`),
  `*service*account*key*.json`,
  `*service*account*cred*.json`, `deploy_key`,
  `*private_key`, `*secret_key`, `*api_key`, `*ssh_key`,
  `local.settings.json`, `kubeconfig.*`, `*.kubeconfig`,
  `*service?account.json`, `*serviceaccount.json`,
  `*firebase-adminsdk*.json`, `client_secret*.json`,
  `*accesskeys.csv`, `*credentials.csv`, the OpenSSH
  private key names (`id_rsa`, `id_dsa`, `id_ecdsa`,
  `id_ed25519`, `id_ecdsa_sk`, `id_ed25519_sk`, `id_xmss`)
  with any extension and a bare `identity`, the data files
  (`.txt`, `.json`, `.yaml`, `.yml`, `.toml`, `.ini` or
  `.env`) named `credentials`, `credentials.*`,
  `credentials-*`, `credentials_*`, `*_credentials`,
  `*-credentials`, `secrets`, `secrets.*`, `secrets-*`,
  `secrets_*`, `secret`, `.secrets`, `*.secret`, `key`,
  `keyfile`, `sa-key`, `sa_key`, `*-sa-key`, `*_sa_key`,
  `*apikey`, `*api-key`, `*secret-key`, `*private-key`,
  `*access_key`, `*access-key`, `*api_keys`, `*api-keys`,
  `*access_keys`, `*secret_keys`, `*private_keys`,
  `token`, `auth`, `*access_token`, `*access-token`,
  `*auth_token`, `*auth-token`, `*refresh_token`,
  `*refresh-token`, `*api_token`, `*api-token`,
  `*bot_token`, `*bot-token`, `*id_token`, `*id-token`,
  `password`, `passwords`, `*_password`, `*-password`,
  `*_passwords` or `*-passwords`, the `.txt` and `.env`
  files named `*_key`, `*-key`, `*_token` or `*-token`
  (not `*public_key` or `*public-key`), and every data
  file in a folder named `secrets`, each name also with
  `.bak`. Source files with those names (`token.py`,
  `credentials.py`) and ordinary data such as
  `sort_key.json`, `public_key.json` or
  `design_token.json` are not named.
- Each tool now carries labels: `read_private`,
  `read_external`, `write_external` (an MCP tool or a tool
  with no labels carries all three). Once external content
  enters a session (a fetched page, a search reply, an MCP
  server's answer, a networked command's output), every
  action labelled `write_external` (commands, `git_push`,
  `web_fetch`, MCP tools) asks the person every time, with a
  line saying why; no allow rule, session answer, step
  approval or `--yolo` covers it, and nobody to answer is a
  recorded denial. The flag lasts for the RACT process,
  nothing clears it, and the session record keeps it, so a
  resume holds it again. Once it is set, the loop's own test
  run and lint and type check do not run. A fetch no longer
  offers a "for this session" answer. A command whose rule
  says network off, where that is not enforced, does not set
  it. Decisions are recorded as
  `policy.decided` with rule `external_content`. See
  TIER3.md.

- `ract trace verify` walks the whole hash chain from
  GENESIS on every verify. The `<run>.verify.json` checkpoint
  is only an extra tail cross-check; it no longer lets a
  verify re-check only the events after it, so an edit
  further back (with or without a checkpoint copied back over
  it) is `TAMPERED` and never `VALID` with exit 0. `--cold`
  skips the cross-check. `ract verify --run` already walked
  the whole chain. `trace.incremental_verify_resumed` is no
  longer emitted; it stays registered.

- Three ship routes run a command a repository chose: a
  command gate in `ract.ship.yaml` (`kind: command`, an argv
  list; a shell string is refused when the manifest loads),
  the `coverage` and `mutation` gates
  (`coverage_gate.command` and `mutation_gate.command` in
  `ract.yaml`), and an adapter gate whose definition is the
  repository's own (`.ract/verifiers/*.yaml`). Each starts
  only when `--allow-commands` was given for that `ract ship
  check` or `ract ship report`, never while the network is
  off (`--no-network` or `RACT_NO_NETWORK`), whatever
  network claim a repository adapter makes, and never under
  `sandbox.strict`. Otherwise the gate is `not_run` with the
  reason, and a blocking `not_run` fails the check. A
  command gate or a coverage or mutation command runs in the
  project with the scrubbed sandbox environment, a
  five-minute limit and a 1 MiB output cap; a non-zero exit
  fails the gate with the exit code in the note, and the
  output is cleaned and capped before anything is shown.
  Only the value True allows, the default of the ship
  functions is no, and outside a check, or in a thread the
  check did not start, nothing starts. Built-in adapters are
  unchanged. `ract doctor --adapters --allow-commands` follows
  the same rule for a repository adapter's version probe: it
  starts the tool only for exactly True and never while the
  network is off, and the row says so.

### Added

- `ract ship init` writes a starter `ract.ship.yaml` of the built-in
  gates that need no outside tool, each with a comment saying what
  it checks. It never writes over a file, folder or link at that
  name, refuses a project folder that is a link, and never marks
  the file trusted: it prints how to review and trust it, then
  to run `ract ship check`. `--json` prints one document.
- An optional advisory reviewer (`advisory_reviewer:` in
  `ract.yaml`, off by default). When it is turned on, each
  plan, step, file-change, tier-2 and tier-3 question a
  person is about to answer first sends the named provider
  slot its fixed instructions, the user's message and the
  proposed action, masked, and nothing else. Its reply must
  be exactly `{"flag", "reason"}`; a flag adds one line
  beside the question, and any other reply, an error or a
  timeout adds a line saying the request could not be
  reviewed. A Ctrl-C during the review is recorded as a
  failed review and then acts as an ordinary Ctrl-C. The
  question is always asked and only the person's answer
  counts; the reviewer never approves, removes a question or
  changes a tier. It is skipped with a note when the network
  is off, when the user configuration says
  `advisory_reviewer: disabled` or cannot be read, or for a
  slot on this machine unless `local_model: true` is set.
  Each verdict given while the run's trace is open is
  recorded as `approval.reviewed`. The
  docs say such reviewers miss about one in six real
  overeager actions in published measurements.
- The agent loops mask stale tool outputs and compact the
  conversation near the model's window, when the window is
  known and the run keeps a trace. At the edit budget's
  `input_target / input_max` share of the window (two thirds
  by default) of the reported input tokens, each older tool
  result over 1 KiB (not among the last two, not refused and
  not RACT's own) is kept in the run's offload store and
  replaced by a placeholder with its call id, the action as
  shown and a handle, which `read_masked` reads again (a
  handle this loop issued, never a path, bounded and
  scanned). If there was nothing to mask, or the next report
  is still past that share, a model's summary in four checked
  sections replaces the conversation between the task and the
  last reply, inside a data region fenced by a nonce on both
  lines with every line behind `| `, after RACT's own copies of
  the system message, the task, the plan, an index of the files
  the tool calls touched and the denied actions; the last reply
  and its tool results are kept as they were. It is tried once
  per crossing, never while RACT's own request waits, and a
  loop at the hard edge of the window after it stops, recorded
  as `loop.stopped` with reason `context_filled`. A new
  `pre-compact` hook
  phase can veto it; a failing hook vetoes. New events
  `context.masked` and `context.compacted` carry keyed digests
  (the output, the replaced conversation and the summary),
  never the text; the summary request is recorded with the
  purpose `compaction`, and `ract trace inspect` notes these
  events (a repeated note once, at most 32) with whether the
  system message changed, and leaves the summary request out
  of its prefix comparison.

- Three documents written from real runs: `docs/TRACE.md`
  (where a run's trace, kept bodies and replies, verify
  checkpoint and item key are kept, how a run names itself
  when it ends, what each command reads and writes,
  `ract verify --run` and `ract doctor`'s runs report),
  `docs/SHIP.md` (the manifest, what each built-in gate
  checks, the four words, every reason a gate says
  `not_run`, the report, approval and verify, and what a
  pass means, with the `not_run` notes `sandbox.strict`
  and an unusable user configuration give), and a
  step-by-step walk-through in docs/ux of `ract trace
  inspect` and `ract eval compare` on two runs, with a body
  changed on purpose. Their output samples are copied from
  captures of real runs against the test server at 60
  columns, and every sentence in them that says something
  does not happen names the test that checks it.
  `docs/TRACE.md` also says where the snapshots `/rewind`
  reads are kept. The documents say, and tests check, that
  `ract trace inspect`, `ract eval compare`, `ract trace
  replay`, `ract trace diff`, `ract trace fork` and plain
  `ract doctor` change no file, `ract verify
  --run` and `ract trace verify` add only the `.verify.json`
  checkpoint, `ract eval replay` adds only its own trace and
  its copy of the bodies and replies, and none of them opens
  a socket.
- `ract eval replay <run> [--json]` builds a recorded run's
  completion requests again with the current provider code
  (from the messages, temperature, output cap, streaming
  choice and reasoning effort of each kept body, through the
  matching provider of the current `ract.yaml`, with no wait
  between retries) and answers each one with the reply the
  run kept, matched by its request digest made as at record
  time. Nothing is sent to a model: the provider's HTTP
  client is replaced by one with no network code and the
  offline switch is on. The first request not in the
  recording, a recorded request the current code does not
  ask, or a reply it reads differently is a divergence named
  by its request number and step, in RACT's own words and
  never with a reply's text (exit 1); a run with no kept
  bodies or replies, a plain digest in a keyed run, a
  missing item key, a kept file that does not match the
  trace, a `ract.yaml` whose providers cannot be built, or a
  trace that cannot be read whole is refused (exit 2). The
  planner, the steps and the tools do not run. The replay
  writes a run trace of its own, with start and end events,
  and prints the `ract eval compare` command for the pair. A
  run that keeps its request bodies now keeps each reply
  too, masked as a kept body is, with its HTTP status, the
  wait its `Retry-After` header asked for, and a keyed digest
  under the run's item key of the run id, the request event
  it answers, its status, failure, asked wait and the
  trace's digest of its text, so none of them can change and
  the file cannot be moved to another request or run; it is
  named by the id of the request event it answers. A replay
  serves the asked wait again and sleeps for none, and reads
  a stream as the harness does, stopping at its first error.
- `ract eval compare <run_a> <run_b>` prints two runs side
  by side: tool calls, requests by purpose, tokens in and
  out, gate denials, halt cause, step verdicts,
  verification and wall time. Under the table it gives
  each run's replay checklist result with its count of
  `fail` and `unavailable` lines, names each failing
  check, and ends with a result line. It exits 1 when
  either run has a `fail` line and names that run, 2 when
  a run cannot be read, and 0 otherwise; `unavailable` is
  never counted as a pass and never makes it exit 1. A run
  is found as the trace verbs find it and is read through
  the same bounded loader as `ract trace inspect`. The
  screen fits 80, 60 and 40 columns and is plain under
  `NO_COLOR` and in a pipe. `--json` prints one
  `ract.eval.compare/1` document. Tool calls include a call
  that ran without the tool gate; gate denials include the
  sandbox refusing to enter a step (`sandbox.denied`), and
  not a rejected
  handshake. A run with no end event shows `not finished`,
  with a note that `ract trace anchor` and `ract trace
  verify --anchor` catch a trace cut short. The replay
  checklist now names a kept request body by the request's
  number ("request 3 does not match its record", or "its
  kept body could not be read") and never shows the body's
  file name, and it fails the gate check when a tool ran
  without the tool gate (`tool.invocation.bypassed`).
- `sandbox.strict: true` in the user configuration runs a
  tier-3 command only inside an enforcing backend whose
  self-test passed. When the sandbox cannot start the command
  is refused before you are asked and nothing runs; a command
  that fails inside the sandbox is never run again outside
  it. Where no enforcing backend exists (Windows, macOS)
  every tier-3 command is refused and the reports say so.
  Routes with no sandboxed path never run with strict on:
  the loop's test run (the loop then never finishes done,
  a test milestone stays unverified and the summary says
  the tests did not run), the loop's lint and type check,
  the harness's mutation and coverage gates, every process
  `ract ship` starts (command, coverage, mutation and
  adapter gates) and `ract --self-test`. A user file that
  cannot be used stops these routes too, with the reason.
  Hooks, MCP servers, the provider command and language
  servers are trust items and still run unconfined; an
  unconfined hook could change the user configuration. The
  loop's lint and type check now always runs its tools with
  `-I`, so a project `ruff.py` is not what runs. With strict
  on the path jail also refuses
  tool writes to the instruction files RACT and other
  coding agents read (`ract.md`, `AGENTS.md` and the others
  docs/SECURITY.md lists) and to the prompts folder. Absent or false, nothing changes; only a
  plain `true` or `false` in the parsed YAML is taken, and
  any other value or a key given twice in the user file
  refuses tier 3 with a plain message naming the line. The
  release approval setting and the operator key pin read
  the user file the same way, and `ract policy keygen`
  refuses to rewrite one that does not parse. The path jail
  now refuses the
  configuration folders of coding agents (the list is in
  docs/SECURITY.md) for every write route, not only the
  write tools. `ract doctor --extensions` and `ract doctor
  --egress` end with what this platform enforces (native
  Windows the weakest; WSL2 or a container the real route)
  and the strict setting; `ract doctor --sandbox` shows the
  setting too.

- Before each turn that can write, RACT snapshots the whole
  working tree into a content store in the user state folder,
  keyed per project (a `--loop` run: its first iteration). It
  never commits, adds a ref or touches the repository's index
  or stash. `/rewind` puts back the code, the conversation
  (this session's record and memory arena) or both as a
  snapshot holds them, including files a shell command
  changed, and removes files made since. A snapshot never
  copies files git ignores, links, files over 8 MiB, any `.git`
  or `.ract` folder at any depth, or anything the secret
  rule (under Security) names. A rewind removes only files a snapshot would list and never
  writes into those folders or secret files. Before it writes,
  a rewind checks every copy and snapshots the tree as it is
  now; if either fails nothing is changed. Just before each
  write or removal it checks the file still matches that
  snapshot's copy; any other file is kept and named. It asks for a yes at a
  terminal, and without one it is refused unless `--yes`, a
  number and a scope are given. The turn's request is shown
  whole and sent again only on a yes at a terminal, never when
  part of it was masked or cut. A tree over 256 MiB or 20000
  files is not snapshotted, and the turn says so. In a session the
  event `checkpoint.created` records each snapshot with counts
  and paths, never a digest. The snapshot runs beside the
  turn, so the first model request does not wait for it unless
  a before-request hook runs, the provider is the internal
  command, or the repository's stdio MCP servers are started
  (their tool listing runs before the first request). These wait for it first: a tool that can write or
  run a command, an MCP tool call, every hook, the internal
  provider command, the coverage and mutation gates, every
  write RACT makes into the tree, and the session record,
  memory arena and project document saved at the end of the
  turn. The conversation it keeps is read when the turn
  starts. A turn stopped during the wait writes nothing, and
  its snapshot stops too. At the prompt, `!` commands,
  `/review`, `/undo` and `/redo` wait for a stopped turn's
  snapshot to end.
- `ract trace anchor <run_id> <file>` checks a run's whole
  hash chain and writes its head to a new file you name: the
  run id, the hash of the last event, the event count, the
  time in UTC and the key id. It is signed with the operator
  key when one exists; without one it is written unsigned
  and says so. A key that cannot be unlocked at a terminal
  writes nothing. An existing file is never replaced, and a
  trace whose chain does not hold is not anchored. The
  record holds no payload, prompt or secret, and RACT never
  sends it anywhere: copying it off the machine is your
  step. `ract trace verify <run_id> --anchor <file>` reads
  the record as untrusted input and exits 2 when the trace
  was cut short, rewritten or deleted since. It exits 1 when
  the record is refused or names another run, when it is
  unsigned while an operator key is pinned (its count and
  head are still checked), when the user config cannot be
  read or its pin is damaged, and when its signature is by
  another key or does not hold. With no key
  pinned, a signed record's count and head are still
  checked, the output says the signature was not checked,
  and it exits 1; an unsigned record with no key pinned
  exits 0 when its count and head hold. Events added after the anchored head are not
  covered. `ract trace anchor` warns when the signing key is
  not the pinned one or no key is pinned. `/trace verify`
  takes `--anchor` in plan mode. The event envelope is
  unchanged and old logs verify as before.
- The write tools refuse any path in RACT's user state
  folder (run traces, keys, the trust store, approvals, the
  egress ledger) and in its user config folder (the
  operator key, its pin, your user rules), also when the
  workspace holds that folder (a project at the home
  folder). A command that runs code is still not confined
  on a machine without an enforcing sandbox; the hash chain
  and the anchor are what show a trace changed that way.
- `ract trace export <run> --otel <file>` writes a run's
  model requests and tool calls to a local file in the OTLP
  JSON form, with the OTLP generative-model attributes: model,
  provider, input and output tokens (only when the provider
  reported them), finish reason and tool name. Nothing else
  from the trace is written: no digest, no key id, no tool
  argument, no body reference, no prompt text, and no switch
  adds prompt bodies. It opens no connection and exports only
  a trace whose hash chain holds. It writes a new file only:
  it refuses the trace it reads, a file that already exists
  (remove it first; there is no flag to replace one), a
  folder that does not exist (it is not made), a path inside
  the runs root, the user state folder, the user config
  folder or the workspace, a network share, a device or long
  path, a NUL character, a colon after the drive (an NTFS
  data stream), a reserved device name and a path
  relative to a drive or to the root of a drive, each with
  its own reason. The attribute values go through the egress
  secret scan, and control characters in every text are
  replaced. The trace id is random for each export, not the
  run id. A value it leaves out, a redaction and a dropped
  torn last line are named on stderr, and a trace whose last
  event is not a run end is said to be maybe cut. A prefix of
  a run cut cleanly at an event boundary still verifies, and
  without an anchor (a head hash kept elsewhere) it is not
  detected as a prefix.

- Plan mode is held by the tool gate, in the REPL's own
  process. While a REPL turn runs in plan mode, `run_tool`
  lets read tools run and lets a write run only to `.md`
  files directly in the project's `plans` folder; any other
  write and any command is denied, with a `policy.decided`
  deny from the `plan_mode` layer. In plan mode the REPL runs
  only listed session commands and listed read-only verbs,
  each verb with an exact list of flags (`doctor` with
  none), and no `!` command. The plan of a plan mode turn is written to
  `plans/<name>.md`, named by a hash over every field of
  every step, the intent and the profile, and shows each of
  them; it is a file that survives compaction and is not
  given to a step as project context. `/approve <name>` at a
  terminal checks that the file is the plan planned here,
  records the approval, switches to `default` mode and runs
  exactly that plan without asking the plan question again.
  Leaving plan mode with `/mode` or `/set dry-run off` is
  refused without a terminal.
- `ract sketch "<description>"` makes a change as a sketch.
  It runs one turn with the purpose and checks of a new
  built-in `sketch` playbook added to the description; the
  playbook's roles are not routed yet. The steps run in their
  own worktrees as in any run, but the change is held: it is
  not reviewed or applied, the operator's files are not
  touched, the commit is kept under `refs/ract/held/<id>`,
  and the change is listed in the user state folder with the
  label `unverified`, which the `unverified` ship gate reads.
  Each held step that changed something says so with a
  `notice` event. Without a
  terminal it is refused unless `--yolo` is given, and a run
  that cannot use step worktrees (no git repository, or
  `substrate_loop: false`) is refused before it writes. An
  answer step in a sketch does not see the held change.
- `ract promote <id>` takes the gates of the project's own
  `ract.ship.yaml`, read from the live project and trusted.
  It refuses (exit 1) when a file the held change touches is
  no longer as it was at the change's base, so a change is
  never applied onto a different version of its files; an
  edit to another file does not block it. It runs the
  built-in gates on a full local clone of the repository,
  made for each promote with
  `git clone --no-local --no-hardlinks` and removed after,
  which may be slow on a large repository. The clone's
  remote is removed, so it has no link back to the live
  `.git`, and the git calls that make, fetch, check out and
  clean it run without the user's or the system's git
  configuration and with LFS smudging off, so a held
  `.gitattributes` cannot start a filter driver while it is
  made. The gates' own listing of tracked files on the clone
  runs git with the user's configuration, as RACT's other
  git calls do. The gates run once on the held change and once on
  its base. A finding counts unless the base has the same
  finding (the same id, severity, category, evidence and
  every other field), and a gate that newly fails or newly
  does not run counts. A held change is not run before
  review: command gates, repository adapter gates and the
  coverage and mutation gates are not run, which leaves the
  change unverified. The `unverified` gate is left out and
  named, since the change being promoted is a held one. A
  change that edits `ract.yaml` or `ract.ship.yaml` at the
  top of the repository, or a `.gitattributes` file
  anywhere, runs no gate and stays unverified,
  since those choose what runs. When every blocking gate passes, the change goes
  through the per-hunk review and the digest-checked apply
  of a normal run; `--yolo` skips the review, never the
  gates. The gates judge the whole change: when the review
  keeps only part of it, that part is not gated on its own,
  the screen says so, and the record keeps each hunk's
  answer. When the review keeps nothing, or nothing can be
  applied, the change stays held (exit 1). Without a person
  at a terminal it is refused, with or without `--yolo`;
  `--yolo` skips only the per-hunk review. A change
  whose blocking gates did not pass is applied only with
  `--accept-unverified --reason "<text>"`, by a person at a
  terminal; this is refused headless and under `--yolo`
  (exit 3), needs a reason (exit 2), and is recorded in
  `promotions.jsonl` in the state folder before anything is
  applied. A promote claims the held change under a lock
  first, so two promotes of one change cannot both go
  through. `ract promote <id> --drop` removes a held change,
  its ref and any claim on it, records `dropped` in
  `promotions.jsonl`, and applies nothing; it works without
  a terminal. The `unverified` gate's hint names both
  commands. The provenance sidecars do not carry the
  `unverified` label.
- `ract release create` can require an approved ship report.
  `ract release create` publishes a release to the hosting
  service when a person runs it; this check is opt-in and
  off by default. The
  setting is `release.require_approval`, read from the loaded
  project's `ract.yaml` and from the user's own `config.yaml`;
  it is on when either says `true`, so a project can turn it on
  but never off. When it is on, the command runs the
  `ract ship verify --require-approval` check on the newest
  ship report of the project whose `ract.yaml` was loaded,
  against its HEAD, and stops before any call to the hosting
  service unless the
  report holds and has a signed approval that verifies. It
  exits 2 with no readable report or when the check itself
  fails, 1 when the report does not hold (stale, changed,
  made from a dirty tree, or with a blocking gate that did
  not pass), and 3 without a signed approval that verifies;
  each refusal gives a cause, and the exit 1 refusal names a
  blocking gate that did not pass when that is the cause. A
  bad value in either file, or a
  `--config` that loads another file while the current
  folder's project turns the check on, stops it with exit 2.
  Right before the release is sent the tree is checked again,
  and a moved HEAD or any changed or added file stops it with
  exit 1. The release is sent with `target_commitish` set to
  the checked commit, and a tag that already names another
  commit, in the repository or on the hosting service (read
  through the same client), stops it with exit 1; a failed read stops it
  with exit 2. The approval covers the commit and the report,
  not the asset files. The user setting is the control and the
  project setting is advisory; the user setting is read from
  the folder the environment names, and RACT trusts its
  environment. The approval check makes no network call, and
  nothing runs `git push` or `git tag`; `ract release list` is
  not checked.

- `ract mcp serve`: a read-only evidence server over stdio for the MCP
  revision `2026-07-28`. An `initialize` request that names any
  `protocolVersion` is answered with the earlier revision `2025-11-25`, and `ping` is
  answered. It has three
  tools: `ract_ship_status` (the newest ship report: digest, commit,
  gates; HEAD and approval are not checked), `ract_trace_inspect` and
  `ract_trace_verify` (one run's trace, found by run id in the state
  folder). No link or junction is followed to a trace or a report.
  Messages are capped at 1 MiB and 64 levels, measured in one linear
  pass; batches, bad ids, numbers that are not finite, unknown methods
  and a request that names another revision in its metadata are refused; notifications and client responses
  get no reply. Arguments meet a strict schema and a run id is never a
  path. Answers are escaped and capped (300 characters a string, 60 a
  key, 200 items a list or object, 8 MiB a reply), tool calls are
  limited to 30 in 10 seconds, and stderr to 20 lines of a kind before
  the rest are counted. No tool writes, starts a process or opens a
  socket. `ract mcp config --target <editor>` (one of the three editors
  `ract mcp --help` lists) prints the block that starts it, with absolute paths, and writes nothing. See
  docs/MCP_CONFORMANCE.md.
- `ract mcp import --from <file>`: reads one editor MCP file
  (`mcpServers` or `servers`, the formats `ract mcp config`
  prints) and prints its entries as a diff against `mcp_servers`
  in ract.yaml. The file is read capped at 64 KiB, a link is
  refused, it is parsed in the bounded child, and a name given
  twice refuses it. An entry is refused when it uses `${...}` (except
  an env value that is exactly `${NAME}` for its own key, which is
  imported as a declared env name), has a key or type RACT does not read, is an sse server whose
  address is not http or https with a host, or fails the
  `mcp_servers` check. It refuses values that look like secrets
  by name or by pattern; it cannot catch every secret. The name
  rule reads word segments, so `TOKENIZERS_PARALLELISM` or
  `SESSION_DIR` imports and `PGPASSWORD` does not. The diff masks
  secrets already in ract.yaml by the same name rule and by
  pattern, and shows the exact blocks before the last question.
  Nothing is written without a person at a terminal; headless it exits 1 and says why. Replacing a
  server needs its name typed. A minimal `permissions`
  declaration is written only on a yes; without one the server
  is not started. The rest of ract.yaml keeps its bytes, or
  nothing is written. The new servers are untrusted until
  `ract trust`. A server, env or declared name that ends in a
  newline is now refused in ract.yaml too.
- Protected files and a locked check. Paths are judged the way the file system reads them (links,
  `.`, `..`, repeated slashes and, on Windows, trailing dots and spaces folded). Changing, moving or
  deleting a test file that exists is tier 2, and so is any write to CI configuration (the
  workflow folders and files of the common CI services, listed in docs/SECURITY.md), to runner
  and build configuration even when new (`conftest.py`, `pytest.ini`, `tox.ini`, `setup.cfg`,
  `pyproject.toml`, `package.json`, the test runner configs of the common JavaScript runners,
  `Makefile`) or to RACT's own configuration. It asks in every
  file-change mode, auto-accept included, whatever made the change: a write tool, the step's reply,
  or a command the step ran (judged from the files' contents, not the route); nobody to answer
  refuses it as a denial. Creating a new test file stays an ordinary write. A step that works through
  the tools and changes files outside its declared target fails, naming them, and nothing is
  applied; a run whose changes RACT cannot tell fails the step, and so does a process that is
  still running after RACT stops the whole Job Object or process group of a model command. At the
  end of every step that worked through the tools, the step's acceptance is the harness's own run
  of the grant's test rule, and it decides: a failure fails the step and nothing is applied; a
  check that did not run, or a test rule that collects no tests, leaves the step unverified with a
  `check.not_run` event. It runs in a copy of the step's result, with read-only files, outside the
  tools' folder, with the project's dependency folders (under their own
  larger limit) and a fresh git repository of its own (one commit, fixed identity, hooks off, no
  remote, no `.env*`, `*.pem` or `*.key` in the commit), recorded as a `check.copied` trace event;
  without the copy it is not run, never a pass. `verify.held_out` in `ract.yaml` lists checks the
  model is never shown: they must be untracked and ignored by git (the run refuses otherwise), so
  no step worktree holds them; the copy always refills them from the project; the read, write,
  test and verifier tools and the context files leave them out in any spelling (the read and
  write tools also through a hard link), and output lines that name them are left out. Bad verify settings stop the run with the reason.
- Each request RACT sends to an MCP server in a run is in its trace:
  `mcp.server.call` for a usable answer, `mcp.server.failed` with a
  reason code RACT writes (never the server's words) for anything else,
  and `mcp.server.started` for each stdio server process RACT starts.
  The events carry the server's name, the transport, the method, the
  tool's name (escaped and cut), the request id, the size of the
  reply, the outcome and the time taken; never the arguments, a digest
  of them, or the result. A call the trace cannot record is denied,
  with words that say whether it had reached the server, and a server
  whose tool listing cannot be recorded is left out of the tools
  offered. HTTP requests are also in the egress ledger as kind `mcp`;
  a stdio server is a local process and has no ledger record.
  Older traces verify unchanged.
- The MCP client follows the revision `2026-07-28`, and
  docs/MCP_CONFORMANCE.md says what it supports, refuses and does not
  implement. Every request carries the per-request metadata and HTTP
  headers that revision asks for and offers the server no client
  capability; replies are capped at 8 MiB and matched to their request.
  A server's request for input is refused (a form field that asks for a
  password, key or token is named as forbidden), no redirect is
  followed, no address a server names is fetched, a cookie a server sets
  is never sent back, and configured credentials go only to their own
  server. Every MCP tool call needs a person's yes: the step approval,
  `--yolo`, or, in a run with no step approval, a question at a real
  terminal showing the tool name and the whole arguments; where nobody
  can be asked it is refused. A tool is offered to the model and
  callable only while its definition (name, description, input schema
  and annotations) is one you approved at a terminal: the first listing
  is shown in full, a changed or new tool as a diff, every character
  escaped. `a` approves and `s` skips for the rest of the process; any
  other answer skips this time only. Approvals are kept in the user
  state folder per trust record, so a repository cannot approve its
  own, and each decision is recorded as
  `mcp.tool_definitions.decided`. A planning prompt that is not RACT's
  own and the skill `ract.yaml` names are trust items covering their
  bytes.

- A claim that the tests pass, lint is clean or the build works needs a receipt: a passing run
  of the same kind that the harness itself made after the last change, in the step's checked
  copy. A run the model asked for is never a receipt. Each command record keeps
  when it started (UTC), the files it changed, and for a test run the passed, failed and skipped
  counts (for display; the verdict reads the exit code). A file a command changes counts as a
  change after it. The claims in
  every step summary (also the unshown summary of a step that writes one file) and in the turn's
  answer are checked; one without a receipt is shown as "not verified" with the reason and recorded
  as a `claim.unverified` event; a passing run of another kind does not clear it. When a claim
  has no receipt, the harness runs the grant's rule for that kind itself, asked like any tier-3
  run and never without the grant; that run, not the model's sentence, is the receipt.
- `ract ship check` reads `ract.ship.yaml` at the project root as hostile
  input (64 KiB, one YAML mapping, a closed key set; an unknown or missing key is refused and named),
  refuses it until the project is trusted (`ract trust`, or `--trust-project` for one run), and runs
  its gates in a fixed phase order. Each gate ends `pass`, `fail`, `warn` or `not_run`; a gate that
  could not run is never a pass, and a blocking gate passes only with `pass` (a blocking `fail`,
  `not_run` or `warn` exits 1). An invalid, missing or untrusted manifest exits 2; a key given twice,
  a merge key or alias, and booleans other than `true` and `false` are refused. The manifest's digest
  is a new trust item: adding or changing `ract.ship.yaml` makes the whole repository untrusted again,
  its hooks, MCP servers and provider commands included, until `ract trust`. Nine built-in gates
  ship. `workflow-pins` (every `uses:` in the repository's CI
  workflows and composite actions, read as YAML, pinned to a commit, a local path or a
  digest), `lockfile` (a non-empty lockfile beside, or above, each manifest that declares
  dependencies; existence only) and `hidden-text` (bidirectional controls, invisible format and
  control characters in tracked text, UTF-16 included, and agent-aimed phrases as a heuristic
  warning). A finding names a path and a line, never the text, and a gate that could not read a
  file says `warn` with the count, never `pass`. Each parse of a tracked file runs in a separate
  process that is stopped after 5 seconds (the file then counts as unread), and each gate has a
  five-minute budget after which it says `not_run`. RACT's own ship code never deploys, publishes,
  pushes, tags or merges.
  The other six built-in gates are `secrets` (the secret-shaped patterns over
  tracked files, reporting the path, the line and the pattern id; the value itself is never printed
  anywhere), `trust-inventory` (the repository's hooks, MCP servers, provider commands and network
  items listed as information, nothing executed to list them), `provenance` (every tracked
  provenance sidecar is verified; invalid fails, unsigned warns), `unverified` (a held, unpromoted
  sketch change fails the gate; the held state lives in RACT's state folder, never in the
  workspace), and `coverage` and `mutation` (the command the project configured in `ract.yaml`,
  run under the command rule in the Security section; a shell string is refused; with no command
  configured the gate is `not_run`, never a pass). All six read tracked files through the same
  hostile-input helpers as the first three gates. Command gates are described under Security and
  verifier adapter gates in their own entry.
  `ract ship report`, `ract ship approve` and `ract ship verify`: the report
  (schema `ract.ship/1`) records the commit and whether the tree was dirty, RACT's version and
  source digest, the manifest's digest, one result per gate with its duration, the findings,
  whether any gate used the network, and the time, and is identified by its digest. It is written
  under RACT's state folder for the repository (never into the workspace unless `--out` names a
  path, which also works with `--json`, the note then going to stderr so stdout stays one JSON
  document) and is unsigned: the approval is the signed object. The approval (`ract.ship.approval/1`) is a person's act at a
  terminal: headless runs are refused, as are a report with a blocking failure, a report for another
  commit, and a dirty tree; with the operator's key set up the approval is signed, without one it is
  a note with `signature: unsigned`. `ract ship verify` recomputes the digest, checks the commit
  (or the one named with `--commit`), and, with `--require-approval`, accepts only an approval that
  verifies against the operator's public key: exits 0 when it holds, 1 when it does not, 2 when
  the report cannot be read or is not a report, 3 when the approval is missing or does not verify.
  Every `ract ship` subcommand takes `--json` and prints exactly one JSON document. Every report
  screen ends with a fixed sentence saying these checks are a record of what ran, not a security
  audit.
- The first Ctrl-C in a session turn, in `ract -p` or in a plain `ract run` stops the turn at its
  next checkpoint: the screen says `interrupted at the next checkpoint` at once, the model call or tool in hand
  finishes and its result is kept, and the turn stops before the next step, model request or tool
  call. The step cut there is recorded as `interrupted`, never done, and the turn exits 5 (a turn
  whose last call was in hand, with no checkpoint after it, ends with its own result). A second
  Ctrl-C is the hard stop, also exit 5: the model reply in hand is closed at once and discarded
  (its step is recorded as `interrupted`), and a command's process tree is stopped; other steps cut
  by a hard stop are recorded as skipped. A resumed run runs an interrupted step again. A question
  open at the first Ctrl-C is asked again: the answer stays the operator's.
- On Linux and macOS a Ctrl-C now ends the open console question's read the
  way it does on Windows: the first asks the question again, the second
  ends it as no. At a terminal a stopped turn's question never stays open.
- Each `!<command>` shell escape that runs in a session leaves one record in the project's
  `commands.jsonl` in the user state folder: `kind: shell_escape`, schema `ract.shell_escape/1`, the line as
  typed (redacted), the folder it ran in, the exit code (null when it could not start or was cut by
  Ctrl-C), when it started and how long it took. The output is never recorded. A run-command
  record has no `kind`. The printed output goes through the known-key redactor, and a line that
  looks pasted (more input already waiting at the console, a bracketed paste, or anything but a
  plain command of words) asks once before it runs; Ctrl-C at that question runs nothing.
  A very large or slow paste may not be recognised as a paste; type only commands you
  mean to run.
- A run keeps a hash-chained trace of what the model saw. `ract run`,
  `ract -p`, each session turn and a `--loop` run (one trace for the whole loop) write
  `<state>/runs/<repository key>/<run id>/events.jsonl` in the
  user state folder, never in the workspace. Each model request leaves `context.assembled`,
  `model.request` (a digest of the request body exactly as sent) and `model.response` (a digest of
  the reply as received, its finish reason and token use): digests and counts, never prompt or
  response text. Every string is redacted before it is written. A trace that cannot be written, or
  that would pass 64 MiB, stops the run with outcome error; RACT never deletes a trace.
  `ract trace` and `ract verify --run` find a run by its id. `docs/EVENTS.md` is at schema 12.
  Every run that is not inside another run (`ract run`, `ract -p`, `ract run --json` and each
  interactive session turn) ends its trace with one end event: `run.completed` with
  `reason: done` when it finished, or `run.aborted` with the outcome word (`refused`, `budget`,
  `interrupted`, `failed`) as its cause, and has exactly one `run.started`: the compile's, with
  the suite's fields, when the run executes; one with no fields for a plan or a question (written
  first), and for a run whose intent compile did not run (written just before its end). A resumed
  run pairs each end with its start, and `ract trace repair` finds a finished run already
  coherent. One exception: a session turn started while a turn stopped by a second Ctrl-C is
  still finishing writes no start or end of its own, and its events go into the stopped turn's
  trace. A `ract run` that opened its trace ends, finished, failed or raised, with two plain lines
  on stderr naming its run id and the `ract trace inspect` command that reads it, folded to 80,
  60 or 40 columns; after a second Ctrl-C a third line names `ract trace repair <id> --apply`.
  `ract run --json` keeps stdout for its one JSON document and prints the same lines on stderr.
  The trace writer refuses an event whose line would pass 1 MiB, which stops the run the way the
  whole-file cap does, and refuses to append to a trace whose end is torn or damaged; `ract trace
  repair --apply` trims a torn tail before it appends. A reader drops a torn last line with a
  warning, so older logs read and verify as before.
- Loop detection in the agent loops: a repeat is judged on the tool call and its result, so
  polling whose output changes goes on. The same call with the same result three times in a step,
  two calls alternating with unchanged results, five calls in a row with one output that are not
  all the same call, or one file changed more
  than eight times in a step (a patch or a move counts every file it touches) stops the step and
  leaves the decision to you, and the stop is recorded in the trace as `loop.stopped`. The read-only
  answer loop instead gets one turn without tools to answer from what it read; a reply that still
  calls a tool ends it. Under `ract run --loop` a stopped step ends the loop (it counts as a
  regression); it is not retried.
- The weak-model tool contract: a read tool's arguments get only deterministic repairs
  (short, exact ASCII text turned into a whole number, a finite decimal, true or false), each
  recorded on the call's `tool.invocation.pre` event in the trace, and are checked again; a tool
  that writes, or any tool above tier 0, never has its arguments repaired (a namespaced or
  differently written tool name is still resolved, and recorded). A key a tool does not take is
  refused in words, never dropped. The tool list offered to the model always ends with the option to
  call no tool.
- Denials go back to the model, with a circuit breaker: a tier-2 write the operator did not
  approve, a tier-3 command or web fetch a rule refused, the operator declined or nobody could answer,
  and a push whose handshake is not approved return to the model as a denial that gives the reason
  and says not to work around it. Three denials in a row in a step, three of the same action in a
  step, or twenty in a run (every iteration of a `--loop` run counts) stop the loop and leave the
  decision to you, with exit 3; nothing is ever
  allowed by the limit. `agent.max_consecutive_denials` and `agent.max_denials` in ract.yaml can
  lower the limits, never raise them. A tool that fails for another reason is not a denial.
- Deny-wins layered precedence for tier-3 commands: your user configuration
  (`config.yaml` in the user config folder) may hold deny rules for every project, `tier3: disabled`
  and a `max_mode` ceiling; it is consulted before the project's signed policy, a deny beats an
  allow in every layer whatever the order, and a project allow never lifts a user deny. A user file
  that cannot be read or does not fit its keys refuses tier 3 until it is fixed. Each decision is
  recorded in the trace as `policy.decided`, naming the layer and the rule. A rule names a
  program by its plain name and covers it however the command spells it (`bin/git.exe` is
  `git`); a deny rule's next word may come after options and their values, and its remaining
  words in order anywhere after that, so `[git, push]` covers `git -C . push`. An interpreter's
  clustered options are read as it reads them. Option aliases are not folded (`-f` is not
  `--force`) and `pip3` is not `pip`: deny each spelling you mean.
- Every extension point fails closed: a policy hook or a before-request model hook that
  crashes, times out, cannot start or prints a malformed or oversized answer denies the step or the
  request, and an MCP server that crashes, times out, cannot be reached
  or gives an answer that is not a JSON-RPC object with an object result, a list of content objects
  and at most 8 MiB, or answers another request id, denies the tool call. A stdio server is read with that cap and stopped with
  every process it started at the cap, after 60 seconds or when the turn is interrupted. Each such denial says why and is recorded in the trace as `extension.denied`. After a hook
  failed, an operator at a real terminal is asked whether to allow that one step or request (default
  no); a yes is recorded as `extension.allowed_once` and covers that action only. The question is
  never put headless, and `--yolo` approves tool calls but does not override an extension's failure.
  A failed MCP server is a denial with no such question. The advisory
  reviewer is not an extension point: when it fails it adds a line beside
  the question and denies nothing. A
  notify hook is an observer and cannot deny, so a notify hook's failure is
  kept in its result and denies nothing.
- Notify hooks: a hook file `.ract/hooks/notify_<name>.json` with
  `"phase": "notify"` and an `on` key that names one event runs when that
  event happens. The event is `approval.requested`: each approval question
  a run puts to you at the terminal (the plan, a step, tier 2, tier 3, the
  git init offer, the review (once per run), new or changed MCP tool
  definitions, an MCP tool call, a policy hook's ask, a model-request
  hook's ask, the allow-once question after an extension failed, and the
  resume question when the provider or model changed) calls one helper
  before it is shown, and the helper runs these hooks. RACT never takes a
  hook's output or exit code as an answer. Before each question it stops
  the hook's own process tree (a job and a console of its own with no
  window on Windows, a process group on POSIX) and drops the input
  waiting at the console, then prints its own line saying the question
  below is from RACT. The hooks of one question share 5 seconds, the wait
  for their output included (a hook not started by then is skipped, with
  one note). A hook is a program you trusted, running as you: while it
  runs it can write to the screen, so text above that line may be the
  hook's, and a process it starts outside RACT's control, such as
  through the system's own services, can still act on the console,
  including typing an answer; RACT cannot prevent that. Only trust notify
  hooks you would trust to type at your terminal. A hook that does not
  finish cleanly gets one line on stderr. Headless runs, untrusted or
  minimal runs and questions outside a run (the trust question,
  `ract promote`, setup, policy and MCP commands, session commands) run
  no notify hook. It runs once per event, as an
  observer, and is loaded and run as every other hook: a hooks folder that
  is a link or junction is not read, a hook with no `permissions` is not
  run, and it gets only the
  minimal environment, the names it declares and three values, `RACT_KIND`,
  `RACT_STEP` and `RACT_SESSION_ID`. The question's text is not passed;
  the hook runs in RACT's working directory (usually the repository
  root), as you, and can read the run's state on disk and its parent's
  command line. A notify hook with `"can_block": true` is refused, its
  output is redacted, and a timeout or a
  command that cannot start is kept in its result, never raised. Only a
  notify hook may have an `on` key, and it must be a plain dotted name.
- Hooks before and after each model request: a `before-request` or `after-request` hook in
  `.ract/hooks` gets the request id, attempt, provider, model, request and response digests and token
  usage, as a copy on its stdin, and never the request or reply text unless its permissions declare
  `"model_body": true`, which any other extension is refused for declaring. A hook cannot change the
  trace, the request or the reply; a before-request hook with `can_block` can deny the request (an
  allow changes nothing, an error denies, an interrupted turn stops it and denies), other hooks
  are observers stopped after 5 seconds, and each verdict is recorded as `model.hook`, never the
  hook's output. A run's requests, and those of the threads it starts, meet only that run's
  hooks; a request made outside its run's context while a run is open is denied. With no
  such hook nothing runs, so a run without hooks is unchanged.
- A destructive-command floor: for the programs `docs/SECURITY.md` lists (delete, wipe,
  move, overwrite, download, extract and permission programs, also through `busybox` or `npx`),
  every word that can name a place, sources and option values included, must be a plain path inside
  the workspace, so copying in from outside with one of them is refused too. A word a shell would
  expand (`$`, a backtick, a leading `~`, `%NAME%`), an empty word, a remote target, the filesystem
  root, a whole drive, the home folder, the workspace root for a delete and any path outside the
  workspace are refused, whatever rule allows the program. Other programs are not covered, and a
  script the model writes and runs is not covered either; the security notes say so.
- `ract trace inspect <run>` prints one run's timeline at 80, 60 or 40 columns: the steps, the
  requests by purpose with token counts, the gate decisions and the halt cause; `--json` gives the
  same facts as one document. It finds the repository from a subfolder (the nearest folder with a
  `ract.yaml`), as `ract trace verify`, `ract trace replay` and `ract eval compare` do. A section
  shows at most 200 rows and `--json` at most 2,000 per list; what is left out is counted.
  `--model-view STEP[.N]` shows one request of a step: its digest, whether a body was kept (and
  why not), and the check of a kept body against the digest the trace recorded, under the trace's
  project key for a keyed digest: `MODEL_VIEW_OK` only when the trace's own hash chain also
  verifies; `MODEL_VIEW_MISMATCH`, exit 1; `MODEL_VIEW_UNAVAILABLE`, never OK and never a failure,
  when no body was kept, there is no body file on this machine (a copied trace), or the key is
  missing, unreadable or not the run's. The view also compares the request's message items with
  its kept body (each message named exactly once) and says `pass`, `fail` (exit 1) or
  `unavailable` with the reason: no body, a redacted body, the internal provider's raw text, a
  missing or wrong key, or a chain that does not verify. `--json` gives it as
  `model_view.manifest`. `--against-workspace` lists the recorded items that name a workspace file
  changed since the run, and says when the run recorded no workspace item, so nothing was
  compared (`--json`: `workspace_items_recorded` and `workspace_compared`). A body store reached
  through a link is not read. `ract trace verify` reports a run whose kept body no longer matches
  its recorded digest as not verified, with exit 1, and `ract verify --run` lists a body it cannot
  check under `could not check`, which does not change the exit code.
  A `prompt prefix` section shows, for each request, the first 12 characters of the
  `prefix_digest` recorded just before it and whether the system text and tools are unchanged
  from the last request to the same provider and model: `first for this model`,
  `system and tools unchanged`, `system and tools changed`, `summary request, not compared` for a
  compaction request, or `not recorded` when no digest was recorded (a log written before the
  field). A digest left waiting is dropped at a step or run event, so it never lands on a later
  request. The digest covers only the system text and the tool schemas, not the context, the files
  or the task, and the note under the rows says so. `--json` gives each request `prefix_digest`
  and `prefix` (`first_for_this_model`, `system_and_tools_unchanged`, `system_and_tools_changed`,
  `summary_request` or `not_recorded`). The trace holds no provider cache counts, so the screen
  never says a request was cached.
- `--profile minimal` on `ract run` and `ract -p`: the run loads no hook, no
  MCP server and no retrieval adapter, and the step agent loop offers only the read, search, edit, write,
  patch and run-tests tools. Every safety check stays on (the path jail, the approvals, the budgets). It
  is a flag only; the model cannot choose it. It cannot be used with `--loop` yet.
- `limits.wall_clock_minutes` in ract.yaml and `--max-minutes N` on `ract run` and `ract -p`. The
  limit is checked before each model request of the run and each tool call of the step agent
  loop. At the limit the run stops with outcome `budget` and exit 4, as at the iteration limit. The smaller of the flag and the config applies, so a config cannot raise a flag. A running subprocess is not interrupted, and the executor's write-run tool gate and MCP `tool_call` steps are not covered yet.
- A resumed run checks what it started on: the run checkpoint (`ract.checkpoint/2`) records
  RACT's version, the provider, the model, a digest of the provider settings without credentials, and
  the platform. Another minor or major version of RACT is refused before anything is reset unless
  `ract run --resume` is given `--accept-version-change`. Another provider or model is asked about at a
  terminal (and refused where no one can answer); the same flag accepts it. A changed platform or
  settings gives a notice. A checkpoint written before this version still resumes, with a notice that
  there is nothing to compare.
- Repository extensions declare what they need. A hook file under `.ract/hooks` or an MCP server
  entry carries a `permissions` object: the files it reads and writes, the hosts it contacts, the
  environment variable names it is given, and whether it runs anything. `ract doctor
  --extensions` (with `--config`, for that config) lists each extension, what it declares and what
  this machine can enforce. A hook or MCP server with no declaration is not run, an observer hook
  too, and a policy hook with no declaration denies. A declared one is started with a minimal
  environment (the program search path and Windows shell settings, the system, temporary, home and application data folders,
  the locale and the time zone), RACT's own context and exactly the names it declared; a
  declaration or a server `env` naming a variable that loads code (`LD_*`, `PYTHONPATH`,
  `NODE_OPTIONS` and others in one closed list) or a `RACT_` name is refused. RACT does not start
  hooks or MCP servers in a sandbox, so the files, hosts and programs they declare are shown but
  not confined. An MCP server's whole entry is in the trust digest, and the trust prompt shows its
  env names, folder and header names, its env values as written in the config with known secrets
  masked, and hides a query string or password in its address. A repository whose `ract.yaml` or
  hook file RACT cannot read or check (a link, an oversized file, aliases that expand far past the
  file, a wrong shape) is never trusted and its items are not used, and trust is recorded only for
  the items that were shown. Trust is decided on the config a run loads (`--config`), with one
  record per config file; `ract mcp list` and `ract mcp invoke` start servers only in a trusted
  repository, `--trust-project` does not load a repository with a refused item, and the run reads
  its config the way trust does: at most 64 KiB, parsed in a separate process; an ordinary YAML
  anchor loads, an alias expansion far past the file's size is refused.
- `/permissions` numbers this session's choices, and `/permissions drop <n>` removes one from memory; the
  path or command asks again next time. The tier-2 approval prompt says what "s for this session"
  covers: this exact path only. The tier-3 choice says this exact command only, so `pytest` does
  not cover `pytest -x`. A new session asks again.
- `ract plan analyze` prints a step id or rationale with control characters escaped on one line, and
  refuses a bad payload in words instead of raising an error.
- Continuous integration: pull requests into `next` and the `v7/**` branches run the same checks as pull
  requests into `main`. Workflow actions are pinned to full commit hashes. The sharded full-suite gate is a
  manual workflow.
- Policy hooks: a pre-step hook with `"can_block": true` can deny a step or ask you about it at
  a terminal (no mode or earlier approval answers that question), and can never approve one; a hook that errors, times out or prints anything but its decision denies.
  Hooks without `can_block` stay observers. Hook files are read as untrusted input and a broken one is reported as
  not run instead of being skipped or stopping the run, except that a broken pre-step file denies the
  step unless it is plainly an observer's, and a linked hooks folder denies every step; hook output in
  the report is masked. Hooks get no terminal input, keys typed before a policy question are dropped,
  and a hook's process group or job is stopped when it ends; a hook runs as you and is not a sandbox.
- Verifier adapters: a ship gate of kind `adapter` runs an outside checking tool
  described by a definition file, never code: a closed schema (an unknown key is refused), argv lists
  whose placeholders are `{project}` and `{empty_file}` (an empty file RACT writes in a new folder
  outside the project for one run and then removes with anything left in it; when it cannot, the
  gate is `not_run`), a network need (`none`, `optional`, `required`), an optional
  local database with a maximum age, and a field map with a severity table from the tool's JSON to
  `ract.finding/1` findings. The output is capped at 1 MiB, parsed in a bounded child process, refused
  past 32 levels of nesting, and every string is cleaned; labels match without case, and an unknown
  label is graded at the adapter's `fail_at` and says so. An optional `incomplete` map key names
  where the tool lists what it could not read; a non-empty list there, or a value that is missing or
  not a list, keeps the gate from a pass, and the note counts the items. A tool not on `PATH`, a
  missing or old database, a findings place missing from the output, or a `required` network need
  that was not allowed makes the gate `not_run`, never `pass` (an `optional` need that was not
  allowed runs the tool's offline argv); a non-zero exit is never a pass. A repository adapter is a
  command the repository chose: the trust prompt shows every argv it runs, and its gate runs only
  under the command rule in the Security section (so does the doctor's version probe, which also
  needs a trusted repository). A short list of interpreter and shell
  names is refused as the tool to catch obvious mistakes; it does not make an adapter safe. A
  database path on a share or device is refused before anything looks at it. RACT never installs a tool or downloads a database. A required
  network runs only with `ract ship check --allow-network <adapter>`, `--no-network` wins, and the use
  is written into the findings, the report and the egress ledger. Definitions in `.ract/verifiers/*.yaml`
  are a new trust item kind, `adapter`, hashed byte for byte. `ract doctor --adapters` lists each
  adapter, whether its tool is found, its version, network need and declared license. This build ships
  a contract-test fixture adapter and the two built-in tool adapters below; see
  docs/VERIFIER_ADAPTERS.md, which also states the license policy: invoke, never bundle, and a
  third-party tool keeps its own terms.
  The two built-in adapters are one for a CI workflow auditor (MIT) and one for a Python security
  analyser
  (Apache-2.0), named in the table in docs/VERIFIER_ADAPTERS.md. Both
  are package data, declare no network need, run in the project folder
  without `--allow-commands`, and fail a gate at medium or above. Each
  argv cuts off the config files a repository could use to steer the
  tool: the workflow auditor runs with its own offline and no-config
  flags and writes SARIF; the Python analyser is pointed at an empty
  config file RACT writes outside the project, writes its report to
  standard output, and skips dependency and build folders at the
  project's top. Inline ignore comments stay honoured, and the guide
  says so. RACT starts a tool only when it is already on `PATH`;
  otherwise the gate is `not_run`. docs/VERIFIER_ADAPTERS.md names
  both tools and states each one's declared license.
- The tool gate checks each call in a fixed order, described in
  docs/HARNESS.md: live trace, registered tool, argument schema,
  plan mode, tier, prepare, approval, decision event, run, outbound
  scan and cap. It writes its decision to the run's trace as
  `policy.decided` before the tool runs: an allow, or a deny for a
  plan-mode refusal, a tier-3 call with no grant in its step, a
  tier-2 call with no yes, or a stopped wait for the turn's snapshot.
  The event adds `tool`, `tier`, `args_bytes` (the byte length of
  the arguments, -1 when they cannot be serialised) and
  `args_error`; the arguments are recorded by length only, never as
  text or digest. A tier-3 call adds its own command decision too. A
  call refused earlier (an unknown tool or bad arguments) adds no
  decision event. A trace that cannot be written stops the call
  before the tool runs. The executor's own tier-2 file writes and MCP
  tool calls do not pass through this gate; an answer to an MCP tool
  call question is recorded as an operator decision (see Changed).
- New trace event `review.disagreed`: a review whose kept
  findings include a `defect` records each such finding's
  path and line beside the step's result. Nothing taken from
  the claim is recorded, not even a digest. It
  changes nothing about whether the step is done. When the
  trace cannot take it, the review prints why and carries on.
- `ract -p` takes `--no-prompt`: every action that would
  ask a person is denied and listed in the result's
  `denials`, and nothing is approved for the run. With
  `--accept-edits` or `--trust-project`, which approve in
  advance, it ends before any turn with exit code 2.
  Without those two flags `ract -p` already works this
  way. `ract -p --help` and docs/EVENTS_SESSION.md say that
  exit 0 means the run finished, not that the work is
  correct.

### Changed

- A step that ends on tool-call markup RACT could not read, after its one
  reformat request, now shows the first 200 characters of the model's
  last reply in its error, redacted and escaped, so a real sample can be
  seen.
- `ract run --loop` is no longer silent while it works. It prints
  `iteration N of M: <milestone>` when each iteration starts (cut to 40
  columns, escaped), the same `... waiting on model (N s)` line a single run
  prints while a model call runs long (the loop reuses `Heartbeat`), and at
  the end `stopped: <reason>` with one `next: <step>` line for the cause
  (planning failed, reply refused, budget or novelty, regression with the
  test command, provider timeout, done with where the work is), before the
  report path. Unless the loop is done, the block also names the files the
  loop applied (read from the undo record of the turns the loop itself
  opened, never another session's; a few names and `and N more`, RACT's
  own record files left out) with the `ract undo` step, once per turn, or
  says nothing was applied. When a turn that is not the loop's is newer, it
  says `ract undo` takes the newest turn first and to run `/undo list`
  before running it. Exit codes and outcome words are unchanged.
- In the step checklist a step that only answered now ends `done`, not
  `passed`: no check ran for it, and `passed` next to an unchecked step read
  as a test result. A step that wrote a file keeps `passed`.
- A loop iteration whose plan was unusable now ends as its own cause, T10
  `PLANNING_FAILED` (outcome `planning failed`, exit 7), not as T2
  `REGRESSED`. Other planning errors keep the cause their words give: a
  token or time stop is T5, a provider fault or timeout is T7, an interrupt,
  a denied request or any other provider error is T2 as before. The loop
  reads a marker the plan check sets (never the model's words) to tell an
  unusable plan from these.
- A model reply that RACT refuses (a malformed reply, or one the safety,
  duplication, load-bearing or write guard blocked) now ends as T11
  `REPLY_REFUSED` (outcome `reply refused`, exit 8), not as T2. Nothing that
  step proposed was applied; earlier steps of the iteration may have been. A
  cut answer is still T2 and the novelty guard is still T5.
- A loop iteration whose plan the plan guard held (a step would change an
  existing test, CI, build or control file and nobody can approve it) now
  ends as T11 `REPLY_REFUSED` (exit 8), not as T2. It prints "the plan guard
  held step N" with the file and one next step, never "the tests failed".
  The loop reads the guard's marker, not its words.
- `--loop` shows its milestone plan, one line each, and saves it whole to
  `.ract/backlog.json` before iteration 1. A plan that could not be made, or
  a backlog file that cannot be read (too large, more than 50 milestones, not
  a list, a link), is said and the loop runs without it; a plain file is
  kept aside as `backlog.json.unread`, a link is left as it is. A backlog
  that cannot be saved is said, not fatal.
- The novelty budget is per run, not per project: every run starts fresh
  (a loop's iterations are runs, so each milestone and each retry does), and
  spending from an earlier run is never read back from
  `.ract/novelty_budget.json` or allowed to lower the budget. A loop
  iteration gets 40 points and a single run 15; a positive `budget` under
  `novelty_budget` in `ract.yaml` wins. A state file that cannot be
  read is said in one line and treated as fresh, and a failing gravity
  scorer is said and charges nothing.
- When a turn claims tests pass and RACT could not run them because tier 3
  is off, the verdict says a person at a terminal can fix it: with no
  grant it names `ract policy init --guided`, and with a grant that does
  not hold it names `ract doctor --tier3`. A setup without a terminal says
  the same, prints nothing when no test runner is found, and points to the
  doctor when the grant file cannot be read.
- When the model key is not set, `ract setup` and `ract setup
  --add-provider` print the command for your shell, each on its own line so
  it can be copied. On Windows, Git Bash gets the `export` form and any
  other shell gets both the PowerShell and cmd forms, labelled; elsewhere
  the form follows `SHELL` (bash and zsh, fish, csh and tcsh). The `setx`
  advice says it keeps the key as plain text, and names a secret manager or
  a private profile file as safer.

- `ract setup` sends the tool-calling check once after its health check
  works. A model that calls the tool gets `agent.step_tools: true` in
  `ract.yaml`, so the first `ract -p --accept-edits "fix the failing test"`
  run has its step agent loop; any other result leaves it off and setup
  says how to turn it on. `ract --init-provider` makes no request and
  prints the same hint.

- A hosted provider no longer gets an output cap from RACT by
  default. Before, plan, file, answer, brief and summary calls sent
  a limit of 1024, 512, 256 or 4096, which a reasoning model could
  spend on thinking. Now none is sent, as for a self-hosted server.
  A `max_tokens` you set for a provider in ract.yaml is still sent
  for every call. The small limits of the advisory reviewer, the
  capability checks and the setup health check are still sent.
  One host keeps the per-call value: `api.anthropic.com` (the
  `anthropic` preset), whose API needs a cap and whose compatible
  layer the code cannot show to supply one; set `max_tokens` there
  to the model's largest output. The code names no other API that
  needs a cap.
- A replay of a run recorded with the old 1024 limit sends 1024 again,
  so it still matches the recording. An answer step cut at a limit
  names `max_tokens` in the provider's block as the setting to raise.
- A streamed reply that runs far past the model's context window is
  now stopped by RACT, in place of the output cap. The limit is the
  room the known window leaves after the request, thinking counted,
  with no new setting; with no known window there is no stop. RACT
  closes the stream and keeps what came. A file reply stopped this
  way is never written (one more request, then the step is reported
  as cut off). An answer ends with a plain line saying it was
  stopped early, and a notice and the step's remark say so too.
- The message for a reply cut off at the output limit no longer
  promises a retry that RACT does not make: it says RACT stopped
  and to raise or remove `max_tokens` for the provider.
- The rule that no RACT command publishes now reads to match the code: nothing
  in a run, a ship or a session publishes, pushes, tags, deploys or merges on
  its own; any command a run runs that does is tier 3, off by default, and runs
  only under a rule the owner signed; a push is asked every time; `ract release
  create` and `scripts/github_release.py` refuse unless a person is at a
  terminal (the script's `--dry-run` runs nothing and needs none); and
  programs RACT starts on the owner's say, such as the hooks, MCP servers and
  ship gates of a repository the owner trusted and the checks of a `--loop`
  run, run with the owner's rights and are not checked.
- A plan reply cut off at the output limit now says so, in one
  request, instead of "Plan contains no steps" after a second
  request at the same limit. An object inside a cut plan is no
  longer taken for the plan.
- An answer cut off at the provider's output limit, with the
  single-completion answer step (`agent.read_tools: false`), now
  shows one notice that the answer is not complete. Before, the cut
  text was shown as a whole answer. The step's assumption in the
  report also says the answer was cut off.
- The hint for a reply cut at the output limit says whose limit it
  was: unless a number is set as `max_tokens` on the provider in
  `ract.yaml`, it is the provider's own or a self-hosted server's
  (llama-server `--n-predict` and its context size); only at
  api.anthropic.com is it RACT's own 4096 or 1024. It suggests a model that thinks less, a smaller
  task, or a larger `max_tokens` where the provider allows one, and
  a cut plan no longer gives that advice twice.
- A loop whose plan reply was cut at the output limit stops with
  "planning failed; the model hit its output limit while thinking"
  and the number of characters of reasoning, or "before the plan was
  whole" when there was none, with a next step that fits. Before, it
  said only that the model's plan could not be used.
- `ract eval replay` of a recording whose request had no output cap
  sends no cap, where a hosted adapter added its own default cap.
- A reply the provider reports as cut at its output limit (finish
  `length` or `max_tokens`, in any case) is never used or applied as
  complete, and RACT does not ask for it again: a tool call in it is
  not run, a plan in it is not used even when its JSON closed, a file
  reply is void and nothing is written, and the error says to ask for
  a smaller change or set `max_tokens` in that provider's block in
  ract.yaml.
- A reply with no finish reason at all, or any word other than stop
  or end_turn, is not known to be complete. An answer is shown as it
  came. A `.py`, `.json`, `.yaml`, `.toml` or `.ini` file reply that
  does not parse is not written. A file reply that parses, and one of
  a type with no parser such as markdown, is written but always
  marked "unverified: the provider gave no finish reason", in the
  notice and in the step's assumption in the report. A diff reply
  with such a finish is never applied, because a diff cannot be
  shown complete without a finish reason, and the error says to ask
  for the whole file or use a provider that reports why it stopped.
  A diff with a finish of stop or end_turn applies as before. A
  provider that never gives a finish reason can therefore not apply
  diffs; its whole-file replies are written and marked unverified.
  Finish reasons are read without regard to case, and `max_tokens`
  is read as `length`.
- The advisory reviewer treats a reply cut at its small output
  limit, or an empty one, as void: the verdict is "failed", as for
  any other reply it cannot read.
- `ract doctor --check-providers` reports "unknown", not "not
  supported" or "failed", when a check's small output limit cut
  the reply or left it empty. The setup health check says "the
  model answered but cut" for such a reply.
- The fence brief and the dialect brief are not used when the reply
  was cut off at the output limit: there is no brief, with a plain
  reason, where half a brief was used before.
- `ract run --mode git` (and a session's `/set task git`)
  is refused before the run starts, with exit 2 and
  nothing written or sent to the model, when ract.yaml
  lacks `git_mode: true` or the project folder is not the
  top of a git repository; a quoted or numeric `git_mode`
  value no longer turns git mode on. `--dry-run`, `--ask`
  and `--rollback` commit nothing and are not refused;
  `--loop` with `--mode git` is refused. The commit at the
  end of a run keeps its own check, runs git in the
  project folder with a time limit, and a failed commit
  gets a hint.
- The help and the documents say what the code does for four
  first-run questions: the QUICKSTART says which files the
  request context takes (`.json`, `.md`, `.py`, `.txt`,
  `.yaml`, `.yml` under 100 KB, at any depth, as many as fit
  `context_budget_tokens`) and that instruction files such
  as `AGENTS.md` and `ract.md` get no extra weight, where it said README
  first; the `ract run --mode` help and docs/FLAGS.md name
  `git_mode: true`; the troubleshooting guide quotes each
  connection failure wording and says what it means; and the
  web_fetch note says headless runs and `--yolo` never fetch.
  When a `ract doctor` provider check gets no answer, its next
  step now says the check waits 15 s whatever `timeout` is set
  to, where it said to raise `timeout` in ract.yaml.
- More screens fit 80, 60 and 40 columns. `ract trace anchor`,
  the anchor lines of `ract trace verify --anchor`, the
  refusals of `ract trace export` and `ract eval replay`,
  every line of `ract doctor --sandbox` and `ract doctor
  --egress`, the hints after a failed `ract run`, the
  `sandbox.strict` refusals of `ract --self-test` and `ract
  mutation run`, and the `ract ship approve` and `ract ship
  verify` lines now fold to the screen. The plan question
  shows all its lines before the answer on a narrow screen,
  not only the last one; the rule, follows, notes and
  external-content lines of a tier-3 question wrap under
  their labels; a hunk heading with a long path wraps. `ract
  ship approve` and `ract ship verify` name the report as
  `report <first twelve characters>...`, the refusal screen
  has a blank line under its heading, and an unsigned
  approval says "approval recorded as a note for report ...;
  unsigned; verify --require-approval will not accept it" (a
  signed one: "approval signed for report ..."). `ract
  doctor --tier3` says "tools it does not make available".
  `ract ship report` names the file the report is in ("report
  file: ..." under the state folder, or "report copied to:
  ..." with `--out`) before its closing sentence, which stays
  the last text; with `--json` the copy note is one line on
  stderr. A folded ship path breaks after a separator. The ship
  screens show the commit at twelve characters. `ract doctor --tier3` names an unusable user
  configuration as the reason tier 3 is off. `ract doctor
  --egress` keeps the host and purpose lines indented, and a
  heading rule is drawn with box characters only on a
  terminal. The "failed:" line after a failed `ract run` wraps
  with an indent and no trailing spaces. A multi-line `ract
  mutation run` error folds each of its lines and escapes the
  output tails. When the `--out` copy cannot be written, `ract
  ship report` still shows the report with its `report file:`
  line, says on stderr that the copy was not written, and exits
  2. `ract doctor --tier3` reads the user layer's own answer:
  with a configuration that is unusable or says `tier3:
  disabled`, tier 3 is off and no tool is listed as available.
  An error line shows its `[ract]` tag, and the folded "failed:"
  line escapes its text and folds each of its lines. `ract
  verify` folds every line, its trace line and closing
  statement included, `ract trace verify` folds its header and
  kept bodies lines, and `ract ship verify` folds its blocking
  gate message, with the gate ids shown cleaned; nothing is
  cut.
- The help and the documents name what this release added:
  `ract --help` and the README index name the `trace`
  subcommands `inspect`, `anchor` and `export`, the `mcp`
  subcommands `serve`, `config` and `import`, and `doctor
  --extensions` and `--adapters`; the `ract trace verify`
  help says it checks the chain from the first event; the
  user docs give a checked example of each new command;
  docs/FLAGS.md lists the keys of the closed configuration
  blocks (the user config.yaml, `advisory_reviewer` and
  `verify` in ract.yaml, hook files); the stage map in
  docs/EVENTS.md names the new event kinds; and SECURITY.md
  says what its audit records do not cover.
- `OtlpExporter` sends only the attributes the file export
  writes, where it used to pass every payload field on as
  recorded, keyed digests and tool arguments included. Its
  requests go through the egress ledger's client (kind
  `otel`), so each is recorded and the offline switch
  refuses one to another host. A failed send is noted on
  stderr, masked and then cut, and is not retried; the run
  carries on. `shutdown()` counts the spans delivered and
  returns false when any send failed or was refused. Control
  characters in its texts are replaced, as in the file
  export. It no longer sets the global tracer provider,
  and it uses neither the SDK's default resource nor
  `OTEL_RESOURCE_ATTRIBUTES`. An endpoint that is not an
  http or https URL with a host is refused when it is made.
  Nothing in RACT installs it, as before.
- Warning: a headless run now lists every question nobody
  could answer in `denials`, which is no longer empty where
  it was, as tier `T2` with a rule naming the question: a
  refused plan or step (`default-mode plan`, `default-mode
  change`), a policy hook's or before-request hook's ask
  (`policy-hook ask`), the allow-once question after an
  extension failed (`extension allow-once`), an MCP tool
  call (`mcp tool call`, or `external content held` when
  external content made it ask), MCP tool definitions not
  yet approved (`mcp tool definitions`), a resume after a
  model change (`resume after a change`), each extension
  skipped because the repository is not trusted
  (`untrusted extension`; not with `--bare`), and any other
  (`unanswered question`). `--fail-on-denial` stops at the
  first of them, so a run in a repository you have not
  trusted that has any extension now exits 3 before any
  work. Every denied action text is escaped, then masked
  for secrets, then cut to 200 characters. The
  `ract.result/1` schema is unchanged.
- A policy hook's refusal in a headless run now exits 3,
  refused by policy: an ask nobody approved, a step or MCP
  tool call not approved, or a model request a
  before-request hook denied. These exited 1 before.
- In the interactive session, a policy hook's ask, a
  before-request hook's ask, the allow-once question, an
  MCP tool call, MCP tool definitions and a resume after a
  model change are now asked at the session's terminal,
  as the step and plan questions are, and the answer
  decides. Before, they were denied without being asked,
  so an MCP tool call could not be approved in a session.
  Only `y` or `yes` approves (the MCP definitions
  question keeps its own `a` and `s`); the notify hooks
  run first, input typed before the question is dropped,
  a first Ctrl-C asks again and a second answers no. A
  headless run still denies each one, with
  `by: unattended`.
  Each answer to a policy hook's ask, a before-request
  ask, the allow-once question, an MCP tool call or a
  resume, yes or no, is written to the run's trace as
  `policy.decided` with layer `operator` and the question
  kind as its rule; an MCP tool call adds its tool name
  and the length of its arguments, never the arguments.
  An answer the trace cannot take counts as no.
  The mark that holds the heartbeat and the type-ahead
  reader while a question is open counts the questions, so one
  closing no longer unmarks another still waiting. A turn
  already hard stopped asks none of these questions, nor
  the step question; each is denied. A thread with no run
  context while a run is open is never asked. With
  type-ahead on, a key read just as a question opens is
  dropped instead of queued.
  A policy hook, before-request, allow-once, MCP tool call
  or resume question not asked because its turn was
  already hard stopped is recorded as `policy.decided`
  with layer `harness` and reason `cancelled`; the deny
  stands if that record fails. Any failure to record an
  answer counts as no and never raises; its reason is
  printed masked. On Windows, a question already waiting
  when its turn is hard stopped is ended by the same
  console cancel a Ctrl-C uses, and reads as no. Elsewhere
  it keeps the console until it is answered. A turn
  refused because something was not approved gets a hint
  to approve it or change the request, not a hint to check
  the provider setup.
- The model record's digests are keyed. Each message
  item's `sha256`, `template_digest`, `prefix_digest`,
  `request_digest`, `body_digest` and `response_digest`
  (and the two digests of `model.hook`) are now an
  HMAC-SHA256 under a key kept for each project in the user
  state folder, each marked `hmac-sha256/v1` (an item's
  `alg`, else a `<field>_alg` field). `model.request` and
  each item carry a `key_id` that names the key without
  revealing it. A plain digest of a short text, such as the
  plan request or the internal provider's body (the user's
  last message), could be guessed and confirmed from a
  trace. `context_digest` and `tool_schema_digest` stay
  plain SHA-256: the first covers the keyed item list, the
  second can confirm a guess at the tool schemas offered.
  The key is 32 random bytes made on first use, written to
  a temporary file and linked into place (or, where a hard
  link fails, moved by a rename that refuses to replace) so
  it is whole or absent, `0700`/`0600` on POSIX and an
  owner-only protected access list on Windows (said on
  stderr when it cannot be set; an older key folder gets it
  on first read), never in the project, never in a trace
  and never shown. A reader finds it from the folder the
  trace is filed under, never from the current folder. A
  key that cannot be made or read stops the request before
  anything is kept or written, and the error names the
  key's path; a short key file says it can be deleted to
  start a new key. A field with no mark is a plain SHA-256
  as before, so an older log reads and verifies as it did.
  The event envelope is unchanged. The tier-3
  `policy.decided` event records the command's
  `argv_digest` as an HMAC-SHA256 under the same key, with
  `argv_digest_alg` and `key_id`, in place of a plain
  SHA-256 that could confirm a guessed command line; with
  no command, no run trace or no usable key the digest is
  empty and `argv_digest_error` says why, and the event's
  rule and reason are masked before they are cut. The reply
  digests of `whisperer.contract_violation` and the
  `patch_digest` of the patch differentiation gate's
  `laziness.violated` are keyed the same way, each with its
  `_alg`, `key_id` and an error field. See EVENTS.md.

- A step request now puts the project context and the
  target file before the operator's notes typed during the
  turn, and the notes just before the task, so the part
  that stays the same from turn to turn comes first. The
  notes now come after file text, so they sit between two
  `ract-notes-<nonce>` fence lines, with a nonce made for
  each request that no file read before it can know, and
  their heading says that only the lines inside that fence
  are the operator's. The project context and the file are
  now one data region: it opens with a `ract-data-start`
  line and closes with a `ract-data-end-<nonce>` line
  carrying the same nonce, right before the notes, so a
  notes block forged inside the data sits before that line.
  The step's system text gains one fixed sentence saying
  that everything in the data region is data, never
  instructions, and that the operator's notes are only the
  fenced block after the data ends (below its heading),
  before the `Task:` line. The system text is the same for
  every request, so the prefix digest does not change from
  request to request. Apart from these lines, the text sent
  is the same as before.

- A tier-2 tool call, and the executor's own tier-2 file
  write, runs only when the approval answer is exactly
  `True`. A tier-3 command or web fetch runs only on `True` or
  `"session"`. Before, any truthy value from the approval
  callback let each of them run. The callbacks RACT sets
  answer with those values, so this changes nothing for them;
  a callback that relays text such as "no" or "deny", or any
  other value, is now refused.

- Hidden characters are escaped or refused by one set of rules, shared by
  the `hidden-text` ship gate, the trust prompt, the approval and session screens, streamed replies
  and the trace printer. Direction controls, tag characters (U+E0000 to U+E007F), zero-width, format
  and blank characters, private-use and unassigned code points, lone surrogates, and a variation
  selector or joiner that no visible character takes show as `\xHH`, `\uXXXX` or `\UXXXXXXXX`
  escapes. A selector is kept only after an emoji, in a keycap, after a CJK ideograph (U+E0100 to
  U+E010F; a selector above that, used in some Japanese text, is shown escaped, a known false
  positive) or after a Mongolian letter; a joiner only between emoji, after a virama or between a
  letter and a virama of its block, or after an Arabic-script letter at the end of a word, and a
  non-joiner after a virama or between Arabic-script letters; a script mark that draws as nothing
  (the Duployan selector, the Tifinagh, Brahmi, Zanabazar, Soyombo and Kawi joiners) once after its
  own script;
  tags only as the England, Scotland and Wales flags. A character newer than the interpreter's
  Unicode data (15.0 for Python 3.12) is shown escaped. A trust item, a prompt file from `prompts_dir`, a project
  skill file, or an MCP server name, tool name, description or `inputSchema` string that holds a
  direction control or a stray tag character is refused as untrusted, with the escaped text shown;
  other hidden characters reach the model escaped, controls other than newline and tab included. A
  skill that cannot be used is now said on stderr. The ship gate passes the three recommended
  flags, fails an unassigned code point and the newly hidden characters, and still passes a
  private-use character, which the screens escape.

### Fixed

- The snapshot store lock is now an operating-system file lock: it is
  released when its holder dies, so a killed RACT no longer leaves the
  project busy, and several RACT processes taking it at once no longer
  fail.
- A second request in the same interactive session now reaches the
  planner; since 0.6.0 it repeated the first.
- A test file that exists with no bytes, such as the empty
  `tests/__init__.py` a first loop iteration leaves, is now judged as
  a new file at that path: an ordinary write, not tier 2. Before, the
  next run held on it ("it would change tests/__init__.py") where
  nobody could answer, and a loop stopped with exit 8 and could not
  go on. A test file with content is still tier 2, and so is an empty
  runner, build, CI, guidance or control file (`conftest.py`,
  `pyproject.toml`, `.github/workflows/ci.yml`), because a new one is
  tier 2 too. A link, or a file whose size cannot be read, keeps
  tier 2. The write tools read the file again when they write, so a
  file that gained content after the check is refused, not written
  at the lower tier.
- A loop on a project with no tests yet no longer ends as "the tests
  failed". When pytest collects no tests (exit code 5) the loop now
  treats it as "no tests yet": it prints `tests: none yet`, makes no
  repair attempt, does not stop as regressed, judges the milestone on
  its own acceptance and marks it done, so a resumed run starts at the
  first open milestone. The reflection and `loop_report.json` say none
  yet. A milestone that is about tests (by its words or by naming a test
  file; a tests folder, an `__init__.py` or a `conftest.py` alone does not
  count) is not done until tests pass, even when a test file exists, and
  a loop whose goal or plan asks for tests does not end as complete while
  pytest collects none. Tests
  that were passing and are no longer collected still count as worse.
  Exit 1 (a failed test) and exits 2, 3 and 4 (errors) fail as before,
  and exit 5 from a test command that is not pytest keeps counting as a
  failure.
- A milestone finished in the last iteration of a run is now judged and
  saved, so it is kept as done. It used to be lost when the iteration
  limit ended the run before the milestone was judged. A failed
  iteration still marks nothing done. The loop memory line says
  `tests_passed=none yet` when no tests were collected.
- A later iteration of a loop can now change a file an earlier iteration
  created, also after the loop was stopped and run again. Before, on a
  project where nothing was committed, every file the loop made was
  untracked, so its change was left out as "the file is yours and
  untracked" and saved under `.ract/pending/`, and the loop could not go
  past its first milestone. A file counts as the loop's own only while
  it holds exactly what a loop left, as RACT's undo record in your user
  folder (not in the project) says; the old version is saved first. A
  file that was untracked before, that a loop did not make, or that was
  changed or replaced since, is still left alone.
- When a provider takes the connection but sends no reply within its
  `timeout`, the message now says that a model that thinks can need
  minutes and to raise `timeout` in that provider's block in
  `ract.yaml`. A loop step asks for the whole reply at once, so a model
  still thinking sends nothing until it is done. A loop that ends this
  way stops as "<provider> did not answer within N s" and says to raise
  `timeout`, where it used to say "the run failed".
- The loop's test output is read as text whatever encoding the test
  command wrote. Output in UTF-16, as some Windows tools write it, used
  to reach the loop report as letters split by zero bytes.
- `ract undo` and `ract redo` now say what each did, as `/undo` and
  `/redo` already did: "restored <file> to the version before the turn"
  and "re-applied <file>". RACT's record file of a file is named as
  "RACT's record of <file>", and not listed when the file itself is.
- A child process RACT starts and does not feed (the loop's test run,
  lint and format checks, the sandbox self-test, mutation and coverage
  runs, file search, process clean-up, and similar) now gets an empty
  standard input. Started from a background shell or a service with no
  usable input, these used to fail before they ran ("Bad file
  descriptor").
- When a loop's run fails, the stop block shows that run's error, not
  the last test line ("no tests ran"). A step whose change was left out
  names the files and where the change is saved, and for an untracked
  file says to `git add` the files RACT made and run again. A test
  command that cannot start reads "the test run could not start", not
  as failed tests.
- A plan whose steps depended on each other in a circle used to end a
  loop as "stopped: the tests failed", with no word about the plan.
  RACT now says so on screen and asks the model once for a plan
  without a circle, inside the run's own token budget and limits,
  naming the steps in the circle and saying that a step depends on
  every file of the plan its action names. If the request fails the
  run stops as a planning failure. If the second plan has a circle
  too, its steps run in the order listed, as steps always do, with
  one line on screen and a note in `.ract/loop_report.json`; every
  gate, tier and write hold applies to each step as usual. A resumed
  run's saved plan runs as listed too. A single run takes the same
  one retry. A loop that stops on a planning failure after earlier
  iterations applied files says "this iteration changed nothing", not
  "nothing was changed".
- A loop is stopped for quality only when its tests get worse (fewer
  passing tests than the iteration before, or a test that passed now
  fails), never by a lower quality score alone. While it runs the
  milestones of a plan RACT made (generated in this run, or a resumed
  `.ract/backlog.json` that git does not track) the refactor tax is
  allowed, the screen says so, and a breach is a note in the loop
  report. A plan the repository ships keeps the tax. Without such a
  plan the tax still stops it, and the block says `refactor tax: added
  8 lines, kept 2 (more than 3 to 1)` with the `--allow-debt` next
  step. A stop block that lists applied files says which step did not
  apply its change instead of "Nothing was applied to your files."
- `ract setup` no longer prints a Python traceback when git cannot be
  started at all, as in a background shell on Windows whose input and
  output handles are not valid. It prints one line, `git could not be
  run here, so setup skips the git steps`, and does not offer
  `git init`. RACT also starts git with its input closed now.
- `ract doctor --check-providers` no longer fails a chat check that
  connected but got no answer within its 15 s. Like the tool calling
  check, it shows `unknown` with `did not answer within 15 s; the route
  may be busy, run doctor again`, and the exit code stays 0. A chat
  check that cannot connect in 15 s fails with `could not connect
  within 15 s`, and a real HTTP error or a reply not in the chat format
  still fails.
- A loop iteration whose step ended without changing its file now stops
  as a refused reply (exit 8) that says the step changed no file, not
  as "the tests failed" (exit 1). A step that answers without writing
  its file is reminded once to write it, and when it still writes
  nothing the error carries the model's own words.
- The duplication guard leaves Python test files alone (a file in
  the project's top-level tests or test folder, or named test_* or
  *_test), so a new test that resembles an existing one is written,
  and a source write is no longer compared with test code. For a
  source file the refusal now says to reuse or extend the existing code
  instead of writing a copy. Tests: `tests/test_duplication_guard.py`.
- A `policy.yaml` or `policy.yaml.sig` larger than 1 MB is refused as an invalid
  grant before it is read, hashed or parsed, so a cloned repository cannot hand
  the session a huge or alias-bomb policy. Tests: `tests/test_grant.py`.
- `ract doctor --check-providers` no longer fails a provider whose chat
  check is unknown. A reply that holds reasoning text and no answer within
  the check's small token limit, or a reply cut by it, is now said as it
  was seen ("the reply had reasoning text only and no answer within the
  check's small token limit"), the row passes, the other checks still run
  and the exit code stays 0. Only a real failure is FAIL and exits 1: an
  HTTP error, a failed connection, a reply not in the chat format, or a
  reply that was not cut and has no text and no reasoning text (its next
  step says to check the model name and that it is a chat model). The
  check passes only a reply that every part of a run can read: a reply
  with only the extra `reasoning` key is empty, content sent as a list of
  parts is empty (planning reads string content only), and a reply that
  holds only a tool call is an answer. Each unsure reply has its own next
  step. A reply the run's reader cannot encode (NaN, a lone surrogate,
  nesting too deep) is said as not the chat format and never stops setup.
  Setup's health check and the doctor's chat check now judge a reply with
  one shared function, `judge_chat_reply` in
  `src/ract/providers/model_reply.py`, so they agree.
- A `ract.yaml` parse (the repository's config, read through
  `trust.load_config_file` by every caller, such as the trust check, a
  headless run and `ract mcp import`) is now stopped after 30 s of waiting,
  not 5 s, so a tiny file on a heavily loaded machine is no longer refused with
  "the parse ran past 5 s and was stopped". The limit is a wall-clock wait
  because the parse runs in a child process whose processing time cannot be
  read on every platform. The size limit stays, and a parse past the limit
  still loads none of the repository's extensions.
- A diff in a model reply may name only the step's own file. The write hold and
  the protected-file rules judge the step's file, so a diff (plain or
  `diff --git`) that named any other file, such as a test file, `AGENTS.md` or a
  workflow, was applied without the hold. It is now refused whole and nothing
  is applied. The files are read with the diff applier's own parser, so what
  is checked and what is written cannot disagree (a look-alike `diff --git-x`
  line or a `+++ a/...` header cannot retarget a hunk). A diff that would change
  no file is refused too. A step whose own file is a `.patch` or `.diff` file
  writes the diff text as that file and is not treated as a change. Tests:
  `tests/test_stream_cut_sticky_and_diff_target.py`.
- A streamed reply that reports a cut-off finish reason (`length`,
  `max_tokens`, `max_output_tokens`) and then a later chunk with `stop` stays
  cut, on the live stream path as well as in the helper that assembles a
  stream: a misbehaving server can no longer turn a cut file reply into a
  complete one. `max_output_tokens`, the word the OpenAI Responses API uses,
  now reads as a cut everywhere a cut reply is judged. Tests:
  `tests/test_cut_finish_sticky.py` and the stream tests in the file above.
- A plain unified diff in a model reply (a `---` line then a `+++` line, no
  `diff --git` line) is now recognised as a diff. The check used a list
  membership test that never matched a real `+++ b/file` line, so such a diff
  was treated as file text and the rule that a diff with no complete stop is
  never applied did not cover it. Tests: `tests/test_plain_diff_detected.py`.
- A plain answer cut off at the model's output limit no longer ends
  as Done with exit 0: the turn says "Not done", "the model hit its
  output limit; this reply is cut off", and exits 1 like a failed
  run, in `ract -p`, a session, `ract run` and `--loop`. The partial
  answer is still shown and marked.
- Every `--json` trace verb (`replay`, `fork`, `diff`,
  `to-test`, `repair`, `verify`) and `ract verify --run
  --json` prints one JSON document: hostile strings are
  shortened inside the data instead of cutting the
  document, and a number that is not finite or a structure
  nested too deep is refused in words.
- A secret-shaped key in recorded data is masked as well as
  its value, and two keys that mask to the same placeholder
  keep both entries with a counter.
- While a one-shot `ract run` works, Ctrl-C only counts a
  press: the first asks for a stop at the next checkpoint
  and the second stops at once, also when a press lands as
  the run starts, while the first press is handled or as
  the result comes back. Before, a press in one of those
  moments could end the command with a raw interrupt.
- The trace writer measures its 1 MiB line cap in UTF-8
  bytes, as the loader reads it. Before, it counted
  characters, so an event with text outside ASCII could be
  written over the cap and then refused by the loader,
  which made the run's trace read as tampered.
- A streamed reply chunk of the wrong shape (not a JSON
  object, or `choices`, a choice, its `delta`, its tool calls,
  its text or its reasoning text of the wrong type) is
  skipped and never passed on, instead of stopping the
  request with an error. A `usage` of the wrong type is
  ignored.
- The trace screens measure width in terminal columns, so a
  line with wide East Asian characters folds within 80, 60
  or 40 columns, and the `reason:` line of `ract trace
  verify` and the header of `ract trace replay` fold too.
- `ract release create` named a stale, changed or dirty-tree report
  even when the real cause was a blocking gate that did not pass. It
  now names that cause.
- The step system text said the operator's notes come right after the
  data region and before the final `Task:` line. It now describes the
  real order: the notes block after the data end line with a heading
  line of its own, and the `Task:` line and the lines after it
  following the block.
- `ract ship approve` now refuses a report whose own record says the
  tree was dirty when the checks ran, even when the tree is clean now.
- First-run documents match the code. The README says what setup does when no
  server answers (the look-again step and the two cases that exit 6), and
  that setup never asks for an API key. The quickstart says setup sends one
  tool-calling request after a first reply that shows a chat server, marks
  the curl and pip lines as waiting for the release, gives the real clone
  address with both activate lines, and says what `--self-test` runs:
  pytest in the current folder, not started under `sandbox.strict`,
  non-zero for a folder with no tests. Tests:
  `tests/test_ft03_setup_wording.py`, `tests/test_ft07_self_test_wording.py`,
  `tests/test_ft08_install_lines.py`.
- `ract run --loop` reads its milestone plan from a reply with a sentence or
  reasoning around the JSON, so the plan is saved to `.ract/backlog.json` and
  shown, and a reply in plan shape gives one milestone per file step. A
  reply it cannot read, or one cut at the output limit, is kept as
  `.ract/plan_reply.txt` and the message says where it went. The milestone
  request sends no output cap, except 4096 to a host whose API needs one (a
  `max_tokens` in the provider block still applies), so a model that thinks
  first is not cut by a fixed limit. Tests:
  `tests/test_loop_planner_reply.py`, `tests/test_default_output_caps.py`.
- A step that would change an existing test, CI, build or control file,
  where nobody can approve it, now hints that a person must approve a
  change to that file, at a terminal, or that new tests go in a new test
  file. It no longer points to `ract doctor --check-providers`. The hint
  is chosen from the denial the run recorded. Tests:
  `tests/test_ft_tier2_hint.py`.
- `ract setup` now sends its tool-calling request, and says what it found
  about the step agent loop, when the health reply was cut at the check's
  small token limit or held reasoning text only (a model that thinks
  first), not only for a full answer. After the health check it prints one
  line about the loop: on, off because the model did not call the tool, or
  off because the tool check could not run, with the reason and how to turn
  it on. The request has a limit of 256 tokens, up from 32, and setup waits
  up to 120 s for it (saying so first); `ract doctor` keeps its 15 s.
  `--add-provider` still sends none and says the loop setting is
  unchanged. Tests:
  `tests/setup/test_step_tools_probe.py`.

## [0.6.0] - 2026-11-04

The Interactive Session release: the interactive session and its controls,
the command on-ramp (signed grants, `/test`, the session's `!` escape), the
write gate's formatting strip, and the audit hardening of the week. The
release notes are `docs/release/RELEASE_NOTES_0.6.0.md`; the
success-condition evidence stands on the real-model legs recorded there.

### Fixed

- The session has a shell escape (CLI_EXPECTATIONS.md row 2, operator ruling
  2026-11-03): `!<command>` runs a command the operator typed, in the
  project, with the operator's authority. Only a line typed at the prompt
  reaches this path — the model never does — so no plan, no approval
  question and no grant stand between the keystrokes and the run, and the
  line says where the machine cannot confine commands. Output and the exit
  code print plainly.
- The guided-grant screen says what the grant is for before the file
  preview (F-3, the post-A beginner walk: the preview alone read as "it
  could do ANYTHING on my computer" and the walk declined out of fear; the
  one plain sentence names the one command, the ask-first rule and
  `ract policy revoke`). The ask screen's `s` (this session) choice is
  named in QUICKSTART, and `!` joins `/help`.
- The manager now sees the project's grant at plan time, and a plain "run
  the tests" ask triggers the granted test run (J11, the command slice's
  evidence row, operator order 2026-11-03 A6): the session's status line
  always knew ("this grant lets RACT run: tests") but the planning request
  did not, so on the hosted leg the model assumed the no-grant branch of the
  manager prompt and answered by inspection — twice — instead of planning the
  fix. The session now sends one facts line with the planning request (the
  grant's rule ids and the ask-first rule, never key material), next to the
  memory and retrieval blocks, and `names_a_test` also matches an explicit
  "run the tests" request, so the tier-3 offer reaches the plainest wording a
  beginner uses. Without a grant, or with nobody to answer the ask, nothing
  runs, exactly as before.
- The manager prompt no longer teaches the pre-command world (J11, the
  command slice's real-model evidence): `prompts/manager.txt` told every
  model "RACT cannot run tests or commands in this release", and on the
  hosted leg the model quoted that sentence in its plan, talked itself out
  of the granted `run_tests` path, and explained the fix instead of making
  it. The line now says the tier-3 truth: with a signed grant RACT runs the
  granted test command and asks the user before every run (offering the run
  itself after a step that changes tested code), RACT runs nothing that is
  not granted, and with no grant a step must not run tests or commands — an
  answer step may say which command the user should run. The golden-prompt
  test now pins the new sentences and forbids the old one, in both the
  repository copy and the bundled default.
- The write gate strips a Python step reply's think blocks and one outer
  code fence before the parse check (B-095, the S2 floor leg, operator
  ruling): a reply that wrapped the file in `<think>...</think>` and one
  ```python fence with prose before and after it was refused as "not a
  valid python file" and the turn died. For a target RACT parses as
  Python, the gate now removes the think blocks, then takes the body
  between the first opening fence and the last closing fence (inner
  fences stay as content), and writes those bytes byte for byte; the
  change screen and the turn summary say in one plain line how many
  characters were removed, the step event records `stripped: true` and
  `removed_chars`, and the diff shows the stripped bytes. A reply with
  no fence, an unclosed fence, or more than one separate fenced block
  is refused exactly as before, and non-Python targets strip nothing.
- The to-do store refuses a folder that is itself a link, not only paths
  under a linked `.ract` (G5, the WSL rerun): `todo_list.save` raised nothing
  when its folder was a symlink to elsewhere, so the list could be written
  outside the workspace; the folder now gets the same link refusal as every
  other state writer. Found by `test_save_refuses_a_path_through_a_link`,
  which only runs where symlinks are creatable (it skips on Windows).
- The six `.ract/` state writers that skipped `check_state_path` now take
  the B-213 link guard, closing the junction escape the G3 seam-6 re-check
  confirmed dynamically: `ract memory init` guards the memory dir before
  any sqlite connection, `ract memory apply-narrowings` guards
  `budget_overrides.yaml`, `policy.grant.sign()` guards `policy.yaml.sig`,
  `DiffApplier` guards `.ract/diff_snapshots` before the rollback backup
  `copy2`, `ConsolidationApplier` guards `.ract/consolidate_backups`, and
  `LoopController.write_report` routes `.ract/loop_report.json` through
  the same guarded `run_reporter.export_report` helper so both writers of
  that file agree. Each refuses loudly with the module's existing error,
  writes nothing to the link target, and keeps the free-path behavior.

- `ract trace verify` reports TAMPERED for an event whose
  `timestamp_ns` is out of uint64 range (negative or >= 2**64)
  instead of crashing with an unhandled `OverflowError`; the bounds
  check lives in `Event.__post_init__`, so `EventReader.load`,
  `ract trace replay/diff/to-test` and `ract verify --run` surface
  the same invalid-content verdicts and the CLI exit-code contract
  (2 for TAMPERED) holds.

- `ract config diff` redacts values the way the setup wizard's diff does
  (B-202, G3-P1): the verb flattened both ract.yaml files and printed the
  raw added/removed/changed values to stdout, so a literal `api_key` in
  ract.yaml, an explicitly supported configuration, reached CI logs in
  cleartext. Credential-named values from both files are now registered as
  known and every printed value is redacted; `${VAR}` references stay
  readable, non-secret values print unchanged, and the diff data itself
  stays raw.

- `ract doctor`'s sandbox posture comes from the live backend self-test
  (`security.command_sandbox.enforcing_backend`), the same fact
  `ract doctor --sandbox` and `/permissions` report, instead of a
  hardcoded all-False table: on a machine whose bwrap self-test passes the
  doctor now says "sandbox: enforced on this machine (linux-bwrap)" and no
  longer advises a best_effort grant there. The other property rows keep
  their meaning; process limits stay "not enforced" because the bwrap
  render applies no rlimits.

- The headless `--allowed-tools` refusal states the true reason: the tool
  layer has shipped, so the exit-2 message no longer claims RACT has no
  tools; it says a headless run has no interactive approver, so per-tool
  approvals cannot be scoped to an allowlist and the flag is not supported
  in headless mode (a session at a terminal approves tools per call), and
  the wording test asserts the new string with the exit code still 2.

- `ract trace verify` reports TAMPERED for an event whose
  `timestamp_ns` is out of uint64 range (negative or >= 2**64)
  instead of crashing with an unhandled `OverflowError`; the bounds
  check lives in `Event.__post_init__`, so `EventReader.load`,
  `ract trace replay/diff/to-test` and `ract verify --run` surface
  the same invalid-content verdicts and the CLI exit-code contract
  (2 for TAMPERED) holds.

### Added

- `/test` runs the granted test command from a session and puts the
  result into the next turn (operator order 2026-11-03 A): the run goes
  through the same tier-3 grant, pin, sandbox and command record as a
  model-requested command, with the operator's keystroke as the approval;
  with no grant it prints the on-ramp and runs nothing. At the end of an
  interactive setup, RACT now offers the guided grant once (default yes),
  and the session names the one command that turns it on.
- `scripts/release_060.py` is the release script (B-167): the ordered steps
  of RELEASE_COMMANDS.md sections A to C, a typed `yes` required before
  every machine-leaving step, a pre-flight that refuses to start without
  the mirror backup, the repair kit, a clean closed-terms gate, operator-only
  authorship on `main..HEAD` and a clean tree, and a `--dry-run` that prints
  the plan and runs nothing.

- `ract verify` checks a commit range and/or a run offline (B-039, ADR-0050
  as amended by D-174): every changed line attributed to a signed step, each
  Rootknot verified, and the run's trace chain when the run has one; a run
  without a trace is reported as a fact, and every report ends with the
  statement that command records are not part of the signed Rootknot.
- The to-do tool is wired (B-177): the step agent loop offers `todo`; the harness applies its facts after the step's work ends and keeps the list at `.ract/todo.json` in the workspace; the read-only answer loop does not offer it (it has no list to apply the facts to); `/todo` shows the list with its counts.
- The guided spec is wired (B-178): `/spec` walks the six questions one at a time, keeps each answer as written, asks for approval per section (keep it, type a replacement, ask again), checks that every acceptance line names something checkable before the file is written, and saves `SPEC.md` with the SHA-256 of the approved bytes in `.ract/spec_hash.txt`; an abandoned walk keeps its draft in `.ract/spec_draft.json` and the next `/spec` continues it. The sections are drafted from the person's own words in this slice; the model-drafted redraft needs a model call and is the stated next piece.
- The fetch question uses the network screen (B-225 part 3): a `web_fetch` approval shows the host, the allowlist entry it matches, the size cap and the follows line (the B-227 screen), with the same once/session/no answer flow; a command approval keeps the command screen. The fetch's facts carry the screen's fields, and the network screens' auction entry is gone (they have a caller).
- Text of unknown origin is marked in front of the model (B-149): each tool result arrives
  in a delimiter naming its origin (`file`, `command output`, `fetched page`, `search
  result`) and saying it is data, and text inside it cannot close the delimiter. A tier-2 or
  tier-3 proposal that follows a fetched page says `follows fetched page from <host>` on its
  card and always asks: an allow rule or a session answer does not run it.
- A grant rule may name `backend: wsl2` or `backend: container` (with an image pinned by
  digest, `name@sha256:...`; a tag alone is refused at load) (B-028, D-142). Such a rule
  does not run yet and is refused at run with the reason; nothing runs on this host in its
  place. `ract doctor --tier3` lists both backends and what each still needs.
- `ract doctor --tier3` reports the tier-3 state in one place (B-147): the grant (status,
  key, expiry, digest, largest mode), why tier 3 is off, the operator key and how it is
  protected, the unlock window, the sandbox as this machine runs it, the entry-point
  record, the session mode, which tier-3 tools the grant makes available, and the command
  that fixes each problem. `--json` carries the same fields.
- `ract policy init --guided` also finds the linter, type checker, formatter and build
  (ruff or flake8, mypy or pyright, ruff format or black, a Python build backend, and the
  npm scripts) and proposes the narrowest rule for each, network off and 15 minutes, in
  one diff under one signature (B-142). `ract policy add-rule ID -- ARGV...` adds one rule
  to a grant that holds, shows the diff and signs it again; a grant changed since its
  signature is refused.
- Verifier tools (B-023): `run_build`, `run_lint`, `run_typecheck` and `run_format` run the
  grant's rule for each kind (by id, or a known command such as `ruff check` or `mypy`) the
  same way `run_tests` does: tier 3, matched, asked, through `run_command`. Each result says
  the kind, the command id, the exit code, the time and the output digest. A failed real run,
  a named test included, makes the turn `failed` (exit 1) and the verdict names it.
- Allowlist mode and session approvals (B-113, ADR-0048 D4, D6): `/permissions allowlist` lets
  a command that matches an allow rule run without asking, up to the grant's `max_mode`;
  `/permissions ask` goes back. Remote git, output and execution flags, tier 2 and a changed
  test, conftest or runner or build configuration file still ask, in every mode; the entry
  points are recorded when the grant is signed, outside the project. `s` at a tier-3 question
  approves that exact command for the session (memory only; it does not carry over to
  `--resume`), and `/permissions` lists those approvals.
- Git tools (B-115, B-024, ADR-0048 D8): `git_status`, `git_diff` and `git_log` read; `git_add`,
  `git_commit`, `git_branch` and `git_worktree` ask once per call with the exact command; a
  staged secret refuses the commit and names the file and line; hooks run only under a grant
  rule with `git_hooks: true`. `git_push` needs a grant rule for it, a signed handshake for the
  remote and branch, and the operator's yes. Every git call runs with fsmonitor off, no hooks,
  no pager and no external diff.
- `web_fetch` (B-116, B-026, ADR-0048 D11): https only, to the grant's `allow_domains`, every
  redirect checked, private, loopback and metadata addresses refused after resolution, a body
  cap, HTML reduced to text, the result labeled external; `--no-network` refuses it.
  `web_search` has no provider and says so.
- On Linux, a tier-3 command runs inside bubblewrap once a self-test inside it shows that a
  write outside the workspace, a host file, the network and the host's processes are out of
  reach (B-114). `ract doctor --sandbox` says, for this machine, what confines a command and
  what does not (B-025). On Windows and macOS grants still say `best_effort`.
- The harness signs what it writes (S-015b): each file a turn changes gets a v4 Rootknot, and
  `ract provenance verify` passes on it; the turn says signed only when every changed file's
  knot verifies, and names any that does not.
- `session.started` carries the session id and the context window when the probe measured it
  or `ract.yaml` declares it; the status line shows both (B-084).
- Session modes: `/mode plan` (the planner proposes, nothing runs or is written), `/mode default`
  (RACT asks before each step that changes a file; a step that only answers is not asked
  about), `/mode auto-accept` (changes are applied without asking). The session starts in
  `default`. The mode is in the status line and comes from the same setting the approval
  uses. `unrestricted` is refused: it needs the tier-3 policy, which this release does not
  have.
- `ract -p` starts in `default` mode too. With no terminal to ask, a step that would change a
  file is refused (exit 3) and the hint names `--accept-edits`, the flag that lets the run
  change files. Answers need no flag. Scripts that let `ract -p` edit files must add
  `--accept-edits`.
- `/undo` and `/redo` in the session, `ract undo` and `ract redo` in the shell: reverse the last
  turn's file changes from its backup. Files the turn replaced are restored and files it created
  are removed; a file you changed after the turn is listed and left alone unless you pass
  `--force`. The undo keeps its own backup, so `/redo` reverses it once. Works outside a git
  repository. The backups and their manifests live in the user state directory, so a cloned
  repository cannot ship one, and every path in a manifest is checked to stay inside the
  workspace, with `--force` too; a refused entry is listed. Interim and file-level;
  checkpoints will replace it.
- The end of each turn is the harness's account, one fact per line: the verdict; what changed
  with lines added and removed (`src/calc.py (+1 -1)`); where the previous versions are; whether
  RACT ran tests; what the plan assumed, with the planner's confidence; how many model requests,
  how long and how many tokens. When the reply says tests pass (or "verified", "done and
  tested") in a turn where RACT ran none, a line says that nothing checked it. Prose after a file
  change is labelled `model summary`. `turn.finished` carries `diffstat`, `undo` and
  `verification.claims`. Line counts compare each file with its copy from before the turn, so
  your own uncommitted edits are not counted and no git repository is needed.
- `ract "<intent>" --json` prints the `ract.result/1` object, as `ract -p "<intent>"
  --output-format json` does; with run flags that path cannot take it is a usage error. Before,
  `--json` with an intent printed the human output.
- `ract setup`: first-run setup. It checks the machine, offers a model server already running on
  a default port (llama.cpp, Ollama, LM Studio, vLLM) or one named in `RACT_BASE_URL`, and
  otherwise asks local or cloud. For a local model it suggests one that fits the memory you give
  it, from a dated table in `src/ract/setup/model_tiers.yaml`, and prints how to start it; it
  never downloads. For a cloud provider it names the key's environment variable and checks only
  that it is set. It writes `ract.yaml` atomically and never over an existing one
  (`--reconfigure` writes a draft and shows the diff), runs one tiny request, offers `git init`,
  and prints the next command. `--answers FILE`, `--print-defaults` and `--yolo` work without a
  terminal. Bare `ract` in a directory without `ract.yaml` offers setup, and every "configuration
  file not found" error points to it. The memory suggestion is a share of the machine's total
  memory, shown with what is free right now and a warning when that is less than the model
  needs. When setup opens the session it suggests a first request.
- Egress ledger. Every request RACT sends to another host (model providers, health checks, web
  search, MCP servers over HTTP, GitHub releases, the skill marketplace) leaves one record in
  `egress.jsonl` in the user state directory: purpose, host, status, time, bytes each way and
  the tokens the provider reported. No path, query, header or body is kept. `/cost` in the
  session and `ract doctor --egress` read it, and the `cost` field of `ract -p
  --output-format json` is filled from it. Tokens are null when the provider reported none.
  `docs/EGRESS.md` lists every outbound site.
- Ask mode. `/ask <question>` in the session, `ract run --ask` and `ract -p --ask` answer a
  question in one step, with no plan and no file written. The prompt for `ract -p` may now also
  follow the flags.
- Interactive session. `ract` with no arguments on a terminal, or `ract repl [--config PATH]`,
  opens a prompt. Plain text runs as an intent. `/plan`, `/loop`, `/set`, `/settings`,
  `/session`, `/providers`, `/config`, `/doctor`, `/report` and every other verb work as slash
  commands. Context carries between turns through a session id, history and tab completion use
  `readline` on Linux and macOS (Python on Windows has no `readline`, so on Windows the session
  has neither yet), and a failing command never ends the session. It dispatches
  through `ract.cli.main`, so tier policy and approval modes are unchanged. No new dependency.
- A step that replaces an existing file now sees that file's current contents and is told to
  return the complete updated file.
- Test fixture: a scripted OpenAI-compatible model server (`tests/fixtures/fake_model_server.py`)
  with streamed text, native tool calls, the JSON fallback envelope, reasoning output,
  truncation, stalls and server faults, plus request recording. Usable from pytest and from the
  command line for walkthroughs. Standard library only; nothing in `src/` imports it.
- `ract.tool_calls`: reads a model reply as tool calls, a final answer, or a named failure.
  It tries native `tool_calls`, then `<tool_call>` tags, Harmony channel markup, fenced JSON,
  RACT's JSON envelope, bare JSON and Python-style calls, and records which form worked.
  Unparsed tool-call markup is never accepted as an answer. Unique near-miss tool names and
  argument keys are repaired and the repair is reported; ambiguous ones are refused with a hint.
  A reply cut off at the output limit is explained with token counts. Loop guards stop a turn
  that repeats the same call three times or hits the same failure twice. Nothing in the module
  runs a tool; the read-only tools loop below uses it.
- Plan approval (ADR-0049 D12). In `default` mode, a plan of two or more steps that changes a
  file is shown once, before the first step, and you answer `approve`, `skip <n>` or `cancel`.
  Approved files are not asked about again step by step; a file the plan did not list, or a
  tool call, still asks. Skipped steps are reported as skipped by you and recorded in the run
  checkpoint. `cancel` runs nothing and the turn ends `refused`. Ctrl-C at the question cancels
  the turn. `ract -p` in `default` mode refuses such a plan before any step (exit 3) and names
  `--accept-edits`. A resumed plan is not asked about again.
- Read-only tools: `read_file`, `list_dir`, `glob` and `grep` (ADR-0047, tier 0). Paths stay
  inside the project, after links too; files RACT never sends are refused; `.git`, `.ract`,
  links and gitignored paths are skipped in walks unless asked. `grep` uses ripgrep from your
  `PATH` (never one inside the project) and falls back to a built-in search. Every result is
  labelled as untrusted file content and checked by the outbound scan before it reaches a
  model.
- An answer step may read the project with those tools before it answers: the model asks for a
  tool, RACT runs it through the tool gate and returns the result, and `tool.call.started` and
  `tool.call.finished` are in the event stream. Limits in `ract.yaml` under `agent`:
  `max_turns` (40), `max_tool_calls` (64), `max_wall_seconds` (1800); `agent.read_tools:
  false` keeps the single request. A model that repeats a call or a failure is asked for a
  summary without tools, and a reply that is a plan where an answer was asked for is asked
  again once in plain words. Tools are offered in the prompt with RACT's JSON envelope; native
  tool calling per provider is not used yet.
- File and line citations in an answer (`src/calc.py:12`) are checked against the repository.
  The end of the turn prints how many are verified, unverified or not checked and names each
  unverified one with the reason; `turn.finished` carries them as `citations`.
- UX walkthrough tooling: `tests/ux/terminal_driver.py` runs a program in a real pseudo-terminal
  (ConPTY on Windows, `pty` elsewhere) and records output with timestamps;
  `python -m tests.ux.run_baseline` runs the session journeys against the fake model server and
  saves transcripts, timings and redacted paths. Baseline transcripts and a defect list for the
  current session are in `docs/ux/baseline/`.
- `review: advisory` in ract.yaml: after each step that writes a file, the model reviews the
  change with a fresh context and reports findings with file, line and quoted evidence. RACT
  checks every finding against the repository, drops what does not check out, and shows the rest
  below the turn summary as advice; a review never changes whether a step is done. Off by
  default; `/model` shows the setting.
- `review: retry`: the defects a review finds and checks against the repository go back to
  the step once, as untrusted advice, and the step is written again through every check a step
  passes. A step retries at most twice in all (a reply cut off at the limit counts); with that
  used, the findings stay advice and the summary says so.
- `/diff` in the session shows the last turn's changes from the copies it saved, and `/undo
  list` shows each checkpoint with its time, its files and its turn.
- `ract -p --output-format json` adds an `error` object to `ract.result/1`: null on success,
  otherwise `kind` (`usage`, `config`, `provider`, `refused`, `cancelled`, `budget`,
  `stdin_stall` or `internal`), `message`, `hint` and `exit_code`. The errors found before the
  turn starts (no prompt, no config, a stalled stdin) now print a result in JSON mode too. The
  other keys and the exit codes are unchanged.
- `/review` in the session goes through the last turn's changes hunk by hunk: accept (`a`),
  reject (`r`, the turn's saved copy of that hunk comes back), edit (`e`), skip (`s`), or
  accept (`A`) or reject (`R`) the rest of the file. A file the turn created is removed when
  rejected, a file it deleted can be restored, and `/undo` still reverses the whole turn
  afterwards. The turn summary's way-back line names it.
- The egress ledger records which run, plan step and role (`manager`, `executor`, `reviewer`)
  each request belongs to, ids only; `/cost --by step` and `/cost --by role` group the model
  requests that way (`--by purpose` is the default). Older records read as before.
- Write tools and the step agent loop (ADR-0047, B-110), off until you turn them on with
  `agent.step_tools: true` in `ract.yaml`. A step that writes a file then works with
  `write_file`, `edit_file`, `delete_file`, `move_file`, `apply_patch` and `repo_map` in its own
  worktree: a change to an existing file needs the digest the model read, the step's file still
  passes every check before it is written, and other files the step changed reach yours only
  through the apply, which skips a file you changed meanwhile. A control or
  executable-configuration file (`AGENTS.md`, `.github/workflows/`, `.envrc`) is tier 2: in a
  session RACT shows the change and asks; with nobody to answer, or with `--yolo`, it is
  refused, and nothing a model writes approves it. The loop stops at `agent.max_turns`,
  `agent.max_tool_calls`, `agent.max_wall_seconds` and `agent.max_tokens_per_step`; when a call
  fails, the calls after it in the same reply do not run.
- `/checkpoint` lists the checkpoints, numbered, newest first, and `/restore N` goes back to
  checkpoint N by reversing every later turn, newest first, with the rule `/undo` uses: a file
  you changed since RACT wrote it is skipped and named, and the walk stops there. `/redo`
  brings back the last turn reversed. Every apply also keeps the snapshot it started from under
  `refs/ract/checkpoints/<checkpoint>/<n>`, so `git gc` does not remove it; the refs go when the
  checkpoint's saved copies are pruned.
- `/rewind` lists the turns that changed files by what you asked (a key in a request is
  masked), numbered; a number goes back to that turn as `/restore` does, and Enter keeps
  everything. Esc Esc at the prompt runs it where the prompt uses readline; the Windows console
  clears the line on Esc, so there it is `/rewind`.
- `--no-network` and `RACT_NO_NETWORK=1`: every request to a host that is not this machine is
  refused before it connects, named by purpose and host, recorded in the egress ledger, and the
  run exits 3. A model server on `localhost` still works. Nothing in `ract.yaml` turns it off;
  `ract doctor --egress` shows whether it is on.
- With `agent.step_tools: true` in the asking mode, a step's changes are proposed before they
  reach your files: each file is shown hunk by hunk (`diff.proposed`) and you accept, reject,
  edit or skip each one (`diff.reviewed`); only what you kept is applied, with the digest check
  (`change.applied`). A rejected hunk is never written to your files. A review that ends
  without an answer applies nothing and names the branch the proposal is on. The review
  replaces the per-step question for a step that writes a file; a tool call still asks first.
  `--yolo`, auto-accept and runs with nobody to ask apply the step as proposed.
- The tier-2 question takes `y` (once), `s` (the same files for the rest of this session) or
  no. An allowance for the session lives in memory only: `/resume` and a new process start
  without it, and the question then says "approvals from session <id> do not carry over".
- With `agent.step_tools: true`, a step that would change files in a folder that is not a git
  repository first offers, as a tier-2 action, to run `git init` and commit the current files,
  with the count and the sensitive names it leaves out (`.env` and other secret-shaped names
  are never committed). On no, or with nobody to ask, nothing is changed and RACT says how to
  enable edits later; questions about the code work without it.
- The operator key and the signed tier-3 grant (ADR-0048 D2, D3, D13). `ract policy keygen`
  makes an Ed25519 key in the user config folder, encrypted with a passphrase typed at a
  terminal (`ract-operator-key/1`: scrypt and AES-256-GCM; never from a pipe or an environment
  variable), and pins its public key. `ract policy init --guided` finds the test runner,
  proposes the narrowest rule (`[python, -m, pytest]`, network off, 15 minutes), explains each
  field, shows `.ract/policy.yaml` as a diff and signs it on one yes; `ract policy sign`,
  `status` and `revoke` do the rest. A grant holds only when your pinned key signed it for this
  folder and it has not expired or been revoked, so a cloned repository's grant grants nothing.
  The session's status line says `T3 off (no grant)`, `T3 off (grant expired <date>)` or `T3
  ask`, a notice says why a grant does not hold or that it expires within seven days, a change
  to the grant during a session suspends tier 3 until `/permissions resume`, and `/permissions`
  shows the grant. No platform confines commands yet, so every grant says `sandbox:
  best_effort` and RACT says so; the signing key stays unlocked in memory only where commands
  are confined (`unlock_window_minutes`), and `/permissions lock` closes it.
- `run_tests` (ADR-0048 D4 to D6, B-112): under a signed grant's test rule, the model can run
  the project's tests, and a request that names a failing test ends with that test run: the
  verdict says it passed or failed and the summary shows the run. Every run asks first in a
  session (`Run it once? [y/N]`), showing the full command, the resolved program, the folder,
  network and that no sandbox confines it here; `--yolo` and runs with nobody to ask never run
  one. Shells, inline code (`python -c`), `xargs`, `find -exec`, package publishing and RACT's
  own governance never run; a program planted in the project does not satisfy a rule for the
  real one. The command gets a scrubbed environment and its own home folder, stops at its time
  limit, and is recorded in the project's `commands.jsonl`: command records are in the trace;
  they are not part of the signed Rootknot. When the named test does not run, the summary's last
  line says why.

### Changed

- A signed file's record sits beside it (`src/.calc.py.rootknot.json`), and the turn
  summary names it: commit it with its file to keep the record (D-143). `turn.finished`
  and the headless result carry `provenance.sidecars`; `/undo` takes it back with its file.
- The session's screens come from the views: the guided grant flow, `/permissions`,
  `/checkpoint`, the `/restore` preview (what goes back and what is left alone, shown before
  it runs), the proposed-change line, the apply result, the test-run summary, the verdict and
  the workspace lines.
- README, QUICKSTART and PHILOSOPHY no longer claim what this release does not do:
  `receipt-export` prints receipts and uploads nothing, skill templates are not signed, and no
  backend enforced the step sandbox (S-017, docs/CLAIMS_AUDIT_2.md).
- `ract run --loop --yolo` exits with the code of the cause that stopped the loop and
  prints it (`halt: T5 BUDGET_EXHAUSTED: outcome budget, exit 4`): T1 0, T2 and T4 1,
  T3, T6, T8 and T9 3, T5 4, T7 6 (D-122). It used to exit 0 for every stop but a
  regression. docs/EVENTS.md lists the table, and a test keeps it equal to the code (B-122).
- `ract handshakes approve` signs the approval with the operator key, asked at a terminal;
  an approval without that signature is listed as unsigned, unlocks nothing and still blocks
  the step's commit (ADR-0048 R2). The intent-recompile key and the per-run sandbox and ALM
  keys live outside the project now; the old places are read once more with a warning, and
  `ract policy migrate-keys` moves them (R3). See docs/UPGRADING.md.
- `ract run "<intent>"` with no terminal (a script or a CI job) no longer changes files without
  a flag: it stops with exit 3 and says to pass `--yolo`, or to use `ract -p --accept-edits`.
  Questions that write nothing still run. `ract run --loop` needs `--yolo` until the loop can
  ask. Scripts that ran `ract run` to change files add `--yolo` (docs/UPGRADING.md).
- `ract session list|export|import|backup|restore` keep their store in `.ract/sessions`, the
  folder the interactive session and `ract plan export` already use, instead of
  `.ract_sessions/`. The first time one of them runs with the default store, sessions saved in
  `.ract_sessions/` are copied in (a session already there is kept) and a notice says so; the
  old folder is left as it was and can be removed. `--store` still names any folder.

### Fixed

- `ract config diff` redacts values the way the setup wizard's diff does
  (B-202, G3-P1): the verb flattened both ract.yaml files and printed the
  raw added/removed/changed values to stdout, so a literal `api_key` in
  ract.yaml, an explicitly supported configuration, reached CI logs in
  cleartext. Credential-named values from both files are now registered as
  known and every printed value is redacted; `${VAR}` references stay
  readable, non-secret values print unchanged, and the diff data itself
  stays raw.

- `test_a_deleted_signed_file_is_attributed_at_the_earlier_commit` no longer
  flakes under load: the workspace fixture writes `src/calc.py` with the
  platform's line endings, and this test turns `core.autocrlf` off, so the
  CRLF file on disk and the LF blob the index cached for it were two
  different contents. Whether the base snapshot restaged the file then
  depended on git's same-second stat-cache race, and when it did not, the
  apply-time guard saw the working file's blob differ from the step's base
  blob on a file nobody touched. The test now pins the file to its exact
  declared bytes before it commits the base, so the tree it builds matches
  what its own premise says it holds.

- `ract verify`'s deleted-file branch applies the line-ending rule (audit
  follow-up): a file deleted after a step signed it now verifies in a
  repository that normalizes line endings (core.autocrlf), where the
  committed blob is LF while the sidecar signed the CRLF disk bytes. The
  knot is first checked against the bytes at the earlier commit as before;
  when those fail, the check retries against the bytes a checkout of that
  commit would hold under the repository's declared normalization, and the
  report says plainly which bytes matched. No silent equivalence: a
  repository without a declared conversion still fails the deletion.

- `docs/EVENTS.md` documents every kind in the closed `EventKind` vocabulary
  (audit round 2, seam 1): eight kinds that had live producers but no schema
  entry (`investigator.report`, `plan.rewritten`, `plan.risk_assessed`,
  `reversal.suspicious`, `sidecar.header.legacy_fallback`,
  `trace.incremental_verify_resumed`, `trace.torn_tail_detected`,
  `trace.verify_completed`) now carry their payload schemas, and
  `tests/docs/test_every_legal_kind_is_documented.py` fails when a registered
  kind drifts out of the document again.
- The small documentation gaps are closed (B-221): the ADR-0049 rollout table records
  that plan `edit` is built; TIER3.md says how `/permissions allowlist` is reached and
  loses the internal note and the citation to a walk that was never recorded; the
  QUICKSTART table lists `/model`, `/diff`, `/context`, `/sessions`, `/resume`, `/queue`,
  `/clear`, `/help` and `/permissions`; the README exit codes add 4 (budget) and give the
  Windows virtualenv activation beside the Linux one; PROVENANCE.md says `.ract/` and
  names the four `provenance verify` results; PROVIDER_SETUP states the retry defaults
  its example uses; and docs/USE_CASES.md renders the use-case catalog.
- The docs say what the code does, round 2 (S-017): the trace writer stays
  unwired (D-166) and `ract trace` names six verbs, `verify` included; the
  threat model opens with what this build enforces and its tier-2 row matches
  the runner, which leaves the approver unset for headless and `--yolo` runs;
  the harness page drops the enricher and signature registry that do not
  exist and keeps the skill registry the harness loads at `.ract/skills/`;
  ARCHITECTURE.md's termination contract names T1 to T9, not T1 to T7, and
  its trace section lists the `verify` verb. Two docs tests pin the contract
  against `TerminationCause` and the shipped trace subverbs.
- Draft release notes for 0.6.0 in `docs/release/RELEASE_NOTES_0.6.0.md`
  (B-151): what 0.6.0 is, the Unreleased changes grouped, the experimental
  label for the sandbox, git and network slices, and the S1 to S7 success
  conditions as the readiness table states them.
- docs/UPGRADING.md walks the upgrade from a real 0.5.2 install: the session-store move
  gets a "What changes" bullet and a "What to run" step, so the walk ends with a clean
  `git status` instead of a stray untracked `.ract_sessions/`. Walked against the tree with
  keys in the old layout; evidence in docs/release/UPGRADING_WALK_2026-11-02.md (G6).
- The CLI wording tests pin the terminal width they assert against (B-138):
  `tests/test_cli_wording_b083.py` sets `COLUMNS` and `NO_COLOR` for the
  child process, so the doctor table folds its cells the same way at any
  ambient width and the next-action phrase survives the flattening.
- `ract skills install` writes where the harness reads (S-017 follow-up,
  B-10skills): installs used to resolve their registry to the `--config`
  parent and landed in `skills/` at the project root, while the harness, the
  initializer and `ract doctor` read `.ract/skills/`, so an installed skill
  was never seen. All install paths now target `.ract/skills/`, skills an
  older release left in the project-root `skills/` are copied into
  `.ract/skills/` once with a one-line notice on stderr (the B-079 shape:
  the old folder is left as it was, a mark in the new store makes it once),
  and the registry takes the state-path guard so nothing writes through a
  linked `.ract`.
- The rollback restore's per-entry project-file writes are atomic too (B-10roll,
  batch-8 follow-up): each entry's payload now goes to a fresh temporary file in
  the target's directory and one rename, so a crash mid-restore leaves the project
  file with its pre-restore content instead of a truncated write.
- `ract verify` covers the deleted-file sidecar path with a test (B-236
  follow-up, N2 batch-7 review): a file a commit deletes is checked against
  the bytes at the earlier commit, and the report says what is true.

- Docs match the code at the round-2 audit (seam 4): docs/HARNESS.md no longer
  names a `SignatureRegistry` that does not exist (per-file Rootknot sidecars and
  `ract provenance verify` are what this build ships); docs/EVENTS_SESSION.md says
  `--json-schema` is refused with exit 2 in this release instead of documenting a
  `structured_output` field that is never emitted; docs/THREAT_MODEL.md puts the
  operator key in the user config directory (ADR-0048 D2) with the sandbox and ALM
  keys under `.ract/`, and carries the env allowlist counts (39 allowlist names,
  202 NEVER_PASSTHROUGH); README's exit-code list gains 4 (a budget was used up);
  `VERB_DESCRIPTIONS` drops the undispatchable `loop` alias entry.
- CHANGELOG history: 153 double-decoded em-dash mojibake sequences in the 0.5.2
  through 0.2.0 sections restored to "-".
- `ract verify` reads the commits, not the working tree (B-236): the line-ending
  fallback runs only when the later commit is HEAD; only sidecar files count as
  RACT's own record, so any other path under `.ract/` is reported as not written
  by RACT; and away from HEAD the knot records are read from the later commit,
  with any working-tree read said plainly in the report.
- The offload store writes the stored output through `check_state_path` and a
  fresh temporary file (B-238): a hard link planted at the file name is replaced,
  not written through; the stub's first and last lines pass the outbound scan
  before they can reach a request; and a handle naming a Windows device (con,
  nul, com1) is refused on every operating system.
- Writers of the workspace and of RACT's state no longer use a predictable
  temporary file name (B-224, the class B-212 closed in the write tool):
  the per-hunk review restore, the plan approval store, the trust store, the
  signed-grant records (revoked list, entry points, guided policy, the pinned
  operator record), the setup config write, the signing sidecar header and the
  assumption snapshot all write through a fresh temporary file and one rename,
  so a link planted at a name is replaced, not written through.
- Every git command RACT runs for itself (step worktrees and commits, snapshots, reviews, the
  history and policy reads, `ract step diff`) starts with the full hardening (B-206), and the
  tool gate lists no file that no longer starts a process.
- One file lock is shared by the assumption log, the suite chain, the workspace chain, the manifest
  ledger and the run marker (B-207); each still names its own file when another process holds it.

- The setup wizard's questions and hints use plain words (B-168), and README, QUICKSTART, TIER3 and
  ARCHITECTURE no longer say false things about this build: `--loop` needs `--yolo`, `--yolo` is off by
  default, and no run writes a trace file yet (B-219, B-223).
- A path sent to a model is checked by what it resolves to (B-211): a junction or symlink
  such as `lnk -> .ract` no longer lets `lnk/sessions/x.json` reach a never-sent file.
- Two `--loop` runs that start at once no longer both write the run id (B-207): the run-marker
  lock reports a lock it cannot take instead of going on without it.
- The grant's signature and the handshake registry are written to a fresh temporary file,
  synced to disk, then renamed into place (B-207): a crash no longer leaves an empty or half
  written file, and two writers no longer share one fixed temporary name.
- A file write goes through a fresh temporary file with a random name (B-212): a hard link
  planted at the old fixed name `.NAME.ract-tmp` no longer sends the write outside the workspace.
- One address check covers every way an address reaches RACT (B-200): setup's question,
  `RACT_BASE_URL` and `OPENAI_BASE_URL`, an answers file, ract.yaml and the provider probe. An
  address with a user name, a password or a key in its query is not used, and the sentence does
  not repeat it. Error messages show an address without those parts, and every line RACT prints
  to stderr is redacted.
- A user name or password written in a provider url before the host is no longer printed in
  notices, refusals or the doctor's advice (B-199). Such a url is refused when ract.yaml is
  loaded, by a sentence that names the provider and not the url, and the probe does not contact it.
- `ract doctor --check-providers` no longer prints the start of a key that a server echoes in
  a long error body (B-198): the body is masked whole, then cut. Every cut of a server reply or
  of an error's text is masked the same way, and a test keeps it so.
- In a headless run, an approval nobody can answer (a tier-2 change, a tier-3 command or fetch)
  is now emitted as `approval.requested` and `approval.resolved` (`by: unattended`) and listed
  in the result's `denials` (B-193). `--fail-on-denial` stops the run at the first one and
  exits 3; it was parsed and never read.
- A refused turn reports the outcome `refused` with exit 3, as the loop does (B-196); the turn
  said `failed`. A trusted headless run lists the extensions it loads in `session.started`, and
  the documented extension kinds now include `command` and `network`.
- A step whose provider could not be reached is shown as failed, as the turn is, and no longer
  as refused (B-196): a step is refused only when the turn exits 3 for its error.
- `ract setup --reconfigure` and `--add-provider` show a diff that masks a literal key already in
  ract.yaml and keeps `${VAR}` references (B-202). MCP connection errors, a server's own error
  output and `ract mcp call` results are redacted before they are shown.
- A broken `ract.yaml` is reported by line and column only (B-202): the YAML error text quoted
  the broken line, so a key written on it was printed by `ract doctor`, `ract run`, a session,
  headless runs, the preflight check and setup's answers file.
- An unset key variable (`api_key: ${VAR}`) and the other configuration problems now exit 2
  with `error.kind: config` in a session, `ract -p` and `ract run` (B-194); they exited 1 with
  `internal`. The providers and the exit table share one list of these sentences, and `ract run`
  uses the same exit table as the other runs.
- An approval screen shows the change, command or path it asks about as written (B-184):
  indentation and double spaces are kept, a tab is shown as `\t`, and a line breaks only where
  it passes the width. A combining mark no longer starts a continuation line. Every approval
  screen escapes control, format and direction characters the same way (B-204); four screens
  printed U+061C and the zero-width characters raw.
- An allowlisted command asks when a runner configuration or test file it would load changed,
  whatever the case of the file's name (B-215): `PYTEST.INI`, `Pyproject.toml` and
  `sub/Conftest.py` were not recognized, though Windows and macOS open them by any case.
- RACT no longer writes its state through a link or junction under `.ract` (B-213): the memory
  arena, plans, sessions, run checkpoints, undo copies and pending patches refuse with a plain
  sentence when `.ract` or a folder in it is a link. A cloned repository could point
  `.ract/memory` outside the project, and the arena was written there.
- A message with brackets in it is shown as written (B-185): `[line 3, column 2]` or a path like
  `C:/proj/[draft]/ract.yaml` was deleted from the line, and `[/bold]` stopped the turn with an
  error. The plan lines of `ract run` show the model's brackets as text too.
- One list decides which file names hold secrets (B-205): the model's reads, writes, the step
  snapshots, git staging and the threat model agree on it. Every OpenSSH private key name, key
  stores (`.p12`, `.pfx`, `.jks`, `.keystore`, `.ppk`, `.kdbx`) and token files (`.netrc`,
  `.pypirc`, `.git-credentials`) are secret; an env file whose last suffix is example, sample,
  template or dist as written is a placeholder (`.env.local.example`; `.ENV.EXAMPLE` stays secret).
  `id_ecdsa` and `id_dsa` were shown to the model.
- RACT no longer runs a bare `git worktree prune` (B-230): it drops only its own step worktree
  registrations whose folder is gone, and never one that the other system (Windows or WSL) made
  in a repository used from both.
- RACT's own git reads in the historian, the fences, the step commits, the worktrees and the
  setup check start git with the full hardening (B-206), so a repository's fsmonitor or hooks
  no longer run a program for them.
- RACT starts git by its full path, and on Windows no program it starts is taken from the
  current folder (B-214): a `git.exe` a repository put at its top could run in place of git. A
  program name with a dot in it, such as `python3.11`, is now found on PATH on Windows.
- The `--loop` test run no longer inherits provider keys, and `ract run` and the loop redact what
  they print and store (B-201): streamed text and step results on the screen, the test output in
  the loop report, the session files and the error memory. A key the run knows is shown as
  `[redacted]`.
- Each mode word has one meaning in a session (B-191): `/mode` sets how file changes are handled
  and its text starts with "File changes:"; `/permissions ask|allowlist` sets how tier-3
  commands are handled and says "Tier-3 commands:". `/set auto` is retired, because `/set auto
  on` selected the mode that asks; it now names `/mode default` and `/mode auto-accept`.
  `/set mode` is now `/set task`, and the old name still works for now.
- The tier-2 git questions (commit, branch, worktree) and the sandbox section of `ract doctor`
  now show the screens designed and walked for them (B-225); the exact git command stays on the
  question. A machine whose sandbox does not run commands reads "best effort, not enforced on
  this machine".
- The session's event stream tells the truth in more places (B-195): an interrupted turn says
  what changed is not known (it said the folder was not a git repository), `mode.changed` carries
  the real tier-3 state, a turn started from the queue says `queued`, the events follow the
  session after `/session` and `/resume`, and `session.resumed` and `session.rewound` are emitted.
- An edited plan is announced again with its assumption, confidence and the planned flag
  (B-195): the summary lost the plan's assumption line after an edit.
- The WSL mutation runner reads the distribution list right (it took the list's header for a
  distribution), passes `RACT_MUTATION_TARGETS` and `RACT_TEST_RUNNER` through `WSLENV`, and
  refuses a network path with a sentence (B-231). With no running distribution it says so and
  runs nothing.
- Program text and help say what is true (B-220): a run's provenance warning and `ract
  provenance verify` no longer say runs do not sign; the `--bare` help says it holds for trusted
  repositories too; `ract trace` takes a run id, a run folder or an events file; the `whisper`
  and `refactor` examples run; `ract memory <sub> --help` shows the sub-verb's help; the global
  `-p`, `--no-color`, `--plain` and `--no-network` are in `ract --help`; `ract -p --help` lists the
  stdin rule and every exit code; `ract setup --help` lists its exits.
- Doctor advice, the model list and the no-config notice wrap by terminal columns (B-210), so wide
  characters no longer push a line past the edge.
- In a session's auto-accept mode a tier-2 call (a commit, a branch, a control file) asks
  at the terminal, as a tier-3 command does; auto-accept covers file edits only (D-145).
  Headless runs and `--yolo` still refuse tier 2 and tier 3.
- `git_commit` scans the commit message for secrets as it scans the staged files, and refuses
  before the question when it finds one (D-145).
- The tier-3 entry-point record is bounded at run entry (B-148): at most 5000 entry points,
  64 MiB and 10 s. Past a bound the record is unknown, so every tier-3 command asks, and the
  turn says which bound was hit. A very large repository no longer makes this read slow or
  large in memory.
- A step worktree an ended RACT process left in `.git/ract-worktrees` is removed when the
  next session starts, and the session says so (B-146); only worktrees RACT made and no
  running process owns are touched. `/exit` after an interrupt waits up to 10 s for the
  step's cleanup and, past that, names the worktree and the `git worktree remove` command.
- On Linux, Ctrl-C mid-stream then `/exit` no longer leaves a step worktree listed (G-249):
  the cancel ends the stalled model read at once, a worktree whose git was cut short is
  pruned, and the session removes its own step worktrees when it ends. Esc Esc reaches
  `/rewind` at once on a POSIX terminal whose system inputrc binds Esc Esc sequences.
- Every line `ract setup` prints wraps to the terminal width (40 to 80 columns), with a
  hanging indent (B-163); at 60 columns five of them ran to 64 to 124 characters. A diff
  is printed as it is.
- Setup's questions and the note that a key was withheld wrap to the terminal width too
  (B-164); at 60 columns they ran to 64, 87 and 227 characters.
- A model server that echoes the key in its error body (for example a 401 that repeats the
  Authorization header) no longer gets the key printed (B-165): the provider redacts the
  body whole before it shortens it, in every error text it makes, and setup redacts what
  it prints. `ract.yaml` never held the key.
- In the hunk review of a proposed change, `s` (skip) applied the hunk; it now makes no
  change to what is on disk on every review screen (B-183): a proposed hunk is not applied
  (`s skip (do not apply it)`), and in the post-turn `/review` the hunk stays as the turn left
  it (`s skip (leave it as it is)`). Only `a`, `y` and `yes` accept a hunk. The whole-file
  questions say when an answer is not understood and show the choices again.
- A turn whose tests passed and that then changed a file again now reports `stale`, not
  `verified` (B-192): the turn counts every write that changes a file's content, the step
  tools' writes included, and each test run keeps how many came before it. A test run that
  collects no tests reports `no-tests`. The headless `ract.result/1` carries the same status.
- `RACT_PRESET_BASE_URL=preset=url` points a preset at another address in what `ract setup`
  writes, for tests and walks against a fake server (B-160d). It is a security-class
  variable that `ract doctor --env` shows, and it never pairs a key with a host: only
  `RACT_KEY_HOSTS` does, so a key is withheld from an overridden address. A malformed value
  (not `preset=url`, an unknown preset, credentials) refuses setup and sends nothing (G-265).
- `ract setup --add-provider` adds a second endpoint to an existing `ract.yaml` (B-160c):
  the same questions, a diff before writing, the same health check on the new provider;
  the manager provider stays, a provider of the same name gets a numbered name, and the
  new block is added as text, so every other line of the file, comments included, is kept.
- `ract setup`'s provider list says `(no key needed)` for the presets that read no key
  (llamacpp, lmstudio, ollama, vllm), where it printed `(key in )`, and picking one no
  longer prints an empty variable name (B-160e).
- After a preset is picked, `ract setup` prints the address it uses and the variable it
  reads, one line each (B-160b); the key's value is never shown.
- When no model server answers on the default ports, `ract setup` asks once for your
  server's address (B-160a). A typed address that answers is written to `ract.yaml`; one
  that does not is named (`nothing answered at <address>`) and not written; one holding a
  user name or password is refused before any request, and not echoed. Looking again
  and still finding nothing now writes no config, where it wrote Ollama's default address
  and its check failed; typing `skip` is the explicit way to write that default.
- The git tools are harder to walk around (G-239). The commit's secret scan reads every
  staged file whole from the index, so a line starting with `++`, a binary or `-diff` file,
  a large file or a U+2028 separator no longer hides a key; it also finds `sk-ant-` keys and
  bare 40-character AWS secrets, and a scan that cannot run refuses the commit. `git_add`
  and `git_commit` refuse `.env`, `*.pem`, `*.key` and `id_*` key files by name. A project
  that is not its own repository's top folder, a repository whose config defines a filter
  program or whose attributes name an undefined filter, a link on the worktree path, and a
  push from a repository whose own config sets a transport, proxy, credential helper or
  other URL are refused. Signing is off for every git call. The tier-2 question quotes the
  command and, for a commit, lists the staged files with their line counts and the scan's
  result; the commit runs only if the staged change is still the one shown. The push
  question shows the resolved push URL and commit, and its handshake id is
  `git-push:<URL>:<branch>:<commit>`, so one approval covers one URL and one commit.
- `web_fetch` asks before every fetch in every mode (D-144; "for this session" covers that
  exact URL), and resolves a host only after the string check, the secret scan of the URL
  and the answer, then connects to that vetted address with the host name kept for TLS
  (G-238). The body is read raw with no content coding up to the cap, one 60 s deadline
  covers DNS, redirects and the body, a control character in the URL is refused, the grant
  pin is read again after the question and before each hop, NAT64, 6to4 and mapped IPv6
  forms of inner addresses are refused, and a connection error is a plain refusal.
- A malformed tool call is answered plainly and never reaches a tool (B-140): a call to a
  tool the loop does not offer gets the offered names back, arguments that do not fit get
  what was wrong and the fields the tool takes, and arguments encoded twice as a JSON
  string are decoded once more. Three malformed calls in one step end it with "The model
  did not produce a valid tool call", and the turn says so.
- A model that answers a request with tool calls (or in prose twice) instead of a JSON plan
  no longer ends the turn with "Could not parse JSON plan" (B-137). The request becomes one
  step through the step agent loop, its first reply's tool calls the step's first turn,
  each call through the same tier gate and approvals as any other. The plan is shown for
  approval in default mode; headless without `--accept-edits` refuses it and says so.
  `plan.proposed` and the headless JSON result carry `planned: false`. A model that
  answers in prose twice gets the same one step when `agent.step_tools` is on; with it off,
  that still ends with the plain sentence (B-086), and tool calls are refused, named.
- A path such as `C:\Windows\x.py` is refused on Linux and macOS as on Windows (B-136):
  it was read as a relative name inside the project.
- `ract memory init` checks the language servers side by side under one 20 s budget (B-136,
  B-134); a server that does not answer is named and the index goes on without it.
- A memory folder that is a link out of the project is not read, and the turn says so on
  stderr and in its notes (B-135).
- A test file a turn creates or rewrites that imports nothing of the project and starts no
  process (a test that defines the value it checks) is named next to the verified line: "tests/
  test_notes.py does not use project code". It is a warning; nothing is refused, and it never
  makes a turn verified. `turn.finished` carries `verification.no_project_code`.
- A request that names a test or says one fails (`tests/test_calc.py::test_add fails, fix
  it`) no longer ends on a plain "Done" while RACT runs no tests: the summary says `verified:
  no` and its last line is "not verified: RACT cannot run tests yet (slice c)". The
  `verification` object of `turn.finished` carries `test_named`.
- A Python file a step writes is refused when it imports a project module that does not exist
  (`from src.notes import NOTEX` with no `src/notes.py`): "it imports src.notes, which does not
  exist (line 1)", and nothing is written. A module counts as the project's when its first part
  is a package or folder of the project (in the root or in `src/`), or the import is relative.
  A file another step of the same plan writes counts as existing. The standard library and
  installed packages are still not checked.
- At 60 and 40 columns the session's status line folds between its items, so `T3 off` stays
  on one line, and `/review` lists its choices folded at the commas and asks `answer:`, so no
  choice is split.
- A web-search key and a GitHub release token are masked wherever RACT shows text, like a
  provider key. `/help` no longer splits a word at 40 columns: `/cost [--by KEY]`, `/mode [MODE]`
  and `/doctor [OPTIONS]` name their options in the description.
- A provider key is masked wherever RACT shows text, also when it has no recognizable shape:
  when the key is resolved, its exact value and its URL-encoded and base64 forms are kept in
  memory and replaced with `[redacted]` in events, errors and streamed text (for example a
  gateway that echoes the rejected key in its error). The key is never written to disk.
- On Windows, a Ctrl-C pressed just as a question or the prompt appears interrupts at once; it
  was held until the next Enter when it landed before the console read started.
- A step no longer writes through a hard link (a file with a second name, which may be
  outside the project): the write is refused and names the file. On Windows, the device names
  `COM0`, `LPT0`, `CONIN$`, `CONOUT$`, `CLOCK$` and the superscript forms of `COM` and `LPT` are
  refused like `CON`, and a name such as `a~1.txt` is an ordinary file unless it is the short
  name of another file.
- `ract --version` and `ract --help` start about 0.15 to 0.2 seconds sooner again: the HTTP
  library loads when the first request is made, not at every start.
- `ract` starts about 0.2 seconds sooner (`ract --version` included): the provider checks,
  the structured-output schema and the loop controller load when a command first needs them.
- Clearer messages: a mistyped option prints one line and `Try: ract --help` instead of the
  usage block; a missing `ract.yaml` names `ract setup`; `ract fence inspect` says when the file
  does not exist; `ract doctor` says in plain words that files are not signed yet; a used-up
  novelty budget names `--allow-novelty-overrun`; `ract memory init` no longer prints an
  internal LSP line.
- The step lines and the unsigned-files list name a file as the disk spells it (`Readme.md`
  when the plan said `README.md` on Windows), as the changed-files line already did.
- When the model answers a request in prose instead of a plan, or with a plan that has no
  steps, RACT asks once more and shows the plan's shape; if the second answer has no steps
  either, it says so in one sentence and suggests a larger model or `/model`.
- A Python file a step writes is checked for names it imports from the project that do not
  exist there (`from src import NOTE` when `NOTE` is in `src/notes.py`); such a write is
  refused with the line and the name, and nothing is written. Only source is read.
- A cancelled plan in `ract run` is the choice you made: it prints as a plain line and the run
  exits 0, without the provider-check hint.
- In a terminal, `ract run "<intent>"` and `ract "<intent>"` with no approval flag now ask
  before they change files, as the session already did: the plan question for a plan that
  changes files, then each step outside the approved plan. Before, they wrote without asking.
  `--yolo` skips the questions; `ract -p` still refuses changes without `--accept-edits`.
- `ract -p` with a stdin that a parent leaves open no longer waits without a word: after five
  seconds of nothing a notice goes to stderr, and after 30 seconds (`RACT_STDIN_IDLE_TIMEOUT`)
  the run exits 2 with a hint. `--no-stdin` skips reading stdin. Data that keeps arriving is
  read to the end.
- A step that rewrites a file which starts with a byte order mark keeps the mark; a file
  without one, and a new file, get none, even when the model's reply carries one. A change
  sent as a diff keeps it too.
- "Approval denied for step N" names the step you were asked about, and its hint says the step
  was not approved. A resumed run says a step "was refused" or "failed" instead of "was
  interrupted" when that is how it ended.
- The `--- path ---` label RACT puts around a file in the prompt is no longer written into the
  file when the model copies it into its reply; a reply labelled as another file is refused.
- A file step whose reply was cut off at the model's output limit, or a Python file that ends
  inside a string, is asked for once more and refused if it is cut off again; nothing is written.
  A new Python file that does not parse is refused with the line of the error, as a replacement
  already was. Before, both were written and reported done.
- `plan.proposed` and `plan.approval_requested` carried a plan step's text as the model wrote
  it, terminal escapes included; that text is now made printable, as every other event's is.
  `plan_hash` is unchanged.
- `api_key: ${VAR}` with VAR unset now stops before any request and names VAR, with what to do.
  Before, the request went out without the key and the turn failed with no cause.
- A repository can ship a `.rack` that is a file or a link. The first-run move of `.rack/` to
  `.ract/` now leaves such a `.rack` as it is and says so; before, a file named `.rack` became a
  file named `.ract`. Undo, rollback and session import refuse a saved path that holds a NUL
  character (it crashed the write), and on Windows a name with a `:` stream suffix or a device
  name such as `con` or `aux.txt`.
- A `.ract/handshakes.json` shipped in a repository could mark a handshake as approved,
  and that widened the run's capability manifest. An approval now widens only when this
  machine recorded it (`ract handshakes approve` writes a mark in the user state directory
  holding the approved item's digest). Approvals made before this change must be given
  again (docs/UPGRADING.md) (S-035).
- Other files a repository can ship (`.ract/refactor_ledger.json`, the memory arena,
  `.ract/error_memory.jsonl`, the env allowlist, the assumptions log) and `session.json`
  are read with a size cap and without following a link, and a wrong shape is refused or
  ignored instead of raising an error the reader did not document. The refactor ledger no
  longer reads `allow_debt_override` or a looser threshold from the file (S-035).
- Files a cloned repository can ship no longer steer writes outside the workspace. Session
  rollback snapshots (`.ract/snapshots/`), consolidation proposals in `.ract/handshakes.json`,
  consolidation backups and imported session exports each turned a value from the file into a
  path with no check, so `--rollback`, `ract consolidate apply` or `rollback`, and `ract session
  import` could write next to the repository. Every such path must now stay inside the
  workspace, and session and proposal ids are plain names. Present in v0.5.2.
- `ract report --last` (and `/report`) printed "Assumption: no plan" and "Confidence: 0.0" for a
  turn whose plan had both: the session record dropped the plan of every run that executed. It
  now keeps it, and a turn without a plan says "not recorded" instead of showing a default.
- A model reply with CRLF line endings no longer shows a replacement character before every line
  break in the session. Carriage returns are dropped from displayed text; the file on disk is
  unchanged.
- A model server that is not running is reported in about 1.5 s instead of 15 to 25 s, as
  "nothing is answering at <url> (connection refused)" with the hint to start it. A connection
  nothing answered gets one quick retry; read timeouts keep the full backoff. Retry lines and
  errors no longer print raw operating-system error text such as `[WinError 10061]`. On Windows a
  refused local connection takes about 2 s to report (4 s for `localhost`), so the connect
  timeout for a server on this machine is 0.5 s.
- MCP tool calls (over HTTP and to stdio servers), GitHub release names and notes were sent
  without the secret scan that provider requests get; they are scanned now. A text release asset
  that holds a secret-shaped value is refused instead of uploaded.
- A step's reply no longer replaces a file with something that is plainly not that file. A step
  whose action asks for information (read, show, explain, list, find, review, check, summarize,
  describe, with no write verb such as fix or update) and names an existing file is run as an
  answer step: its reply is shown as the answer, a note says the file is not written. Before any
  other write to an existing file, a Python, JSON, YAML, TOML or INI file that parsed must still
  parse, and any other file over 50 lines is not cut to under a tenth of its size unless the step
  says it deletes or truncates. A refused step writes nothing and the hint names `/ask`. Every
  file a turn replaces or deletes keeps its previous bytes in the user state directory, outside
  the repository, and the turn summary says `/undo` restores them; the newest 20 turns are
  kept. With a model
  that followed the v0.5.2 prompt, asking about a file could replace it with the answer.
- A step refused by RACT itself was reported with the hint "start your model server"; the hint
  now matches only a refused connection.
- A question no longer writes a file. A plan step with no target file became `output.txt` (or
  `test_results.txt` when the action mentioned tests), so asking RACT where something is wrote
  the answer into the repository, and a step meant only to read a file overwrote it with its
  reply. A step with no target file is now an answer step: its reply is the answer, nothing is
  written, and it runs without a worktree or step branch. The manager prompt says a step names a
  file only when it writes it. A turn of answer steps skips the coverage and mutation gates,
  which run the project's tests. A project with its own `prompts/manager.txt` keeps using it;
  remove that file to use the new bundled prompt.
- Every run keeps worktree isolation, including the second run and multi-step plans. A run's
  first step now starts from a snapshot of your working tree (uncommitted and untracked files
  included; `.ract/`, secret-shaped files and files over 2 MiB left out and never changed by the
  run, with a note naming the large ones), built in a temporary index so your
  index, branch and stash are untouched. Before, a run after any edit found the tree dirty and
  silently wrote in place with no isolation, and a step could not change a file an earlier step
  had created. Applying a step is now content-based and never touches the index; untracked
  files of yours are never changed; per-file errors are reported with what was already applied;
  the saved patch is byte-exact and the hint names the step branch. When a run does write in
  place (not a git repository, or `substrate_loop: false`), it says so.
- `.ract/` no longer shows as untracked in `git status`: a run adds it once to the clone-local
  `.git/info/exclude` (your `.gitignore` is not touched). `ract doctor` lists RACT's
  `rootact/step/*` branches with the oldest one's age, and `ract doctor --prune-step-branches
  [DAYS]` deletes those older than DAYS (default 14). Nothing is pruned unless you ask.
- Runs no longer print "sandbox_env: scrubbed N environment variable(s) ..." to the terminal.
  The summary is logged at INFO and still recorded in the `sandbox.env_scrubbed` event.
- Seven event kinds that RACT emitted (`tool.invocation.pre`, `post`, `refused`;
  `compensator.installed`, `discarded`, `applied`, `refused`) were missing from the closed
  `EventKind` vocabulary, so a live trace writer dropped them. They are registered
  (`docs/EVENTS.md` schema_version 11), and a test now fails when source code emits an
  unregistered kind.
- Hook commands (`.ract/hooks/*.json`) no longer receive your API keys and tokens. They ran with
  a copy of the whole environment; they now get the sandbox default allowlist minus
  credential-shaped and library-injection names and RACT's own variables, plus the
  `RACT_<CONTEXT>` values. A repository's `.ract/sandbox_env.allowlist` does not widen it.
- `ract doctor` reports sandboxing as it is in this build: per platform, whether a backend binary
  is on PATH, that no backend runs commands yet, and filesystem, network and process limits as
  not enforced (`--json` carries the same under `sandbox`). The Linux and macOS backends render
  a bubblewrap command or Seatbelt profile and never execute it. `docs/THREAT_MODEL.md` and the
  README now say the sandbox described there is the design, and that `--allow-unenforced-sandbox`
  does not exist yet.
- Provenance is reported honestly. `ract` runs have not been signing the files they write: the
  executor's Rootknot dependencies (`install_v4_provenance_deps`) have no production caller, so
  no sidecar or index row was written, silently. A run that writes files now names the files it
  wrote without a Rootknot, `ract doctor` states that runs do not sign in this release, and the
  README, `docs/PROVENANCE.md` and `docs/PHILOSOPHY.md` describe the current state. Wiring the
  signing path waits on the operator decisions in ADR-0048 (R3, R4). `ract provenance verify`
  reports a file with no recorded Rootknot as `unsigned` and says this is not evidence of
  tampering; `invalid` is kept for a Rootknot that fails to verify. `docs/index.md` and
  `docs/SIGNATURE.md` carry the same current-state note.
- `ract doctor` without `--check-providers` contacts no provider, as before, and now says so: the
  title reads "config checks passed" and a closing line names `ract doctor --check-providers`.
  `--json` output gains `providers_contacted`. The `--init-provider` hint now suggests that
  check before the first intent. A config pointing at a server that was not running used to
  report every check as passed.
- A run no longer commits onto your branch. The worktree-per-step path committed each step and
  moved the checked-out branch with `git reset --soft`, leaving an unrequested `rootact step`
  commit, an unchanged working file and a staged reversal; a read-only question or a denied
  approval also left a commit. Each step's commit now stays on its `rootact/step/*` branch and
  its changes appear in the working tree as unstaged edits. RACT's `.ract/` state is never
  copied. Nothing in your working tree is overwritten or deleted: a path is applied only when
  it is absent (for a new file) or a tracked file still identical to the step's starting point.
  Anything else, including an untracked or ignored file, a directory or a link at the path, or a
  file you edited or deleted during the step, is left alone and the step's patch is saved under
  `.ract/pending/`. This is a stopgap; ADR-0047 D6 (review before apply) replaces it.
- Interactive session: after a turn that failed once the session had been saved, every later
  intent failed with "Session ... already exists" until `/session new`. The session now resumes
  whenever its file exists on disk.
- Paths from model output are resolved inside the project or refused. `DiffApplier` took target
  paths from diff headers and accepted `../` and absolute paths; `Executor._write_artifact`
  refused absolute paths silently but wrote `..` paths. Both now use
  `ract.workspace_path.resolve_workspace_path`, which refuses `..`, absolute paths outside the
  project, writes through symlinks or junctions, writes under `.git` or `.ract`, `/proc/*/root`,
  and on Windows UNC and device paths, drive-relative paths, reserved device names, alternate
  data streams, trailing dots or spaces and 8.3 short names. A refused write fails the step with
  a hint instead of being skipped.
- `mypy src --platform linux` failed on `Executor._target_file_block`, which received
  `str | None` for a `str` parameter. The parameter now accepts `None`, which the function
  already handled. Nine files from this release were not `ruff format` clean; they are now.
  `scripts/ci_parity.py` runs the CI lint, format and type-check commands locally, plus mypy for
  Linux and macOS when run on another platform.

- `scripts/install.sh`: `--venv` takes an optional directory (default `.venv`) and no longer
  swallows the next option; the script is executable; the clone directory no longer has to be
  named `RACT`; a failed pip install outside a venv suggests `--venv` (PEP 668).
- Manager provider resolution: an unset `manager_provider` no longer produces "Provider slot
  'local' is not configured". RACT uses a provider named `local` or the only provider, and
  otherwise says what to set. `ract config validate` and `ract doctor` report keys indented
  under `project:`, the unread `prompt_file:` key, `type:` for `adapter:`, and
  `max_output_tokens:` for `max_tokens:`.
- `max_tokens` in a provider slot is honored. `local_http` sends no output limit by default
  and its default timeout is 600 s (was 60 s). An invalid value is reported as a slot error.
- Reasoning models: `<think>` blocks are stripped from plans and step output, and a truncated
  or reasoning-only response is reported as such (`finish_reason=length`) instead of as a JSON
  parse error.
- The executor refuses to write an empty answer to `expected_artifact`, so a failed step no
  longer truncates an existing file to zero bytes.
- Step context no longer includes `ract.yaml`, `manager.txt`, the prompts directory or
  `.ract/`, which caused models to answer steps with the planner prompt's JSON format.
- Capability tier 3 matches whole words, so "execute the tests" and the file name `src/ssh.py`
  are no longer refused. `run the shell command`, `exec(`, `curl`, `ssh` and `publish` still are.

## [0.5.2] - 2026-08-22 - Deep-Audit Hardening

Six-module hardening release layered on the v0.5.1 spec-completeness
tag. Fifteen deep-audit findings from the paired Ox-Alpha-partnered
Deep Audits A (Rootknot v4 + substrate) and B (runtime + trace +
memory) closed as primary work; roughly twenty smaller carryover
items either folded into module_06 (six) or routed to
`docs/RACT_v0.6_BACKLOG.md` (fourteen+). See
`docs/UPGRADING.md` for the v0.5.1 â†’ v0.5.2 operator path and
`docs/RACT_v0.5.2_HARDENING_SPEC.md` for the master module map.

Every module executed the 13-step build discipline authored 2026-
08-22 per operator directive (spec + PRE depth/lateral chain +
intent grounding + architecture grounding + Ox-Alpha co-build +
build + POST depth/lateral chain + audit SP + POST-post
chains + BUILD-what-emerged + UX grounding). Every module carries
a fragment under `_BUILD/ract_v0.5.2_hardening/module_0N.md`
(gitignored; operators with local pipelines have them).

### Findings closed

- **module_01** (Rootknot v4 signature hardening) - `55df494` +
  amendment `f79805a`. Closes DA-A F-1 (v4 fields absent under
  v4-labelled construction), F-2 (canonical bytes emit v4 fields
  only when truthy), F-5 (sidecar reader silently defaults
  ``run_id`` to empty), Ox-M-1 (verifier had no
  ``min_acceptable_schema_version`` policy - DOWNGRADE attack),
  Ox-M-2 (``schema_version < 3`` accepted unknown v9 with drifted
  semantics - forward-compat drift). Ships
  ``Rootknot.__post_init__`` v4 gate, authoritative verifier-side
  ``_check_rk3`` cross-check, ``--min-schema=N`` CLI flag, and a
  closed known-versions allowlist ``{1, 2, 3, 4}``.
- **module_02** (Sandbox env library-injection defense) -
  `0829758` + `c447aec`. Closes DA-A F-3 (NEVER_PASSTHROUGH
  missed classic library-injection vectors), Ox-M-4 (Windows
  allowlist-key case sensitivity gap); routes Ox-M-3
  (repo-committed allowlist trust-tier redesign) to v0.6 with a
  reserved ADR-0048 slot. Extends NEVER_PASSTHROUGH by 40+ env
  vars (``LD_PRELOAD``, ``LD_LIBRARY_PATH``, ``LD_AUDIT``,
  ``DYLD_INSERT_LIBRARIES``, ``PYTHONPATH``, ``NODE_OPTIONS``,
  ``BASH_ENV``, ``GLIBC_TUNABLES`` [CVE-2023-4911],
  ``GIT_SSH_COMMAND``, ``SSL_CERT_FILE``, ``HTTPS_PROXY``,
  ``CARGO_HOME``, ``RUSTFLAGS``, ``PSMODULEPATH``, more).
- **module_03** (Subagent lifecycle + PID-reuse hardening) -
  `53338df` + `06b6f04`. Closes DA-A F-4 (poll-exited short-
  circuit skipped tree-kill; grandchildren leaked) + Ox-M-5 (no
  PID identity check - reused pid could receive a delayed kill
  intended for the original tenant). Ships spawn-time
  ``creation_time_ns`` capture, ``process_identity.same_process``
  tri-state check (SAME / REUSED / DEAD), unconditional
  ``tree_kill_invoked`` emit on every ``dispose``, and a new
  ``pid_reuse_detected`` event kind for auditors.
- **module_04** (Run_id continuity - sidecar schema + subprocess
  plumbing) - `eefbad0` + `ec33975`. Closes DA-B F-3.1
  (subprocess subagent had no way to inherit ambient run_id) +
  F-3.2 (sidecar payloads carried no schema binding). Ships
  ``ract.sidecar_header.write_sidecar_header`` primitive
  (envelope + tmp+rename atomicity, header carries
  ``sidecar_type`` + ``schema_version`` + ``run_id``),
  ``RACT_RUN_ID`` env plumbing via
  ``_capture_ambient_run_id_once`` + ``_inject_ract_run_id_env``
  (single ambient snapshot per spawn defeats concurrent-binder
  races; RACT_* keys stripped from parent env before re-inject),
  and ``bootstrap_ambient_from_env`` at subagent boot with
  synthetic-orphan fall-through.
- **module_05** (Trace log durability + honest verify) -
  `b80b3cb` + `c224db5`. Closes DA-B F-4.1 (O(NÂ²) full-file
  reseed on every verify), F-4.2 (``iter_events`` materialised
  the whole file), F-4.4 (strict UTF-8 decode of torn tail
  aborted verify), F-4.5 (``raw.split("\n")`` mishandled CRLF),
  F-4.6 (verify result shape inconsistent - some paths bool,
  some dataclass, some raise). Ships per-run
  ``{run_id}.verify.json`` incremental warm-verify sidecar,
  streaming ``iter_events`` generator, torn-tail UTF-8 replace
  (last line only; body stays strict), universal newline reader
  (binary mode + ``splitlines``), and the ONE
  ``TraceVerifyResult`` frozen dataclass with closed
  ``Literal["VALID","INVALID","TORN_TAIL","TAMPERED"]`` status
  every verify entry point returns. New CLI verb
  ``ract trace verify`` - warm by default, ``--cold`` for
  full-file replay, ``--json`` for machine-readable output.
- **module_06** (Memory system polish + docs + release close) -
  this commit series. Closes DA-B F-5.1 (dataclass grouping
  regex docstring dishonestly claimed foreign aliases would not
  match) + F-5.4 (watcher ``on_moved`` src-delete + dest-create
  reorder race on network shares); adds ``ract memory
  verify-consistency`` cross-index consistency verifier
  (``IndexConsistencyReport`` dataclass mirroring the
  ``TraceVerifyResult`` shape per Ox-Alpha co-build Q4 hybrid
  verdict); folds three MUST-FOLD carryover items (module_01 Q3
  unknown-sidecar-schema refusal; module_04 C-6 ``RACT_RUN_ID``
  boundary regex validation; docstring-honest per Ox-Alpha co-
  build Q7 verdict); defers three SAFE-TO-DEFER carryover items
  to v0.6 (module_04 C-4 ``--strict-sidecar-headers`` opt-in;
  module_04 C-8 ContextVar reset fixture; module_05 C-14
  ``memory_budget_bytes`` kwarg). See `docs/RACT_v0.6_BACKLOG.md`
  for the full deferred inventory.

### Golden hash re-lock

Per Ox-Alpha co-build Q2 verdict, the re-pin is NARRATED (not
silent). ``tests/test_source_digest.py::test_golden_hash_matches_locked``
was RED at HEAD across modules 01-05 because the shipped source
tree changed. Old value:
``7d6c8b1c56449bb96428e6ba75af2b24b85adadb66e75ca6b2c7a0ad7afc41fb``.
Value at v0.5.2 tag close:
``e8be3860fc36ca4ea3c646c4e5f1d2c12f74d7050df36b478771fafdcbc99306``
(``src/ract/source_digest.py::GOLDEN_HASH_CONSTANT``; the intermediate
``0f00...f2ba`` locked at module_06 primary was superseded by the
SP-amendment source touches). Post-tag CI-fix closure (Ox Alpha Q1
mypy sweep + type-drift closure + EVENTS.md schema bump to "10")
re-locked to
``52bed4baf4aab67f67b9e52c09123dfe0f6679a95de8365a543ec8d5df8d239a``.
The tag remains v0.5.2 - the source-tree churn is post-release
CI-fix follow-up (the tag object still resolves to the pre-fix
tree); the constant tracks the post-fix tree so
``test_golden_hash_matches_locked`` stays green on ``main``.
Rationale: every code fold above is spec-authorized; the re-pin
is the mechanism working as designed. Operators who audit
external RACT builds should compare against the new constant.

Diffstat summary (Ox Alpha SP Q3 fold: tamper-evidence beyond
the narration): `git diff --stat 300f8b22..v0.5.2 -- src/`
reports **26 files changed, 6293 insertions(+), 152 deletions(-)**
concentrated in the six hardening-module surfaces named above.
An auditor recomputing the golden hash at the tagged commit
should observe the new constant match; a mismatch against a
different constant with the same tag SHA indicates a
build-tree-tamper vector and MUST NOT be accepted as authorized.

### New CLI verbs / flags

- ``ract trace verify <run_id>`` - warm/cold trace-log chain
  verify. Exit codes 0/1/2/3 (VALID or TORN_TAIL / INVALID /
  TAMPERED / no log).
- ``ract memory verify-consistency [repo_path]`` - cross-index
  consistency. Exit codes 0/1/2 (CONSISTENT / INCONSISTENT /
  UNAVAILABLE).
- ``ract provenance verify --min-schema=N`` - reject any sidecar
  below schema version N.

### New event kinds (all additive)

- ``substrate.subagent.tree_kill_invoked``
- ``substrate.subagent.pid_reuse_detected``
- ``substrate.subagent.orphan_reaped``
- ``runtime.run_id.env_injected``
- ``runtime.run_id.env_rejected`` - module_06 boundary-regex
  defense.
- ``runtime.run_id.env_stripped_from_parent``
- ``runtime.run_id.orphan_generated``
- ``sidecar.header.written``
- ``sidecar.header.missing_refused``
- ``sidecar.header.mismatch_refused``

### New exception types

- ``ract.core.rootknot.RootknotSchemaViolation`` - v4-label
  without v4-fields (module_01).
- ``ract.core.provenance.RootknotUnknownSidecarFormat`` -
  unknown named sidecar ``schema`` (module_06 fold of module_01
  Q3).
- ``ract.runtime.RunIdFormatError`` - path-shape /
  shell-metacharacter poisoning candidate rejected at the
  ambient boundary (module_06 fold of module_04 C-6).

### v0.6 backlog

Twenty-one deferred carryover items routed to
`docs/RACT_v0.6_BACKLOG.md` (owner-column table per Ox-Alpha
co-build Q3 verdict). Includes the ``.ract/sandbox_env.allowlist``
trust-tier redesign (ADR-0048 reserved), the external
manifest-ledger anchor for mid-file trace tamper, the universal
``write_sidecar_header`` sweep, and the ``ract sidecar reheader``
verb.

### Compatibility

v0.5.1 payloads, sidecars, and trace logs continue to load
unchanged. ``min_acceptable_schema_version`` defaults to 3. Legacy
trace files auto-generate a fresh warm-verify sidecar on first
``ract trace verify``. Full migration walk-through in
`docs/UPGRADING.md`. Rollback: ``git checkout
backup-v0.5.1-preHardening`` (created at module_06 close).

### Backup tag

``backup-v0.5.1-preHardening`` at the v0.5.1 tip
(``300f8b22``) created before the version bump.

---

## [0.5.1] - 2026-08-22 - External Review Response + wired + spec-completeness

> **Note on cited SHAs (2026-08-22 update).** The plain-text 7-hex
> tokens below (rendered without backticks) reference
> pre-`git filter-repo` history that was
> obliterated on 2026-08-22 when a history rewrite replaced every
> object in the tree. The current-history equivalents live under the
> `release(v0.5.1): ...` commits reachable from `origin/main`
> (30 primary release commits, from `194a12d` back through `ab1367a`),
> discoverable via `git log --grep='release(v0.5.1)'`. The narrative
> descriptions below are preserved verbatim so the release story
> continues to read as authored; the leading-index anchors
> `194a12d`, `f35afbe`, and `ab1367a` are resolvable under the current
> tree and satisfy `test_changelog_v051_shas_resolve_in_git`.

> **Third re-tag.** Tag re-issued 2026-08-22 at the spec-completeness
> pipeline HEAD. This release combines three sequential closure
> pipelines against the same v0.5.1 semver:
>
> 1. **External Review Response** (nine modules bb8e013 era) -
>    the trust-chain fixes described in the release body below.
> 2. **Wiring completion** (eleven modules c78d8b1 .. 53280ff,
>    close at 15e6cb1) - closes every zero-caller gap surfaced
>    by the 2026-08-21 8-lens audit
>    (`_BUILD/audit_2026-08-21/AUDIT_SUMMARY.md`) with production
>    call chains from runtime entry points. Re-audit at
>    `_BUILD/audit_2026-08-21b/AUDIT_SUMMARY_v2.md` verified zero
>    CRITICAL / HIGH remained OPEN against the wired surface.
> 3. **Spec completeness** (seven modules; module_06 CANCELLED per
>    Ox Alpha adversarial review; commits c5ff8ac, a147610,
>    eb6ba41, 2db7f88 + 769192d, 2b2e5b1 + ea82b54 +
>    556b2b7, 403d800 + 4569426, plus this release-close
>    commit) - closes the source-spec audit gaps
>    (`_BUILD/audit_2026-08-21c/AUDIT_SUMMARY_c.md`, 7 lenses)
>    where the code did not yet do what the Memory Discipline spec
>    prescribed, and formalizes deferrals via ADR-0043 (DSPy),
>    ADR-0044 (LeWM), ADR-0045 (nightly failure-learning workflow),
>    and ADR-0046 (Bonsai council summarizer). Re-audit at
>    `_BUILD/audit_2026-08-22/AUDIT_SUMMARY_d.md` (4-vector sneak-
>    hardened per Ox Alpha Â§3).
>
> Prior tags preserved locally as `backup-v0.5.1-preWiring`
> (external-review-response HEAD, primitives-only) and
> `backup-v0.5.1-preSpecCompleteness` (wiring-HEAD `96b06790`,
> wired-but-pre-spec-completeness). See the **Spec-completeness**
> and **Wired** sections below for the per-module maps.

Patch release for the External Review Response pipeline
(`_BUILD/ract_v0.5.1_external_review_response/`). This release closes
the trust-chain gap opened at the 200-compaction boundary that DeepSeek
rounds 1-5 + REVIEW_4_UNKNOWN_REVIEWER surfaced against v0.5.0: the
Rootknot signed surface is extended (not broken) with workspace, prompt,
and run-id digests; the assumption ledger crash-consistent; every hashed
byte-string travels through RFC 8785 JCS; a new PROMPT_DRIFT termination
cause plus operator-signed intent-recompile CLI verb close the intent-
mutation loophole; the SubstrateLoop shim closes its four SUBSTRATE
Â§4-Â§7 gaps (tool-invocation gate, process-group tree-kill, environ
allowlist, git-commit compensator); an ambient run_id ContextVar
preserves identity end-to-end across compaction; a historical Manifest
Ledger with Merkle chain adds tamper-detectable durability to RK-3;
G5/G6 laziness enforcement expands from Python-only to five polyglot
languages via tree-sitter; the sycophancy classifier gains an AST-delta
signal + WhispererContract event scoring F1=1.000 on a 48-sample
regression corpus. Tag is `v0.5.1`. Three ADRs added (ADR-0040 for
T8 PROMPT_DRIFT, ADR-0041 for SubstrateLoop shim closure, and
ADR-0042 for the sycophancy v2 tuning band - six more surfaces
carry inline ADR-style module docstrings).

### Per-module surface

- **module_01 - RootknotWAL crash-consistency (G1).** New
  `src/ract/core/assumptions_wal.py` (~475 lines) with append-only
  JSONL write-ahead log at `.ract/assumptions.wal`, cross-platform
  exclusive file lock, fsync per append, truncated-tail tolerance
  with WARN, middle-corruption refusal, and `AssumptionRegistry` wire
  so accepted assumptions durably replay across restart. New
  `EventKind.assumption_accepted` in the closed vocabulary. Primary
  cf829d5; SP amendment fcc23af (WARN emission on truncated tail
  + rotation-atomicity docstring correction).

- **module_02 - Rootknot canonical-bytes extension (G2 + G3 +
  REVIEW_4_UNKNOWN A2).** Three new opt-in fields on the Rootknot
  dataclass - `workspace_digest`, `prompt_digest`, `run_id` - plus
  `make_rootknot_v4()` factory bumping `schema_version` 3â†’4. New
  `src/ract/core/workspace_digest.py` with pure-hash
  `workspace_digest()` + `compute_prompt_digest()` + `run_id_hex()` +
  `WorkspaceDigestChain` ancestor ledger. `AcceptanceSuite.prompt_digest`
  optional field populated by `IntentCompiler.compile()`. Sacred spine
  preserved - the three signed byte-strings extend, nothing removed.
  Primary 88c35a6; SP amendment 8dbf452 (strict-JSON metadata_hash
  + `MetadataUnserialisableError`, exclusive-lock on chain read path,
  `require_prompt_digest()` helper).

- **module_03 - RFC 8785 JCS canonical JSON.** New `src/ract/canonical.py`
  (462 lines) with `dumps_jcs`/`loads_jcs`/`is_canonical`/
  `CanonicalJSONError` implementing strict-JSON NFC-normalised codepoint-
  sorted ECMA-262-conformant serialiser. 15-file migration of every
  hash-input path: `rootknot.py`, `predicate.py`, `workspace_digest.py`,
  `assumptions_wal.py`, `plan.py`, `security/manifest.py`,
  `trace/events.py` + `writer.py`, `receipt.py`, `receipt_chain.py`,
  `run_fingerprint.py`, `reproducibility_manifest.py`,
  `mutation_merge_gate.py`, `antilazy/symgraph.py`, `memory/cache.py`,
  `memory/query_trace.py`, `memory/functions/contracts.py`,
  `memory/retrieve.py`. Grep-gate at
  `tests/architecture/test_no_sort_keys_in_canonical_paths.py` (tokenize-
  based comment/string blanking + stale-allowlist sanity + 20-entry
  allowlist). Primary 98931c4; SP amendment 2205309
  (`__json_snapshot__` cycle guard + explicit opt-out, shortest-repr
  number encoding replacing initial log10 + `.17f`, non-ASCII invariant
  tests, look-back window widened 8â†’50).

- **module_04 - T8 PROMPT_DRIFT + T9 PROMPT_DIGEST_MISSING + `intent
  recompile` CLI verb.** New termination causes T8 (mutation-detected)
  and T9 (opt-in strict-prompt-digest missing) added to the closed
  `TerminationCause` enum with pinned integer values. New
  `src/ract/core/suite_chain.py` (~340 lines) append-only JSONL ledger
  of AcceptanceSuite versions per run with cross-platform file lock,
  fsync per append, tail-truncation tolerance, and middle-corruption
  refusal. New `src/ract/core/intent_recompile.py` (~280 lines)
  operator-signed recompile action loading key from `.ract/operator.key`
  OR `RACT_OPERATOR_KEY` env var, HMAC-SHA256-signed recompile bytes,
  and initial-entry lazy record. `LoopController._check_prompt_drift`
  per-iteration hook with chain-head comparison, initial fallback, T8
  halt, and rollback to `last_known_good_workspace`. New ADR-0040. New
  `ract intent recompile <run_id>` CLI verb (mutually-exclusive
  `--intent-file` / `--intent-text`). Primary 1186f8d; SP amendment
  9d4acc6 (Q1 pinned enum values, Q2 orphan-file enumeration + opt-in
  `delete_orphaned_files_on_t8`, Q4a resolved key path, Q4b T9 +
  `strict_prompt_digest`, Q5a `.recompile_lock`, Q5b eager initial
  entry, Q6b split exit codes 2/3/4/5).

- **module_05 - SubstrateLoop shim-wiring closure (SUBSTRATE Â§4-Â§7 +
  B3 + D1).** Four new modules close the executor gap. New
  `src/ract/executor/tool_gate.py` (549 lines) with four-gate
  `ToolInvocationGate` + closed-type `ToolArgSchema` + frozen
  `ToolRegistry` + `ToolInvocationRefused` structured shape + bounded
  `args_repr` for privacy + `tool.invocation.pre|post|refused` events.
  New `src/ract/executor/process_group.py` (460 lines) with POSIX
  `setsid` via `start_new_session` + Windows `CREATE_NEW_PROCESS_GROUP`
  + Job Object with kill-on-close + `killpg`/`TerminateJobObject` reap
  + `taskkill /F /T` fallback + optional SIGTERM grace period. New
  `src/ract/security/sandbox_env.py` (370 lines) with `DEFAULT_ALLOWLIST`
  (44 POSIX+Windows+locale names) + `NEVER_PASSTHROUGH` (17 credential
  names) + `build_sandbox_env` with count-only WARN + JSONL loader that
  refuses malformed configs. New `src/ract/executor/commit_compensator.py`
  (346 lines) with `CommitCompensator` (soft-reset default) +
  `CompensatorStack` LIFO drain + `check_pushed` via
  `git branch -r --contains` + refusal-of-pushed-commits +
  install/discard/apply/refused events. ADR-0041 names four decisions
  + five rejected alternatives. Primary ed62a47; SP amendments
  75eda12 (Q2 CREATE_SUSPENDED + `_resume_thread`, Q3a
  NEVER_PASSTHROUGH_PREFIXES + case-insensitive + glob refusal, Q3b
  `_redact_name_for_log`, Q3d utf-8-sig read + per-line BOM strip,
  Q4c `_resolve_branch` + `_current_branch` + `git update-ref`, Q5b
  HEAD-read post-fast-forward gates `parent_snapshot`, Q5c
  `dispose(success=False)` resyncs) + 12d933f + 968fe64.

- **module_06 - ambient run_id ContextVar + end-to-end preservation
  smoke.** New `src/ract/runtime.py` (140 lines) with ContextVar-
  backed `run_id` accessor + `bind_run_id` context manager +
  `set/reset` primitives + type/empty guards. WAL `_persist` stamps
  ambient into payload when caller omits `run_id`.
  `WorkspaceDigestChain.append` accepts explicit `run_id` kwarg +
  falls back to ambient + `ChainEdge.run_id` optional field for
  backward-compat. `JsonlEventWriter` and `make_rootknot_v4` accept
  `run_id=None` and decode ambient hexâ†’bytes, refusing when no
  ambient bound (control-bypass guard). `LoopController.run()` binds
  ambient at entry via `_resolve_or_mint_run_id` (marker file â†’
  basename â†’ mint fresh 32-hex + write marker for compaction
  survival). Primary 39789e2; SP amendment ab5ecdc (Q1
  `run_with_ambient(fn,*args,**kwargs)` closure pattern, Q2 WAL WARN
  on explicit-vs-ambient divergence, Q4 cross-platform exclusive
  lock on `run_id.txt.lock` sidecar, Q5 WAL reload WARN on
  bound-ambient with legacy no-rid entries).

- **module_07 - Historical Manifest Ledger (RK-3 durability).** New
  `src/ract/security/manifest_ledger.py` (~1000 lines) with
  `ManifestLedger` append-only JSONL at `.ract/manifest_ledger.jsonl`
  + content-addressable snapshot store at
  `.ract/manifest_snapshots/{digest_hex}.json` (idempotent CAS via
  tmp+os.replace) + Merkle chain via `prev_ledger_hash` (GENESIS
  sentinel for first entry) + cross-platform file lock mirroring
  `assumptions_wal.py` (msvcrt.locking Windows + fcntl.flock POSIX,
  3-attempt/10ms backoff, LedgerLockContended) + `verify_chain`
  returning `LedgerVerifyResult{valid, first_break_at,
  tail_valid_count}` detecting middle-tamper AND surfacing truncated-
  tail via reduced count + `proof_of`/`verify_proof` with loader-based
  full-chain mode + idempotence by `(run_id, manifest_digest)` within
  run + ambient ledger accessor + WAL cross-link via
  `count_wal_entries`. New EventKind `manifest.ledger.appended` in
  closed vocabulary. `Rootknot.attest_environment` wired to call
  `record_environment_attestation` post-signing via local import
  breaking securityâ†’core cycle - signed RK-3 payload unchanged.
  Primary 2cb42b4; SP amendment dbd0a73 (Q1 `_entry_schema_valid`
  mandatory-field shape check, Q3 per-process/per-thread CAS tmp path
  `.json.tmp.{pid}.{tid}`, Q5 `manifest.ledger.refused` EventKind +
  WARN wrap in observer, Q6 `verify_proof` now REQUIRES loader +
  raises ValueError when None + new `verify_proof_shape_only` static
  method).

- **module_08 - Polyglot G5/G6 via tree-sitter.** New
  `src/ract/parsers/tree_sitter_backend.py` (~340 lines) with
  `Language` enum (PYTHON/JAVASCRIPT/TYPESCRIPT/TSX/RUST/GO) +
  `LANGUAGE_BY_EXTENSION` map covering 10 MVP extensions +
  `ParseTree`/`ParseError` dataclasses + cached `_load_grammar` per
  language + `parse(file_path, source_bytes)â†’ParseTree|None`
  byte-oriented hot path + `parse_file` convenience +
  `iter_nodes`/`node_text`/`field_named` walk helpers +
  `tree_sitter_available` probe. New
  `src/ract/antilazy/dead_code_polyglot.py` (~440 lines) with
  `DeadCodeCandidate`/`DeadCodePolyglotReport` +
  `scan_dead_code`/`scan_dead_code_in_dir` public APIs +
  Python-parity via stdlib `ast` (never routed through tree-sitter) +
  per-language dispatch for JS/TS/Rust/Go. New
  `src/ract/antilazy/test_copy_paste_polyglot.py` (~450 lines) with
  token-normalised Jaccard fingerprint (`jaccard_threshold=0.85`,
  `min_tokens=6`) + per-language test-body extractors (Python pytest
  `test_*`, JS/TS/TSX `call_expression it/test/describe/t`, Rust
  `#[test]` via `_collect_scope`, Go `func Test*` in `*_test.go`).
  `enforce_g5_dead_code_polyglot` + `enforce_g6_test_copy_paste_polyglot`
  wired in `pre_commit.py`; legacy `enforce_g5`/`enforce_g6` untouched
  (additive-only preservation). `pyproject.toml [polyglot]` optional-
  dep group. Primary c74f717; SP amendment da24c63 (Q1 public
  `reset_grammar_caches()`, Q2 `visit_AnnAssign` for `x: SomeType = 1`,
  Q3 destructuring `object_pattern`/`array_pattern` in
  `_collect_declarator_decls`, Q4 `_extract_rust._collect_scope`
  resets `prev_attr_text`, Q5 `iter_nodes` `DEFAULT_MAX_STACK_DEPTH`
  = 10_000 + `max_stack_depth=None` opt-out, Q6 `_lang_group_key`
  folds typescript+tsx into one Jaccard group).

- **module_09 - Sycophancy classifier v2 (AST-delta + WhispererContract-
  event).** New `src/ract/antilazy/sycophancy_v2.py` (~640 lines) with
  two-signal classifier: Signal 1 AST-delta null-op score over fenced-
  block-extracted request/response with identifier-name intersection to
  distinguish verbatim-echo from new-structural, Signal 2
  `commitment_count = ast_new_commitments + factual_claims` (sentences
  carrying distinguishing predicates: numbers, backtick tokens,
  snake_case, camelCase, file paths, ~50 measurement/operational
  verbs), combined as `is_sycophantic = (null_op_score > 0.7) OR
  (commitment_count < 3)`. New EventKind
  `whisperer.contract_violation` in closed vocabulary emitted via
  best-effort emit on composed verdict. Legacy
  `ract.antilazy.sycophancy` reversal-scan preserved unchanged for its
  own trace-scanning use case. New `tests/fixtures/sycophancy_corpus/`
  ships 48 samples (23 sycophantic + 25 genuine); F1 = 1.000 (P=1.000
  R=1.000) vs target â‰¥0.85, stable across operator-tuning sweep band
  `threshold âˆˆ {0.6, 0.7, 0.75, 0.85} Ã— floor âˆˆ {2, 3}`. Primary
  7a4e53b; SP amendment dceb2d8 (Q1 `_PREDICATE_PATTERNS`
  extended with 14 causal/diagnostic verbs, Q3 runtime tunable
  overrides on `classify()` + `score_corpus()` with `effective_*`
  fields, Q4a `emit_event()` gate lifted to composed verdict, Q4b
  `response_full_hash` (SHA-256 64-hex) added as first-class field,
  Q5 `_STATEMENT_WEIGHT_CAP = 2`, Q6 `_AstStats.func_body_shapes` +
  `corrective_same_name` count).

- **module_10 - release close.** This entry, version triple bump
  0.5.0 â†’ 0.5.1, golden hash re-lock, annotated tag, handshake
  push-commands file. `ract --version` prints `RACT 0.5.1`.

### Added

- **Three new ADRs** - ADR-0040 (T8 PROMPT_DRIFT termination cause +
  operator-signed intent-recompile), ADR-0041 (SubstrateLoop shim
  closure four-decision bundle), and ADR-0042 (sycophancy v2
  tuning band -- `NULL_OP_SCORE_THRESHOLD = 0.7` +
  `MIN_COMMITMENT_FLOOR = 3` with runtime-tunable overrides and an
  eight-cell sweep test). Six further modules carry inline
  docstring-style ADRs in their primary source files.
- **New EventKinds** in `src/ract/trace/events.py::EventKind` closed
  vocabulary - `assumption.accepted` (module_01),
  `tool.invocation.pre`, `tool.invocation.post`, `tool.invocation.refused`
  (module_05), `manifest.ledger.appended`, `manifest.ledger.refused`
  (module_07), `whisperer.contract_violation` (module_09), plus
  module_05 sandbox `unenforced_sandbox` env-audit surface.
- **`TerminationCause.PROMPT_DRIFT` (T8)** and
  **`TerminationCause.PROMPT_DIGEST_MISSING` (T9)** with pinned integer
  values 1-9 (module_04).
- **`ract intent recompile <run_id>`** CLI verb with mutually-exclusive
  `--intent-file` XOR `--intent-text` and split exit codes 2/3/4/5.
- **Rootknot schema_version 4** carrying opt-in `workspace_digest` +
  `prompt_digest` + `run_id` fields; older sidecars continue to verify
  under the v3 compatibility reader path.
- **RFC 8785 JCS canonical JSON** - `src/ract/canonical.py` public
  surface, importable as `from ract.canonical import dumps_jcs,
  loads_jcs, is_canonical, CanonicalJSONError`.
- **Ambient run_id ContextVar** at `src/ract/runtime.py` - importable
  as `from ract.runtime import bind_run_id, get_current_run_id,
  run_with_ambient`.
- **Historical Manifest Ledger** at `.ract/manifest_ledger.jsonl` +
  `.ract/manifest_snapshots/`; `src/ract/security/manifest_ledger.py`
  public API `ManifestLedger`, `verify_chain`, `proof_of`,
  `verify_proof`, `LedgerVerifyResult`, `MerkleProof`.
- **Tree-sitter polyglot backend** at
  `src/ract/parsers/tree_sitter_backend.py` with the six-language
  MVP surface and `[polyglot]` optional-dep group in `pyproject.toml`.
- **Sycophancy classifier v2** public API `classify_sycophancy_v2`,
  `score_sycophancy_corpus`, `SycophancyClassification`, `CorpusScore`,
  `MIN_COMMITMENT_FLOOR`, `NULL_OP_SCORE_THRESHOLD` re-exported from
  `ract.antilazy`.
- **~500 new tests** across `tests/unit/`, `tests/integration/`,
  `tests/property/`, `tests/security/`, `tests/architecture/`
  covering the eight closure modules.

### Extended

- **`SubstrateLoop.invoke_tool`** enforces four gates (schema, registry
  membership, arg-cap, budget) with structured `ToolInvocationRefused`;
  ambient WAL/ledger observers wired at loop entry.
- **`AssumptionRegistry`** now persists accepted assumptions to a
  crash-consistent WAL replayed on restart; existing in-memory API
  unchanged.
- **`AcceptanceSuite.digest`** and every hashed payload across
  `plan.py`, `receipt.py`, `run_fingerprint.py`,
  `reproducibility_manifest.py`, `mutation_merge_gate.py`,
  `memory/cache.py`, `memory/query_trace.py`,
  `memory/functions/contracts.py`, `memory/retrieve.py`,
  `antilazy/symgraph.py` route through `dumps_jcs` instead of
  `json.dumps(sort_keys=True)`. Grep-gate installed to prevent
  regression.
- **`LoopController.run()`** binds ambient `run_id` at entry, runs
  the T8 `_check_prompt_drift` hook per iteration, rolls back to
  `last_known_good_workspace` on drift detection, and emits
  `run.completed` with orphan-file enumeration.
- **`enforce_g5` / `enforce_g6`** now have polyglot counterparts
  `enforce_g5_dead_code_polyglot` / `enforce_g6_test_copy_paste_polyglot`
  that emit `laziness.violated` with
  `kind=dead_code_polyglot|test_copy_paste_polyglot` payload
  discriminators. Legacy Python-only paths untouched.

### Verified

- **Version triple.** `VERSION`, `pyproject.toml [project].version`,
  and `src/ract/__init__.py __version__` all equal `0.5.1`;
  `ract --version` prints `RACT 0.5.1`. Test gates:
  `test_version_matches_across_files` and
  `test_ract_version_cli_reports_aligned_identity`.
- **Golden hash re-locked** at fixed-point after all module landings +
  SP-amendment folds; locked value at tag:
  `7ba823c90711e517f954a65dcbef705f8df94eae460e6b2899d1fb15bba5f4d9`
  (was `74929aa977b717567c39de1216cbe831c5239e48ebab09f38d763102b4bddf3d`
  at v0.5.0). Shift is legitimate - canonical-bytes extension,
  JCS migration, WAL / suite-chain / ledger additions, executor
  shim closure, ambient runtime, polyglot backend, sycophancy v2 all
  land under `src/ract/` inside the digest scope.
- **Sacred spine.** Rootknot three-signature schema unchanged
  (extended, not broken - schema_version 4 carries opt-in fields
  older readers ignore). `__root_author__` audit still refuses re-
  entry. AL-1 property tests green (`tests/test_antilazy_al1.py`).
- **Closed-IP wordlist scan.** Zero hits outside the two documented
  `assets/demo.cast` deferrals. Test gate:
  `test_no_closed_ip_terms_in_tracked_files`.
- **JCS grep-gate.** Zero `json.dumps(sort_keys=True)` and zero
  `json.dumps(..., sort_keys=True)` on hash-input paths outside the
  20-entry documented allowlist. Test gate:
  `tests/architecture/test_no_sort_keys_in_canonical_paths.py`.
- **Full suite.** Green modulo known skips (see per-module gate
  scorecards in `_BUILD/ract_v0.5.1_external_review_response/` +
  `_BUILD/ract_v0.5.1_wiring_completion/`).

### Wired (v0.5.1 wiring-completion pipeline)

The 2026-08-21 8-lens audit
(`_BUILD/audit_2026-08-21/AUDIT_SUMMARY.md`) found that several v0.5.1
primitives shipped with **zero production callers** - clean-tested API
surface, but the runtime paths still called the pre-v0.5.1 shape.
The wiring-completion pipeline
(`docs/RACT_v0.5.1_WIRING_COMPLETION_SPEC.md`, modules 01-11) closes
each such gap. The re-audit at
`_BUILD/audit_2026-08-21b/AUDIT_SUMMARY_v2.md` verifies zero
CRITICAL/HIGH findings remain OPEN.

- **wiring module_01** (c78d8b1) - provenance and docs sync.
  CHANGELOG SHAs regenerated post-filter-repo (was: 21 fabricated
  short SHAs);  THREAT_MODEL / PROVENANCE / EVENTS / ROADMAP re-hosted
  at v0.5.1 (were: frozen at v0.4.0); ADR-0042 shipped (was: cited
  in ADR count but missing on disk). Lens B C1-C6 closed.
- **wiring module_02** (c07f8a8) - **wired:** `make_rootknot_v4`
  now called from `src/ract/executor/steps.py:624`; sidecar
  `provenance.py` round-trips v4 fields (`schema_version=4`,
  `workspace_digest`, `prompt_digest`, `run_id`); WAL torn-pair
  regression fixed in `assumption_registry.py`; Windows chain
  readers switched to lock-free `O_APPEND` atomicity;
  `intent_recompile` now auto-scans the workspace to avoid empty
  snapshot regression. Lens D D1-D5 closed.
- **wiring module_03** (3d039c6) - **wired:** tool gate chokepoint.
  `SubstrateLoop.invoke_tool` now called from `executor/steps.py`
  MCP `tool_call` dispatch with `ToolInvocationRefused` handling
  (was: 0 production callers). SUBSTRATE Â§5 chokepoint claim now
  load-bearing. Lens C C-01 closed.
- **wiring module_04** (9d3a534) - **wired:** `NEVER_PASSTHROUGH`
  env allowlist. `security/sandbox_linux.py:248` and
  `security/sandbox_macos.py:152` now call `build_sandbox_env` and
  filter env against the scrubbed allowlist (was: enforced sandboxes
  bypassed the deny list entirely). SUBSTRATE Â§4.3 deny surface now
  active on the enforced paths, not just the Windows unenforced stub.
  Lens C C-02 closed.
- **wiring module_05** (f51af72) - **wired:** process-group
  tree-kill. `SubstrateLoop.spawn_subprocess` wraps
  `process_group.spawn`; `_reap_active_processes` calls `kill_tree`
  from every rollback path (was: 0 production callers in `src/`).
  `_fast_forward_head` gains `soft: bool` parameter defaulting to a
  `git reset --soft` so the compensator can inspect the tree before
  discarding. Lens C C-03 + C-04 closed.
- **wiring module_06** (6b48e58) - **wired:** ambient run_id +
  loop-resume. `LoopController._run_with_timeout` wraps
  `executor.submit` in `run_with_ambient` (was: bare
  `ThreadPoolExecutor` at `loop_controller.py:1362` reintroduced the
  exact bug module_06 was written to close). Full loop-resume
  protocol added (`_LOOP_STATE_SIDECAR_NAME`, `on_pause`, `on_resume`,
  `resume`, `start_index` persisted, `last_known_good_workspace`
  rehydrated). `core/loop.py` chain-init `except Exception: pass`
  replaced with a narrow tri-arm handler; `SuiteChainCorruptError`
  re-raises. T8 orphan-file delete now gated on
  `allow_iter1_delete_orphans` kwarg (was: iter-1 T8 wiped tree).
  Lens G G-01 through G-08 closed.
- **wiring module_07** (3079aa0 + e4258b6) - **wired:** anti-lazy
  dispatch. `_run_sycophancy_v2_check`,  `_run_polyglot_g5_g6`, and
  `_run_canonical_g1_g7_g8` now fire per iteration from
  `loop_controller.py` (was: `classify_sycophancy_v2` and
  `enforce_g5/g6_polyglot` had 0 live callers; G1/G7/G8 had no
  `enforce_gN`). Every `*GateOutcome` in `antilazy/pre_commit.py`
  carries a `rootknot_signature` validated in `__post_init__` via
  `_require_gate_signature` (raises on empty). **AL-1 is now a
  structural invariant, not a convention.** Lens E AL-E-01 through
  AL-E-04 closed.
- **wiring module_08** (968b7e9 + 6203f60) - **wired:** memory
  index watchers. `SymbolIndexWatcher` now holds a cache handle and
  `_reindex_write` / `_reindex_delete` call `cache.invalidate_by_file`
  with TTL (was: silent staleness after first save). Watcher
  constructor accepts `graph_populator` + `semantic_index` and
  cascades on every reindex with per-index counters +
  `memory.freshness_gap` event. `budget_registry
  .get_with_capability_clamp` narrows via `apply_runtime_narrowing`.
  Probe scheduler fires once per `run()`;
  `_run_composed_retrieval` dispatches composition. Lens E MEM-E-01
  through MEM-E-04 closed.
- **wiring module_09** (0879ab0 + a061f3d) - JCS + EventChain +
  ledger tamper. Three real hash-input sites migrated to `dumps_jcs`
  (`plan_replay.py`, `memory/repo_fingerprint.py`,
  `memory/probes/scheduler.py`); remaining sites documented as
  human-report/storage-only in the JCS grep-gate allowlist; the gate
  now also forbids `sha256(json.dumps(sort_keys=True))` +
  `.encode(...)` on hash inputs. `EventChain` no longer resets on
  fresh writer construction -  `writer.py::_reseed_tip_from_disk`
  walks the tail, seeds from the last parseable event, refuses on
  UTF-8 decode failure. `EventReader.load` / `iter_events` now
  tail-tolerant + middle-strict + WARN (was: only ledger that
  hard-failed on truncated tail). `manifest_ledger._build_entry`
  stamps `entry_index`; `verify_chain` detects middle-excise via
  physical-vs-stamped density check. Lens F H1-H4 + Lens G G-06
  closed.
- **wiring module_10** (427537c + 53280ff) - UX + CLI + retrieval
  wire + `.ract`/`.rack` unification + manifest-ledger CLI verbs.
  Full-verb `ract --help` catalog via `cli_help.py`;
  `workspace_state.migrate_rack_to_ract` idempotent migration at CLI
  entry; `ract retrieval query` now calls the real `retrieve()`
  primitive (was: documented stub); `ract manifest ledger
  {verify,inspect,show,proof}` verbs added; duplicate marketplace
  dispatch deleted (tombstone comment kept); `--auto` refuses on
  non-TTY stdin with exit 3; bare `ract retrieval` / `memory` /
  `plan` exit 0 after help; README verb index regenerated + drift
  gate; module_02 executor test fixture updated to full v4 dep set;
  distinct exit codes for `verify` chain-valid / broken / crashed.
  Lens A C1-C3 + M1-M9 closed.
- **wiring module_11** (15e6cb1) - release close for the wiring
  pipeline. Golden hash re-locked at that HEAD; 8-lens re-audit at
  `_BUILD/audit_2026-08-21b/AUDIT_SUMMARY_v2.md` verified zero
  CRITICAL/HIGH findings remained OPEN against the wired surface;
  `v0.5.1` tag re-issued at the wired HEAD (prior bb8e013
  preserved as `backup-v0.5.1-preWiring`). Superseded at the third
  re-tag by the spec-completeness close commit (see the
  **Spec-completeness** section below); the wired HEAD is preserved
  as `backup-v0.5.1-preSpecCompleteness`.

### Spec-completeness (v0.5.1 spec-completeness pipeline)

The 2026-08-21 source-spec audit
(`_BUILD/audit_2026-08-21c/AUDIT_SUMMARY_c.md`, 7 lenses) checked
the wired v0.5.1 surface against two source design documents - the
Memory Discipline spec and a second internal design document
(salvage items only). The wiring pipeline had closed every zero-caller
gap; the source-spec audit surfaced a distinct class of findings -
places where the code did not yet do what the spec prescribed, or
where docs claimed a mechanism the code did not ship. The v0.5.1
spec-completeness pipeline
(`docs/RACT_v0.5.1_SPEC_COMPLETENESS_SPEC.md`, 8 modules, one
CANCELLED per Ox Alpha adversarial review 2026-08-21) closes those
findings and formalizes the deferrals via ADRs. Re-audit at
module_08 (`_BUILD/audit_2026-08-22/AUDIT_SUMMARY_d.md`, 4-vector
sneak-hardened per Ox Alpha Â§3) verifies every CRITICAL / HIGH
finding either CLOSED or explicitly DEFERRED via ADR.

- **spec-completeness module_01** (c5ff8ac) - docs honesty pass.
  `[0.5.1]` CHANGELOG rewrite (this section framing); ROADMAP +
  THREAT_MODEL + PROVENANCE + EVENTS scrub of DSPy / LeWM claims;
  Memory Discipline spec Â§Self-Adjustment items 3 (DSPy) and 4
  (LeWM) gain "Not-yet-shipped" callouts. **ADR-0043** (DSPy
  compilation-recompilation deferred to v0.6) and **ADR-0044**
  (LeWM 23-dim drift detection deferred to v0.6) authored. New
  grep-gates in `tests/test_release_surface.py` refuse `dspy` /
  `lewm` string mentions in the `[0.5.1]` CHANGELOG section
  outside a tight allowlist (window widened per SP amendment).
- **spec-completeness module_02** (a147610) - budget hardening.
  New `BudgetInputMaxExceeded` exception subclass carrying
  `function_name` + `budget` + `actual_input_tokens`; new
  `refuse_over_max` wrapper in `provider_adapter.py` wired at all
  four shipped memory-discipline functions (intake / research /
  plan / edit) **before** the existing `refuse_over_ceiling` gate.
  15% `state_context` sub-budget cap via `seat_state_section` with
  `STATE_CONTEXT_CAP_FRACTION = 0.15` computed against
  `input_target` (SP-mandated drift guard against `input_max`);
  `truncate_tail` strategy emits a `state.budget_capped` event and
  returns `(section, effective_content)` so callers assemble the
  truncated body (audit-trail truth). New `state.budget_capped`
  EventKind (`schema_version` 5â†’6). Closes Lens 1A A-1 + A-2
  (both CRITICAL).
- **spec-completeness module_03** (eb6ba41) - write-first
  invariant hardening + `src/ract/trace/repair.py`. `WriteFirstViolation`
  exception + `_committing` flag guard + fsync-inside-lock in
  `JsonlEventWriter._write_line`; two observer classes explicit
  (`_post_commit_observers` fire on every emit, raise WARN-logged
  and not propagated; `_durability_observers` fire only on
  `checkpoint()`, raise propagates); legacy `add_mirror` backward-
  compat preserved. New `repair(events)` deterministic (synth id =
  `sha256(_SYNTH_MARKER || open.id || close_kind)[:16]`) and
  idempotent (`repair(repair(x)) == repair(x)` via by-id
  `source_event_id` pairing) - synthesizes close events for the
  5 first-party lifecycle kinds RACT tracks (`run.started`,
  `step.started`, `tool.called`, `prompt.sent`,
  `handshake.requested`). `JsonlEventWriter(..., repair_on_open=True)` opt-in.
  `ract trace repair <run_id> [--apply] [--json]` CLI verb. Closes
  Lens 2 Delta 1.
- **spec-completeness module_04** (2db7f88 + 769192d) - cross-
  function grouping rules. New `src/ract/memory/grouping.py`
  (`GroupingRules` + `SymbolGroup` + `group_symbols(...)` pure +
  `load_grouping_rules(...)` YAML loader). Four rules per Memory
  Discipline spec Â§Cross-Function Grouping: `dataclass_methods`
  (Python `@dataclass` / `@dc` / `@dataclasses.dataclass` /
  `@pydantic.dataclasses.dataclass` / `@attrs.dataclass` +
  methods), `trait_impls` (Rust trait + `impl <Trait> for <T>`
  when the query names the trait; namespaced + generic impl heads
  handled), `test_subject` (`test_foo` â†’ `foo`, `class TestFoo` â†’
  `class Foo`), `function_type_aliases` (Python fn/method
  signatures â†’ module-scope `type` aliases with 32-word stopword
  guard). Wired at `retrieve.py::_extend_with_grouping` post-
  cascade / pre-bundle-build; two-step budget cascade (caller
  format â†’ SIGNATURE â†’ drop with `dropped_companions` trace
  field). New `retrieval.grouping.applied` EventKind
  (`schema_version` 6â†’7). Cache-key distinctness includes
  `grouping_enabled` (SP DEFECT fix). Closes Lens 1C HIGH C-1.
- **spec-completeness module_05** (2b2e5b1 + ea82b54 +
  556b2b7) - AST-deterministic SUMMARY chunking + Python AST
  sub-chunker + **ADR-0046** (Bonsai council model-based path
  deferred). New `src/ract/memory/summary.py` with
  `summarize_chunk_deterministic(chunk, language=None)` producing
  signature + first-line docstring (`DOCSTRING_MAX_CHARS = 120`) +
  control-flow region counts + up-to-ten external-call targets
  (`MAX_EXTERNAL_CALLS = 10`); Python uses stdlib `ast`, non-Python
  uses per-language bounded regex catalogues.
  `format_chunk(SUMMARY, ...)` no-provider branch now returns this
  deterministic body (was `"summary unavailable"`);
  `summary_pending = False` whenever body is non-empty. Provider
  hook preserved as the v0.6 slot per ADR-0046. New
  `_split_python_ast_boundaries` walker cutting oversize function
  bodies at For / AsyncFor / While / If / Try boundaries with
  contiguous-line-range slicing + defensive byte-identity check
  falling through to the blank-line heuristic; renamed
  `_split_blank_line_groups` marker `SUB_CHUNK_METHOD_BLANK_LINE`
  vs new `SUB_CHUNK_METHOD_AST`. `sub_chunk_method` threaded
  through `ChunkRow.sub_chunk_method` + `Chunk.sub_chunk_method`
  for observability (SP fold-through). `chunk_from_chunk_row`
  language inference (`.py/.pyi`, `.ts/.tsx`, `.js/.jsx/.mjs/.cjs`,
  `.rs`, `.go`) so re-hydrated non-Python bodies pick the right
  regex catalogue. Closes Lens 1C MEDIUM findings 4 + 5.
- **spec-completeness module_07** (403d800 + 4569426) - verifier
  availability pre-check + `SubagentHandle` compensator cascade
  (with Ox Alpha Â§2 mandatory forced-failure integration test).
  New `VerifierUnavailable` exception in `src/ract/core/predicate.py`;
  `AcceptancePredicate.available()` delegates to new
  `check_invocation_available` in `src/ract/core/gates.py`
  (per-invocation dispatch: `shutil.which` for pytest / mypy,
  `importlib.util.find_spec` for hypothesis, `_resolve_callable`
  for assertion, always-True for artifact + related_file_coverage,
  fail-closed for unknown kinds - SP D1 amendment wraps unexpected
  exceptions into `VerifierUnavailable` rather than raw
  tracebacks). `build_loop_state` gains a structural pre-check
  walking `suite.required()` and refusing loop entry on the first
  miss; single opt-out kwarg (`skip_verifier_availability_check=True`)
  per Ox Alpha SP Q4 (STRUCTURAL not advisory). New
  `src/ract/executor/subagent_handle.py` (~240 lines) with
  `SubagentHandle` Protocol + `SubprocessSubagentHandle` (Popen
  wrapper reaping via `process_group.kill_tree`; SP D2 amendment
  short-circuits on already-exited Popen to avoid false
  `ok=False` telemetry) + `InlineSubagentHandle` (teardown
  callable wrapper). `SubstrateLoop` gains
  `_active_subagent_handles` list + `register_subagent_handle`
  (identity dedup via `any(existing is handle)` per SP #2, not
  value-equality `in`) + `_reap_subagent_handles` (LIFO drain,
  best-effort dispose in try / except, emit-belt-and-suspenders
  per SP #3). Cascade wired into `dispose(success=False)` after
  `_reap_active_processes` + into `run_step` exception unwind. T1
  dispose discards the list without teardown (caller natural
  cleanup owns disposal). New `subagent.disposed` EventKind
  (`schema_version` 7â†’8); `docs/EVENTS.md` `kind` field described
  as OPEN VOCABULARY (SP A1 amendment corrects a prior closed-enum
  claim; third-party handles may set any `kind`). **`index_digest()`
  sub-item CANCELLED** per Ox Alpha Â§2 - no named production caller
  exists (verified by pre-build grep of retrieve / cache / watcher
  / composition surface). Closes Lens 2 Delta 2 (verifier
  availability pre-check). Addresses Lens 2 Delta 3 (SubagentHandle
  cascade wired end-to-end with Ox Alpha Â§2 forced-failure test)
  with four documented flagged gaps carried to v0.6: (a)
  SubagentHandle wired-in-anger from Whisperer / Fence async
  refactor, (b) resume-path bypass of the pre-check when
  `LoopState` is reconstructed from `suite.json`, (c) cross-thread
  `register` / `_reap` race (single-thread today), (d)
  `subagent.spawned` EventKind for trace-graph symmetry. SP
  amendment (module_08): pre-amendment wording "Closes Lens 2
  Deltas 2 + 3" overpromised on Delta 3; corrected here.
- **spec-completeness module_08** (this commit) - release close.
  **ADR-0045** authored (module_06 cancellation â†’ v0.6 deferral,
  per Ox Alpha Â§1). `[0.5.1]` CHANGELOG rewritten to reflect the
  final shipped state - every spec-completeness module named
  above appears with its behavior change described (Ox Alpha
  CHANGELOG-presence retroactive gate). Golden hash re-locked.
  Full pytest suite: 3139 passed / 21 skipped / 1 deselected / 3
  failed. All three failures are pre-existing before the spec-
  completeness pipeline started (git blame confirms none of the
  five spec-completeness modules that touched `src/ract/` modified
  the affected files):
  `tests/test_cli_retrieval.py::test_retrieval_no_action_prints_help`
  (the "1 deselected" - carried forward from module_01 baseline);
  `tests/test_readme_cli_index.py::test_readme_contains_cli_verb_index`
  and `tests/test_readme_version.py::test_readme_verb_index_includes_core_verbs`
  (both stem from the same README verb-index gap flagged as an
  R10 softbump during wiring module_10 close - README missing
  `ract config validate` and other core verbs). All three carried
  to v0.6 hardening (README verb-index refresh). SP amendment
  (module_08): pre-amendment wording claimed "green modulo the
  known [one] failure" - false-simplification that named a
  deselected test as the sole known failure while omitting the
  two README failures that actually failed in the run. Correction
  landed in this amendment. 7-lens re-audit
  at `_BUILD/audit_2026-08-22/AUDIT_SUMMARY_d.md` reports two
  numbers per lens (open against original spec + open against
  ADR-amended spec, the honesty metric per Ox Alpha Â§3 Vector 1);
  cold-read exercise per Vector 3; SP-picked excerpts + random
  seed per Vector 2; every by-design reclassification carries an
  SP citation per Vector 4. `v0.5.1` tag re-issued at this HEAD
  (prior `96b06790` wired-HEAD preserved as
  `backup-v0.5.1-preSpecCompleteness`); `HANDSHAKE_PUSH_COMMANDS.md`
  written for operator-gated push.

### Not yet shipped in v0.5.1 (deferred to v0.6)

The 2026-08-21 source-spec audit
(`_BUILD/audit_2026-08-21c/AUDIT_SUMMARY_c.md`) surfaced a gap
between what the Memory Discipline spec
(`docs/RACT_v0.5.0_MEMORY_DISCIPLINE_SPEC.md`) prescribes and what
v0.5.1 actually ships. The v0.5.1 spec-completeness pipeline
(`docs/RACT_v0.5.1_SPEC_COMPLETENESS_SPEC.md`) addresses the
release-label honesty gap by naming every prescribed mechanism that
is **not** shipping in v0.5.1, so readers do not have to grep the
tree to discover the deferral:

- **DSPy signature compilation-recompilation** (Memory Discipline
  spec Â§Self-Adjustment Mechanisms item 3, v0.6-backlog line 70)
  is **not shipped in v0.5.1**. No `src/ract/compilation/` directory;
  no `signatures.py` or `training.py`; the `dspy` dependency is not
  present in `pyproject.toml`. Deferred to v0.6 per **ADR-0043**.
  The substrate the mechanism will consume (probes, failure
  records, repo fingerprint, JCS canonical hashing, event trace)
  is production-live.
- **LeWM 23-dim behavioral-vector drift detection** (Memory
  Discipline spec Â§Self-Adjustment Mechanisms item 4,
  v0.6-backlog line 72; also referenced as an emit field in
  Â§Operational Metrics) is **not shipped in v0.5.1**. No
  `src/ract/observability/` package; no `lewm.py`, `drift.py`, or
  `spc.py`; no SPC statistics harness; no drift-alert path. Zero
  source hits for `lewm` / `LeWM` / `23-dim`. Deferred to v0.6
  per **ADR-0044**. The substrate (event trace, per-repo capability
  record, per-repo fingerprint, failure-record aggregation) is
  production-live.
- **`verify` / `review` / `commit` / `document` memory-discipline
  functions** (Memory Discipline spec Â§Function contracts;
  v0.5.0 shipped `intake` / `research` / `plan` / `edit`) remain
  deferred per ADR-0036 and ADR-0037. Loop composition today runs
  the four v0.5.0 verbs; the four deferred verbs are v0.6 scope.
- **Language chunkers for Java / Kotlin / C# / C / C++** (Memory
  Discipline spec Â§AST Chunking Rules; spec explicitly defers
  Java / Kotlin / C# / C / C++ to v0.6). v0.5.1 ships **four
  chunkers covering five of the ten spec languages** - a `python`
  chunker for Python, a shared `typescript_javascript` chunker for
  TypeScript and JavaScript (grouped per spec Â§AST Chunking Rules
  "TypeScript/JavaScript" bullet), a `rust` chunker for Rust, and
  a `go` chunker for Go. The remaining five languages (Java,
  Kotlin, C#, C, C++) are deferred to v0.6 as roughly four
  additional chunkers (C and C++ grouped per the spec's "C/C++"
  phrasing). SP amendment (module_08): pre-amendment wording
  ("chunkers for Python / TypeScript / Rust / Go - four of the
  nine spec languages") mis-omitted JavaScript from the shipped
  list and mis-counted the spec at nine; both fixed in this
  amendment.
- **Bonsai council model-based SUMMARY chunk generation** (Memory
  Discipline spec Â§Chunk Overflow item 2). The AST-deterministic
  SUMMARY body producer ships in v0.5.1 via spec-completeness
  module_05 (`format_chunk(SUMMARY, ...)` returns a real
  deterministic body - signature + first-line docstring + control-
  flow region counts + up-to-ten external-call targets - instead
  of the pre-pipeline `"summary unavailable"` placeholder). The
  provider hook is preserved as the v0.6 slot for a Bonsai council
  adapter; no shipping caller passes a provider in v0.5.1.
  Deferred to v0.6 per **ADR-0046**.
- **Non-Python AST sub-chunker paths** (TypeScript / Rust / Go).
  Python routes through stdlib `ast` in v0.5.1 via spec-
  completeness module_05; the non-Python languages fall through to
  the blank-line heuristic (`SUB_CHUNK_METHOD_BLANK_LINE` marker
  threaded through `ChunkRow.sub_chunk_method` +
  `Chunk.sub_chunk_method` for observability). Full AST boundary
  support for TS / Rust / Go ships v0.6 alongside the five deferred
  language chunkers. Flagged in ADR-0046.
- **Failure-learning nightly job + human-review queue + retrieval-
  strategy adjustment surface** (Memory Discipline spec
  Â§Failure Learning items 3-5). Aggregation + narrowing-only
  invariant + `apply-narrowings` CLI verb ship v0.5.0 and remain
  operational; the scheduler, the review queue, the reviewer CLI
  surface (list / approve / reject verbs + approval durability
  store per ADR-0045 Â§Flagged gaps), and the retrieval-strategy
  override reader are deferred to v0.6. Originally
  scheduled as module_06 of the v0.5.1 spec-completeness pipeline;
  **module_06 CANCELLED** per Ox Alpha adversarial pipeline review
  2026-08-21 Â§1
  (`_BUILD/ract_v0.5.1_spec_completeness/ox_alpha_reviews/pipeline_challenge_2026-08-21.md`) -
  bundling three primitives without an operator workflow was
  identified as the primitive-without-wiring trap pre-committed
  for a point release. Deferred to v0.6 per **ADR-0045**.
- **`index_digest()` equivalence-based no-op-rebuild short-circuit
  on the 3 indexes** (v0.2-primitive salvage item, Lens 2 Delta 4).
  Sub-item of spec-completeness module_07; **CANCELLED** per Ox
  Alpha Â§2 rule ("utility functions with green tests + zero
  production callers are the classic residue of wiring pipelines").
  A named production caller - reload cadence that would short-
  circuit on unchanged digest - does not exist in the v0.5.1
  retrieve / cache / watcher / composition surface (verified by
  pre-build grep at module_07). Reopens in v0.6 only if a reload
  cadence emerges.

### Known limitations (carried to the v0.6 hardening backlog)

The nine external-review-response modules each queued their own
`## Flagged gaps` roll to v0.6. The load-bearing items:

- **POSIX dir-fsync + one-instance-per-dir enforcement for WAL
  rotation** (module_01). Rotation is atomic within a single instance;
  concurrent-writer safety across `os.replace` boundary defers to v0.6.
- **UTF-16 code-unit sort upgrade for JCS.** RFC 8785 specifies
  UTF-16 code-unit sort; current implementation uses codepoint sort.
  Byte-identical output on the ASCII path; non-BMP disagreement
  surfaces on v0.6 fuzz corpus (module_03).
- **Merkle-of-JCS-lines for JSONL ledgers** (module_03). JSONL ledgers
  hash each line under JCS but no per-line Merkle summary; a v0.6 rot
  audit reads the whole file.
- **HMAC operator key â†’ Ed25519 with revocation ceremony**
  (module_04). Current HMAC-SHA256 matches the stated threat model
  (possession-only); Ed25519 upgrade + revocation flow defer to v0.6.
- **Push-time compensator escalation** (module_05). `check_pushed`
  refuses compensation on pushed commits; the operator-facing
  escalation path (RFC-signed override) defers to v0.6.
- **Env allowlist Merkle attestation** (module_05). Env passthrough
  logged count-only; per-name attestation defers to v0.6.
- **EventChain prev_hash reset on fresh writer** (module_06). A
  freshly-instantiated writer resets the chain-head pointer; the
  pre-existing invariant is exposed by the ambient path but was not
  introduced by v0.5.1.
- **Ledger rotation with roll-forward Merkle tie** (module_07). The
  ledger is single-file append-only; rotation-with-roll-forward-
  hash-tie defers to v0.6.
- **Ed25519-signed ledger appends** (module_07). Current appends
  are covered by the run_id + manifest_digest binding in the signed
  Rootknot canonical bytes; a per-append signature defers to v0.6.
- **Consolidate two Python dead-code detectors** (module_08). Legacy
  `enforce_g5` and new `dead_code_polyglot` both cover Python; a
  single detector routed by extension defers to v0.6.
- **Grammar-version pin ADR** (module_08). Tree-sitter grammars pin
  via `pyproject.toml` version specifiers; an ADR documenting the
  pin policy defers to v0.6.
- **Dense one-liner boundary case** (module_09). Pure single-liner
  function response with no prose lands at floor 1; adding a
  "function body non-empty AND response body non-empty" bump
  defers to v0.6.
- **`retrieval_attestation` run-context binding.** Carried from the
  v0.5.0 CHANGELOG "Known limitations" section. Module_02's
  Rootknot canonical-bytes extension partially closes it (the new
  `run_id` field is now bound into the signed surface); a unified
  payload that folds `prompt_digest` + `workspace_digest` INTO the
  `retrieval_attestation` bundle-hash context defers to v0.6.
- **Regex fallback F1 gate for sycophancy v2** (module_09). The
  regex fallback path lacks its own corpus gate; a "fallback corpus"
  subset that force-flips `used_regex_fallback` to True defers to
  v0.6.

Deferred from the wiring-completion pipeline (see
`_BUILD/ract_v0.5.1_wiring_completion/module_XX.md`):

- **8 doc footers still carry pre-v0.5.1 stamps** (wiring Lens B M3
  residual). Four of twelve older docs were bumped to a v0.5.1
  footer; the rest keep their v0.1.1 / v0.2.0 / v0.4.0-rc1 stamps
  because their content did not change materially. A bulk footer
  refresh defers to v0.6.
- **`index.md` framing** (wiring Lens B M4 residual). The doc index
  CHANGELOG link + footer land at v0.5.1 but the v0.3 framing +
  solo v0.2.0 release-note link remain.
- **`RACT_v0.4.1_INTENT_FIDELITY_SPEC.md` and
  `RACT_v0.5.0_PRE_PUSH_CLEANUP_SPEC.md`** (wiring Lens B M8 OPEN)
  are cited in older CHANGELOG entries but not present under
  `docs/`. Reconstruction defers to v0.6.
- **Manifest-ledger `verify_chain` external anchoring** (wiring
  Lens F H4 SP Q3 PARTIAL residual). The physical-vs-stamped-index
  density check catches naive middle-excise; a full-recompute + a
  correlated tail-truncate + pre-module_09 excise class still
  require external anchoring (Merkle root pinned in a signed
  Rootknot). Documented in `verify_chain` docstring; defers to v0.6.
- **Loop-controller L1/L2/L3 low-severity items** (wiring Lens G
  G-09/G-10/G-11) - `OSError` transparency in a specific error
  path, dup-digest short-circuit micro-optimisation, and
  `check_t2` docstring polish. Non-blocking.

Complete Flagged gaps roll per module is preserved in the pipeline
fragments at `_BUILD/ract_v0.5.1_external_review_response/module_0N.md`
and `_BUILD/ract_v0.5.1_wiring_completion/module_0N.md`.

## [0.5.0] - 2026-08-19 - Memory Discipline

Minor release for the Memory Discipline pipeline
(`_BUILD/ract_v0.5.0_memory_discipline/`). This release installs a new
memory substrate on top of v0.4.1: a token budget accountant with a
hard ceiling, three query indexes (symbol / graph / semantic), a
four-level retrieve primitive with cascade + query cache, four
function contracts (intake / research / plan / edit), four playbooks
carrying compositions of those functions, three self-adjustment probes
(needle / coherence / adherence) with per-repo capability fingerprint,
and integration wiring into the existing SubstrateLoop and Rootknot
schema. Tag is `v0.5.0`. Nine ADRs (ADR-0031 through ADR-0039) name
the load-bearing decisions.

### Per-module surface

- **module_01 - token budget system.** `src/ract/memory/budget.py`
  ships `BudgetAccountant` + `BudgetDeclaration` with hard-ceiling
  refusal, composition override, and runtime narrowing;
  `budget_defaults.yaml` defines defaults for the four v0.5.0
  functions; ADR-0031 names the ceiling policy.
- **module_02 - symbol index.** `src/ract/memory/symbol_index.py` with
  SQLite schema at `symbol_index_schema.sql`, tree-sitter parsers for
  Python / TypeScript / Rust / Go under `memory/languages/`, and an
  incremental file watcher at `watcher.py`; ADR-0032.
- **module_03 - graph index.** `graph_index.py` with SQLite edge
  schema, `multilspy` LSP client at `lsp.py`, `lsp_fallback.py` for
  when a language server is not installed, and a query API covering
  callers / callees / blast_radius / path / orphans / hotspots;
  ADR-0033.
- **module_04 - semantic index.** `semantic_index.py` backed by a
  LanceDB store at `.rack/index/semantic/`, `bge-small-en-v1.5` as the
  default embedding, and a token-bounded search API; ADR-0034.
- **module_05 - retrieve primitive.** `retrieve.py` with a four-level
  cascade (symbol â†’ graph â†’ semantic â†’ best-effort), `cache.py`
  keyed on `(query_hash, repo_commit_hash)`, `chunk.py` formatter with
  four formats (FULL / BODY_ONLY / SIGNATURE / SUMMARY), and
  `query_trace.py` for observability; ADR-0035.
- **module_06 - function contracts.** `memory/functions/` package
  ships `intake.py`, `research.py`, `plan.py`, `edit.py` with typed
  contracts, prompts under `functions/prompts/`, a mock provider under
  `functions/testing/`, and a session context at `memory/session.py`;
  ADR-0036.
- **module_07 - playbook composition.** Four YAML playbooks
  (`refactor_rename`, `refactor_extract`, `bug_fix`, `unit_test`)
  under `memory/playbooks/`, `composition_runner.py` orchestrating
  the four-function stack per playbook step, and `composition.py`
  primitives; ADR-0037.
- **module_08 - self-adjustment probes.** Three probes
  (`needle`, `coherence`, `adherence`) under `memory/probes/` with
  `scheduler.py` per-repo dispatch, `failure_records.py` aggregation,
  and `repo_fingerprint.py` for per-repo capability persistence at
  `.rack/probes/capability.json`; ADR-0038.
- **module_09 - integration with existing RACT.** Seven new EventKind
  members (`budget.declared`, `budget.exceeded`, `retrieval.requested`,
  `retrieval.satisfied`, `retrieval.cascaded`, `retrieval.refused`,
  `probe.evaluated`) added to `trace/events.py`; `SubstrateLoop`
  reads `SubstrateStepSpec.metadata["retrieval_bundle"]` and emits a
  paired `retrieval.satisfied` event; `Rootknot` generator payload
  gains optional `retrieval_attestation`; ALM `enforce_g6` +
  `enforce_g7` accept `CandidateDiff | None`; `ract memory init`,
  `ract memory apply-narrowings`, and `ract retrieval query` land as
  CLI subverbs; ADR-0039.
- **module_10 - release close.** This entry, version triple bump
  0.4.1 â†’ 0.5.0, ROADMAP compilation, combined 56-signal sweep, tag.

### Fixed (memory-discipline)

Fix commits landed in this pipeline (all under
`memory(v0.5)` and identified by short SHA):

- `86583f2` memory(v0.5): fix module_01 auction allowlist for
  pre-wired helpers.
- `5b62a21` memory(v0.5): re-lock golden hash for module_01
  additions.
- `9bc0bb6` memory(v0.5): allowlist module_02 imports in
  public-provenance test.
- `b38a425` memory(v0.5): fix module_02 SP findings Q1+Q2 -
  type-alias and let-arrow chunking.
- `ede85a9` memory(v0.5): fix module_03 SP findings Q1+Q3 -
  atomicity docstring + probe.
- `d97d50b` memory(v0.5): fix module_04 SP findings Q1+Q3 +
  closed-IP scan.
- `b8bb510` memory(v0.5): fix module_07 SP findings Q2+Q3 + POST
  chains + hash re-lock.
- `72a83d3` memory(v0.5): untrack `_BUILD/` pipeline scratch
  (gitignored per convention).

Modules 04-09 also folded Second-Pass regression tests INTO the
main landing commit (no separate fix commit) per each module's
Second Pass log; the module fragments record the fold decisions.

### Added

- **`src/ract/memory/` package** - 30+ Python modules covering budget
  accountant, three indexes, retrieve primitive, four function
  contracts, playbook composition, and three self-adjustment probes.
- **Four playbooks** - `refactor_rename.yaml`, `refactor_extract.yaml`,
  `bug_fix.yaml`, `unit_test.yaml` under
  `src/ract/memory/playbooks/`. Eight further playbooks defer to v0.6.
- **Four function prompts** - `intake_v1.md`, `research_v1.md`,
  `plan_v1.md`, `edit_v1.md` under
  `src/ract/memory/functions/prompts/` gated by
  `verify_prompt_coverage` at import time.
- **Budget defaults** - `src/ract/memory/budget_defaults.yaml` with a
  declaration per v0.5.0 function.
- **Two SQL schemas** - `symbol_index_schema.sql` and
  `graph_index_schema.sql`.
- **Seven new event kinds** in `src/ract/trace/events.py::EventKind`:
  `budget.declared`, `budget.exceeded`, `retrieval.requested`,
  `retrieval.satisfied`, `retrieval.cascaded`, `retrieval.refused`,
  `probe.evaluated`.
- **Nine ADRs** - ADR-0031 through ADR-0039 under `docs/ADRs/`.
- **Three CLI subverbs** - `ract memory init`,
  `ract memory apply-narrowings`, `ract retrieval query` (skeleton;
  full three-index wiring queued for v0.6 polish).
- **`docs/ARCHITECTURE.md`** - nine new sections describing each
  memory-discipline surface.
- **`docs/EVENTS.md`** - schema_version bumped 2 â†’ 3 with the seven
  new kinds documented.
- **`tests/memory/`** - 450+ new tests across the memory-discipline
  surface; five new tests under `tests/contracts/` +
  `tests/test_release_surface.py` covering the integration wiring.

### Extended

- **`SubstrateLoop.run_step`** reads
  `SubstrateStepSpec.metadata["retrieval_bundle"]` when present and
  emits `retrieval.satisfied` per step. Absent metadata is a no-op;
  existing callers do not need to change.
- **`Rootknot` generator payload** gains an optional
  `retrieval_attestation` field; older sidecars continue to verify
  under the v2 compatibility reader path. No signature added, no
  schema-version bump.
- **ALM `enforce_g6_edit` and `enforce_g7_edit`** land as edit-path
  gate helpers.
  `enforce_g6_edit(diff: CandidateDiff | None, plan, *, step_id=None)`
  raises `LazinessViolatedError(kind="diff_without_plan")` when
  `diff is None`, so a caller cannot silently bypass the under-edit
  closure gate; legacy callers reach `enforce_g6(transaction, graph,
  edited_symbols)` instead.
  `enforce_g7_edit(diff: CandidateDiff, companion, *, step_id=None)`
  requires a non-Optional `CandidateDiff` and raises
  `LazinessViolatedError(kind="companion_flagged")` when the companion
  provider rejects the review.
  Path normalization at `_normalize_file_path` closes the
  backslash / leading-dot-slash Second-Pass finding.
- **`ract` CLI** learns `memory` and `retrieval` subverbs via the
  existing dispatch layer; existing verbs untouched.
- **`docs/ARCHITECTURE.md`** gains nine new sections; every ADR-0031
  through ADR-0039 named in the ADR comment lines.

### Verified

- **56-signal sweep.** 11 REBUILD + 16 SUBSTRATE + 16 ALM + 13 new
  MEMORY signals all evaluate true at the tag commit via
  `pytest -q tests/test_release_surface.py`.
- **Per-module attestations.** Nine memory-discipline modules each
  ship a Second Pass log + POST-audit chains + Flagged gaps section.
  Test gate: `test_roadmap_carries_memory_discipline_module_gaps`.
- **Sacred spine tests.** Rootknot three-signature schema unchanged;
  `__root_author__` audit still refuses re-entry; AL-1 property tests
  green.
- **Closed-IP wordlist scan.** 25 terms; zero hits outside the two
  documented `assets/demo.cast` deferrals. Test gate:
  `test_no_closed_ip_terms_in_tracked_files`.
- **Version triple.** `VERSION`, `pyproject.toml [project].version`,
  and `src/ract/__init__.py __version__` all equal `0.5.0`;
  `ract --version` prints `RACT 0.5.0`. Test gates:
  `test_version_matches_across_files` and
  `test_ract_version_cli_reports_aligned_identity`.
- **Golden hash re-locked** at fixed-point after every landing +
  Second Pass fold; locked value at tag:
  `2905a2b789aa9900398de7ce6924d32919dd532618a835c118841c8c3826b8b0`.
- **Baseline pre-existing failures from v0.4.1 remain fixed** at the
  v0.5.0 tag (four failures triaged and closed at v0.4.1 release
  close; verified green here).

### Known limitations (carried to the v0.6 hardening backlog)

Module_09 explicitly deferred 19+ inbound integration constraints
from modules 01-08 POST chains to v0.6, on the judgment that
module_09 ships the integration *shape* while v0.6 ships the
*polish*. The load-bearing deferrals are:

- **`retrieval_attestation` run-context binding (deferred to v0.5.1).**
  The new `retrieval_attestation` field on the Rootknot generator
  payload binds the retrieval bundle bytes but not the surrounding
  run context. A valid signed knot can carry a byte-authentic bundle
  attestation unbound to the `run_id`, `prompt_hash`, or
  `workspace_snapshot_digest` under which it was produced, so a bundle
  can be replayed into a different run context. Same replay-attack
  vector the DeepSeek REVIEW_2 external-review pass identified during
  Memory Discipline Rootknot review; the new field arrives with the
  weakness rather than the fix. Unified-payload extension
  (`run_id` + `prompt_hash` + `workspace_snapshot_digest` folded into
  the signed surface) is queued as a v0.5.1 blocker.
- **Three-index CLI query wiring.** `ract retrieval query` lands as a
  CLI skeleton; the actual retrieve primitive is invoked programmatically
  from `SubstrateLoop`. Wiring the CLI subverb to the three indexes
  end-to-end defers to v0.6.
- **Provider bridge for MemoryFunctionProvider.** The four function
  contracts are called via a mock provider in tests; wiring the real
  provider adapter to production `LlmProvider` defers to v0.6.
- **SUMMARY chunk-format provider adapter.** Retrieve emits
  SUMMARY-format placeholder text; a real summarization provider
  hook defers to v0.6 (module_05 gap #2 / module_06 gap #9).
- **`verify_prompt_coverage` startup wiring.** The gate runs at
  import time inside `prompts_loader`; wiring it to a startup-time
  RACT invocation check defers to v0.6.
- **`probe_lancedb` startup probe.** LanceDB availability check runs
  on first index touch; a startup-time probe defers to v0.6.
- **`current_budgets` from probes.** Probes emit
  `probe.evaluated` events; feeding probe outcomes back into
  `current_budgets` per function defers to v0.6.
- **`PhaseRecord` token counts.** PhaseRecord carries an outcome but
  not the token counts consumed by each phase; wiring the estimator
  to write token counts per phase defers to v0.6
  (module_08 gap #4).
- **Wall-clock `update_file` guard.** Retrieve's update_file path is
  guarded by a call-count budget, not a wall-clock budget
  (module_05 gap #4).
- **LSP language dispatch.** `composition_runner._run_edit_single`
  groups by file path; the LSP dispatch per language defers to
  v0.6 (module_07 gap #1).
- **`composition_runner` as `ract run`.** Composition is exposed
  programmatically; wiring it as the default runner behind
  `ract run` defers to v0.6.
- **Playbook budget overrides.** Playbooks parse `retrieval_overrides`
  at YAML load; forwarding full `RetrievalQuery` shape defers to v0.6
  (module_07 gap #4).
- **`plan.mid_invocation_queries`.** Plan phase queues mid-invocation
  retrieval queries; the runner does not yet re-run retrieve on each
  such query (module_07 gap #4 pair).
- **Noise-tolerant needle reducer** (module_08 gap #1).
- **`mkstemp` tmp-file leak on SIGKILL** in atomic-replace paths
  (module_08 gap #2).
- **Fallback-reference inflation** in adherence probe when the
  operator's rejected proposal itself references a fallback
  (module_08 gap #3).
- **Coherence-probe semantic-diff** - probe compares hashes not
  semantic overlap (module_08 gap #5).
- **Adherence-probe placement variants** - probe accepts the operator's
  proposal at any position (module_08 gap #6).
- **Fingerprint git-log purity** - probe reads git log fields that are
  not strictly deterministic under concurrent commits (module_08 gap #7).
- **Second-Pass prompt-must-inline-source convention.** Module_08 SP
  first attempted a description-only prompt and got fully hallucinated
  verdicts. The convention is now: inline the source bundle in every
  SP prompt for release-surface changes. Documented as inbound
  constraint to module_09 pipeline dispatch (module_08 gap #8).

All items compiled into `docs/ROADMAP.md` under
`## v0.6 hardening (from memory-discipline module_0N)` sections
per module.

## [0.4.1] - 2026-08-17 - Intent-Fidelity

Patch release for the Intent-Fidelity pipeline
(`_BUILD/ract_v0.4.1_intent_fidelity/`, patch-versioned per semver since
the pipeline delivered drift-audit and fix commits only, no new features
and no breaking changes). This release verifies that seven prior eras' stated
intents still hold as actual behavior of the current tree and lands fix
commits for drift the audits found. Tag is `v0.4.1`.

### Verified (intent-fidelity by era)

- **v0.1.x era (module_01).** Nine intent statements: 6 PERSISTS, 2 PARTIAL,
  1 DRIFTED. Trust and tooling surface (dead-code auction, Fence,
  consolidation pass, rot report, provider routing) audited against the
  current tree; drift closed with fix commits. See
  `_BUILD/ract_v0.4.1_intent_fidelity/module_01.md` for the per-statement
  verdict rollup.
- **v0.2.0 REBUILD era (module_02).** Nine intent statements: 7 PERSISTS,
  2 PARTIAL. Signed Rootknot origin, RK-1 and RK-2 invariants, assumption
  registry, T1-T7, threat model, versioned plan schema, eval harness first
  cut audited. Both PARTIAL verdicts routed to ROADMAP with substrate-era
  owners.
- **v0.3.0 REBUILD era (module_03).** Ten intent statements: 10 PERSISTS.
  Auditability and depth surface (`PROVENANCE.md`, independence lint,
  benchmark harness, `SessionKey.rotate`, provenance verify CLI, executor
  wiring) audited clean; two fix commits landed for module_02 carry-forward
  gaps.
- **v0.4.0 SUBSTRATE era (module_04).** Sixteen Â§11 signals: 12 PERSISTS,
  4 PARTIAL (signals 4, 5, 9, 10 sharing one architectural root cause: the
  executor-adapter shim constructs SubstrateLoop without manifest /
  sandbox_backend / event writer). One fix commit landed for the v0.3
  provenance-verify silent-partial gap.
- **v0.4.0 ALM era (module_05).** Sixteen Â§13 signals: 6 PERSISTS, 10
  PARTIAL. All ten PARTIAL share the same architectural root cause as
  SUBSTRATE 4/5/9/10 (no runtime path plumbs run_id + workspace-root
  through the loop). One fix commit extended the AL-1 property test to
  enumerate all three sub-clauses independently.
- **v0.4.0-rc1 audits era (module_06).** Six intent statements: 5
  PERSISTS, 1 PARTIAL note-only (CHANGELOG retag-addendum cite stale by 11
  commits; tag body itself clean). One fix commit generalized two residual
  filename references and pinned a wordlist regression gate at
  `tests/test_release_surface.py::test_no_closed_ip_terms_in_tracked_files`.
- **Restoration clusters 1 + 2 era (module_07).** Eleven intent statements:
  10 PERSISTS, 1 PARTIAL note-only (primitive lands with 4 green tests but
  zero consumers; a genuine None-vs-unpassed ambiguity is required at a
  callsite before adoption is warranted). Zero fix commits - all persistence
  paths are behavior-gated and hold.

### Fixed (intent-fidelity)

Ten fix commits landed in this pipeline under `intent-fidelity(v0.5): fix`:

- `755578f` intent-fidelity(v0.5): fix - merge-gate `_score` reads current
  value not delta (module_01).
- `f4598ed` intent-fidelity(v0.5): fix - restore `ract manifest` alias for
  `repro-manifest` (module_01).
- `ceeef12` intent-fidelity(v0.5): source-tree golden hash re-lock after
  fix commits (module_01).
- `84ece29` intent-fidelity(v0.5): fix - `ai-sbom` accepts current-shape
  `Receipt` (module_03, closing module_02 punt gap).
- `fdd7474` intent-fidelity(v0.5): fix - `PROVENANCE.md` names v0.4
  extended attestations (module_03).
- `9e56078` intent-fidelity(v0.5): source-tree golden hash re-lock after
  module_03 fix commits.
- `881c5ee` intent-fidelity(v0.5): fix - `provenance verify` names unset
  v2/v3 extended fields (module_04, closing module_03 gap 2).
- `b6cc908` intent-fidelity(v0.5): source-tree golden hash re-lock after
  module_04 fix.
- `bfecde4` intent-fidelity(v0.5): fix - AL-1 property test enumerates all
  three sub-clauses independently (module_05).
- `9e6d0f9` intent-fidelity(v0.5): fix - generalize residual dispatcher-name
  filename references plus pin wordlist regression gate (module_06).

Plus, at module_08 release close:

- `intent-fidelity(v0.5): fix` - carried-forward gaps + pre-existing test
  failures (QUICKSTART template scrub, `plan analyze` vs. spec `plan risk`
  naming drift, CHANGELOG retag-addendum cite refresh, four pre-existing
  test failures triaged: two G7/G8 date-drift fixtures refreshed, one
  dead-code allowlist entry for `sentinels.py`, one README `evals/README.md`
  reference).
- `release(v0.5.0)` - initial release-close commit: VERSION triple bump,
  release-surface test refresh, initial `[0.5.0]` CHANGELOG entry, README
  refresh, ROADMAP compiled from every era. Version was corrected to
  `0.4.1` by the pivot commit below per semver (drift-audit plus fix
  commits, no new features and no breaking changes â†’ patch, not minor).
- `release(v0.4.1)` - semver pivot: VERSION triple `0.5.0` â†’ `0.4.1`,
  CHANGELOG heading `[0.5.0]` â†’ `[0.4.1]`, ROADMAP labels
  `v0.6 hardening` â†’ `v0.5 hardening`, tag `v0.5.0` retagged as
  `v0.4.1` on the pivot commit.

### Verify

- 43-signal sweep: 11 REBUILD + 16 SUBSTRATE + 16 ALM. Every signal
  evaluates true at the tag commit via
  `pytest -q tests/test_release_surface.py`.
- Per-module intent-fidelity attestations: seven modules, one
  `## Intent verification results` section per module fragment. Test
  gate: `test_intent_fidelity_module_attestations_logged`.
- Closed-IP wordlist scan: 25 terms, zero hits outside the two documented
  deferrals in `assets/demo.cast`. Test gate:
  `test_no_closed_ip_terms_in_tracked_files`.
- Version triple: `VERSION`, `pyproject.toml [project].version`, and
  `src/ract/__init__.py __version__` all equal `0.4.1`; `ract --version`
  prints `RACT 0.4.1`. Test gate: `test_version_matches_across_files` and
  `test_ract_version_cli_reports_aligned_identity`.

### Known limitations (carried to the v0.5 hardening backlog)

- **Ten ALM PARTIAL signals share one shim-wiring root cause.** ALM signals
  1-10 plus signal 16 (module_05) and SUBSTRATE signals 4, 5, 9, 10
  (module_04) all lack the same architectural piece: the executor-adapter
  shim constructs `SubstrateLoop` without a `CapabilityManifest`, a
  `SandboxBackend`, or a `JsonlEventWriter`, so no runtime path plumbs
  `run_id` + workspace-root through the loop and the ten anti-lazy report
  files never land under `evals/runs/<run_id>/`. Fixture-only coverage
  holds; the runtime side is v0.5 hardening scope (see
  `docs/ROADMAP.md::v0.5 hardening (from substrate close)` and
  `::v0.5 hardening (from intent-fidelity module_04/05)`).
- **`sentinels.py` primitive holds without a consumer callsite** (module_07
  statement 5 PARTIAL). The `MISSING` sentinel is production-ready but no
  current API surface has the None-vs-unpassed ambiguity that motivates
  adoption. Consumer-site migration is v0.5 scope, gated on new-surface
  need.
- **11 Flagged gaps carried forward from intent-fidelity modules 01-07.**
  See `docs/ROADMAP.md` v0.5 hardening sections.

## [0.4.0] - 2026-07-26 - Substrate + Anti-Lazy (v0.4.0-rc1)

Combined release close for the SUBSTRATE pipeline (`_BUILD/ract_v0.4.0_substrate/`)
and the Anti-Lazy Module (ALM) pipeline (`_BUILD/ract_v0.4.0_antilazy/`). Tag is
`v0.4.0-rc1`; the `rc1` suffix reflects that the ALM code is new and the combined
release surface warrants a candidate cycle before the `v0.4.0` final tag. Every
new CLI verb, every new invariant, every new event kind, and every new config
option added by either pipeline appears in the bullets below.

### Added (substrate)

- **AcceptanceSuite + IntentCompiler + T1 rewrite (module_01, ADR-0010).**
  `AcceptanceSuite`, `AcceptancePredicate`, and `IntentCompiler.compile` land in
  `src/ract/core/`. Every run commits `evals/runs/<run_id>/suite.json`. Loop
  termination T1 reads: all required predicates evaluate true against the final
  snapshot. `LoopState` refuses zero-required-predicate suites.
- **Worktree-per-step transactional execution (module_02, ADR-0011).**
  `StepTransaction` + `TransactionOutcome` in `ract.core.transaction`;
  `WorktreeManager` in `ract.executor.worktree`; `SubstrateLoop` in
  `ract.executor.loop`. `HandshakeRegistry.blocks_commit` blocks dependent
  commits at the git layer. New CLI verbs: `ract session ls`,
  `ract session diff <step_id>`.
- **Capability manifest + OS-enforced sandbox (module_03, ADR-0012 + ADR-0013).**
  `CapabilityManifest` + `ManifestValidator` + `ManifestDigest` in
  `src/ract/security/manifest.py` (Pydantic v2 promoted to a runtime
  dependency). `LinuxSandbox` (Bubblewrap + Landlock + seccomp-bpf) +
  `MacosSandbox` (Seatbelt / sandbox-exec) + `SandboxBackend` protocol.
  `StepTransaction` accepts a `manifest` and carries `manifest_digest`.
  `--yolo` semantics changed to "auto-widen within pre-declared bounds"
  gated on `HandshakeRegistry.widen_manifest_for`. New adversarial
  `tests/security/` corpus.
- **Typed action union + conformance corpus + provider gate (module_04,
  ADR-0014).** Closed 8-kind `Action` discriminated union in
  `src/ract/core/actions.py` with path-traversal guards and `extra="forbid"`.
  Three schema converters in `src/ract/providers/schema.py`
  (`to_openai_structured_outputs`, `to_anthropic_tool_use`,
  `to_json_schema_fallback`). `ResponseValidator` with two-strike halt
  hooked to `TerminationCause.PROVIDER_TIMEOUT`. `evals/conformance/`
  (68 fixtures: schema_compliance + tool_discipline + refusal_fidelity).
  New CLI verb: `ract conformance run --provider <name>`. Router gates
  registration on a passing recent conformance report.
- **Event trace: hash-chained log + OTel export + trace CLI (module_05,
  ADR-0015).** Closed 24-kind `EventKind` vocabulary +
  hash-chained `EventChain` in `ract.trace.events`. `JsonlEventWriter` at
  `evals/runs/<run_id>/events.jsonl`. `OtlpExporter` mirrors events as
  OpenTelemetry spans per GenAI Semantic Conventions. New CLI verbs:
  `ract trace replay`, `ract trace fork`, `ract trace diff`,
  `ract trace to-test`. `docs/EVENTS.md` published (`schema_version: "1"`,
  later bumped to `"2"` in module_06 to add `auction.proposal`).
  `RunReporter` becomes a projection over the event stream.
- **Rootknot re-oriented to environment attestation (module_06, ADR-0016).**
  `Rootknot` extended with `environment_signature`, `acceptance_suite_digest`,
  `predicate_results`, `manifest_digest`, and `schema_version`. **Invariant
  RK-3 (Environmental Attestation)** landed in `verify_workspace` with
  four sub-clauses. Sidecar reader dispatches on `schema`: `sidecar/v1`
  verifies under RK-1 + RK-2 only (RK-3 skipped with `DeprecationWarning`);
  `sidecar/v2` embeds the raw sandbox pubkey (base64) for offline verify.
  `SandboxKey` in `src/ract/security/keys.py`.
- **Whisperer / Fence / Auction contracts (module_06, ADR-0017).** New
  `src/ract/contracts/` package: `WhispererContract` (pre-plan dialect-brief
  injection with per-snapshot cache), `FenceGate` (pre-delete gate with
  single-use ticket admitted by `open_transaction`; `UnfencedDeleteError`
  is the structural refusal), `AuctionSweep` (between-iteration schedule
  gated by `min_iteration_wall_seconds`). New event kind
  `auction.proposal` added to the closed vocabulary; `docs/EVENTS.md`
  `schema_version` bumped 1 â†’ 2.
- **External eval anchors: Aider Polyglot + SWE-bench Lite + LEADERBOARD
  (module_07, ADR-0018).** 10-problem Aider Polyglot subset
  (`evals/polyglot/subset.json`); 5-instance SWE-bench Lite pin
  (`evals/swe_bench_lite/instances.json`) spanning django, pytest, sympy.
  `evals/LEADERBOARD.md` is the canonical published record;
  `evals/leaderboard/update.py` regenerates it idempotently.
  `.github/workflows/evals-full.yml` nightly workflow gated by
  `RACT_EVAL_ENABLED`.
- **SubstrateLoop-as-CLI-default via executor-adapter shim (module_08
  substrate close, `substrate_loop` config flag).** `src/ract/executor/substrate_adapter.py`
  drives `SubstrateLoop.run_step` per `PlannedStep` from a `Harness.run`
  branch gated on `substrate_loop: true` in `ract.yaml`. Legacy
  `Executor.execute` path preserved for non-git workspaces.

### Added (anti-lazy)

- **Held-out suite (G1) + Mutation-kill (G2) (module_01, ADR-0019).**
  `DualAcceptanceSuite` + AES-GCM-sealed held-out predicates in
  `src/ract/antilazy/holdout.py`. `enforce_g1` / `enforce_g2` pre-commit
  helpers. `MutmutSource` stub. `evals/antilazy/G1-G2/` fixtures. New
  event kind `laziness.violated`. New config: per-intent G2 threshold,
  trivial-rate ceiling (0.3 over last 20 compositions) in module_04.
- **Patch differentiation (G3) + Coverage delta (G4) (module_02, ADR-0020).**
  `src/ract/antilazy/patchdiff.py` (companion-generated differentiator
  suite + AST-normalized leakage fingerprint + `--grep-marker` scan +
  retrieval-index secondary query). `coverage.py` (per-touched-file delta,
  three-run flakiness sample). `enforce_g3` / `enforce_g4` pre-commit
  helpers. `evals/antilazy/G3-G4/` fixtures (null_patch, solution_leakage,
  coverage_stagnation).
- **Test integrity (G5) + Symbol-graph under-edit (G6) (module_03, ADR-0021).**
  `src/ract/antilazy/testintegrity.py` - AST diff analyzer denying
  `pytest.skip`, `xfail`, `mark.skip*`, `mark.xfail`, assertion-removal,
  `assert True`, denied-file-edit, monkey-patch, and metaprogramming-escape
  shapes (including `importlib.import_module` and
  `type().__getattribute__`). `symgraph.py` - stdlib-ast symbol graph
  with SQLite snapshot-digest cache; `symgraph.db` + `.gitattributes`
  linguist-generated exclusion; `UnderEditReport`. Capability manifest
  extended with a `test_integrity` section (ALM Â§3.5 defaults;
  `ManifestValidator` refuses narrowed `denied_ast_patterns` /
  `denied_file_edits`). `enforce_g5` / `enforce_g6` pre-commit helpers
  emit `laziness.violated` with `kind=test_hack_denied` /
  `under_edit_uncovered_callers`.
- **Companion provider (G7) + Effort reconciliation (G8) (module_04,
  ADR-0022).** `src/ract/antilazy/companion.py` (`CompanionConfig` +
  `CompanionRedTeamReport` + `run_companion` + `enforce_different_provider`
  + `CompanionProviderCollisionError`). `effort.py` (`EffortEstimate` +
  `EffortActual` + `EffortReconciliation` - deterministic static
  heuristic with keyword-packing defense + small-fix suppressor +
  greenfield fallback). `completion_gate.py` (`CompanionBundle` +
  `CompletionGateOutcome` + `run_completion_gates`). `LoopController`
  accepts `companion` + `effort_estimate` kwargs; T1 done-callback runs
  completion gates. `evals/conformance/anti_lazy/` (10 fixtures);
  `_score_anti_lazy` scorer; `check_provider_gate anti_lazy_conformance`
  threshold (default 0.7). `evals/conformance/COMPANION_MATRIX.md` +
  `evals/leaderboard/update_companion_matrix.py` (idempotent regenerator).
- **Sycophancy circuit + Investigator + three-signature Rootknot +
  Invariant AL-1 (module_05, ADR-0023) - SACRED-SPINE CHANGE.** Rootknot
  schema bumped to `sidecar/v3` adding `antilazy_signature`,
  `gate_results` (tuple of eight `GateResult`), and `reversal_taint`
  (`"clean" | "partial"`). `AlmVerifierKey` in
  `src/ract/security/alm_verifier_key.py`. `Rootknot.attest_antilazy` /
  `verify_antilazy` / `make_rootknot_v3` triple-attester. `verify_workspace`
  extended with **Invariant AL-1 (Anti-Lazy Attestation)** three
  sub-clauses (AL-1.1 signature verifies; AL-1.2 every `GateResult` PASS
  or approved handshake; AL-1.3 `reversal_taint` clean or on operator's
  `accepted_partial_taint_runs` set). `sycophancy.py` (deterministic
  regex + heuristic classifier; `scan_trace` five-turn window;
  `force_evidence_or_restore` via `_RepairIntentSink` Protocol; emits
  `reversal.suspicious` event). `investigator.py` (`InvestigatorReport` +
  `InvestigatorFinding`; top-20 file selection by symbol-graph adjacency
  with lexicographic-earliest padding; emits `investigator.report` and
  `laziness.violated` `kind=investigator_missing`). Two new event kinds:
  `reversal.suspicious`, `investigator.report`.
- **Isomorphic perturbation gate for rule-like intents (module_06,
  ADR-0024).** `src/ract/antilazy/iso_perturb.py` (`RuleLikeDetection`
  with confidence score + word-boundary matched detector;
  `IsomorphicTransformation`; `transform_intent` producing
  `rename_entities` / `swap_syntax` / `permute_examples`;
  `compare_solutions` with AST-normalized digest + reverse-rename +
  string-similarity fallback; `run_iso_perturbation` orchestrator).
  `IntentCompiler.compile_and_detect_rule_like` extension surfacing
  `(suite, rule_like)`. `LoopController.iso_perturb` kwarg. New
  `iso_perturb.json` report per run; new advisory event kinds
  `iso_perturb_rename_degenerate` and `iso_perturb_producer_error`.
- **Anti-Lazy eval corpus + attested pass rate + companion matrix (module_07,
  ADR-0025).** `evals/antilazy/` corpus with 10 adversarial cases drawn
  from documented public incidents (OpenAI SWE-bench Verified audit,
  Palisade chess-hacking, METR reward-hacking taxonomy, Anthropic
  sycophancy research, iso-perturbation spec). `evals/leaderboard/update.py`
  extended with `claimed_pass_rate` + `attested_pass_rate` +
  `attestation_gap` columns; runs with no rootknot file EXCLUDED from
  both numerator and denominator. FakeProvider caveat marker on the
  leaderboard row. New CI workflow `evals-smoke.yml` (PR-tier 7-fixture
  smoke) alongside the nightly `evals-full.yml`.

### Changed

- **`signature` renamed to `generator_signature` on `Rootknot`** (substrate
  module_06). Deprecated `@property` alias emits `DeprecationWarning`
  and is removed in v0.5.
- **`--yolo` semantics changed** (substrate module_03) from "bypass
  handshake" to "auto-widen within pre-declared bounds" gated on
  `HandshakeRegistry.widen_manifest_for`. Tier 3 stays denied at a
  compile-time constant.
- **T1 termination rewritten** (substrate module_01) from milestone
  oracle to a predicate check reading the final snapshot. The old
  `ProgressOracle` becomes a scheduling heuristic only.
- **Rootknot schema bumped to `sidecar/v3`** (ALM module_05) adding
  `antilazy_signature`, `gate_results`, `reversal_taint`. `sidecar/v1`
  and `sidecar/v2` continue to verify at the non-strict floor; `strict=True`
  refuses v1 and v2 outright.
- **`__root_author__` moved to display-only** (substrate module_06) in
  `src/ract/_about.py`, read only by `ract --about`. Audit grep gate
  enforced by `tests/test_root_author_display_only.py`.
- **`evals/LEADERBOARD.md` FakeProvider display marker** (ALM module_07)
  - `` `fake` `` renders as `` `fake` (synthetic, mechanism-check only) ``
  in the provider column.

### Deprecated

- **`Rootknot.signature` property alias** - emits `DeprecationWarning`;
  removed in v0.5. Consumers migrate to `Rootknot.generator_signature`.
- **`sidecar/v1` and `sidecar/v2`** - continue to verify at the non-strict
  floor but skip RK-3 (v1) and AL-1 (v1 + v2) with
  `DeprecationWarning`. `strict=True` refuses them. Re-sign under
  v0.4-ALM to lift the bar.

### Removed

- Unused experimental modules and CLI subcommands from earlier
  development that were not part of the v0.4 substrate design. Users of
  the shipped v0.4 CLI verbs are unaffected.

### Verify

- **`v0.4.0-rc1` naming convention.** Substrate pipeline's plan referred
  to a `v0.4.0` tag, but substrate module_08 deferred the entire release
  surface (CHANGELOG, README, VERSION, ROADMAP, tag) to this pipeline.
  ALM's module_08 lands the FIRST v0.4-family tag as `v0.4.0-rc1` - the
  `rc1` suffix reflects that ALM code is new and the combined shape
  warrants a candidate cycle before `v0.4.0`. VERSION carries the
  human-friendly `v0.4.0-rc1`; `pyproject.toml` and `__init__.py` carry
  the PEP 440 canonical `0.4.0rc1`; `ract --version` prints `RACT
  0.4.0rc1` (PEP 440 normalises `0.4.0-rc1` and `0.4.0rc1` to the same
  version identity - see `tests/test_release_surface.py`
  `test_version_matches_across_files` and
  `test_ract_version_cli_reports_aligned_identity`). The tag itself
  uses the `v0.4.0-rc1` git convention.
- **46-signal sweep (documented total).** The plan called for a combined
  46-signal sweep (14 REBUILD + 16 SUBSTRATE + 16 ALM). Honest
  enumeration of the three specs finds 11 REBUILD signals (per
  `docs/RACT_v0.3_REBUILD_SPEC.md` Â§4) + 16 SUBSTRATE + 16 ALM = **43
  distinct signals**. `tests/test_release_surface.py` enumerates and
  evaluates all 43; the test formerly named `test_combined_signal_count_46`
  is renamed `test_combined_signal_count_matches_documented_total` and
  asserts 43.
- **New invariants.** RK-1 (Author Attestation, v0.2), RK-2 (Sidecar
  Integrity, v0.2), RK-3 (Environmental Attestation, this release), AL-1
  (Anti-Lazy Attestation, this release).
- **New CLI verbs (substrate).** `ract session ls`,
  `ract session diff <step_id>`, `ract conformance run --provider <name>`,
  `ract trace replay|fork|diff|to-test`.
- **New CLI verbs (ALM).** Anti-lazy gates are pre-commit helpers rather
  than top-level CLI verbs; a run's `evals/runs/<run_id>/` gains
  `mutation_kill.json`, `patch_diff.json`, `coverage_delta.json`,
  `test_integrity.json`, `under_edit.json`, `companion_report.json`,
  `effort_reconciliation.json`, `sycophancy.json`, `investigator.json`,
  and (for rule-like intents) `iso_perturb.json`.
- **New config options.** `substrate_loop: true` in `ract.yaml` (substrate
  module_08); `anti_lazy_conformance` threshold in
  `check_provider_gate` (default 0.7, ALM module_04); `AuctionConfig`
  block; `test_integrity` section in `CapabilityManifest`.
- **Retag addendum (2026-07-27, refreshed 2026-08-17).** The
  `v0.4.0-rc1` tag was first cut on commit `1fd764d` (2026-07-26). Two
  audit sweeps have force-moved the tag since:
  1. **2026-07-27 retroactive endpoints audit** landed two initial
     release-surface fix commits, moving the tag to `8b0a6c5`:
     - `0c853a9` audit(v0.4.0-rc1): fix - remove operator-project name
       from shipped docs.
     - `8b0a6c5` audit(v0.4.0-rc1): fix - substrate adapter rebinds
       every captured helper (enumerated `_HELPER_ATTRS` set plus
       regression test).
  2. **2026-07-27 through 2026-08-17 content-hygiene + functionality
     audits** landed nine more `audit(v0.4.0-rc1)` fix commits and the
     tag rests today at `dafab9a`. The eleven audit commits past the
     initial `1fd764d` tag position, in chronological order:
     `0c853a9`, `8f8b03f`, `c88ddc9`, `224fd90`, `0eed92d`, `2a11bef`,
     `17a4794`, `2fb5715`, `9b63094`, `3577149`, `dafab9a`. Version
     identity, 43-signal count, and every other release-surface claim
     are unchanged.

### Known limitations (carried to the v0.5 hardening backlog)

- Live-model reruns for the ALM `evals/runs/*_antilazy/` reports are
  FakeProvider mechanism-checks; the informative attested-vs-claimed
  delta requires live providers (queued as the nightly
  `evals-full.yml` workflow gated on `RACT_EVAL_ENABLED`).
- Reviewer-drift across the ALM pipeline: four of eight ALM modules'
  Second Pass reviewers fell back from the plan-named endpoint (see
  `docs/ROADMAP.md` "Operator-side dispatcher gaps").
- Full v0.5 backlog compiled from every module's Flagged gaps and every
  Second Pass deferral: see `docs/ROADMAP.md`.

## [0.3.0] - 2026-07-25 - Auditability and Depth

### Added

- **Public provenance statement** - `docs/PROVENANCE.md` is the single public document describing what a Rootknot attests, how RACT stays independent of private systems, how to verify a Rootknot, and what happens on violation (T3 `PROVENANCE_FAILURE`).
- **Independence lint** - `tests/test_public_provenance.py` AST-scans `src/ract/` and fails the build if any module imports from a root not in the curated allowlist. Adding a third-party dependency is now a conscious, reviewed act.
- **Failure-mode architecture** - `docs/ARCHITECTURE.md` gained a "Failure modes and concurrency" section; every named failure maps to a real `TerminationCause` or the `authorize_action` gate.
- **Two new ADRs** - [ADR-0008](docs/ADRs/ADR-0008-ract-yaml-versioning.md) (`ract.yaml` schema versioning) and [ADR-0009](docs/ADRs/ADR-0009-mcp-tool-execution-boundaries.md) (MCP/tool-execution boundaries), each with rejected alternatives. The repo now carries 9 ADRs.
- **Benchmark harness** - `evals/benchmarks/refactor-token-usage/` compares the milestone-driven loop against a naive fixed-iteration baseline on tokens-to-pass, with a committed `report.md` and a CI `benchmark` job. The contender is strictly better (80% fewer tokens on the refactor task).
- **Rootknot ergonomics** - `SessionKey.rotate()` archives the old key (pre-rotation rootknots still verify); `ract provenance verify <path>` CLI verb prints `valid`/`invalid`; the executor optionally signs and indexes every artifact write (SQLite + sidecar) when configured.
- **Repo hygiene** - `tests/fixtures/` convention with a hygiene lint test (no tracked root JSON, runtime dirs gitignored); CONTRIBUTING documents branch-protection requirements and repository conventions.

### Changed

- README trimmed to under 500 words; every public claim now references a command or a committed report. Added a "Verify" section.
- CI runs `ruff` over `evals/` and adds the `benchmark` job with report artifact upload.

### Removed

- The `_ROOT_KNOT = object()` sentinel deprecation note is retired - the sentinel is fully gone from `src/` and `tests/` (verified by grep).

### Known limitations (carried to the hardening backlog)

- `ract.yaml` schema-version enforcement (ADR-0008) is documented but not yet implemented in `config.py`.
- The benchmark proves the termination mechanism on one deterministic task; a multi-task sweep with varied pass-iteration profiles is queued.
- `ract provenance verify` resolves the generator public key from the local key store (the sidecar stores the key *id*, not the raw pubkey); embedding the raw pubkey in the sidecar is queued.
- Branch protection is documented; applying the GitHub settings is an operator action.

## [0.2.0] - 2026-07-23 - Provenance and Invariants

### Added

- **Signed Rootknot provenance** - every artifact carries an ed25519-signed `Rootknot` binding it to its plan step, assumption, generator, and parent artifacts. See [ADR-0001](docs/ADRs/ADR-0001-provenance-anchored-artifacts.md).
- **Provenance workspace verifier** - `verify_workspace` checks invariants RK-1 and RK-2 before every recursion step. See `src/ract/core/provenance.py`.
- **Assumption registry** - four-state lifecycle (`proposed`, `active`, `discharged`, `violated`) with transitive violation propagation. See [ADR-0002](docs/ADRs/ADR-0002-assumption-registry.md).
- **Formal loop termination** - recursion halts on T1-T7 with a distinct `TerminationCause`. See [ADR-0003](docs/ADRs/ADR-0003-milestone-driven-recursion.md).
- **Threat model** - capability tiers T0-T3, sandbox gating, and a published refuse-list. See [ADR-0004](docs/ADRs/ADR-0004-tool-execution-threat-model.md) and [ADR-0007](docs/ADRs/ADR-0007-what-ract-refuses.md).
- **Capability-based provider routing** - router selects providers by capability hint and health. See [ADR-0005](docs/ADRs/ADR-0005-provider-capability-routing.md).
- **Deferred-approval handshakes** - high-risk actions queue for async operator review. See [ADR-0006](docs/ADRs/ADR-0006-deferred-approval-handshakes.md).
- **Versioned plan schema** - `src/ract/core/schemas/plan-v1.json` with migration support.
- **Eval harness** - three reproducible tasks under `evals/tasks/` with committed run reports in `evals/runs/`.

### Changed

- README rewritten to a concise, technical pitch; author content moved to `AUTHOR.md`.
- CI badge and coverage badge added to README.

### Deprecated

- The `_ROOT_KNOT = object()` sentinel is retained as a legacy fallback through v0.2.0 and will be removed in v0.3.0.

## 0.1.2

### Added

- **Signed receipts and receipt chain**: every run produces a signed receipt; receipts can be chained tamper-evidently and exported.
- **Handshake queue**: operator handshakes queue high-risk items for async review.
- **Dead-code auction**: `ract auction list` identifies unreachable modules; `ract auction html-report` exports HTML reports.
- **AI provenance manifest / SBOM**: `ract ai-sbom` and `ract manifest` build and export AI provenance manifests.
- **Configurable CI policy gate**: `ract policy-gate` evaluates JSON policies against run evidence.
- **Coverage delta**: `ract coverage delta|baseline|status|badge` implements earned-coverage gates.
- **Mutation merge gate**: `ract merge-gate` evaluates natural-language merge policies against mutation metrics.
- **Native internal provider**: route prompts to local scripts via `adapter: internal`.
- **MCP adapter health probe**: verify MCP tool wiring before running loops.
- **Receipt leaderboard**: `ract leaderboard` renders model/plan ranking tables from receipts.
- **Deterministic run fingerprints**: `ract run-fingerprint` fingerprints runs for reproducibility studies.
- **Run report exports**: Markdown, HTML, and JSON run reports for CI artifacts.
- **Quality scorecard JSON export**: archive and compare quality scorecards across runs.
- **Novelty scan fast mode**: `ract novelty scan --fast` finishes in seconds for CI.
- **New CLI verbs**:
  - `ract --version`
  - `ract config validate`
  - `ract provider health`
  - `ract session list`
  - `ract plan diff`
  - `ract init --list-templates`
  - `ract doctor --json`
- **JSON output flags** across the CLI surface:
  - `ract retrieval search --json`
  - `ract diff apply --json`
  - `ract skills list --json` and `ract skills marketplace list --json`
  - `ract mcp list --json`
  - `ract run-fingerprint --json`
  - `ract leaderboard --json`
  - `ract mutation run --json`
  - `ract refactor --dry-run --json`
  - `ract whisper --json`
- **Diff applier context verification**: `ract diff apply` now validates hunk context before writing and parses both git-style and plain unified-diff headers.

### Changed

- Thermal governance in the build loop now uses a hard ceiling and a separate concurrency-fallback threshold.
- Provider router now registers the `internal` adapter by default.

## 0.1.1

- Trust and tooling release: dead-code auction, Chesterton's Fence, consolidation, rot report, and provider routing.

## 0.1.0

- Initial public release of RACT.
<!-- RACT v0.7.2 - Evidence and Replay -->
