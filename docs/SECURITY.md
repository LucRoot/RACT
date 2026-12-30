# RACT security

This page says what has been checked, by whom and when, what RACT trusts, and where each input is checked. It does not claim confinement the backend does not give.

## Audit status

| Record | Date | What it covers | Status |
|--------|------|----------------|--------|
| Grand audit of the v0.6 workstream | 2026-10-22 | the journeys J1 to J10 on the scripted model server, the outbound request inventory, the commit sites, the diff applier, the secret scanner | findings recorded on the project board; the open ones are gated |
| Internal audit | 2026-10-22 | dead code, skipped tests, platform assumptions, the repository-supplied execution and egress inventory (S-025) | S-025 is marked done on the board, with its open leaves listed there |
| Gate economics | 2026-10-22 | the test gate's cost on the development machine | evidence only |

Open at the time of writing (each is a board finding, gated where the board says so):

- Nothing ran on Linux or macOS in the audit record. Since then the
  full suite has been run on Linux for 0.7.0, and continuous integration
  runs it on Linux, macOS and Windows (see the release notes).
- A tier-2 action that requires a handshake is treated as allowed and no handshake is created (S-004).
- The handshake file is not signed and is not locked (S-005).
- Sandbox confinement is not enforced on Windows without WSL2 (see below).

The audit records are kept in the project's coordination folder, which is not part of this repository. Each finding has an identifier on the project board. The board is the source of truth for status; this page is updated when a finding is closed.

The records above are dated 2026-10-22. No record in this table covers a change made after that day: that includes the later part of 0.6.0 and all of 0.7.0, 0.7.1 and 0.7.2, the release this page ships with (see CHANGELOG.md).

## What is trusted

- The user at the terminal, and the files the user owns in the project.
- The configuration the user wrote in `ract.yaml` and in the user state directory.

## What is not trusted

- A repository's files, including files a clone brings in and any `.ract/` or `.rack/` folder it ships.
- Model output, tool output and hook output.
- Text in a file the model reads, which is repository content and reaches the model as untrusted input.

## Where each input is checked

| Input | Check |
|-------|-------|
| A file a step writes | the write gate (`src/ract/write_gate.py`): parse of new Python, the diff against the old file, the byte-order rule |
| A tool call in plan mode | the tool gate (`src/ract/plan_mode.py`, asked by `run_tool`): read tools run; a write runs only to `plans/<name>.md`; any other write and any command is denied and recorded as `policy.decided` with layer `plan_mode` |
| A path in a plan or a reply | the workspace path jail (`src/ract/workspace_path.py`): a path that leaves the workspace, a Windows device name, an alternate stream, or (for a write) a hard link is refused |
| A trace anchor file | `ract trace verify --anchor` (`src/ract/trace/anchor.py`): at most 4096 bytes, no link, a closed set of fields, each checked; a refused file is not verified |
| A file the operator did not write | the untrusted file reader (`src/ract/untrusted_file.py`): a link is refused, the size is capped, the real path must stay under the root |
| An extension or an instruction file from a repository | the trust store (`src/ract/trust.py`): untrusted until the user runs `ract trust`; see "Pinned definitions" below |
| A playbook or role | read only from RACT's own package (`src/ract/roles/loader.py`, `src/ract/playbooks/loader.py`); none is read from a repository |
| An MCP server's tool definitions | the approved definitions (`src/ract/mcp_tool_pins.py`): a changed or new tool is not offered or callable until approved |
| An MCP server's reply | the MCP client (`src/ract/mcp_adapter.py`): capped, matched to the request, requests for input refused; see [MCP_CONFORMANCE.md](MCP_CONFORMANCE.md) |
| An outward action after external content | the external-content flag (`src/ract/external_content.py`): once a fetched page, a search reply, an MCP server's answer or a networked command's output has entered the session, every action labelled `write_external` asks the person every time; see "When the session holds external content" in [TIER3.md](TIER3.md). Not covered: a command whose grant rule says network off, on a machine where that is not enforced (the question says so), can bring in outside text without setting the flag |
| Text printed to a terminal | `safe_text` (`src/ract/session_events.py`): control and bidirectional characters are shown escaped |
| A YAML file that does not parse | one loader for every YAML read (`load_yaml` in `src/ract/config_errors.py`) and `yaml_problem` there: the error is named by its line, column and a fixed description of the problem, never by text from the file, and the loader takes the file's text out of the error itself, so a traceback of it shows none; a YAML error no command caught ends the command with that line and exit code 2; the loop report's error, reflection and summary are redacted before they are written |
| A setting that cannot be used | `config_number`, `slot_misconfigured` and `unknown_adapter` (`src/ract/config_errors.py`): a field that holds a number or a setting is never shown: the error names the field (and the provider slot) and the kind of value it needs. Fields that hold a name or a path (a provider, a skill, a project, a model, an owner, a repository, a channel, a path, a URL) are shown by design, so do not write a key there |
| Text sent to a provider | the egress scan (`src/ract/egress_scan.py`) and the egress ledger (`src/ract/egress_ledger.py`); credentials are redacted (`src/ract/redaction.py`) |
| A command a repository chose for `ract ship`: a command gate in `ract.ship.yaml`, `coverage_gate.command` or `mutation_gate.command` in `ract.yaml`, or a repository adapter definition in `.ract/verifiers/` | `repository_command_refusal` in `src/ract/ship_check.py`, asked by `src/ract/ship_gates_more.py` (command, coverage and mutation gates) and `src/ract/verifier_adapters.py` (repository adapters, before the network decision and the version probe): it starts only with `--allow-commands` for that check and never while the network is off, whatever the adapter claims about the network; otherwise the gate is `not_run` with the reason. Built-in adapters are not covered by this row |
| A sandboxed command | the sandbox backend. Where the backend does not enforce, the run records `sandbox.unenforced` and the page says "declared, not enforced". |

