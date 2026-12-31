# Upgrading RACT

## From 0.7.1 to 0.7.2

0.7.2 is a patch release with two security fixes. It needs no migration step,
unless a number field in your `ract.yaml` holds `true` or `false`: `ract run` in
0.7.2 refuses it (`ract config validate` and `ract doctor` still pass it), so
write the number instead. Or unless you ran 0.4.1 to 0.7.1 on a config that held
a key where RACT could not read it: see the section below. Otherwise install it
over 0.7.1 or 0.7.0 and keep your `ract.yaml`, your sessions and your `.ract`
folder as they are. No command, flag, config key or file format was added or
removed; the CHANGELOG lists the five changes in behaviour.

The trust fix is listed in the 0.7.2 section of CHANGELOG.md. In a repository
you have not trusted, `ract run --loop`, `ract whisper`, `ract fence inspect`,
`ract provider health`, `ract router health`, `ract retrieval search` and `ract
doctor --check-providers` now decide trust first, for the config they read: at a
terminal they ask, and without one they skip the repository's own commands and
the hosts it names. In a trusted repository they work as before, with one
difference: the loop's planning request now meets the repository's
before-request and after-request hooks, so a policy hook can refuse it.

Releases 0.6.0, 0.7.0 and 0.7.1 are affected. Releases before 0.6.0 had no
folder-trust check.

### If a key may have been shown (0.4.1 to 0.7.1)

Tested versions, with a key in `ract.yaml`: 0.4.1, 0.5.0, 0.5.1, 0.5.2, 0.6.0,
0.7.0 and 0.7.1. On those versions a broken line in a YAML file, or a setting
RACT could not use, could show the key on the terminal, and `ract run --loop`
could also write it to `.ract/loop_report.json`. 0.7.2 stops this for new errors,
but it does not remove a key that was already shown. Earlier versions were not
all tested; treat them the same way.

If you ran one of those versions on such a file:

1. Revoke that key at the provider and make a new one.
2. Check the terminal scrollback, logs and CI output where RACT ran, and remove
   the old key from them where you can.
3. Delete `.ract/loop_report.json` in that project.
4. In a git repository, check `git status` before you commit, and do not commit
   `.ract/`.

## From 0.7.0 to 0.7.1

0.7.1 is a patch release. It needs no migration step: install it over 0.7.0
and keep your `ract.yaml`, your sessions and your `.ract` folder as they are.
No command, flag, config key or file format changed.

What changed for a person using it is listed in the 0.7.1 section of
CHANGELOG.md. The install text now leads with the released wheel. The doctor's
provider check waits the provider's own timeout. A resumed run shows your
request as the step title and in the approval line. A setup line reads
differently, the short `--no-network` help says what the switch does, and
`ract report` with no choice names its two options. None of these needs you
to do anything.

One change can be felt: `ract doctor`'s provider check now waits the timeout
set for that provider in `ract.yaml` (60 seconds when it is not set, 600 for a
local server), not a fixed 15 seconds. A slow server gets longer to answer, and
a very high `timeout` makes `ract doctor` wait that long. Lowering `timeout` is
optional.

## From 0.6 to 0.7

What you must change, from the 0.7.0 section of CHANGELOG.md:

- A verb that records consent or changes what RACT will run without asking
  again now needs a person at a terminal. Both stdin and stdout must be a
  terminal. In a script or CI job these verbs print one line, exit 2 and
  change nothing: `ract trust` (not `--list` or `--remove`),
  `ract setup --add-provider`, `ract skills install`, `ract promote`,
  `ract consolidate apply` and the others the CHANGELOG lists. Run them
  yourself at a terminal (`ract promote --accept-unverified --reason`
  exits 3, and `ract skills install --dry-run` needs no terminal). The
  per-run flags such as `--trust-project` and `--allow-commands` still work
  without a terminal.
- `RACT_RUN_ID` is now set for every command a model proposes and for the
  repository code RACT starts (ship gates, hooks, tool servers). With it
  set, the terminal test says no. If you set it by hand, unset it.
