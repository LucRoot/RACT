# Verifier adapters

A verifier adapter runs an outside checking tool (a dependency auditor, a
scanner) as a ship gate and turns its JSON report into findings
(`ract.finding/1`). An adapter is data, never code: a short YAML file with a
closed set of keys. RACT reads the tool's output as hostile evidence, never
as instructions.

## Where definitions come from

- Built-in definitions ship inside the package
  (`src/ract/verifier_definitions/*.yaml`) and are covered by the source
  digest. This build ships one: `contract-fixture`, a fixture for RACT's own
  contract tests. No real tool has its tool name, so on your machine its gate
  is `not_run`.
- A repository can add definitions in `.ract/verifiers/*.yaml`. Each file is a
  trust item of kind `adapter`, hashed byte for byte: it is used only after
  `ract trust` (or `--trust-project` for one run), and any change to it asks
  again. A definition the schema refuses keeps the repository untrusted. A
  repository definition cannot take the name of a built-in one.

Adding an adapter is one definition file plus a recorded sample of the
tool's output for its test.

## The format

```yaml
name: sample-auditor          # lower-case letters, digits, dashes
kind: dependency              # dependency, package, workflow, secrets, other
source: https://example.invalid/sample-auditor   # shown, never fetched
license: Apache-2.0           # the license the operator confirmed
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
  severities:
    LOW: low
    MODERATE: medium
    HIGH: high
  fail_at: medium             # a finding at this level or above fails the gate
```

Rules:

- An unknown or missing key is refused and named.
- Every argv is a list of words. The first word is a tool name looked up on
  `PATH`, never a path, and all argvs name the same tool. The one placeholder
  is `{project}` (the project root); any other brace is refused.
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
tool is not on `PATH`, the network it needs is not allowed, the
local database is missing or older than `max_age_days`, the tool runs out of
time, its output passes 1 MiB, nests deeper than 32 levels or holds more than
200000 values, or the tool exits non-zero without naming a finding. A tool
that exits non-zero with output that is not JSON fails the gate with one
finding, "tool exited N", whose evidence is the digest of what it printed.

The tool runs inside the project with the scrubbed environment of a command
gate, a five-minute limit and its whole process tree stopped at the limit.
`PATH` folders inside the project, relative ones and the current folder are
never searched, and on Windows a batch file is never run.

Each finding's severity comes from the adapter's table; a label the table
does not know is `medium`, and the gate's note says so. Strings from the
tool are cleaned and cut to a fixed length. Evidence is the file and line
when the tool gave both, otherwise the digest of the item, never the value.
At most 1000 findings are kept; past that the gate warns.

## The network

- `none`: the tool runs offline.
- `optional`: without `--allow-network <adapter>` RACT runs `offline_run`;
  with it, `run`.
- `required`: the gate is `not_run` unless the operator passes
  `ract ship check --allow-network <adapter>` (or `ract ship report`).

`--no-network` and `RACT_NO_NETWORK` win over `--allow-network`. When the
tool is allowed the network, the finding (`network_used`), the gate's note,
the report and the egress ledger (kind `verifier`) say so. RACT does not
confine what the tool itself sends: the network need is declared, not
enforced. RACT never downloads a tool's database; update it with the tool.

## What is on this machine

`ract doctor --adapters` lists each adapter: found on `PATH` or not, its
version, its network need and its declared license. A repository's
definition is listed whether or not the repository is trusted; its tool's
version is probed only once it is.

## Licenses

Invoke, never bundle. RACT starts a tool that is already installed; it never
installs one, never ships one, and never copies a tool's code or database.
RACT's own license covers RACT only. A third-party tool keeps its own terms,
and you accept them when you install it. An adapter definition records the
license the operator confirmed for the tool, as stated by the tool; RACT
makes no automatic license check.