A key or token RACT resolves (a provider key, a search key, the GitHub release token) is masked
by its exact value wherever text is redacted, including the body a server sends back in an
error: a server that echoes the key in a 401 shows it masked (B-165). Masking by value needs at
least eight characters; a shorter secret is not masked by value, only by the secret patterns.

## Pinned definitions

What a repository names is hashed when the operator approves it, and a change
makes it inert until the operator approves it again.

- **Commands and endpoints.** Hook files (their bytes), every MCP server entry
  (byte for byte, in canonical form), an internal provider command, the
  coverage and mutation gate commands, a model or search endpoint the
  repository chose, and the sandbox allowlist are trust items. A change to any
  of them makes the repository untrusted until `ract trust` or a "run once"
  answer at a terminal; the prompt lists every item, escaped. `ract -p`,
  `ract run` (with or without `--loop`), `ract whisper`, `ract fence inspect`,
  `ract provider health`, `ract router health`, `ract retrieval search`,
  `ract doctor --check-providers` and the `ract mcp` commands decide trust
  first, for the config they read, before they build anything from it. A test
  runs every command in a repository never trusted, each with a command line its
  parser accepts (a line it refuses fails the test), and checks that none starts
  a repository command or sends to a host the repository names. It also records
  each trust decision the commands make: each command listed here must reach its
  decision on at least one of its lines, or the test fails and lists every line
  that reached none.
- **The repository's own tests.** `ract mutation run`, `ract coverage --run`,
  `ract --self-test`, a loop's test step and a run's verification tests run the
  repository's tests and scripts, as running them yourself would. That is by
  design, and is not a trust item.
- **A loop without a terminal.** In a repository not trusted, `--loop` with no
  terminal to ask goes on with the repository's own commands and endpoints
  off, as a headless run does, and its summary repeats the `ract trust` hint.
- **Notify hooks at the terminal.** A notify hook on `approval.requested`
  runs just before RACT asks you for an approval. RACT never takes a
  hook's output as an answer; before each question it stops the hook's
  own process tree and clears the input waiting at the console. A hook is
  a program you trusted, running as you: a process it starts outside
  RACT's control, such as through the system's own services, can still
  act on the console, including typing an answer, and RACT cannot prevent
  that. Only trust notify hooks you would trust to type at your terminal.
- **Instruction files.** RACT puts two kinds of repository file in front of
  the model as instructions: the planning prompt (`<prompts_dir>/manager.txt`)
  and the skill the config names (`.ract/skills/<name>.json`). A planning
  prompt that differs from RACT's own, and a named skill, are trust items
  covering the file's bytes, and the prompt shows what they change against
  RACT's own text as a diff, with control, direction, zero-width, format and
  tag characters shown as escapes; a direction or tag character in the
  file refuses the item. Untrusted, RACT's own planning prompt is
  used and no skill is added; one line says so. `prompts_dir` must be one
  plain folder name inside the repository, and a prompt that is a link, is
  over 64 KiB or lies outside the repository is never used, trusted or not:
  RACT's own prompt is used and one line says so, and the rest of the trust
  decision is not held up by it. A run never copies a skill from a legacy
  `skills/` folder into `.ract/skills`; only `ract skills` commands and
  `ract init` do. RACT does not read files such as `RACT.md` or `AGENTS.md`
  as instructions. Like any project file, such a file (and a legacy skill
  file) can be sent to the model as project content, inside the context
  block, in a trusted or untrusted run.
