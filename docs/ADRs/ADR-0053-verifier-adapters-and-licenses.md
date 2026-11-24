# ADR-0053: Verifier adapters and their licenses

## Status

The adapter mechanism is built and merged (v0.7 plan items V7-26 and
V7-28). This record describes what the code does at the tip it was
written from. The license reading in the section "License reading
(awaits the operator's confirmation)" is a proposal only. Nothing in it
is a settled legal position.

## Context

A ship gate of kind `adapter` runs an outside checking tool, such as a
dependency auditor or a scanner, and turns its JSON report into findings
(`ract.finding/1`). Three facts shape the design:

- The tools belong to other people and carry their own license terms.
  RACT has its own terms, which cover RACT only.
- A definition inside a repository is hostile input: a cloned
  repository can name any program and any argument.
- RACT's rules hold here as everywhere: a model proposes, the harness
  decides, a person approves risky actions, and nothing leaves the
  machine by default.

The user guide is `docs/VERIFIER_ADAPTERS.md`. The code is
`src/ract/verifier_adapters.py`, with the gate wiring in
`src/ract/ship_check.py` and the trust item in `src/ract/trust.py`.

## Decision

### D1. Invoke, never bundle

RACT starts a tool that the user already installed and finds on `PATH`.
It never installs a tool, never ships one, never copies a tool's code,
and never downloads a tool's database. A tool that is not on `PATH`
makes its gate `not_run`, with the note "RACT never installs a tool".
`ract doctor --adapters` ends with the same statement and adds that a
third-party tool keeps its own license terms.

### D2. A definition is data with a closed schema

A definition is a YAML file with a closed key set. The required keys are
`name`, `kind`, `source`, `license`, `version_probe`, `run`, `network`,
`output` and `map`; `offline_run` and `offline_data` are optional. Each
definition therefore declares:

- **source**: a string that is shown and never fetched;
- **license**: a short license id as the definition's author declared
  it; RACT checks only its form;
- **version**: the argv that asks the tool for its version
  (`version_probe`), whose first line the doctor and the gate note show;
- **network need**: `none`, `optional` or `required`.

An unknown, missing or repeated key is refused and named. A definition
is at most 16 KiB and is parsed in a bounded child process. Strings may
not hold control, direction or other hidden characters. The `map` is a
table from places in the tool's JSON to finding fields; it is read as a
field map and nothing in it is evaluated.

Built-in definitions ship as package data under
`src/ract/verifier_definitions/` and are covered by the source digest.
This build ships three: `contract-fixture`, used only by RACT's own
contract tests, and two definitions for third-party tools, listed with
their licenses in `docs/VERIFIER_ADAPTERS.md`. The fixture's tool name
belongs to no real tool, so on a user's machine its gate is `not_run`.
A tool that is not on `PATH` makes its gate `not_run` too.

### D3. A repository adapter is a command the repository chose

A definition in `.ract/verifiers/*.yaml` is a trust item of kind
`adapter`, hashed byte for byte. It is used only after `ract trust` (or
`--trust-project` for one run), and any change to it asks again. A
definition the schema refuses keeps the repository untrusted, and a
repository definition cannot take a built-in definition's name.

Because the tool and every argument come from the repository, a
repository adapter runs only with `--allow-commands`, in both places
that start it:

- at the gate, on `ract ship check` and `ract ship report`: without the
  flag the gate is `not_run` and its note names the flag;
- at the doctor's version probe, `ract doctor --adapters`: without the
  flag, or while the repository is untrusted, the row says
  "not probed: a repository adapter runs only with --allow-commands".

A built-in definition does not need the flag.

### D4. Every argv is shown at trust

The trust prompt lists everything a repository definition runs or looks
at: `run`, `version_probe`, `offline_run`, the `offline_data` path with
its age limit, and `fail_at`, with a note that it is a command the
repository chose and runs only with `--allow-commands`. The lines are
escaped, and the trust item's digest covers the file's bytes, so what
was shown is what runs.

### D5. Argv rules, and what the interpreter list is

Every argv is a list of words. The first word is a tool name looked up
on `PATH`, never a path, and all argvs in one definition name the same
tool. `run` and `offline_run` have two placeholders: `{project}` and
`{empty_file}`, an empty file RACT writes outside the project for one
run and removes after. Any other brace is refused.

A built-in definition runs without `--allow-commands`, so its argv must
cut off every config file through which the repository could steer the
tool (for example by pointing the tool's config option at
`{empty_file}`). Ignore comments written inline next to the line they
quiet are reviewable content; they stay honoured, and the user guide
says so for each built-in tool.
Folders on `PATH` that lie inside the project, relative folders and the
current folder are never searched, and on Windows a batch file is never
run.

A short list of interpreter and shell names is refused as the tool, in
any case, with or without `.exe` or a version number. **This list is a
guard against an obvious mistake, not a boundary.** Many other tools run
code that their arguments name. The boundary is D3 and D4: trust after
reading what will run, and `--allow-commands` for each run.

### D6. `offline_data` paths are local only

`offline_data.path` must be a local absolute path, or start with `~` or
one of a fixed set of user folder variables followed by a separator. A
share (two leading separators, which covers the long-path and device
prefixes), a device name, a stream after a colon and a relative path are
refused when the definition is read. The expanded path is checked again
before RACT looks at it, so nothing is opened over the network. A
missing database, or one older than `max_age_days`, makes the gate
`not_run`.

### D7. Network use is declared, gated and recorded, not confined

An adapter with `network: required` runs only with
`--allow-network <adapter>`. With `optional`, RACT runs `offline_run`
unless that flag names the adapter. `--no-network` and `RACT_NO_NETWORK`
win over `--allow-network`. When a tool is allowed the network, the
finding, the gate note, the report and the egress ledger (kind
`verifier`) say so. RACT does not confine what a tool sends; the gate
note says "not confined by RACT" and never that the tool ran offline.

### D8. Output is hostile evidence, and a pass is never inferred

Output is capped at 1 MiB, 32 levels of nesting and 200000 values, and
every string is cleaned and cut. A missing findings place, a time-out,
or a tool that exits 0 with no output is `not_run`. A non-zero exit with
no parsable output fails with one finding, "tool exited N", carrying
the digest of what was printed. A severity label the table does not
know is graded at the definition's `fail_at` level, with a note. When a
definition names `map.incomplete`, a non-empty list there, or a value
there that is missing or not a list, keeps the gate from a pass.

## License reading (awaits the operator's confirmation)

This is a reading recorded for the operator to confirm or correct. It
is not legal advice, and RACT asserts no legal position on it. RACT
makes no automatic license check, because such a check would state a
conclusion RACT cannot make.

1. **Invoking a separately installed tool does not combine its license
   with RACT's.** RACT starts the tool as a separate program, passes it
   an argument list and reads its JSON output as data. No code is
   linked, imported or copied in either direction. On that reading,
   each program stays under its own terms, and the user accepts the
   tool's terms when they install it.
2. **RACT ships only data-only definitions.** A packaged definition
   holds a tool's name, its argument lists, a field map and a short
   license id. It holds none of the tool's code, data or text. This
   build packages the contract-test fixture, which names no real tool
   and is under RACT's own terms, and two definitions for third-party
   tools. One declares MIT and one Apache-2.0, each as the tool's own
   package metadata states it. Neither tool has a database. Both
   licenses await the operator's confirmation.
3. **The `license` field is a declaration, not a check.** It records
   what the definition's author declared; for a packaged definition
   the operator confirms it (see Consequences). The doctor shows it as
   "(as declared)".

License kinds that would need care before a definition for such a tool
ships with RACT, or before a guide recommends one:

- **Strong copyleft terms.** The reading in point 1 depends on the tool
  staying a separate program. A future change that imported, linked or
  embedded such a tool, or copied its output schema text or data
  verbatim into RACT, would need a new reading.
- **Network copyleft terms.** These matter mainly when a modified tool
  is offered to others over a network. RACT does neither, but a
  definition whose `network` is `required` may reach a service with
  its own terms of use.
- **Noncommercial, source-available or field-of-use terms.** These can
  limit who may run the tool. RACT cannot check how a user runs it, so
  the docs must keep saying that the tool's own terms apply.
- **Database and data licenses.** A tool's local database
  (`offline_data`) may be licensed apart from the tool, for example
  with attribution or noncommercial terms. RACT never copies it, and
  findings quote only short cleaned strings and digests.
- **Recorded output samples in tests.** A sample of a real tool's
  output kept in RACT's test tree is a copy of that output. Each such
  sample needs its own short note before it is added.

## Alternatives Considered

- **Bundle the tools or vendor their databases:** rejected. RACT would
  then distribute other people's code and data under their terms, and
  would have to keep them current.
- **Adapters as code (a plugin per tool):** rejected. Code from a
  repository would run inside RACT; a closed data schema keeps the
  definition reviewable at trust time.
- **An automatic license compatibility check:** declined. It would
  assert a legal conclusion RACT cannot make.
- **Treat the interpreter list as the safety boundary:** rejected. The
  list cannot be complete; trust and `--allow-commands` are the
  boundary.

## Consequences

- A user who wants an adapter installs the tool themselves and accepts
  its terms. RACT records the declared license and shows it.
- A repository can add adapters, but none runs until a person trusts
  the exact bytes and passes `--allow-commands`.
- Each adapter added to the package later needs the operator's
  confirmation of its license and offline behavior, recorded with it.

## Follow-ups (small and safe)

- The module docstring of `src/ract/verifier_adapters.py` said an
  unknown severity label is graded `medium`; it now says the
  definition's `fail_at` level, as the code does.

## Open questions for the operator

1. Confirm or correct points 1 to 3 of the license reading.
2. Confirm the list of license kinds that need care, and whether any
   kind should be refused outright for a packaged definition.
3. Confirm the declared license and the offline behavior of the two
   packaged tool definitions listed in `docs/VERIFIER_ADAPTERS.md`.
