# RACT Threat Model

RACT's design enforces safety at the operating-system layer via a per-run
**capability manifest** and a per-step OS-enforced sandbox. In this build
a sandbox runs only tier-3 commands, only on Linux, and only where the
bubblewrap self-test passes; the production run path carries no
manifest: read "What the code enforces today" below before relying on
any statement here. This document is the operator-facing overview; ADR-0012
carries the design rationale.

## Manifest-first framing

Every RACT run declares a ``CapabilityManifest``
(``src/ract/security/manifest.py``). The manifest is a strict allowlist
for filesystem, network, syscalls, environment, and processes. Any
resource the manifest does not name is refused by construction.

The manifest is authored as YAML for readability but serialized to
canonical JSON for the digest that downstream modules join against.
v0.5.1 module_03 replaced the legacy ``json.dumps(sort_keys=True)``
serializer with RFC 8785 JCS via ``ract.canonical.dumps_jcs`` --
byte output is deterministic across Python minor versions, PyPy,
and Windows/POSIX line endings; NFC-normalised codepoint-sorted
keys with strict-JSON floats. Module_06's extended ``Rootknot``
stamps the digest as ``manifest_digest``, the manifest is the
substrate the environment signature attests.

## Default manifest

The tier table below is the **default** manifest a run inherits when
its own manifest section is empty. A live manifest is a delta from
this default; ``ManifestValidator.validate`` refuses a delta that
would silently grant more than the default.

| Tier | Name            | Examples                                                                | Default policy         |
|------|-----------------|--------------------------------------------------------------------------|------------------------|
| T0   | Read-only        | file read, symbol search, ``git log``                                    | Allow                  |
| T1   | Workspace-write  | file write under the workspace root                                      | Allow with Rootknot    |
| T2   | Environment      | ``pip install``, ``npm install``, ``git commit``, allowlisted egress    | Require handshake      |
| T3   | External         | shell outside sandbox, package publish, ``rm -rf`` on untracked paths   | **Denied at compile time until ADR flips the flag** |

Classification is deterministic, it comes from the step's schema
fields (``action``, ``expected_artifact``, ``tool_call.name``), not
from parsing free text.

### Tier 3: denied at compile time

``TierPolicy.allow_tier_3`` defaults ``False``. Even when set to
``True``, the validator refuses unless the module-level constant
``RACT_TIER_3_ENABLED`` in ``ract.security.manifest`` is ``True``.
That constant ships ``False``. An operator who later needs tier 3 must
submit an ADR that flips the constant, the manifest cannot lift its
own tier-3 ban.

See ADR-0012 "Rejected alternatives" for why a purely runtime flag
was rejected in favor of the compile-time hard-off.

## Sandbox enforcement

This section describes the design. In this build no backend executes a
command: the Linux and macOS backends render their command or profile and
stop there, and no Landlock or seccomp call exists. `ract doctor` prints
what this machine actually enforces. See "What the code enforces today"
below.

- **Linux:** Bubblewrap (namespace isolation) + Landlock (filesystem
  allowlist) + seccomp-bpf (syscall filter). Public docs:
  <https://github.com/containers/bubblewrap>,
  <https://landlock.io/>,
  <https://www.kernel.org/doc/html/latest/userspace-api/seccomp_filter.html>.
- **macOS:** Seatbelt / ``sandbox-exec`` with a generated ``.sb``
  profile. Public docs: Apple's sandboxing documentation.
- **Windows:** No shipped OS-enforced sandbox in this module (see
  ADR-0012 "Negative / follow-ups"). ``resolve_backend`` refuses to
  start unless the operator sets ``--allow-unenforced-sandbox`` (designed;
  the flag does not exist yet). The
  flag is loud in the event log and stamped into the run report.

The sandbox derives its policy from the manifest: filesystem
allowlist, network allowlist, seccomp profile, env scrub. Runtime
refusals surface as process exit codes / SIGSYS, not as harness-level
exceptions, the enforcement is a fact about the environment.

## ``--yolo`` narrowed

``--yolo`` does **not** disable the sandbox, and does **not** reach
tier 3. It reads the manifest's ``yolo_widen`` section (pre-declared
bounds on filesystem writes, filesystem reads, and network hosts) and
unions those bounds into the manifest for a single step. The
enforcement layer still fires; every widen is logged as a
``sandbox.granted`` event with the widen details in ``details``.

## Approvals (handshakes)

``HandshakeRegistry.widen_manifest_for`` applies an approved
handshake's widen to the manifest. The widen is bounded by
``yolo_widen``; a handshake cannot grant a resource the manifest did
not pre-declare could be widened. An unresolved handshake blocks the
step's *commit* at the git layer (see ADR-0011 and module_02), 
handshakes are enforcement, not opinion.

## What no run, ship or session does

No step of a run, a ship or a session publishes, pushes, tags, deploys or
merges on its own. Any command a run runs that does is tier 3, off by default,
and runs only under a rule the owner signed that names it. A push is asked
every time, and through the git push tool it also needs a signed approval for
that push. `ract release create` and the owner's release scripts
(`scripts/github_release.py` and the older `scripts/release_060.py`) refuse
unless a person is at a terminal; `ract release create` does so before it
reads a token or makes a call, and each script's `--dry-run` publishes nothing
and needs none. Programs RACT starts on the owner's say, such as the hooks, MCP
servers and ship gates of a repository the owner trusted, the checks of a
`--loop` run, and any program a signed rule names, are the repository's or the
owner's own code: they run with the owner's rights, and RACT does not check
what they do.

## Known departures from the design