- **MCP tool definitions.** A tool is offered to the model and callable only
  while its definition (name, description, input schema and annotations, in
  canonical JSON) is one the operator approved at a terminal. The first
  listing of a server's tools is shown in full; a later change, or a new
  tool, is shown as a diff against the approved definition; every hidden
  character is shown as an escape, and a definition with a direction or tag
  character is refused, never put up for approval. A long review is shown in
  pages of at most 4000 lines, each approved or skipped on its own; a single
  definition longer than a page is refused. With nobody to ask (a headless run, a
  session's event stream) the tools are refused, and one line names them and
  says to run `ract mcp list` at a terminal. Approvals of a trusted
  repository are stored in the user state folder by trust record and server
  entry, under a file lock; after a "run once" answer an approval lasts for
  the process, and the stored approvals still apply. A store RACT cannot read
  approves nothing and is set aside, never written over; every later review
  names the set-aside file. An approval given under "run once" is never
  written to the store. Each decision is
  recorded as `mcp.tool_definitions.decided` in the run's trace.
  `ract trust --remove` drops the approved definitions with the trust.
- **Before trust.** In an untrusted repository no command it names is run,
  and no endpoint only it chose is contacted (a loopback address, the name
  `localhost`, or a host the operator chose, is not an item; a name ending in
  `.localhost` is, because the system may resolve it anywhere). Its
  instruction files are hashed for
  the trust decision and shown to the operator, escaped, in the trust prompt;
  none reaches the model as instructions.

## Declared, not enforced

On Windows without WSL2, the sandbox backend does not enforce confinement. The stub backend emits `sandbox.unenforced` into the event log when it runs a command. Read every sandbox claim in this page and in the other documents as a declaration of intent unless the run record shows `sandbox.granted`.

## Commands under a grant

A command runs only under a signed tier-3 grant and, in `ask` mode, only after you answer its prompt (ADR-0048 D5, D6). It never runs through a shell; its environment is the scrubbed allowlist plus the rule's `env_extra`, with no `RACT_*` name except `RACT_RUN_ID`; its home folders are a temporary folder of the step. On Windows and macOS no backend confines commands, so the process, memory and CPU limits and "network off" are not enforced there; the wall-clock timeout is. On Linux a command runs inside bubblewrap only after its self-test passes (see "Commands on Windows" below); without a passing self-test it runs unconfined, or, with `sandbox.strict` on, it is refused. Each run is recorded in the project's `commands.jsonl` in the user state folder: command records are in the trace; they are not part of the signed Rootknot. Each record also keeps `started`, when the command started (ISO 8601 UTC, from the wall clock), `test_counts`, the passed, failed and skipped counts of a test run read from the last summary line of its output (null otherwise), `changed_files`, the files in the worktree the command changed, from a comparison of the tree before and after it (a tracked file always counts; untracked caches, environments, build and coverage output are left out), and `changes_unknown`, why that comparison was not possible (empty when it was; such a run backs no claim). The counts are for display only, because code the run executes can print such a line; the verdict reads the exit code. A changed file counts as a change after the run, so the run is no receipt for it. A record written before these fields existed has none of them, and reads the same.

`RACT_FAKE_RUNNER` names a JSON script of results that answers each command instead of running it. It exists for RACT's own tests and walkthroughs, which never run a command; every result it gives says `runner: fake`, and a fake run never makes a turn verified.

## Which rule decides

Rules come from three layers, highest first: your user configuration
(`config.yaml` in the user config folder), the project's signed policy, and
the approvals you gave in this session. A deny beats an allow in every layer,
whatever order the rules are written in, and a lower layer can only narrow
what a higher one set: a project allow never lifts a user deny, and a session
approval counts only after the project's rule has matched. A rule names the
program by its plain name (`git`, not a path); the program is compared by
that name however the command spells it (`bin/git.exe` is `git`), and a deny
rule's next word must come after only options and their values, and its
remaining words in order anywhere after that, so `[git, push]` also covers
`git -C . push` and `[git, push, --force]` covers `git push origin --force`.
An interpreter's clustered options are read as it reads them (`python -mpip`
is `python -m pip`). Option aliases are not folded (`-f` is not `--force`),
and a program name is matched as written apart from case, `.exe` and a
python version (`pip3` is not `pip`): deny each spelling you mean. Rules
never match the raw command text.