- The `--output` or `--out` of `report`, `openapi`, `plan export`,
  `coverage badge`, `auction html-report`, `rot baseline`, `session export`,
  `calibrate` and `repro-manifest`, and `trace to-test --out`, never write
  into `.git` or `.ract`, over the settings, or to a protected name, for a
  person at a terminal as well. Without a person at a terminal they also
  stay inside the current folder. `ract ship report --out` writes only
  inside the project folder or this repository's ship folder in the user
  state folder. `trace export --otel` writes only a new local file outside
  the project and RACT's own folders, but is not kept to the current folder.
  `--backup-dir` and `--catalog` are not confined by the code. Only the
  command check stops a model from using these three.
- Without a person at a terminal, `ract docs generate` checks every file it
  would write against the project folder and refuses the whole run when a
  module sits in a protected folder such as `.venv` or `.github`; run it at
  a terminal. `ract refactor` and `ract rename` refuse a change to a
  protected file without a person at a terminal, and need a new name that is
  one plain identifier.
- A hook or MCP server that declares no `permissions` no longer runs. Add a
  declaration to keep it.
- Adding or changing `ract.ship.yaml` makes the repository untrusted until
  you run `ract trust` again.
- A resumed run now checks what it started on (RACT's version, the provider
  and model, the platform). A checkpoint written by 0.6 still resumes, with
  a notice that there is nothing to compare. A resume across another minor
  version needs `--accept-version-change`.

## From 0.5.2

Checked with a workspace that v0.5.2 made, opened by this branch. The test is
`tests/integration/test_upgrade_from_v052.py`. It runs the v0.5.2 tree from its
git tag, with the fake model server; nothing is installed.

### What carries over

- Config. A v0.5.2 `ract.yaml` loads, and `ract doctor` exits 0.
- Sessions. A session file written by the v0.5.2 session store is read here
  without error. (The store itself moved; see "What changes" and step 4. The
  old file was written by the old code directly, because a one-shot run does
  not save a session and no terminal was available.)
- History. `ract report --last` prints a plain answer and no traceback. A
  one-shot run leaves no loop report, so it says so.
- Corrupted files. A session file that is not JSON gives no traceback.

### What changes

- A failed command that RACT ran in a turn (a named test, or a build, lint,
  typecheck or format run) now keeps the turn from "done": the outcome is
  `failed`, the process exits 1, and the verdict names the command. A script
  that read exit 0 after a red test now sees 1.
- The turn summary's first line reads `verdict: ...`; when the turn ran a
  command it is followed by where the command records are kept.
- `ract run --loop --yolo` exits with the code of the cause that stopped the
  loop (for example 4 when it ran out of iterations, 3 for a prompt that
  changed mid-run), where it used to exit 0 for every stop except a
  regression.
- `ract policy sign` shows what the policy allows and asks `y` before the
  passphrase, and every `ract policy` command acts on the folder that holds
  `ract.yaml` (or the git root), named on its first line.
- `max_mode: unrestricted` in `.ract/policy.yaml` is refused at load.
- A planning prompt (`prompts/manager.txt`) that differs from RACT's own, and
  the skill `ract.yaml` names, are now trust items: until the repository is
  trusted, RACT's own prompt is used and no skill is added, and a change to
  either asks again. A copy of RACT's own prompt needs nothing.
- `prompts_dir` in `ract.yaml` must now be one folder name inside the
  repository. A path such as `config/prompts` or `../prompts` is refused:
  RACT's own planning prompt is used instead and one line says so. Move the
  prompt into a folder at the top of the repository, such as `prompts/`.
- An MCP tool is offered and callable only once its definition is approved
  at a terminal (`ract mcp list` shows the first listing in full and later
  changes as a diff); a headless run refuses unapproved tools. An MCP tool call in a run with no step approval at all
  (`ract -p --accept-edits`, a session that accepts edits) is asked about at
  a terminal and refused where nobody can be asked; `--yolo` still approves.
- A turn that changes files says `signed` only when each changed file's
  Rootknot verifies; on Linux with bubblewrap, a tier-3 command runs inside
  it, and `ract doctor --sandbox` says so.
