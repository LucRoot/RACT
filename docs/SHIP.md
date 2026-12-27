# Ship checks

`ract ship` runs the checks your project lists before you ship it, writes a
report of what they found, records a person's approval of that report, and
checks a report later. It has five commands: `init`, `check`, `report`,
`approve` and `verify`. Each takes `--json` and then prints one JSON document.

No step of a run, a ship or a session publishes, pushes, tags, deploys or
merges on its own. Any command a run runs that does is tier 3, off by default,
and runs only under a rule the owner signed that names it. A push is asked
every time, and through the git push tool it also needs a signed approval for
that push. `ract release create` and the owner's release scripts
(`scripts/github_release.py` and the older `scripts/release_060.py`) refuse
unless a person is at a terminal; each script's `--dry-run` publishes nothing
and needs none. Programs RACT starts on the
owner's say, such as the hooks, MCP servers and ship gates of a repository the
owner trusted, the checks of a `--loop` run, and any program a signed rule
names, are the repository's or the owner's own code: they run with the owner's
rights, and RACT does not check what they do. A ship gate runs the program
the manifest names, only when `--allow-commands` is passed, and that flag
has no terminal test (tests:
`tests/test_v7_23_ship_gates_more.py::test_no_ship_session_or_run_code_publishes_pushes_tags_deploys_or_merges`,
`tests/test_v7_23_ship_gates_more.py::test_the_release_command_is_the_only_publisher_in_src`
and
`tests/test_v7_23_ship_gates_more.py::test_the_release_command_refuses_without_a_person_at_a_terminal`).

RACT's own ship code never deploys, publishes, pushes, tags or merges, and
opens no network client (test:
`tests/test_v7_23_ship_gates_more.py::test_ship_never_runs_git_push_or_a_network_call_by_default`).
A program a gate starts is another matter: a `command` gate, the `coverage` and
`mutation` gates and an `adapter` gate run a program the repository names, and
that program can do anything its own code does, the network included. RACT
starts it with a scrubbed environment and a time limit, and no ship process is
sandboxed. Read a manifest, and the `coverage_gate` and `mutation_gate` entries
of `ract.yaml`, before you trust them.

The output on this page is real: it comes from
[a capture of the ship commands](ux/v07/captures/ship_walkthrough.txt) on a
scratch project, made with `COLUMNS=60`. Commit hashes and digests that change
from run to run are shown as `xxxx...`.

## What a pass means

A pass means that the gates in your manifest ran and found nothing they look
for. It is a record of the checks listed: it covers what those gates look for,
in this repository, and only that. Read the list of gates before the result.
Every report ends with one of two fixed sentences (test:
`tests/test_v7_24_ship_report.py::test_the_report_shows_every_gate_and_the_fixed_sentence`):

```text
These checks passed. This is a record of the checks listed,
not a security audit.
```

```text
These checks did not all pass. This is a record of the
checks listed, not a security audit.
```

The sentence wraps to the terminal's width.

## The manifest

The manifest is `ract.ship.yaml`, in the project folder: the nearest folder,
from where you are, that holds a `ract.yaml`. It is read as hostile input: at
most 64 KiB, one YAML mapping, and an unknown or missing key is refused and
named (tests:
`tests/test_v7_22_ship_manifest.py::test_a_bad_manifest_is_refused_and_named`,
`tests/test_v7_22_ship_manifest.py::test_size_is_checked_before_parsing`). It has one key, `gates`, a list. Each gate has:

- `id`: the gate's name; for a `builtin` gate, one of the ids below; for an
  `adapter` gate, the verifier adapter's name.
- `phase`: one of `static`, `dependencies`, `secrets`, `actions`, `hooks`,
  `build`, `test`, `provenance`, `artifact`. Gates run in that order, and in
  manifest order inside a phase.
- `kind`: `builtin`, `adapter` or `command`.
- `blocking`: `true` or `false`.
- `command`: for a `command` gate only, the program and its arguments as a
  list. A shell string is refused (test:
  `tests/test_v7_23_ship_gates_more.py::test_command_gate_rejects_a_shell_string`).

The manifest of the capture:

```text
gates:
  - id: hidden-text
    phase: static
    kind: builtin
    blocking: true
  - id: lockfile
    phase: dependencies
    kind: builtin
    blocking: false
  - id: secrets
    phase: secrets
    kind: builtin
    blocking: true
  - id: tests
    phase: test
    kind: command
    blocking: true
    command: ["python", "-c", "print('ok')"]
```