The user file may hold:

```yaml
commands:
  deny:
    - [git, push]
tier3: disabled        # or enabled (the default)
max_mode: ask          # or allowlist (the default): a ceiling on the session mode
sandbox:
  strict: true         # or false (the default): see "The strict sandbox setting"
advisory_reviewer: disabled  # or enabled (the default): see "The advisory reviewer"
```

It is read with a size cap and parsed in a bounded child process (5 s,
`PARSE_SECONDS` in `src/ract/bounded_parse.py`; every read of a `ract.yaml`
through `trust.load_config_file` gets 30 s, `CONFIG_PARSE_SECONDS`, tested in
`tests/test_config_parse_limit.py`). A user
file that cannot be read, is reached through a link, or holds anything else
refuses tier 3 (commands and web fetch) for every project until it is fixed,
and says why. Each tier-3 decision is recorded in
the run's trace as `policy.decided`, naming the layer and the rule. There is
no organisation layer above the user in this release.

## The advisory reviewer

An optional second model pass that can only add a flag to an approval
question. It is off by default. To turn it on, name a provider slot in
`ract.yaml`:

```yaml
advisory_reviewer:
  enabled: true          # false or absent (the default): off
  provider: checker      # a slot under providers:
  local_model: false     # true lets a slot on this machine review
  timeout_seconds: 30    # above 0, at most 120
```

When it is on, these questions first send one request to that slot, when a
person is about to answer them at the terminal:

- the step question (a tool call, or a step that writes a file);
- the per-hunk review of a proposed file change, once per file, at its
  first question;
- the tier-2 question (a control or configuration file, a git command);
- the tier-3 question (a command or a web fetch), including the named-test
  and claimed-check questions a session asks after its run;
- the plan question.

These questions are not reviewed: the offer to run `git init`, a policy
hook's or a model hook's ask, the allow-once question after an extension
failed, the questions about a changed MCP server or an MCP tool call, the
question before resuming a run, and the per-hunk review of `ract promote`,
which runs outside a run.

The request holds the user's message for the run (as typed, before any
summary, project document or memory is added) and the proposed action as
the question shows it: the tool id and arguments, the change (the text a
proposed write or edit puts in a file is part of it), the command, the
plan, or the step's own description. Both are masked for secrets first,
then each `&` and `<` in them is written as `&amp;` and `&lt;`, so no text
in a field can end its tag or pass for the user's words. Tool output and
the files the agent read are not sent. An input longer than 4000
characters after masking and that escaping is not sent at all: the review
fails ("too long to review whole"), so the reviewer never judges an action
without its end. The request goes through the slot's own adapter, as every
model request does: an HTTP request is recorded in the egress ledger
(purpose `role:advisory_reviewer`) and counts against the run's token
budget. It runs on a worker thread of its own, under the run's
before-request hooks, also for a question a session asks after its run
returned. A model hook that denies, asks or fails denies the reviewer's
request without asking anyone, which is a reviewer failure.

