# Verifier adapters

A verifier adapter runs an outside checking tool (a dependency auditor, a
scanner) as a ship gate and turns its JSON report into findings
(`ract.finding/1`). An adapter is data, never code: a short YAML file with a
closed set of keys. RACT reads the tool's output as hostile evidence, never
as instructions.

## Where definitions come from

- Built-in definitions ship inside the package
  (`src/ract/verifier_definitions/*.yaml`) and are covered by the source
  digest. This build ships three: two for real tools (see "The built-in
  tool definitions" below) and `contract-fixture`, a fixture for RACT's own
  contract tests. No real tool has the fixture's tool name, so on your
  machine its gate is `not_run`.
- A repository can add definitions in `.ract/verifiers/*.yaml`. Each file is a
  trust item of kind `adapter`, hashed byte for byte: it is used only after
  `ract trust` (or `--trust-project` for one run), and any change to it asks
  again. A definition the schema refuses keeps the repository untrusted. A
  repository definition cannot take the name of a built-in one.
- The trust prompt lists everything a repository definition runs or looks
  at: `run`, `version_probe`, `offline_run`, the `offline_data` path with its
  age limit, and `fail_at`.
- A repository adapter is a command the repository chose: the tool and
  every argument come from the repository. Like a command gate, it runs only
  with `--allow-commands` on `ract ship check` or `ract ship report`, and
  `ract doctor --adapters` starts it to read its version only with
  `--allow-commands` too. Without the flag the gate is `not_run` and the
  doctor's row says it was not probed. With the network off (`--no-network`
  or `RACT_NO_NETWORK`) a repository adapter gate is `not_run` even with the
  flag, whatever its `network` field says, and `ract doctor --adapters
  --allow-commands` does not start its tool either; the row says the network
  is off. A built-in definition does not
  need the flag.

Adding an adapter is one definition file plus a recorded sample of the
tool's output for its test.

## The built-in tool definitions

| Name     | Checks                   | License    | Network |
|----------|--------------------------|------------|---------|
| `zizmor` | GitHub Actions workflows | MIT        | none    |
| `bandit` | Python source            | Apache-2.0 | none    |

- RACT starts each tool only when it is already installed and on `PATH`;
  otherwise the gate is `not_run`. RACT never installs either tool.
- Each runs in the project folder on `.`, without `--allow-commands`,
  because the definition comes with RACT, not with the repository. For
  that reason each argv cuts off every config file the repository could
  use to steer the tool, as set out below.
- The license is the one the tool's own package metadata states, as the
  definition declares it; it is a label that RACT does not check
  (ADR-0053). Neither tool has a database, so neither definition has
  `offline_data`.
- For both, a finding at medium or above fails the gate.
- The tests check both definitions against output built by hand from
  each tool's documented format, not against a recorded run. Their live
  tests run only where the tool is installed.
  Neither definition has been tested against the real tool for this
  release. Two tool definitions and a contract-test fixture are bundled.

### zizmor

It runs as:

```
zizmor --offline --no-config --format sarif .
```

- `--offline` is the tool's own switch for skipping every audit that
  needs the network.
- Without `--no-config` the tool would read a `zizmor.yml` or
  `.github/zizmor.yml` from the repository, or, outside a git
  repository, from a folder above the project. Such a file can turn
  audits off or ignore findings. `--no-config` makes it read none, so
  the repository's config file is cut off. The tool's release notes
  list the flag under 0.3.0; no older release was checked. A release
  that does not know the flag stops with an argument error (exit 2) and
  prints no report, and the gate fails with "tool exited 2".
- Ignore comments written inline in a workflow are still honoured. They
  sit in the workflow next to the line they quiet, where a reviewer
  sees them.
- Its SARIF level grades a finding: `error` is high, `warning` medium,
  `note` low and `none` info. The tool writes both its informational
  and its low findings as `note`, so both are low here.
- In SARIF mode the tool exits 0 even with findings, so the gate grades
  them by level. It exits 3 when it finds nothing to audit, and the gate
  is then not a pass.

### bandit

It runs as:

```
bandit -f json -o - --ini <empty file> -x <folders> -r .
```