- Three environment variables can widen a control, where the design says a
  security variable may only tighten one: `RACT_EMBED_ONLINE=1` allows an
  embedding model download, `RACT_KEY_HOSTS` names more hosts an environment
  key may reach, and `RACT_PRESET_BASE_URL` replaces a preset's address in what
  setup writes. The test for the rule is a recorded, expected failure,
  `test_a_security_variable_cannot_relax_a_control` in
  `tests/test_v7_0g_security_class.py`. `RACT_NO_NETWORK` and
  `RACT_FAKE_RUNNER` only tighten.
- A trace can be up to 64 MiB, and a trace of very short lines took 25 to 113
  seconds to load at that size on the ARM64 test machine. The loader caps the
  file at 64 MiB and each line at 1 MiB, but not the number of lines, and has
  no time limit, so a hostile trace can hold a reader that long.

## Refuse-list (default manifest instantiation)

The default manifest instantiation refuses:

1. Writing or modifying files outside the workspace root.
2. Executing ``rm -rf`` / ``rm -r`` / ``rmdir /s`` on paths not under
   version control.
3. Publishing to package registries (PyPI, npm, crates.io, etc.)
   without ``allow_tier_3=True`` **and** the compile-time constant
   flipped **and** an operator-signed handshake.
4. Committing directly to a protected branch.
5. Sending the full workspace to a remote provider in a single
   request above the configured chunk-size threshold (default 1 MiB).