- A `git_push` handshake is now named `git-push:<resolved URL>:<branch>:<commit>`
  (G-239), so one approval covers one URL and one commit. A push handshake you
  approved before this change no longer matches; approve the new id when the
  push asks.
- `git_push` refuses a repository whose own `.git/config` sets `pushurl`,
  `credential.helper`, a transport, a proxy or a URL rewrite. Keep those in your
  global git config.
- Each file a run signs gets its record beside it, `.<name>.rootknot.json`
  (for `src/calc.py`, `src/.calc.py.rootknot.json`). It shows in
  `git status` as a new file, and the turn summary names it. Commit it with
  its file to keep the record with your history; `/undo` and `/restore`
  take it back with its file (D-143).
- A handshake you approved before this change no longer widens a run's
  capability manifest. Approve it again with `ract handshakes approve
  <milestone-id>`. An approval now counts only when this machine recorded it,
  in the user state directory, so a `.ract/handshakes.json` that a repository
  ships cannot approve anything (S-035).
- `ract run "<intent>"` asks before it changes a file. In a terminal it asks
  the plan question and the step question. With no terminal (a script or a CI
  job) it does not change files: it stops with exit 3 and says so; questions
  that write nothing still run. A script that ran `ract run` to change files
  adds `--yolo`, or moves to `ract -p "<intent>" --accept-edits`. `ract run
  --loop` needs `--yolo` until the loop can ask (D-104).
- A step no longer commits onto your branch. v0.5.2 committed each step
  (`rootact step 1: ...`) onto the branch you had checked out. This branch
  leaves the change unstaged. `tests/integration/test_run_never_moves_user_branch.py`
  checks this; this upgrade test does not repeat it.
- A commit made by v0.5.2 stays in your history. Its `.ract/gravity_index.json`
  is tracked, so `git status` shows it as deleted once RACT ignores it.
- A run on this branch does not show `.ract/` as untracked. The v0.5.2 run did, so
  step 3 below is still the way to stop tracking an old commit's copy.
- `ract handshakes approve <id>` signs the approval with your operator key, so
  it asks for the passphrase at a terminal; create the key once with `ract
  policy keygen`. An approval without that signature (one recorded by an
  earlier version, or by `ract consolidate apply`) is listed as "approved
  (unsigned: unlocks nothing)": it widens no manifest and still blocks the
  step's commit. Approve it again to sign it (ADR-0048 R2).
- Keys leave the project. The intent-recompile key moves from
  `.ract/operator.key` to the user config folder, and the per-run sandbox and
  ALM keys move from `.ract/sandbox/` and `.ract/alm/` to the user state
  folder. The old places are still read in this release, with a warning on
  stderr; `ract policy migrate-keys` moves them and overwrites nothing
  (ADR-0048 R3).
- Sessions move into the state folder. The store was `.ract_sessions/` in the
  project; it is now `.ract/sessions/` (B-079). The first `ract session`
  command (or any run that uses the default store) copies the old sessions in
  once and says so on stderr; a session already in the new store is kept. The
  old folder is left as it was and can be removed once the copy is there.

### Not yet checked

These are in the plan for this release. They are not verified by a test yet, so
do not rely on them until they are:

- A repository's own hooks, MCP servers and model endpoint need `ract trust`
  before they run.
- A new session starts in `default` mode.
- `/undo` backups live in the user state directory.

### What to run

1. Check the workspace: `ract doctor`.
2. If v0.5.2 committed a step onto your branch, check the log with
   `git log --oneline -3`. Keep the commit or drop it, as you prefer. RACT does
   not rewrite your history.
3. Stop tracking the RACT state folder if an old commit added it:
   `git rm --cached -r .ract` then commit. Add `.ract/` to `.gitignore` so it
   stays out of `git status`.
4. Let the sessions move, then drop the old folder: run any `ract session`
   command once (for example `ract session list`). It copies `.ract_sessions/`
   into `.ract/sessions/` once and says so on stderr. Remove
   `.ract_sessions/` when the copy is there, so `git status` stops listing it
   as untracked.
5. Move any keys out of the project: `ract policy migrate-keys` in each project
   that has a `.ract/operator.key`, `.ract/sandbox/` or `.ract/alm/`.