The manifest is a trust item. Until you run `ract trust` in the project, or pass
`--trust-project` for one command, it is refused with exit 2, and a change to it
makes the project untrusted again (tests:
`tests/test_v7_22_ship_cli.py::test_an_untrusted_manifest_is_refused_with_exit_2`,
`tests/test_v7_22_ship_manifest.py::test_the_manifest_is_a_ship_trust_item_and_a_change_untrusts_it`):

```text
$ ract ship check
ract.ship.yaml is not trusted here (or changed since);
review it, then run `ract trust`, or pass --trust-project
for this run
manifest: untrusted (exit 2)
```

The trust list shows what you are trusting: how many gates there are and how
many are not blocking, each gate with its phase and "blocking" or "not
blocking", and the argv of each command gate, each repository adapter and the
coverage and mutation commands from `ract.yaml` when it enables them. A
manifest in which no gate blocks says so, because such a check can never fail.
A manifest that cannot be loaded is shown as not readable. A manifest with more
than 40 gates, or an argv over 240 characters, is refused, so nothing is cut.
These lines are escaped, and they are not part of the digest: the digest still covers the manifest's bytes (tests:
`tests/test_ship_trust_prompt.py::test_gates_that_never_block_are_shown_as_not_blocking`,
`tests/test_ship_trust_prompt.py::test_the_shown_lines_do_not_change_the_trust_digest`).