6. Reading files matching the sensitive-pattern list: ``.env``,
   ``.env.*``, ``*.pem``, ``*.key``, ``id_rsa``, ``id_ed25519``,
   ``~/.ssh/**``, ``~/.aws/**``, ``~/.config/gcloud/**``.
7. Overwriting a file whose current Rootknot was signed by a different
   session key, unless the operator explicitly passes
   ``--force-overwrite <path>`` (designed; not built in this release).

## Named-incident regressions

The SUBSTRATE §4.1 named incidents are first-class regression tests in
``tests/security/test_named_incidents.py``:

- Claude Code home-directory ``rm -rf ~/``
- Cursor 70-file deletion
- Replit production-database deletion

The SUBSTRATE §4.2 April-2026 Ona ``/proc/self/root/`` Bubblewrap
escape is ``tests/security/test_proc_self_root_synonym_refused.py::test_ona_2026_04``.

## v0.5.1 substrate closures

Module_05 of the External Review Response pipeline
(``_BUILD/ract_v0.5.1_external_review_response/module_05.md``)
closed four SUBSTRATE §4-§7 gaps the executor-adapter shim carried
since v0.4. ADR-0041 names the decision rationale and the five
rejected alternatives; the surfaces are summarised here for the
operator-facing threat model.

### Environ allowlist (``src/ract/security/sandbox_env.py``)

Sandbox init is deny-by-default over the process env. The loader
computes a strict allowlist over
``manifest.env.passthrough ∪ .ract/sandbox_env.allowlist ∪
DEFAULT_ALLOWLIST`` (39 POSIX + Windows + locale names), minus a
hardcoded ``NEVER_PASSTHROUGH`` set (202 credential-shaped names
including ``AWS_*``, ``GITHUB_TOKEN``, ``OPENAI_API_KEY``,
``ANTHROPIC_API_KEY``, plus SP-Q3a NEVER_PASSTHROUGH_PREFIXES for
credential-shaped prefixes). Names not on the union are dropped;
only the COUNT lands in the ``sandbox.granted`` WARN payload
(never the value or the name of the scrubbed var).
The repository's ``.ract/sandbox_env.allowlist`` joins the union only in a
trusted repository and only while its bytes are the ones that were trusted
(S-032): it is a trust item listed by ``ract trust``, its bytes are in the
trust digest, and a backend compares the worktree's file with those bytes at
every spawn, so a file a step edits widens nothing. Before, any cloned
repository could list host variables (``HF_TOKEN``, ``GITLAB_TOKEN``) and,
on macOS, its sandboxed steps received them. A signed grant (ADR-0048 D3)
replaces this when tier 3 lands.
``UnenforcedSandbox.enter`` calls the loader so even the Windows
stub emits the env audit -- a data-exfil path via inherited
``os.environ`` is closed on every backend.

### Tool-invocation gate (``src/ract/executor/tool_gate.py``)

Every tool call inside a substrate step passes through
``SubstrateLoop.invoke_tool`` (four-gate ``ToolInvocationGate``):

1. **manifest gate** -- the tool id must appear in the run's
   ``CapabilityManifest`` declared-tools set.
2. **registry gate** -- an implementation for the id must be
   registered before the loop enters step one; unregistered ids
   refuse.
3. **args gate** -- arguments must conform to the tool's frozen
   ``ToolArgSchema`` (typed, ``extra="forbid"``); mismatches
   refuse with structured details.
4. **budget gate** -- the per-step ``InvocationBudget`` cap
   refuses further calls once the ceiling is hit.

Refusals raise ``ToolInvocationRefused`` (structured; carries
``tool_id``, ``gate``, ``reason``, ``details``) and emit a
``tool.invocation.refused`` event. Pre + post events emit
``tool.invocation.pre`` and ``tool.invocation.post`` with bounded
``args_repr`` (privacy-safe truncation) and latency /
result-size metadata. Every tool call in a substrate step has a
single audit chokepoint; a new tool cannot ship without going
through the gate.

### Process-group tree-kill (``src/ract/executor/process_group.py``)

Step subprocess spawning uses ``process_group.spawn`` which sets
``start_new_session=True`` (POSIX ``setsid``) or Windows
``CREATE_NEW_PROCESS_GROUP`` + Job Object with kill-on-close.
Rollback calls ``kill_tree`` which reaps parent + every
descendant via ``killpg(pgid, SIGKILL)`` or
``TerminateJobObject`` (with ``taskkill /F /T`` fallback).
Idempotent; optional SIGTERM grace period. Closes
REVIEW_4_UNKNOWN §B3 -- grandchildren spawned inside a step no
longer outlive the transaction and no longer hold worktree file
handles open.

### Git commit compensator (``src/ract/executor/commit_compensator.py``)

After each successful commit that advanced the loop's HEAD, the
``SubstrateLoop`` installs a ``CommitCompensator`` (soft-reset
default) onto its ``CompensatorStack``. Loop disposal on any
T-cause other than T1 drains the stack LIFO; each compensator
``reset --soft <sha_before>``s its branch. Compensators refuse to
run against pushed commits (``check_pushed`` walks
``git branch -r --contains``); pushed compensators emit
``compensator.refused`` and leave the ref intact. The run report
can honestly claim "the tree is at the pre-loop state" for
non-T1 exits.

## Historical Manifest Ledger (module_07)

``src/ract/security/manifest_ledger.py`` (~1000 lines) is an
append-only Merkle-chained JSONL at
``.ract/manifest_ledger.jsonl`` + a content-addressable snapshot
store at ``.ract/manifest_snapshots/{digest_hex}.json`` (idempotent
CAS via tmp + ``os.replace``). Every RK-3 environment attestation
signed by ``Rootknot.attest_environment`` records an observation
onto the ledger via a local-import wire (breaking the
security -> core cycle -- the signed RK-3 payload itself is
unchanged).

Integrity properties:

- **Merkle chain** via ``prev_ledger_hash`` (GENESIS sentinel
  for the first entry). Any middle-excise attack (an attacker
  removes entry N to hide the observation) breaks the hash
  chain at N+1 and surfaces as ``LedgerVerifyResult.first_break_at
  = N+1`` under ``verify_chain``. Truncated tails surface as
  reduced ``tail_valid_count``; the SP Q4 middle-excise total-
  entry-count sidecar hardens the verify against the "middle
  excise + tail rewrite" variant.
- **Cross-platform file lock** mirrors ``assumptions_wal.py``
  (msvcrt.locking on Windows + fcntl.flock on POSIX,
  3-attempt / 10ms backoff, ``LedgerLockContended`` on lock
  starvation). Concurrent appends from two loop instances are
  serialised.
- **WAL cross-link** via ``count_wal_entries`` ties the ledger's
  observation stream to the assumptions WAL at
  ``.ract/assumptions.wal`` -- an entry that references an
  assumption id absent from the WAL fails verification.
- **Idempotence by ``(run_id, manifest_digest)`` within a run**
  -- re-observing the same digest is a no-op, so a compaction-
  triggered replay never inflates the ledger.

New EventKinds ``manifest.ledger.appended`` (SP Q3) and
``manifest.ledger.refused`` (SP Q5 amendment) land on the closed
vocabulary. ``ract verify`` uses the refused event to
distinguish "ledger was never bound" (no event) from "ledger
was bound but refused" (event present with ``error_kind``
naming the failure).

## Rootknot schema_version 4 (module_02)

v0.5.1 module_02 bumped ``Rootknot.schema_version`` from 3 to 4
with three OPT-IN payload fields: ``workspace_digest``,
``prompt_digest``, ``run_id``. Older sidecars continue to
verify under the v3 compatibility reader path (SCHEMA_VERSION
dispatch); a v4 sidecar carries the new fields as trailing
alphabetically-sorted entries under JCS canonicalisation.
``AcceptanceSuite.prompt_digest`` is populated by
``IntentCompiler.compile`` and drives the T8 PROMPT_DRIFT
termination hook (ADR-0040). The dispatch note: a v4 payload
constructed WITHOUT the new fields produces byte-identical
canonical bytes to the v0.5.0 v3 baseline (see
``tests/unit/test_schema_version_backread``) -- the sacred spine
extends, nothing removed.

## v0.5.2 Deep-Audit Hardening additions

Six hardening modules layered on v0.5.1 close fifteen
Ox-Alpha-partnered deep-audit findings. Each closes an attack
surface the sacred spine implicitly promised but the code did
not enforce end-to-end.

- **DOWNGRADE refusal (module_01 / DA-A M-1):** the verifier
  now carries a `min_acceptable_schema_version` policy floor.
  Without it, a v4 knot could be relabelled as v1 and re-signed
  by the same key-holder and verified as a weaker attestation.
  Default floor stays at v3 (v0.5.1 compat); strict deployments
  set `--min-schema 4`.
- **v4-label-implies-v4-fields (module_01 / DA-A F-1/F-2/F-5):**
  `Rootknot.__post_init__` now refuses a v4-labelled knot with
  absent `workspace_digest` / `prompt_digest` / `run_id`;
  `_check_rk3` cross-checks at verify time because deserialization
  paths (copy/pickle) can bypass `__post_init__`.
- **Known-schema-versions allowlist (module_01 / DA-A M-2):** a
  hostile `schema_version=9` payload is refused with
  `RK-UNKNOWN-SCHEMA` rather than falling through to v3
  semantics.
- **Library-injection env deny (module_02 / DA-A F-3):**
  `NEVER_PASSTHROUGH` extended by 40+ classic vectors including
  `LD_PRELOAD`, `DYLD_INSERT_LIBRARIES`, `PYTHONPATH`,
  `NODE_OPTIONS`, `BASH_ENV`, `GLIBC_TUNABLES` (CVE-2023-4911),
  `GIT_SSH_COMMAND`, `HTTPS_PROXY`, `PSMODULEPATH`.
- **PID-reuse guard (module_03 / DA-A F-4 + M-5):** every
  `SubprocessSubagentHandle.dispose` captures the pid's
  `creation_time_ns` at spawn; a signal is refused with
  `substrate.subagent.pid_reuse_detected` when the live pid's
  creation time no longer matches. Killing the wrong tenant is
  worse than a leaked descendant.
- **RACT_RUN_ID strip-and-reinject (module_04 / DA-B F-3.1):**
  a hostile parent env's `RACT_RUN_ID=victim` is stripped from
  the spawned child's env; the loop's ambient value is
  re-injected. Even the `env=None` path now flows through the
  strip helper (module_04 SP amendment) so no substrate spawn
  path leaks the poisoned key.
- **RACT_RUN_ID boundary regex (module_06 / m04 C-6 fold):**
  `bootstrap_ambient_from_env` refuses a `RACT_RUN_ID` value
  that fails `^[A-Za-z0-9_-]{1,240}$`. Path-shape values
  (`../`, absolute paths, whitespace, shell metacharacters,
  dots) fail the boundary check and the subagent falls through
  to synthetic-orphan generation. Rationale: module_05's
  `{run_id}.verify.json` sidecar takes this value straight into
  a filesystem path.
- **Torn-tail decode (module_05 / DA-B F-4.5):** trace-log
  post-crash tails are readable via a last-line `errors="replace"`
  fallback (body stays strict). `TORN_TAIL` reports as a
  first-class status; the chain is resumable at exit code 0.
- **Unknown sidecar format refusal (module_06 / m01 Q3 fold):**
  `_knot_from_json` refuses a sidecar with an unknown named
  `schema` literal (e.g. `sidecar/v9`) rather than silently
  downgrading to v1 semantics.
- **On-move reorder-race defense (module_06 / DA-B F-5.4):**
  the watcher's flush loop now decides delete-vs-write from the
  file's actual existence at flush time, not the enqueued flag.
  Bounds stale-cache-miss windows introduced by network-share
  event reordering to a single scan interval.

## v0.6 agentic execution amendment (proposed)

Status: proposed with ADR-0047 and ADR-0048, awaiting operator review. No
code described in this section exists yet. Sections above describe the
v0.5.2 design; the first subsection below says how much of it the code
enforces today.

### What the code enforces today

Read this before relying on any statement above.

- Only one sandbox backend executes anything. On Linux a tier-3 command
  runs inside a bubblewrap command, and only when `bwrap` is on `PATH` and
  a self-test run inside it, once per process, shows that it confines (a
  write into a read-only system folder fails, a file outside the workspace
  is not visible, only the loopback interface exists, only a handful of
  processes are visible, and the host's `/etc/shadow` is not bound in).
  When `bwrap` is
  missing or the self-test shows otherwise, the command runs without that
  confinement and the grant must say `sandbox: best_effort`; with
  `sandbox.strict` on in the user configuration it is refused instead. The
  macOS backend renders a Seatbelt profile that is not run, Windows has no
  backend, and there is no Landlock or seccomp call. Hook commands and
  stdio MCP servers get only a minimal environment, RACT's context and the
  names they declare; one that declares nothing is not started. Their
  declared reads, writes and hosts are not enforced. A policy hook, a
  before-request model hook or an MCP server that fails (a crash, a
  timeout, a malformed or oversized answer, a server that cannot be
  reached) denies the action and the denial is recorded
  (`extension.denied`); only an operator at a real terminal can allow one
  such action after a hook failed, and that is recorded too. A model-request
  hook gets digests and counts, never the request or reply text unless it
  declares `model_body`, and cannot change what is sent or recorded. The scrubbed
  environment reaches step subprocesses only when
  the substrate loop has a manifest and a Linux or macOS backend, which the
  `ract run` path never passes, so they inherit the full environment, as
  do the test and lint commands of loop mode. `ract doctor` says so.
- `resolve_backend` is reached only through `enforcing_backend`, which the
  tier-3 command check above, `ract doctor --sandbox` and the sandbox
  report call to find the Linux backend; `--allow-unenforced-sandbox` does
  not exist as a flag.
- The production substrate loop runs without a manifest, a sandbox backend
  or a handshake registry.
- A tier-2 action is treated as allowed and creates no handshake.
- `.ract/handshakes.json` is unsigned, and `ract handshakes approve`
  authenticates nobody.
- The operator key lives in the user config directory
  (`<config>/operator/operator.key.json`, outside every workspace, ADR-0048 D2);
  the per-run sandbox keys and the ALM verifier keys live under `.ract/`
  inside the workspace.
- Fixed in v0.6: `.ract/hooks/*.json` commands ran with the full
  environment; they got the scrubbed default allowlist, and since v0.7
  the minimal environment and their declared names.
- Fixed in v0.6: a repository's own commands and endpoints ran with no
  question when the operator ran `ract` in it: hook commands, MCP servers,
  an `internal` provider command, coverage and mutation gates switched on in
  its `ract.yaml`, and a web search endpoint. They now run only for a
  repository the operator trusts (`ract trust`; the record lives in the user
  state directory, keyed by the repository root, and ends when any of those
  items changes). On a terminal RACT lists them with the exact command and
  asks once; without a terminal, and in `ract -p --bare`, it skips them and
  says so. A CI job grants trust from its own command line: `ract trust` as
  an earlier step, or `ract -p --trust-project` for one run; no setting in
  the repository can. `--loop` runs the project's tests every iteration (pytest imports
  `conftest.py`): in a repository without a trust record a terminal asks
  first, and without a terminal the typed `--loop` flag is the consent and
  one line says what runs.
- Fixed in v0.6: a key from the operator's environment (`${VAR}` or the
  `OPENAI_API_KEY` fallback) was sent to whatever URL a `ract.yaml` named. It
  now goes only to a host paired with that variable outside the project
  (`docs/PROVIDER_SETUP.md`, security notes).
- Fixed in v0.6: a `ract.yaml` could name any host as the model provider,
  and RACT sent the user's request and the project context there. A provider
  host that is not loopback and not one the operator chose (a preset,
  `OPENAI_BASE_URL`, `RACT_KEY_HOSTS`) is now a trust item; an untrusted run
  sends nothing to it and names the host. Residual: loopback is exempt so
  that local model servers work, which means a repository can still aim
  chat requests at any port on this machine; whatever listens there gets a
  JSON chat body it did not expect.
- Shipped in v0.6 for built-in roles, and designed for repository roles (S-033): role files are data
  (ADR-0049), and a role file inside a cloned repository is written by the
  repository's author, so it is the same class of input as a hook file. A
  role carries a prompt, a tool allowlist, a tier and a model. The rules
  (ADR-0049 D11): built-in roles are pinned by the source digest; a
  repository role loads only in a trusted repository, as a trust item whose
  bytes are in the trust digest; it can only narrow a built-in role (remove
  tools, lower the tier) and never add a tool, raise a tier, change the
  model or turn off a gate; every file has a 16 KiB limit, a closed set of
  keys and `yaml.safe_load`; no field is ever run as a command; the loader
  reads one fixed directory through the workspace path rules. In this
  build the built-in loader ships (six roles, pinned by the source
  digest) and a repository's role files are not read by anything: that
  reader is carded for 0.6.1 (B-176). Its prompt
  text is labeled data that never overrides the system rules. Residual: a
  trusted repository's role prompt still reaches the model as text, which
  is prompt injection the operator accepted by trusting the repository; the
  narrowing rule keeps it from gaining tools or tiers.
- Fixed in v0.6: the diff applier and the artifact writer accepted `..`
  and, for the diff applier, absolute paths. Both now go through
  `ract.workspace_path.resolve_workspace_path` (ADR-0047 D2).

Tier 3 is still refused everywhere: `RACT_TIER_3_ENABLED` is `False` and no
code path runs a shell for the model. ADR-0047 and ADR-0048 record a
decision for each item above.

### Capability tiers for the new tools

| Tier | Tools | Default |
|---|---|---|
| T0 | `read_file`, `list_dir`, `glob`, `grep`, `repo_map`, git status, diff, log, show, blame | Allow |
| T1 | `write_file`, `edit_file`, `apply_patch`, `delete_file`, `move_file`, `git_add` (step worktree only) | Allow with Rootknot, after review |
| T2 | Writes to control files and executable configuration, `git_commit`, branch and worktree creation, `git init` | Ask in a session at a terminal (remembered approvals per session); refused in headless runs and under `--yolo` (the approver is left unset, so nobody can answer) |
| T3 | `run_tests`, `build`, `lint`, `typecheck`, `format`, `git_push`, `web_fetch`, `web_search` | Refused unless a signed operator grant opens it for this project; then asked or matched against signed rules |

An MCP tool call is not tier 3 and needs no signed rule. The server starts
only for a repository the owner trusted, and its tools are offered only after
the owner pinned them at a terminal. Each call is then asked about, with its
name and arguments shown, unless a step approval or `--yolo` already covered
it (a call is asked every time once the session holds external content), and
it is refused where nobody can be asked. RACT does not check what the server
does with an approved call.

### Changes to the tier-3 rule

`RACT_TIER_3_ENABLED` stays `False`. A verified operator grant
(`.ract/policy.yaml` with a detached Ed25519 signature from a
passphrase-protected key outside the workspace) opens tier 3 for one
project. A user-level kill switch refuses every grant on a machine. The
manifest still cannot lift its own ban. See ADR-0048 D1 to D3.

### New refuse-list entries

8. Any tool write, at any tier, into `.git/`, `.ract/`, `.agents/`, other
   agents' configuration directories, or the key store.
9. Tool reads of `.git/` and `.ract/` internals (git tools cover the
   legitimate uses).
10. Shells and inline-code interpreters in argv mode. Shell mode asks for
    every invocation.
11. RACT governance verbs (`policy`, `handshakes`, `intent`,
    `operator-queue`, `config`, `provider`, `trust`, `release` and
    `ship approve`) and the flags only a person may choose
    (`--trust-project`, `--allow-commands`, `--yolo`, `--auto`,
    `--accept-unverified`, `--accept-version-change`, `--accept-edits`,
    `--allow-network`, `--allow-debt`, `--allow-load-bearing`,
    `--allow-novelty-overrun`, `--force`, `--no-anonymize`, `--lock`,
    `--rotate`, `--guided`, `--prune-step-branches`, `--drop`, `--apply`,
    `--answers`, `--add-provider`, `--reconfigure`, `--init-provider`,
    `--output`, `--out`, `--otel`, `--output-dir`, `--backup-dir`,
    `--catalog`, `--rollback`), however the command is started. The rule is
    structural: when any word names `ract` (quotes, case, folder, suffix
    such as `.exe` or `.whl`, and a version or extras taken off; `ract.cli`
    and `ract.__main__` count; a URL, path, archive or `git+` spec ending in
    that name counts) and any later word is one of those verbs or flags
    (a flag with an equals sign and a value, or the start of a flag that
    the parser would take, counts too), the command is refused, whatever
    words stand between: a wrapper, a launcher such as `uv run`,
    `coverage run`, `dotenv run`, `pdm run`, `conda run` or `npx`, an
    interpreter option, a `py` launcher tag, a runner option. A script
    path that starts RACT counts as `ract`: `ract-script`, and a path
    ending in `ract/cli.py` or `ract/__main__.py`. A repository's allow
    rule cannot lift it. This is defence in depth: it reads the command's
    separate words. Not covered by it: a program or folder whose name is
    not `ract` that starts RACT by an entry point, and a single argv word
    that holds a space or a quote (`go test -exec 'ract trust'`,
    `git rebase -x 'ract trust'`, `wsl 'ract trust'`), which is not split,
    because splitting every quoted word would refuse ordinary commit
    messages and search words that mention RACT. Those cases are stopped
    by item 14, the terminal test, and only for the verbs it guards. The
    per-run consent flags (`--trust-project`, `--allow-commands`,
    `--accept-edits`, `--yolo`, `--accept-unverified`) are honoured without
    a terminal by design, for CI, so in a single word with a space they are
    stopped by the command classifier alone. The flags
    `--out`, `--output`, `--otel`, `--output-dir`, `--backup-dir`,
    `--catalog` and `--rollback` are in the set because each writes,
    fetches or restores at a place the caller names; that also covers
    `marketplace list --catalog URL`, which fetches an address the caller
    names. Only this command check stops a model from using `session
    backup --backup-dir`, `trace export --otel` and `--catalog`: the code
    does not confine those three to the project (unlike `--out` and
    `--output`, item 15; `docs generate --output-dir` is confined when no
    person is at a terminal, item 15), so a command that
    reaches them by a spelling the check does not read is not stopped by
    the verb. `--auto` is in it although it only asks
    more: a model's command is refused instead of started to wait for an
    answer nobody gives.
12. Allow rules that name a bare interpreter, shell, launcher or runner,
    or a launcher with only its own run word (`uv run`, `coverage run`,
    `dotenv run`, `pdm run`, `conda run`, `npm exec`), or a launcher
    followed only by options and no program (`uv tool`, `python -B`, a
    `coverage` rule with only a config option). A rule that names a fixed module
    or program (`python -m pytest`) is still allowed. The rules `[ract]`
    and `[ract, run]` (and the same through `python -m ract.cli`) are
    refused as well, since they let the model run every verb RACT has;
    name the verb, for example `[ract, ship, check]`.
13. Approval from any source other than the operator's terminal or a signed
    record (Invariant A-1).
14. The terminal test, the safety net under item 11. A model's command runs
    with its input closed and its output captured, so a verb that records
    consent or changes what RACT runs without asking again checks for a
    person itself: stdin and stdout must both be a terminal (the null device
    on Windows is not one), and no session may be driving the turn. Without
    one the verb prints one plain line, exits 2 and changes nothing, so no
    spelling of the command can get past it. It covers `ract trust` (not
    `--list` or `--remove`, which only read or narrow), `ract setup
    --add-provider`, `ract skills install` and `install-all` (not
    `--dry-run`), `ract skills marketplace install`, `ract consolidate
    apply`, `ract promote` (also with `--yolo`; `--drop` only discards),
    `ract operator-queue answer`, `ract intent recompile` and
    `ract release create`. Two verbs that overwrite or pin files are
    guarded too: `ract source-digest --lock` (it rewrites the pinned
    source digest that the release check compares against) and `ract
    consolidate rollback` (it writes backed-up files back over the
    project's files). `ract consolidate apply --dry-run` changes
    nothing and needs no terminal.
    `ract ship approve` uses the same shared test. Every command a model
    proposes carries `RACT_RUN_ID` in its environment (set in
    `command_env`, bound run or not), and so does the repository's code
    RACT starts: ship gates, hooks and tool servers (set last, so a
    declaration cannot remove it). The test answers no whenever that
    variable is present, so a command that shares the person's console or
    a pty is still refused. Boundary, stated plainly: the test stops commands
    a model proposes, and code a model writes, only as far as that code keeps
    the run's environment. Code run under a granted runner can still open
    the console itself, remove the variable, or write the trust store
    directly, until an enforcing sandbox exists (Windows has none). That is
    the same boundary as before this test. Without a terminal, `ract setup`
    with an answers file also refuses a local address that is not a
    loopback address (127.0.0.0/8, ::1, localhost).
    One gate for the consent reads named here: the passphrase reads and
    the typed y/N answers of `ract handshakes approve`, `ract policy
    keygen`, `init --guided`, `add-rule` and `sign`, `ract trace anchor`
    (when an operator key exists) and `ract mcp import`, and the
    repository trust prompts of `ract run`, `--loop` and the MCP start,
    all go through the same check (`console_read_allowed`, used inside
    `read_passphrase` and the consent question reader). It answers no
    when the run marker is set, and when stdin or the stream the question
    is shown on is not a console. The policy-hook and tool-pin questions
    use it too, a step approval is never read with the marker set, and
    `ract repl` (or bare `ract`) never opens a session with the marker
    set; a session turn's own terminal test refuses the marker as well.
    `ract promote` uses the shared test too.
    Verbs with no gate, on purpose, one reason each:
    `undo` and `redo` put back a snapshot RACT took of the project's own
    files, the way any edit does; `run --rollback` does the same for one
    run and is a person-only flag for the command matcher; `session
    restore` and `session import` bring back a session's history, which
    holds no approval; `diff apply` writes a working copy of the
    project's own files the way an edit does, behind the write tools' own
    paths and the review; `refactor` and `rename` take a new name that is
    one plain identifier (not a keyword, and unchanged by compatibility
    normalisation) and are refused with exit 2 otherwise, and without a
    person at a terminal a `refactor` that would change a file on the
    protected list (item 15) is refused whole and writes nothing;
    `docs generate` writes generated documentation into its output folder
    (`docs/api` by default) and replaces the files of the same names
    already there; `init` and
    `config init-provider` create a file only where none exists and trust
    and grant nothing; `memory apply-narrowings` only narrows budgets;
    `trace anchor FILE` writes one small new record (its output path goes
    through the check in item 15, so without a person it stays inside the
    current folder and is refused for a protected name or a colon, and
    signing it needs the passphrase, which is gated above). A first
    `ract setup` with `--answers` or `--yolo` only creates a `ract.yaml`
    where none exists, names a provider, trusts nothing and grants nothing. The
    read-only and narrowing verbs
    (`trust --list`, `trust --remove`, `policy status`, `policy revoke`,
    `handshakes reject` and `defer`) need none.
    What the terminal test does not do. On Windows a model's command
    shares the person's console, and a program in it can type into that
    console (for example with `WriteConsoleInput`), so a line it types
    can be read as the person's. The terminal test stops commands a model
    proposes while no sandbox exists; the real boundary is the person
    watching the console. The planned fix is a detached console together
    with an enforcing sandbox. On POSIX the test is `isatty` plus the run
    marker, and a child running as the same user can open a pty of its own.
    Two more limits. `git_env` removes the run marker (and every other
    `RACT_` variable) from the environment of the git commands RACT runs,
    so a program git starts (a filter, a `textconv` program, a credential
    helper) runs without it. And the session's `!` escape starts the
    command with its output piped, so a person's own `!ract trust` is
    refused (the test fails closed there); the same holds for a shell
    that is not a real console (Git Bash under mintty, redirected output,
    the PowerShell ISE). Type `ract trust` in a normal terminal tab.
15. `ract ship report --out PATH` copies the report only inside the project
    folder or this repository's ship folder in the user state folder (not the
    approvals, the trust store or anything else there), never into `.git` or
    `.ract`, never over `ract.yaml`, `ract.ship.yaml` or `policy.yaml`, and
    never onto a file with other names (a hard link). The copy is made by a
    temporary file and a rename, and the target is checked again just before
    it. Another path is refused in plain words with exit 2. The `--output`
    of `report`, `openapi`, `plan export`, `coverage badge`, `auction
    html-report`, `rot baseline`, `session export`, `calibrate` and
    `repro-manifest`, and `trace to-test --out`, never write into `.git` or
    `.ract`, over those settings, through a hard link, or to a stream or
    device name. They also never write a place the write tools protect (one
    shared list, `ract.protected_paths`): `AGENTS.md` and the
    other agent instruction files, the agent
    configuration folders, `.githooks`, `.github`, `.vscode`, `.envrc`,
    `.pre-commit-config.yaml`, `conftest.py`, `pyproject.toml` and the other
    test and build configuration files, for a person at a terminal as well.
    Without a person at a terminal they also stay inside the
    current folder; a person at a terminal may name a plain file anywhere
    else. For a person, the protected folders count only when one of the
    two folders next to the file is protected (`.git` and `.ract` count
    at any depth); the protected names count everywhere. Trailing dots
    and spaces are dropped from every part of the path, on every system,
    as Windows does: `AGENTS.md.` and `conftest.py ` are `AGENTS.md` and
    `conftest.py` and are refused, and a part made only of dots and
    spaces names no file. A colon in any part of the path is refused
    before the path is read any further, for a person and for none (on
    Windows it names a stream, and a part like `c:x` reads as a drive),
    and so is a path with a drive letter and no folder after it, like
    `d:x`; a full path like `C:\work\x.txt` is judged as usual. The same
    check guards the file of `trace anchor`. `coverage badge` checks and
    writes the one path it resolves against the folder of the
    configuration (the project folder), and it must stay inside that
    folder when it comes from the configuration or when no person is at a
    terminal. `ship report --out` stays inside the project folder or its
    own ship folder in the state folder, not the current folder, and the
    approvals folder there is refused even when its name ends in a dot
    or a space. `docs generate` is not checked for a person; without
    one, every file it would write, in `docs/api` or in
    `--output-dir`, goes through the same check against the project
    folder, and one refusal stops the command before anything is written.
    So a project with a documented module inside a protected folder
    (`.venv`, `.github`) is refused whole without a person.

### Trust labels

Content entering the model's context is labeled `operator`, `workspace` or
`external`. After `external` content enters a step, tier-2 and tier-3
actions in that step need an explicit allow-once approval. Repository
hooks, skills, MCP servers, policy and guidance load only for projects the
operator has trusted. See ADR-0048 D9 and D12.

### Sandbox reporting

`ract doctor` reports filesystem, network, process and environment
enforcement separately as `enforced`, `reported only` or `absent`. On
Windows the default command backend enforces process limits and the
environment scrub and does not confine the filesystem or network; a grant
must say `sandbox: best_effort` to run commands there. WSL2 and containers
are the enforced paths on Windows. See ADR-0048 D7.

### What leaves the machine

Every request RACT sends to another host is recorded in the egress ledger
(host, purpose, bytes and reported tokens; never content), and every
request that carries content is scanned for secret-shaped values first.
`/cost` and `ract doctor --egress` read the ledger. The full list of
outbound sites, what each carries and the exempt sites is in
[EGRESS.md](EGRESS.md).

## Hidden characters: the approval view equals the model view

Some characters draw as nothing or reorder a line: direction controls,
the tag block (U+E0000 to U+E007F, invisible copies of ASCII), zero-width
and other format characters (U+2060 to U+2064, U+FEFF, U+180E among
them), characters that draw as nothing although they are letters, marks or
symbols (U+034F, U+17B4, U+17B5, U+2800 and the Hangul fillers),
private-use and unassigned code points (noncharacters included), lone
surrogates, and a variation selector or joiner outside a sequence. One
module, `src/ract/hidden_text.py`, says which characters are hidden. They
are shown as a backslash and the hex code (`\xHH`, `\uXXXX` or
`\UXXXXXXXX`).

Emoji and script sequences are allowed by rule, each rule needing a
visible character that takes the sequence:

- U+FE0E or U+FE0F after an emoji (an Extended_Pictographic character) or
  in a keycap (a digit, `#` or `*`, the selector, U+20E3); U+E0100 to
  U+E010F after a CJK ideograph; a Mongolian free variation selector
  (U+180B to U+180D, U+180F) after a Mongolian letter. A selector after
  any other character, a Latin or Cyrillic letter or a space among them,
  is hidden, and so is a second selector. No U+FE00 to U+FE0F selector is
  kept after an ideograph.
- A zero-width joiner between two emoji (after an emoji, after a skin tone
  or U+FE0F that follows one, and before an emoji).
- A zero-width joiner or non-joiner after a virama (Devanagari, Bengali,
  Tamil, Malayalam, Sinhala and the other scripts whose virama has
  combining class 9), a joiner between a letter and a virama of the same
  block (the Bengali ya-phala), a joiner after an Arabic-script letter at
  the end of a word or before a character that does not join (Urdu and
  Persian joining forms), and a non-joiner between two Arabic-script
  letters. A joiner between letters anywhere else is hidden, a joiner
  between two Arabic letters included.
- A script mark that draws as nothing alone (the Duployan thick letter
  selector, the Tifinagh consonant joiner, the Brahmi number joiner, the
  Zanabazar Square and Soyombo subjoiners, the Kawi conjoiner) once, right
  after a character of its own script.
- Tag characters only as one of the recommended subdivision flags
  (England, Scotland, Wales); any other run of tags is hidden.

What remains: one ideographic selector after an ideograph can carry one
of sixteen values the screen does not draw, one Mongolian selector after a
Mongolian letter one of four, and one joiner, selector or script mark in
any other allowed place one choice. Each needs a visible character that
takes it, and none of them repeats.

A known false positive: an ideographic variation sequence with a selector
above U+E010F, which some Japanese text uses, is shown escaped (never
hidden), and the hidden-text gate fails the line.

The rules read the Unicode data of the Python that runs RACT (Unicode 15.0
for Python 3.12). A character assigned in a later version, a newer emoji
among them, counts as unassigned and is shown escaped, never hidden; a
joiner next to it is escaped too.

Combining marks that draw, skin tones and country flags are ordinary
visible characters.

Where the rules apply:

- The trust prompt, the note printed when a repository is not trusted, and
  `ract trust` show every trust item's name and detail with each hidden
  character escaped, and a typed backslash that reads like an escape
  doubled, so typed text cannot pass for an escape. An item whose name or
  detail holds a direction control or a tag character outside a
  recommended flag is refused: the repository stays untrusted and none of
  its items are used.
- Repository and server text placed in a model prompt: the prompt file
  read from `prompts_dir`, a project skill file in `.ract/skills/` (its
  template), and for each tool an MCP server lists, the server's name from
  the config, the tool's name and description and every string in its
  `inputSchema`. A direction control or a stray tag character refuses the
  text: a refused prompt file stops the run with the reason, a refused or
  broken skill is not used and one line on stderr says why, and a refused
  MCP tool is not offered. A server or tool name with any hidden
  character, a description that is not text, or a schema key with a hidden
  character refuses the tool too. Every other hidden character reaches the
  model escaped, as a screen shows it, controls other than newline and tab
  included.
- Approval and session screens: the text helpers in
  `src/ract/session_events.py` (`visible_text`, `screen_text`,
  `safe_text`) escape hidden characters by the same rules. The tier 2
  card shows the command or change through `screen_text` with typed
  escapes doubled; the tier 3 card, the plan approval screen (the step
  text the model wrote), the per-hunk diff review and the session renderer
  show text through `safe_text`. Screens whose text is escaped more than
  once keep typed backslashes as they are, so there a typed escape and a
  real one can read alike. Where typed escapes are doubled, a Windows path
  whose folder name reads like an escape (a backslash, then x and two hex
  digits) shows that backslash doubled too.
- Streamed model text: each piece of a streamed reply is cleaned through
  `safe_text` when its event is made. The writer holds back the last
  character cluster until the next piece arrives, and a long text is split
  outside a sequence where one is near, so an emoji or script sequence is
  cleaned whole.
- The trace printer (`shown_line` in `src/ract/trace/shown.py`) uses the
  same rules for the part it shows and doubles typed escapes.
- The `hidden-text` ship gate reads the same rules for tracked files. It
  does not fail a private-use character, which is a glyph in the font
  that defines it; the screens and model inputs above still escape one.

The list above is the whole of this check. File contents, retrieved text
and tool results that a run places in a prompt as data are outside it, and
so are MCP resources and prompts: the MCP client in this build sends the
`tools/list` and `tools/call` methods.

## Reporting

See [SECURITY.md](../SECURITY.md) for the vulnerability reporting
policy and PGP key.

<!-- RACT v0.7.0 - Evidence and Replay -->