## v0.5.1 → v0.5.2 (Deep-Audit Hardening)

v0.5.2 is a hardening release. Fifteen deep-audit findings are
closed across five hardening modules plus a release-close module.
No wire-format break: v0.5.1 payloads, sidecars, and trace logs
remain readable. A short list of operator-visible changes and the
few migration steps follows.

**tl;dr, most operators do nothing.** Upgrade the package,
optionally re-run `ract memory verify-consistency` to see the new
verb work, and read the CHANGELOG entry for the finding-level
summary. WARN lines may appear on first ambient run against a
poisoned parent env; that is the new
`runtime.run_id.env_rejected` gate doing its job.

### Version reporting

```
ract --version
# RACT 0.5.2
```

The `__version__` in `src/ract/__init__.py`, the `version` field
in `pyproject.toml`, and the CLI banner all now equal `0.5.2`.

### Payload / sidecar / trace compatibility

- v0.7 narrows what a trace's LAST line may be treated as: a torn tail is a
  failing line that carries no newline (a cut write). A complete last line
  that fails is a refusal in the loader, in a writer reopen, and in the
  verifier, all three saying the same thing. A log that verified before this
  change with a complete-but-bad final line now refuses; that line was a
  real defect in the log, not a cut write. The committed fixture
  `tests/trace/fixtures/old_log_events.jsonl` pins the wire format this
  build reads.

- **Rootknot sidecars**: v1, v2, v3, and v4 payloads continue to
  load unchanged. The `min_acceptable_schema_version` policy
  defaults to `3` (module_01), matching v0.5.1 behavior.
  Operators who want strict v4-only should pass
  `--min-schema=4` (new CLI flag in v0.5.2). A `sidecar/v9` or
  other unknown `schema` literal now REFUSES rather than
  silently downgrades to v1 (module_06 fold of module_01 Q3).
- **Trace event logs**: v0.5.1 files continue to read. On first
  `ract trace verify` a fresh `<run_id>.verify.json` sidecar
  auto-generates so subsequent verifies take the warm-path
  (incremental) short-circuit.
- **Trace log torn tails**: files with an aborted final write
  now surface as `status: TORN_TAIL` (exit code 0, chain is
  resumable) rather than raising `UnicodeDecodeError`. Callers
  that grep exit codes see 0 remain 0 for the healthy + torn
  cases.

### New CLI verbs / flags

- `ract trace verify <run_id>`: verify the on-disk event chain.
  Warm sidecar by default; `--cold` re-verifies from GENESIS.
  Exit codes: 0 = VALID or TORN_TAIL; 1 = INVALID; 2 = TAMPERED;
  3 = no event log at path. `--json` emits the full
  `TraceVerifyResult` payload.
- `ract memory verify-consistency [repo_path]`: cross-index
  consistency check (module_06 addition). Exit codes: 0 =
  CONSISTENT; 1 = INCONSISTENT; 2 = UNAVAILABLE. `--no-disk-check`
  skips the missing-file probe; `--json` emits the full report.
  Requires a populated `.ract/memory/symbols.db` (run `ract memory
  init` first).
- `ract provenance verify --min-schema=N`: reject any sidecar
  whose `schema_version` is below N. Default off; passing
  `--min-schema=4` enables strict v4-only deployment.

### New event kinds

Consumers of the trace-event stream may see these additional
`kind` values in v0.5.2. All are additive; the LEGAL_EVENT_KINDS
frozenset admits every v0.5.1 kind plus the new set.

| Kind | Emitter | Payload highlights |
|---|---|---|
| `substrate.subagent.tree_kill_invoked` | module_03 | `pid`, `creation_time_ns`, `path` |
| `substrate.subagent.pid_reuse_detected` | module_03 | `stored_pid`, `stored_ctime`, `current_ctime` |
| `substrate.subagent.orphan_reaped` | module_03 | `count`, `pids` (capped 32) |
| `runtime.run_id.env_injected` | module_04 | `run_id`, `child_pid`, `source` |
| `runtime.run_id.env_rejected` | module_06 (m04 C-6 fold) | `reason` (≤80 chars), `child_pid`, `source` |
| `runtime.run_id.env_stripped_from_parent` | module_04 | `stripped_key`, `stripped_value_hash` |
| `runtime.run_id.orphan_generated` | module_04 | `synthetic_run_id`, `reason`, `child_pid` |
| `sidecar.header.written` | module_04 | `path`, `sidecar_type`, `schema_version`, `run_id` |
| `sidecar.header.missing_refused` | module_04 | `path`, `reason` |
| `sidecar.header.mismatch_refused` | module_04 | `path`, `header_run_id`, `expected_run_id` |