- Without `--ini` the tool would read a `.bandit` file from anywhere
  under the project. Such a file can send the report to another path
  (`output`), raise the level or confidence it reports (`level`,
  `confidence`), compare with a baseline that hides known findings
  (`baseline`), or skip paths and tests (`exclude`, `skips`, `tests`).
  `--ini` names an empty file RACT writes outside the project for this
  run (the `{empty_file}` placeholder) and removes after, so the
  repository's `.bandit` is cut off. The tool reads no other config
  file unless it is given `-c`, which RACT does not pass.
- `-o -` sends the report to standard output, where RACT reads it.
- `-x` skips the folders `./.venv/`, `./venv/`, `./node_modules/`,
  `./build/`, `./dist/`, `./.git/` and `./.tox/` at the project's top.
  The tool turns an entry that is a folder into a pattern for everything
  under it, and also drops any path that holds an entry as plain text.
  The trailing slash keeps that text match to the whole folder name, so
  `buildkit/`, `build_tools.py`, `distance.py` and `.github/` are still
  scanned. These entries replace the tool's own default list. A large
  tree elsewhere in the project can still push
  the report past the 1 MiB cap, and the gate is then `not_run`.
- Inline `# nosec` comments are still honoured. They sit in the source
  next to the line they quiet, where a reviewer sees them.
- Its levels `LOW`, `MEDIUM` and `HIGH` are low, medium and high. The
  tool exits 1 whenever it reports a finding, so a run with only low
  findings warns.
- A file it could not parse is listed in its report's `errors` list,
  which the definition names as its `incomplete` place. When that list
  is not empty the gate warns at best, and the note counts the files.

## The format

```yaml
name: sample-auditor          # lower-case letters, digits, dashes
kind: dependency              # dependency, package, workflow, secrets, other
source: https://example.invalid/sample-auditor   # shown, never fetched
license: Apache-2.0           # the license id as declared
version_probe: [sample-auditor, --version]
run: [sample-auditor, --format, json, "{project}"]
offline_run: [sample-auditor, --offline, "{project}"]   # only with optional
network: optional             # none, optional, required
offline_data:                 # optional: the tool's local database
  path: ~/.cache/sample-auditor/db
  max_age_days: 7
output: json
map:
  findings: /dependencies/*/vulns   # * walks a list
  id: /id
  severity: /severity
  category: ^/name            # ^ reads from the list element one level up
  file: /location/path
  line: /location/line
  remediation: /fix
  incomplete: /errors         # optional: what the tool could not read
  severities:
    LOW: low
    MODERATE: medium
    HIGH: high
  fail_at: medium             # a finding at this level or above fails the gate
```

Rules:

- An unknown or missing key is refused and named.
- A key given twice in one mapping is refused.
- Every argv is a list of words. The first word is a tool name looked up on
  `PATH`, never a path, and all argvs name the same tool. `run` and
  `offline_run` have two placeholders: `{project}` (the project root) and
  `{empty_file}`. For `{empty_file}` RACT writes an empty file in a new
  folder outside the project just before the tool starts, and removes
  that folder, with anything left in it, once the tool has exited. If
  the temporary folder would be inside the project, RACT removes it and
  the gate is `not_run`. A definition points a tool's own config
  option at it so the tool reads no config file from the repository. Any
  other brace, or any brace in `version_probe`, is refused.
- `map.incomplete` is a place read from the top of the output, with no
  `*` and no `^`. It names where the tool lists what it could not read.
- A short list of interpreter and shell names is refused as the tool (in
  any case, with or without `.exe` or a version number), only to catch an
  obvious mistake. It does not make an adapter safe: many other tools run
  code their arguments name. Read what a repository adapter runs before you
  trust the repository or pass `--allow-commands`.
- `offline_data.path` is a local absolute path (a drive path or a POSIX
  path), or `~` or one of `${HOME}`, `${USERPROFILE}`, `${LOCALAPPDATA}`,
  `${APPDATA}`, `${XDG_CACHE_HOME}`, `${XDG_DATA_HOME}` followed by a
  separator. A share (two leading separators, which covers the long-path and
  device prefixes), a device name such as `NUL`, a stream after a colon and a
  relative path are refused when the definition is read, and the expanded
  path is checked again before RACT looks at it, so nothing is ever opened
  over the network.