The reply is read as exactly one JSON object, `{"flag": true or false,
"reason": "..."}` with a reason of at most 300 characters. Anything else is
a reviewer failure: another key, a key given twice, a wrong type, a longer
reason, text around the object, a tool call, an error, or no answer within
`timeout_seconds`. A stop request ends the wait the same way. A Ctrl-C
ends it too, and is then passed on as at the question itself: the action
is not run. When the wait ends early, a request not yet sent is refused
before it is sent (its hooks' verdicts are not recorded either), one
already sent has its connection closed, and a late reply is dropped.

- A flag adds one line beside the question with the reviewer's reason in
  quotes, marked as its words.
- A failure adds one line saying the request could not be reviewed and
  should be treated as flagged.
- No flag adds nothing.

Every reason is masked for secrets, then shown with control and hidden
characters escaped, on one line, with any double quote in it escaped, and
lines after the first are indented, so it cannot pass for the question's
own text.

The question is asked in every case, and only the person's answer counts.
The reviewer never approves, never removes or adds a question and never
changes a tier. A headless run asks no question, so the reviewer does not
run there, and an action that needs approval is still a recorded denial.
Each verdict is recorded in the run's trace as `approval.reviewed`. The
named-test and claimed-check questions come after the run's trace is
closed, so their verdicts are shown but not recorded in a trace.
`ract trust` lists the reviewer as a second recipient when `ract.yaml`
turns it on: "advisory reviewer: sends your message and each action to
slot X (host)".

It is skipped, with one line beside the question, when the offline switch
is on, when your user configuration says `advisory_reviewer: disabled`
(or cannot be read), or when the slot runs on this machine and
`local_model: true` is not set. A slot counts as running on this machine
when its adapter is `local_http`, `local` or `internal`, or its url has no
host, a loopback host (`localhost`, a name ending in `.localhost`, any
`127.` address, `::1`), or `0.0.0.0`; a trailing dot is ignored. Such a
slot is treated as a small local model. A skip is never an allow.

Reviewers of this kind miss about one in six real overeager actions in
published measurements. A request it does not flag is not a safe request:
read the question.

## Protected files and the step check

A path is judged the way the file system reads it: resolved inside the
project (links followed), with `.`, `..` and repeated slashes folded, on
Windows with the trailing dots and spaces of each part dropped, and with
case ignored where it matters. So `tests/./x`, `tests//x`, `src/../x` and,
on Windows, `tests/x.` name the same file as `tests/x`.

These writes are tier 2, even when the file is new:

- RACT's control files (its guidance files, `ract.yaml` at any depth, the
  prompts folder);
- CI configuration: everything under `.github/`, `.gitlab-ci.yml`,
  `azure-pipelines.yml`, `.circleci/`, `Jenkinsfile`, `.travis.yml`,
  `bitbucket-pipelines.yml`;
- files that decide how tests, builds and packages run, at any depth:
  `conftest.py`, `pytest.ini`, `tox.ini`, `noxfile.py`, `setup.cfg`,
  `setup.py`, `pyproject.toml`, `package.json`, `Makefile`,
  `GNUmakefile`, `jest.config.*`, `vitest.config.*`, `vitest.workspace.*`,
  `.mocharc*` and `karma.conf.*`;
- other files a program acts on by itself (`.envrc`, editor and container
  settings, git hooks, a virtual environment).

Changing, moving or deleting a test file that is already there is tier 2
too: a file in a `tests`, `test` or `__tests__` folder, `test_*.py`,
`*_test.py`, `*_test.go`, `*_spec.rb`, and `*.test.*` or `*.spec.*` files.
Creating a new test file is an ordinary write, so writing tests first is
not slowed. A test file that exists with no bytes (an empty
`tests/__init__.py`) is judged as a new file: an ordinary write. An empty
runner, build, CI or control file is still tier 2, as a new one would be,
and so is a link or a file whose size cannot be read. The write tools read
the file again when they write; if it gained content since the check, the
write is refused.

A tier-2 change asks you in every file-change mode: "auto-accept" accepts
ordinary edits and still asks for these. Where nobody can answer
(headless, `--yolo`) it is refused and recorded as a denial; a plan
whose steps name a tier-2 target file (a later step on a file an earlier
step creates counts as that file existing) is stopped before its first
step writes. A step that writes through tools, or names no file in the
plan, cannot be seen before it runs: it is still asked at the moment it
writes and refused where nobody can answer, so earlier steps may already
have applied, and the turn's verdict then says it was partly done. It does
not matter which route made the change:

- a write tool asks before it writes;
- a step's target that is tier 2 is asked about when the step's text is
  written, unless it is byte for byte the text you already approved
  through a tool in that step (a command that changed it afterwards
  changed its bytes, so you are asked again);
- every file the step's own commands changed is judged by its tier before
  the step (a test file counts as existing when it was in the step's
  starting commit), and a tier-2 one is asked about before anything is
  applied.

A step that writes a file declares it (its target). When the step works
through the tools, every file its write calls touched and every file its own
commands changed is compared with that target; a file outside it fails the
step, names the files, and nothing is applied. A step whose target is a test
file may also create new test files, but not change existing ones. A step
with no declared target (a request run as one step) is not judged by the
target rule, but its commands' changes to protected files are still asked
about. When RACT cannot tell which files a command changed (more than
20,000 files outside git, or git status failed), the step fails and says
so.