### New exception types

Direct API consumers may catch:

- `ract.core.rootknot.RootknotSchemaViolation`: v4-label without
  v4-fields (module_01).
- `ract.core.provenance.RootknotUnknownSidecarFormat`: unknown
  named sidecar `schema` (module_06 fold of module_01 Q3).
- `ract.runtime.RunIdFormatError`: supplied run_id failed the
  `^[A-Za-z0-9_-]{1,240}$` boundary regex. Note: the
  runtime's own `bootstrap_ambient_from_env` catches this and
  falls through to orphan-generate; the exception is exported for
  callers that want strict handling.

### New result types

- `ract.trace.verify.TraceVerifyResult`: the ONE frozen
  dataclass returned by every trace-log verify entry point.
  Closed `status: Literal["VALID","INVALID","TORN_TAIL",
  "TAMPERED"]`. `.is_valid` = chain is resumable (VALID or
  TORN_TAIL); `.is_healthy` = pristine (VALID only).
- `ract.memory.verify_consistency.IndexConsistencyReport`: frozen
  dataclass mirroring the TraceVerifyResult protocol shape.
  Closed `status: Literal["CONSISTENT","INCONSISTENT",
  "UNAVAILABLE"]`. Carries `inconsistencies: tuple[
  IndexInconsistency, ...]` for domain-specific detail.

### Migration steps (typical operator path)

1. Install the new release's wheel (RACT is not on PyPI yet; see the README Install section), or your preferred install mechanism.
2. Confirm the version bump: `ract --version` prints
   `RACT 0.5.2`.
3. (Optional) Regenerate cached memory indexes if you have not
   run them in a while: `ract memory init`.
4. (Optional) Sanity-check cross-index consistency:
   `ract memory verify-consistency`. A `CONSISTENT` result means
   the symbol and graph indexes cross-check cleanly (no orphan edges,
   no missing files); the semantic index is checked only when it is
   attached, which a normal run never does.
5. (Optional) Sanity-check any long-running trace logs:
   `ract trace verify <run_id>`, warms the incremental sidecar
   and returns `VALID` for a clean chain.

No configuration changes are required. Existing sandbox env
allowlists continue to be trusted (with the caveat that the
`.ract/sandbox_env.allowlist` trust-tier redesign is queued for
v0.6 -- see `docs/RACT_v0.6_BACKLOG.md`).

### Behavioral changes that MAY surface a WARN

These lines are the new defenses doing real work, not new bugs:

- `[ract] rejected RACT_RUN_ID env value ...; generating orphan`
  -- a parent process passed a `RACT_RUN_ID` env value that
  failed the boundary regex. The subagent falls through to
  synthetic-orphan generation (v0.5.1 behavior; v0.5.2 adds the
  format validation gate).
- `[ract] sidecar.header.missing_refused ...` -- a legacy
  headerless sidecar was refused in strict mode. Default mode
  falls through with a warn only.
- `[ract] substrate.subagent.pid_reuse_detected pid=... stored_ctime=...`
  -- a subprocess subagent was disposed AFTER its pid was reused
  by an unrelated process. The dispose refuses to signal the new
  tenant. If this fires on a healthy long-running system,
  investigate for PID pressure or process-table exhaustion.

### Rollback

`git checkout backup-v0.5.1-preHardening` restores the v0.5.1 tip
prior to module_01. `git checkout v0.5.1` restores the v0.5.1 tag
proper.

Both tags are locally created only; no push. See
`HANDSHAKE_PUSH_COMMANDS_v0.5.2.md` for the operator's push +
tag ceremony.