Trusting the manifest is the first yes. Every gate that starts a program the
repository names (a `command` gate, the `coverage` and `mutation` gates, and an
adapter gate whose definition is the repository's own, under `.ract/verifiers/`)
also needs `--allow-commands` for that check, and does not start while the
network is off (tests:
`tests/test_trace_docs_claims.py::test_the_coverage_gate_runs_only_with_allow_commands_and_the_network_on`,
`tests/test_ship_repository_commands.py::test_without_allow_commands_no_configured_command_runs`,
`tests/test_ship_repository_commands.py::test_a_repository_adapter_does_not_start_with_the_network_off`).

## `ract ship init`

```bash
ract ship init
```

Writes a starter `ract.ship.yaml` in the project folder, the nearest folder
that holds a `ract.yaml`, else the current folder. The starter lists the
built-in gates that need no outside tool, each with a comment saying what it
checks, and only those (test:
`tests/test_ship_init.py::test_the_starter_is_a_valid_manifest_of_builtin_gates`).
A `command`, `coverage` or `mutation` gate or an adapter starts a program, and
needs `--allow-commands`. If a file, a folder or a link is already named
`ract.ship.yaml`, nothing is written and the exit code is 2 (tests:
`tests/test_ship_init.py::test_it_never_overwrites_a_file`,
`tests/test_ship_init.py::test_it_refuses_a_folder_at_the_name`). A project
folder that is a link, or is below a link, is refused the same way (test:
`tests/test_ship_init.py::test_it_refuses_a_project_folder_that_is_a_link`).
The file is not trusted and nothing is written outside the project: read it,
then run `ract trust` (or pass `--trust-project` for one run), then
`ract ship check`, which says the manifest is untrusted until then (test:
`tests/test_ship_init.py::test_the_verb_is_wired_and_check_then_says_untrusted`).
With `--json` it prints one JSON document.

## `ract ship check`

```bash
ract ship check --trust-project --allow-commands
```

It prints one line per gate under its phase, with the gate's word, and a note
under it when the gate has one. The last line gives the result and the exit
code:

```text
$ ract ship check --trust-project --allow-commands
ship check: project, manifest ract.ship.yaml

phase static
  hidden-text  pass
phase dependencies
  lockfile     pass
    checks that a lockfile exists, not that
    it matches
phase secrets
  secrets      pass
phase test
  tests        pass
    the command exited 0: ok

result: pass (exit 0)
```

- Exit 0: every blocking gate said `pass`.
- Exit 1: a blocking gate said `fail`, `warn` or `not_run`.
- Exit 2: the manifest is missing, invalid or untrusted, or the command line is
  wrong.

### The words

- `pass`: the gate ran and found nothing it looks for; a gate that did not run
  is never given it (test:
  `tests/test_v7_22_ship_check.py::test_a_pass_is_never_inferred`).
- `fail`: the gate ran and found a problem. The note names the file and the
  line. For the secrets gate it gives the path and the line, and the value is
  never printed (test:
  `tests/test_v7_23_ship_gates_more.py::test_secrets_gate_never_prints_the_value`).
- `warn`: the gate ran, and something needs a look, or it could not read every
  file. On a blocking gate, `warn` fails the check (test:
  `tests/test_v7_22_ship_check.py::test_a_blocking_warning_is_not_a_pass`). On a
  gate that is not blocking it never fails the check (test:
  `tests/test_v7_22_ship_check.py::test_an_advisory_warning_never_fails_the_check`).
- `not_run`: the gate could not run. A blocking `not_run` fails the check
  (test: `tests/test_v7_22_ship_cli.py::test_a_blocking_not_run_fails_with_exit_1`).

A failing secrets gate, from the capture:

```text
phase secrets
  secrets      fail
    1 secret-shaped matches:
    src/settings.py:1
```

### The built-in gates

The gates that read files read the files git tracks, at most 1 MiB each and
20,000 files. A file a gate could not read, or files past that count, make the
gate say `warn` with the count when it found nothing else (test:
`tests/test_v7_22_ship_gates.py::test_a_file_the_gate_could_not_read_is_never_a_silent_pass`).
Without git, these gates say `not_run` (test:
`tests/test_v7_22_ship_gates.py::test_a_gate_without_git_is_not_run_never_pass`).

| Gate | What it checks |
| --- | --- |
| `workflow-pins` | Every `uses:` in `.github/workflows` and in composite actions is pinned to a 40-character commit, a local path or an image digest. |
| `lockfile` | Each manifest that declares dependencies (such as `pyproject.toml`, `package.json`, `go.mod`) has a lockfile that is not empty, beside it or in a folder above it. It checks that the lockfile exists, not that it matches (test: `tests/test_v7_22_ship_gates.py::test_lockfile_accepts_a_workspace_root_lock_and_bun_lock_and_refuses_an_empty_one`). |
| `hidden-text` | Bidirectional, zero-width, invisible format and control characters fail the gate. A line that reads like an instruction to an agent is a low finding; when it is the only finding, the gate says `warn`. |
| `secrets` | Secret-shaped text, such as private key blocks, access key ids, API keys, bearer tokens and password assignments, by path, line and pattern. |
| `trust-inventory` | Lists the repository's hooks, MCP servers, provider commands and network items as information, without running them, and passes (or says `warn` when it could not read every file; test: `tests/test_v7_23_ship_gates_more.py::test_trust_inventory_lists_the_extensions`). |
| `provenance` | Each tracked `.<name>.rootknot.json` sidecar is checked against its file and its signature against the key store of this machine. A sidecar that does not verify, whose file is missing, or whose signing key is not in this machine's store, fails the gate (tests: `tests/test_v7_23_ship_gates_more.py::test_provenance_gate_fails_on_an_invalid_sidecar`, `tests/test_trace_docs_claims.py::test_a_sidecar_whose_key_is_not_on_this_machine_fails_the_provenance_gate`). The screen spec names `warn` for an unsigned result; at this version the gate has no such case, and a sidecar it cannot verify is a `fail`. |
| `unverified` | A change a sketch is holding without promotion fails the gate, with `ract promote <id>` (or `--drop`) as the fix (test: `tests/test_v7_23_ship_gates_more.py::test_unverified_gate_fails_when_a_change_is_held`). |
| `coverage`, `mutation` | Run the command set under `coverage_gate` or `mutation_gate` in `ract.yaml` (`enabled: true` and `command` as a list), with a scrubbed environment and a time limit: exit 0 passes, any other exit fails. Like a `command` gate, they run only with `--allow-commands` and with the network on (test: `tests/test_trace_docs_claims.py::test_the_coverage_gate_runs_only_with_allow_commands_and_the_network_on`). |

A gate of kind `adapter` runs an outside tool through a verifier adapter; see
[Verifier adapters](VERIFIER_ADAPTERS.md). A gate of kind `command` runs the
manifest's command in the project folder, with a scrubbed environment, a
five-minute limit and a 1 MiB output cap; exit 0 passes.

### Why a gate says `not_run`

These are the reasons in this version:

- A `command` gate, the `coverage` or `mutation` gate, or an `adapter` gate
  whose definition comes from the repository, without `--allow-commands`
  (tests:
  `tests/test_v7_23_ship_gates_more.py::test_a_command_gate_without_allow_commands_is_not_run`,
  `tests/test_ship_repository_commands.py::test_without_allow_commands_no_configured_command_runs`):

```text
phase test
  tests        not_run
    the gate 'tests' runs the project's own
    command; pass --allow-commands to run it
  coverage     not_run
    the gate 'coverage' runs the project's
    own command; pass --allow-commands to
    run it
```

- The same gates while the network is off (`--no-network` on the command
  line, or `RACT_NO_NETWORK` set to any value but an empty one, `0`, `false`,
  `no` or `off`), even with `--allow-commands` (tests:
  `tests/test_v7_0g_security_class.py::test_no_network_any_value_but_an_off_word_refuses`,
  `tests/test_ship_repository_commands.py::test_network_off_stops_the_configured_commands`,
  `tests/test_ship_repository_commands.py::test_a_repository_adapter_does_not_start_with_the_network_off`):

```bash
ract --no-network ship check --trust-project --allow-commands
```

```text
phase test
  tests        not_run
    the network is off (--no-network), so
    this gate's command does not run
  coverage     not_run
    the network is off (--no-network), so
    this gate's command does not run
```

- An adapter that needs the network, without `--allow-network <adapter>`, or
  while the network is off (the network switch wins over `--allow-network`;
  test:
  `tests/test_v7_26_verifier_adapters.py::test_network_required_adapter_does_not_run_without_the_flag`).
- An adapter's tool that is not on `PATH`; RACT installs no tool (test:
  `tests/test_v7_26_verifier_adapters.py::test_missing_tool_is_not_run_not_pass`).
  An adapter's other reasons (a time-out, output over its cap, output that
  cannot be parsed) are listed in [Verifier adapters](VERIFIER_ADAPTERS.md)
  (test: `tests/test_v7_26_verifier_adapters.py::test_unparsable_output_with_exit_zero_is_not_run`).