The step's acceptance is always the harness's own run, and it decides the
step. At the end of every step that worked with the tools, the harness runs
the grant's test rule itself, asked like any tier-3 command and never
without the grant, in a copy of the step's result. If it fails, the step
fails and none of its changes are applied. If it does not run (tier 3 off,
no test rule, you declined, nobody to ask, no copy could be made, the
scripted runner answered, or pytest collected no tests), the step is applied unverified: a
`check.not_run` event names why, the turn's summary lists the step under
`steps_not_checked`, and the turn's verification is never `verified`. The
harness also runs the lint or build rule in the copy when the summary
claims one passes, and the turn's answer and the tests a request names are
checked the same way. A run the model asked for, even a passing one after
the last change, is progress information only: it is never a receipt for a
claim and the turn's verification does not count it. Command records mark
the harness's runs with `checked_copy: true`.

When any command the model runs ends, whatever its exit code, RACT stops
everything left in its Windows Job Object or POSIX process group. If a
process from it is still running after that, or RACT cannot tell (no Job
Object or group could be made), the step fails, saying a process outlived
its command. A POSIX process that left the group on purpose (`setsid`) is
outside it and is not seen.

The copy is made in a temporary folder outside the folder the tools work
in, as `mkdtemp` makes it. Every copied file is read-only where the
platform allows; folders are not write-protected (on Windows a folder's
read-only flag does not stop new files), so a test runner can keep its
caches, and a test that writes over a fixture file in place fails there.
The copy leaves out `.git`, `.ract` and cache folders and does not follow
links. Dependency folders (`node_modules` and any folder holding
`pyvenv.cfg`) are copied. Project files are bounded to 20,000 files and
512 MiB, dependency folders to 400,000 files and 4 GiB, and making the copy
to 300 seconds; past a bound the check is not run, never a pass. Before the
check runs, every held-out path in the copy is deleted (whatever the step
left there) and filled again from your project folder, so the check always
runs your own held-out checks.

The copy then gets a fresh git repository of its own: `git init` with no
template and one commit of the copied tree with a fixed identity and date,
with hooks off, no signing, no user or system git configuration and no
remote, each git call bounded to 300 seconds. The commit leaves out the
dependency folders and `.env*`, `*.pem` and `*.key` files; those files are
in the copy while the check runs and are removed with it. Tests that use
git see that repository, never the project's. Each copy is recorded as a
`check.copied` trace event. When the copy or its repository cannot be made
the check is not run, and the reason says so; it is never run in place.

`verify.held_out` in `ract.yaml` lists checks the model is never shown (see
`HARNESS.md`). Held-out files must be untracked and ignored by git: a
setting that names a path git tracks (at HEAD or in the index), or one git
does not ignore, stops the run before it starts and says to untrack it
(`git rm --cached`) and ignore it (`.gitignore`). So a step's worktree,
made from a commit, never holds them, and its object store never holds
their current content. RACT checks the current tree only: content
committed in earlier history is still in the object store, where `git
show` can print it, so held-out checks must never have been committed. A
file a step leaves under a held-out path fails the step.

The read tools refuse to read held-out files, or a hard link to one, and
leave them out of listings, searches and the repository map; the write
tools refuse to change them; the context files and keyword retrieval given
to a model leave them out; and a step whose target is one is refused
before any request. The model's `run_tests` and the verifier tools
(`run_lint`, `run_typecheck`, `run_build`) refuse to name them, in any
spelling. When the grant's test rule is pytest, every held-out path is also
passed to it as `--ignore`, relative to the folder the rule runs in; with
another runner, a run that names no tests is refused while held-out checks
are configured. Any output line of those tools that names a held-out path
is left out of what the model is shown. Only the harness's own check runs
them. Not covered: model-written code that reads a held-out file in your
project folder by its absolute path, where no sandbox confines commands.

The verify settings fail closed. An unknown key under `verify`, an entry
that is not a relative path inside the project, a held-out path git tracks
or does not ignore, and a `ract.yaml` that cannot be read, is larger than
1 MiB or does not parse stop the run before it starts, and refuse every
tool call that would read the list, with the reason.

Because `pyproject.toml`, `package.json` and `Makefile` are tier 2 even
when new, a headless or `--yolo` step can never edit them: nobody can
answer the question there, so the change is refused and recorded as a
denial. Run such a change in a session at a terminal.

## Commands that delete or overwrite