- Severity labels are matched without regard to case.
- `source` is information only. RACT never fetches it.
- Strings may not hold control, direction or other hidden characters.
- A definition is at most 16 KiB and is parsed in a bounded child process.

## How a gate runs

Declare it in `ract.ship.yaml` with `kind: adapter`; the gate's id is the
adapter's name:

```yaml
gates:
  - id: sample-auditor
    phase: dependencies
    kind: adapter
    blocking: true
```

The gate is `not_run`, never `pass`, when no adapter has its name, the
tool is not on `PATH`, the network it needs is not allowed, the local
database is missing or older than `max_age_days`, the version probe, the
database check or the tool runs past the gate's time limit, the output passes
1 MiB, nests deeper than 32 levels or holds more than 200000 values, the
findings place is missing from the output or is not a list there (a tool
that printed `{}`, `null` or an error object has not reported zero findings),
or the tool exits non-zero without naming a finding. RACT's own time limit is
told apart from the tool's exit code by RACT itself, so a tool that exits 124
or 126 is graded like any other exit code.

A tool that crashes or exits non-zero with no output, or with output that is
not JSON, fails the gate with one finding, "tool exited N", whose evidence is
the digest of what it printed. A tool that exits 0 with no output is
`not_run`. A non-zero exit is never a pass: when its findings are all below
`fail_at`, the gate warns and says the exit code.

When the definition has `map.incomplete` and the list there is not empty,
the gate is never a pass: it warns when no finding fails it, and the note
counts the items ("N items the tool could not read"). The same holds when
that place is missing from the output or is not a list there. When RACT
cannot write the `{empty_file}` file outside the project, the gate is
`not_run`.

The tool runs inside the project with the scrubbed environment of a command
gate, a five-minute limit and its whole process tree stopped at the limit.
`PATH` folders inside the project, relative ones and the current folder are
never searched, a `PATH` entry whose file leads into the project through a
link is skipped, and on Windows a batch file is never run.

Each finding's severity comes from the adapter's table. A label the table
does not know is graded at `fail_at`, the finding's remediation says the
label was unknown, and the gate's note counts them. Strings from the tool
are cleaned and cut to a fixed length. A finding's file is kept only when it
is a path inside the project (no absolute path, drive, share, `..` part or
colon); otherwise it is dropped. Evidence is the file and line when both are
kept, otherwise the digest of the item, never the value. Every finding is
graded, but at most 1000 are kept in the report: one past the cap at or above
`fail_at` still fails the gate, and the note counts findings by level.

## The network

- `none`: the definition declares that the tool needs no network.
- `optional`: without `--allow-network <adapter>` RACT runs `offline_run`;
  with it, `run`.
- `required`: the gate is `not_run` unless the operator passes
  `ract ship check --allow-network <adapter>` (or `ract ship report`).

`--no-network` and `RACT_NO_NETWORK` win over `--allow-network`. When the
tool is allowed the network, the finding (`network_used`), the gate's note,
the report and the egress ledger (kind `verifier`) say so. RACT does not
confine what the tool itself sends: the network need is declared, not
enforced. The gate's note says "network declared none (not confined by
RACT)", never that the tool ran offline. A finding's `offline` field (part of
`ract.finding/1`) means only that RACT did not allow the tool the network
this run, not that the tool was kept off it. RACT never downloads a tool's
database; update it with the tool.

## What is on this machine

`ract doctor --adapters` lists each adapter: found on `PATH` or not, its
version, its network need and its declared license. A repository's
definition is listed whether or not the repository is trusted; its tool's
version is probed only when the repository is trusted and you pass
`--allow-commands`; otherwise its row says "not probed: a repository adapter
runs only with --allow-commands". The definitions are read once, trust is
decided on those bytes, and only those bytes are probed.

## Licenses

Invoke, never bundle. RACT starts a tool that is already installed; it never
installs one, never ships one, and never copies a tool's code or database.
RACT's own license covers RACT only. A third-party tool keeps its own terms,
and you accept them when you install it. An adapter definition records the
license id as the definition declares it, a label; RACT makes no
automatic license check.