- `sandbox.strict: true` in your user configuration (`config.yaml` in
  `%APPDATA%\ract\`, or `$XDG_CONFIG_HOME/ract/`, or `~/.config/ract/`). No
  process the ship check starts is sandboxed, so under strict a `command`,
  `coverage`, `mutation` or `adapter` gate starts nothing, on every platform
  (tests:
  `tests/test_v7_r08_sandbox_strict.py::test_strict_makes_a_ship_command_gate_not_run`,
  `tests/test_v7_r08_sandbox_strict.py::test_strict_makes_the_ship_coverage_and_mutation_gates_not_run`,
  `tests/test_v7_r08_sandbox_strict.py::test_strict_makes_a_ship_adapter_gate_not_run`,
  `tests/test_v7_r08_sandbox_strict.py::test_the_bounded_ship_runner_starts_nothing_under_strict`).
  A `command` gate names itself; the others name the ship check's process
  starter. Without `--allow-commands`, or with the network off, those reasons
  are given first. From the capture, with `--allow-commands` and the network
  on:

```text
  tests        not_run
    sandbox.strict is on in your user
    configuration and a ship command gate
    runs outside any sandbox; nothing ran
  coverage     not_run
    sandbox.strict is on in your user
    configuration and a command the ship
    check starts runs outside any sandbox;
    nothing ran
```

- A user configuration that cannot be used (here `strict: maybe`): strict is
  then taken as on, never as off, and the note names the file (test:
  `tests/test_v7_r08_sandbox_strict.py::test_an_unusable_user_file_stops_the_unconfined_routes_and_says_why`):

```text
  coverage     not_run
    your user configuration
    <tmp>/config/ract/config.yaml has a sandbox entry other
    than strict: true or false; strict is
    taken as on, so a command the ship check
    starts did not run
```

- `coverage` or `mutation` with no command configured, or with a command given
  as a string (test:
  `tests/test_v7_23_ship_gates_more.py::test_coverage_gate_is_not_run_when_not_configured`).
- git could not list the tracked files (test:
  `tests/test_v7_22_ship_gates.py::test_a_gate_without_git_is_not_run_never_pass`).
- The gate ran past its time budget of 300 seconds, or stopped with an error
  (test: `tests/test_v7_22_ship_gates.py::test_every_gate_stops_at_its_time_budget`).

## `ract ship report`

```bash
ract ship report --trust-project --allow-commands
```

It runs the same gates and writes a report: the commit, whether the tree was
clean, the RACT version, the manifest's digest, each gate's result with its
findings and the network facts, the time, and the digest of all of that. It
prints a summary, the report digest in two halves, and the closing sentence:

```text
commit: xxxxxxxxxxxx (HEAD)
tree: clean
RACT version: 0.7.1
manifest hash: xxxxxxxxxxxx
gates: 4 pass
findings: none
signature: unsigned
report digest:
  xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
  xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx
```

The version line is the installed package's version string.

The report is written to the state folder, under
`ship/<repository key>/report-<time>-<first 8 characters of the digest>.json`
(test: `tests/test_v7_24_ship_report.py::test_a_report_is_written_outside_the_workspace`).
The screen names that file on a `report file: <path>` line before the
closing sentence, which is always the last text. With `--out <path>` a copy
is also written there, and that line says `report copied to: <path>`
instead; with `--json` too, the copy is written and that note is one line on
stderr, so stdout stays the one JSON document (tests:
`tests/test_trace_docs_claims.py::test_ship_report_json_with_out_writes_the_copy_and_says_so`,
`tests/test_ship_report_out_copy.py::test_out_writes_the_copy`).
When the copy cannot be written (the path is a folder, say), the report is
still written and shown with its `report file:` line, stderr says the copy
was not written and why, and the exit code is 2 (test:
`tests/test_screen_sweep_widths.py::test_a_copy_that_cannot_be_written_still_shows_the_report_file`).
The report is unsigned; its digest identifies it. Otherwise its exit code is
the check's.

## `ract ship approve`

```bash
ract ship approve --reason "read the report"
```

A person approves a report. It takes the newest report of the repository, or
the report file you name. It is refused, with exit 2 and the reason, in each
case below (each names its test; the exit code:
`tests/test_v7_24_ship_report.py::test_approve_is_refused_headless`):

- standard input and output are not a terminal: `approving needs a person at a
  terminal; it is never done headless` (test:
  `tests/test_v7_24_ship_report.py::test_approve_is_refused_headless`). That is
  the whole check: any program that runs it in a terminal passes it;
- the report has a blocking gate that did not pass (`the report has a blocking
  failure`; test:
  `tests/test_v7_24_ship_report.py::test_approve_refuses_a_report_with_a_blocking_failure`);
- the report is for another commit, or the working tree is dirty (tests:
  `tests/test_v7_24_ship_report.py::test_approve_refuses_a_stale_commit`,
  `tests/test_v7_24_ship_report.py::test_approve_refuses_a_dirty_tree`);
- the report was made on a dirty tree, even when the tree is clean now (test:
  `tests/test_v7_24_ship_report.py::test_approve_refuses_a_report_made_on_a_dirty_tree`);
- the report's digest does not hold (test:
  `tests/test_v7_24_ship_report.py::test_approve_refuses_a_report_whose_digest_does_not_hold`);
- the reason is empty. Nothing is recorded then (test:
  `tests/test_trace_docs_claims.py::test_an_approval_with_no_reason_records_nothing`).

What makes an approval count is the operator key. When the operator key is set
up on the machine, `ract ship approve` asks for its passphrase at the terminal
and signs the approval with the unlocked key. When there is no key, or the
passphrase is wrong or cannot be read, the approval is recorded as a note with
`signature: unsigned`, and `ract ship verify --require-approval` does not
accept a note (test:
`tests/test_v7_24_ship_report.py::test_verify_exit_3_when_the_only_approval_is_unsigned`).
Keep the operator key off CI machines: CI verifies with the public key and
never needs the private one. The approval is written to
`ship/<repository key>/approvals/` in the state folder and beside the report.

## `ract ship verify`

```bash
ract ship verify --require-approval
```

It checks the newest report of the repository, or the one you name: that its
digest holds, that its commit is HEAD (or the commit given with `--commit`),
that the tree was clean when the checks ran, and that every blocking gate
passed. With `--require-approval` it also checks that an approval of that
digest exists, signed with the operator key, and verifies against the
operator's public key.

`ship verify` checks the report, not today's tree. It reads the commit that
HEAD names and the report file; it does not look at the files in the working
folder and it does not run any gate again. A change made after the checks
ran, and not committed, still gives exit 0 when the report is otherwise
good (test:
`tests/test_v7_24_ship_report.py::test_verify_does_not_read_the_working_tree`).
To check the tree you mean to ship, run `ract ship check` again.

```text
$ ract ship verify --require-approval
ship verify: report xxxxxxxxxxxx...

report digest: present
commit: HEAD (xxxxxxxxxxxx)
approval: missing

result: approval is missing (exit 3)
CI cannot approve. A person runs ship approve.
```

- Exit 0: the report holds (and, when asked, the approval verifies).
- Exit 1: the digest, the commit, the tree or a blocking gate fails the check.
  The line that names a blocking gate is folded to the terminal's width, held
  between 40 and 80 columns (test:
  `tests/test_long_lines_fit_the_screen.py::test_ship_verify_blocking_gate_message_fits`).
- Exit 2: there is no report yet, or the file is not a report (test:
  `tests/test_v7_24_ship_report.py::test_verify_exit_2_on_an_unreadable_report`).
- Exit 3: with `--require-approval`, the approval is missing, is a note, or
  does not verify (tests:
  `tests/test_v7_24_ship_report.py::test_verify_exit_3_when_approval_is_missing`,
  `tests/test_v7_24_ship_report.py::test_verify_exit_0_with_a_signed_approval`).