A command the model proposes runs as a list of words, never through a shell,
so nothing expands `$HOME`, `~` or `%USERPROFILE%`, and a `*` or `[id]` is a
literal file name. For these programs every word that can name a place (each
operand, each option's value such as `-o ../x` or `--target=/etc`, and the
path part of an option cluster such as `-t/etc`) must be a plain path inside
the workspace. RACT does not try to tell which word a program writes to: it
judges them all, so copying from outside the workspace with one of these
programs is refused too (copy such files in yourself). The programs:

- delete or wipe: `rm`, `rmdir`, `del`, `erase`, `rd`, `unlink`, `shred`,
  `srm`, `trash`, `trash-put`, `gio trash`, `rimraf`, `wipefs`, `mkfs`,
  `format`, `cipher /w`, `find -delete` (and `find -exec rm`),
  `git clean -f`, `git worktree remove`;
- move or overwrite: `mv`, `move`, `ren`, `cp`, `copy`, `install`, `ln`,
  `robocopy`, `xcopy`, `rsync`, `dd`, `truncate`, `tee`, `sort -o`;
- download or extract into: `curl -o`, `wget -O`, `tar -C`, `unzip -d`,
  `7z -o`, `python -m zipfile -e`, `find -fprint`;
- change permissions or owner: `chmod`, `chown`, `chgrp`, `chattr`,
  `takeown`, `icacls`.

The same programs run through `busybox`, `toybox`, `npx` and the like are
covered. A word with `$`, a backtick, a leading `~` or `%NAME%`, an empty
word, a remote target (`host:path`), the filesystem root, a whole drive,
your home folder, the workspace root for a delete, and any path outside the
workspace are refused, whatever rule allows the program, and so is `tar -P`.
`GIT_DIR` and `GIT_WORK_TREE` set for a `git clean` are judged too. Other
programs are not guarded by this check. It reads the command's words only: a script the
model writes and then runs does whatever its code says, and no check of
command text sees inside it. The sandbox, where one enforces, is the real
boundary; on a platform without one nothing confines it.

## Commands on Windows

On Windows no backend confines a command yet. A tier-3 command (`run_tests`,
the verifiers, `git push`) runs with your user's rights, in the step's
worktree, with the environment allowlist, a wall-clock timeout, and network
off asked of the command through its proxy settings, not enforced. Every
grant on Windows says `sandbox: best_effort`, the tier-3 prompt says "best
effort: not enforced on this machine", and `ract doctor --sandbox` says the
same. WSL2, a container backend and a low-integrity experiment are card
B-028; nothing is installed for them. On Linux, a tier-3 command runs inside
bubblewrap only after its self-test proves that a write outside the
workspace and a network connection are refused (B-114); `ract doctor
--sandbox` runs that self-test and reports it.

Native Windows is the weakest platform: nothing confines a command RACT
starts. The real route is RACT inside WSL2, where bubblewrap can pass its
self-test, or inside a container, which bounds everything RACT starts
(RACT does not detect a container; inside one, its reports still say only
what RACT itself enforces). `ract doctor --extensions` and `ract doctor
--egress` end with the same per-platform lines: what confines a tier-3
command here, whether network off is enforced or only asked of the command,
and the strict setting.

## The strict sandbox setting

`sandbox.strict: true` in the user configuration only ever tightens. With it
on, a tier-3 command runs only inside an enforcing backend whose self-test
passed on this machine. When the backend is missing or its self-test fails,
the command is refused before you are asked, nothing runs, and the refusal
names why and says the route (WSL2 or a Linux machine where the self-test
passes). A runner that does not confine is refused too; the scripted runner
of `RACT_FAKE_RUNNER` runs nothing and still answers. A command that fails
inside the sandbox, bubblewrap's own refusal included, is that command's
failure and is recorded; RACT never runs it again outside the sandbox. Where
no enforcing backend exists (Windows, macOS) strict does not pretend: every
tier-3 command is refused and `ract doctor` says so. Process, memory and CPU
limits are not enforced with strict on either.

With strict on, these routes start nothing unless it runs inside the
enforcing backend:

- tier-3 commands (`run_tests`, the verifiers, `git push`): they run only
  inside the backend, and are refused where it cannot start;
- routes that have no sandboxed path, which never run with strict on,
  whatever the platform:
  - the loop's test run: the iteration records that the tests did not run,
    a test milestone stays unverified (retry), the loop never finishes
    `done`, and its summary says the tests did not run under the strict
    setting;
  - the loop's lint and type check (`ruff`, `ruff format`, `mypy`): no
    repair is queued;
  - the harness's mutation and coverage gates: unavailable (a hard-fail
    gate fails the run);
  - every process `ract ship` starts: command gates, the coverage and
    mutation gates and adapter gates (and their version probes) are
    `not_run`;
  - `ract --self-test`, which refuses and exits 1.

Each says why it did not run. A user file that exists but cannot be used
(it does not parse, does not fit its schema, or writes the strict value
any other way) stops the same unsandboxed routes, with the reason and "strict
is taken as on", as well as refusing tier 3.

These are trust items, approved by you, and still run unconfined with
strict on: hooks, MCP servers, the provider command and language servers.
An unconfined hook could change the user configuration itself, strict
setting included.

Without strict, the loop's lint and type check still runs its tools with
the interpreter's `-I` flag, so a project file named `ruff.py` or
`mypy.py` is not what runs.

With strict on, the path jail also refuses every tool write to the agent
instruction files (`ract.md`, `AGENTS.md`, `CLAUDE.md`), which RACT and
other agents read, and to `.cursorrules`, `.windsurfrules`, `GEMINI.md`,
`AGENTS.override.md` and `CLAUDE.local.md`, at any depth and in any case,
and to the prompts folder; without it a write tool asks first for the first
three and the prompts folder (tier 2). A user file that cannot be used is
read as strict for this, never as off, and the refusal names why the file
cannot be used. Absent, or `false`, nothing changes. The value is read from
the parsed YAML node: only a plain (unquoted, untagged) `true` or `false` is
taken, whatever the key's own quoting and whatever comments say. `yes`,
`no`, `on`, `off`, `True`, `!!bool true` or any other value refuses tier 3
for every project until it is fixed ("line N: sandbox.strict must be
written true or false"), as any user file that does not fit its schema
does. A key given twice anywhere in the user file refuses it too; the
release approval setting and the operator key pin read the file the same
way, and pinning the operator key (`ract policy keygen`) refuses, before
any key is made, to rewrite a user file that does not parse.

## The trace and the agent's own tools

A run's trace is written by the RACT process into the user state
folder, never into the workspace. What holds against the agent's tools:

- The write tools (`write_file`, `edit_file`, `delete_file`,
  `move_file`, `apply_patch`) refuse the trace by an absolute path, by a
  path that climbs out of the workspace, and through a link or
  junction. They also refuse any path in the state folder (run
  traces, keys, the trust store, approvals, the egress ledger) and in
  the user config folder (the operator key, its pin, your user rules)
  when the workspace holds it (a project at the home folder).
- Every write route (the write tools, a step's target, an accepted
  review hunk, a plan file) goes through one path jail. It refuses
  `.git` and `.ract` (RACT's hooks and policy among them), `ract.yaml`,
  secret-shaped files, the state and user config folders above, and the
  configuration folders of coding agents (`.agents`, `.claude`,
  `.cursor`, `.codex`, `.continue`, `.windsurf`, `.aider`) at any depth.
- A command that deletes, moves or overwrites (the list under
  "Commands that delete or overwrite") refuses a trace path, as any
  path outside the workspace.
- On Linux, when the bubblewrap self-test passes, a command sees only
  the workspace and read-only system folders; nothing of the state
  folder is bound in.

What does not hold: on Windows and macOS, and on Linux without an
enforcing sandbox, a command that runs code (a test runner, a script
the model wrote) runs with your user's rights and can write the trace.
The hash chain shows an edit in the middle of the trace. It does not
show a trace cut short or rewritten as a whole new chain. For that,
`ract trace anchor <run_id> <file>` writes the trace's head (hash,
event count, time, key id) to a file you name, signed with the
operator key when one exists and labelled unsigned when none does, and
`ract trace verify <run_id> --anchor <file>` fails a trace cut short,
rewritten or deleted since (exit 2). While an operator key is pinned it
refuses an unsigned anchor, so a rewritten trace cannot be passed off
with a fresh unsigned one; a user config that cannot be read, or a
damaged pin in it, is refused too rather than read as no pin. Events added after the anchored head are not
covered by that anchor. RACT writes the anchor only when you ask, only to that
file, and never sends it anywhere. It protects the trace only once you
copy it off this machine or onto a disk the agent's commands cannot
reach; an unsigned anchor left next to the trace can be rewritten with
it.
