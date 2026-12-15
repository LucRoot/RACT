# ADR-0052: Ship gates, the evidence report and the approval record

## Status

Accepted, 2026-11-06, option A of D5 (the operator's ruling of 2026-11-06). The built-in gate ids were added under D2 on 2026-11-08 as an editorial clarification from the v0.7 specification (WP6). Proposed 2026-11-04 (v0.7 WP6). The open questions below were answered with their defaults, and `--public-key <file>` (question 4) is an approved flag. It answers the v0.7 specification's question Q5 as amended by the operator's ruling (signing exists in 0.6.0, so this ADR decides what is signed).

## Context

A developer who is about to ship asks two questions RACT cannot answer today: "did the checks I rely on run on this exact commit?" and "did a person look at the result and say yes?". The v0.7 plan adds `ract ship check` (declared gates in a fixed order), `ract ship report` (the evidence), `ract ship approve` (a person's yes) and `ract ship verify` (does the evidence hold, and is there a yes).

Three facts shape the design:

- The gates are named in a manifest that lives in the repository. A cloned repository is hostile input: its manifest can name any command. This is the class of S-025.
- RACT already has the pieces: the workspace-reader rules (a checked file name, a size cap checked before parsing, `safe_load`, a closed key set; the playbook loader is the model), the trust store with item kinds (`hook`, `mcp`, `command`, `network` today), the unattended refusal of untrusted items without `--trust-project`, the operator key (encrypted, its passphrase typed at a terminal, the signer of grants), and the outbound secret patterns of S-022.
- A passed check is easy to read as "safe". The report must say what ran and must never claim more.

## Decision

### D1. The manifest is hostile input and a trust item

`ract.ship.yaml` at the project root is read with the workspace-reader rules: the exact file name, at most 64 KiB checked before parsing, one YAML mapping through `safe_load`, a closed key set at every level (an unknown or missing key is refused and named). Its digest is a trust item of a new kind, `ship`. It is untrusted until `ract trust`; a change to it makes it untrusted again; an unattended run refuses it without `--trust-project`. The manifest names gates; it never names a shell string.

### D2. Gates, phases and what a pass means

Each gate has `id`, `phase`, `kind` (`builtin`, `adapter`, `command`) and `blocking`. Phases run in a fixed order: static, dependencies, secrets, actions, hooks, build, test, provenance, artifact; inside a phase, manifest order. Each gate ends in one word: `pass`, `fail`, `warn` or `not_run`.

- **pass** means the gate ran and found nothing it looks for. A pass is never inferred: a gate that could not run (tool missing, network refused) is `not_run`.
- **A blocking `not_run` fails the check**, exactly like a blocking `fail`.
- A `command` gate is an argv list, run in the project folder with the scrubbed environment of S-003, a timeout and a 1 MiB output cap. It runs under the operator's authority because the operator typed `ract ship check`, and only with `--allow-commands`. That flag stays required in v0.7; a later ADR may replace it with a named policy, and until one is accepted nothing removes it. A headless check runs command gates only with both `--trust-project` and `--allow-commands`, and its report records that commands ran with no person present. No model turn can start a ship check, and there is no `/ship` in a session.

### Built-in gate ids

The closed list of `builtin` gates, from the v0.7 specification (WP6). Ids are lowercase with hyphens.

| Id | Card | What it checks |
|---|---|---|
| `workflow-pins` | V7-22 | Every `uses:` in `.github/workflows` is pinned to a 40-character commit, or a local path, or a digest. |
| `lockfile` | V7-22 | A lockfile exists for each manifest found, with consistency checks only where an ecosystem tool offers an offline one, through an adapter. |
| `hidden-text` | V7-22 | Bidirectional controls, zero-width characters and control characters in tracked text, plus a short list of instruction-like phrases aimed at agents, labeled heuristic. "Zero-width characters" covers every invisible format character: Unicode categories Cf, Zl and Zp (tag characters, soft hyphen, invisible math), the Hangul fillers, and joiners or variation selectors outside an emoji or script sequence. |
| `secrets` | V7-23 | The secret patterns (S-022) over tracked files, reporting path, line and pattern id, never the value. |
| `trust-inventory` | V7-23 | Hooks, MCP servers, provider commands and network items listed. |
| `provenance` | V7-23 | `ract provenance verify` over files RACT wrote: invalid fails, unsigned warns. |
| `unverified` | V7-23 | No unpromoted sketch changes. |
| `coverage` | V7-23 | The existing coverage gate, when configured. |
| `mutation` | V7-23 | The existing mutation gate, when configured. |

A clean tree is not a gate: `ract ship approve` refuses a dirty tree (D5).

### D3. Exit codes

| Code | `ract ship check` | `ract ship verify` |
|---|---|---|
| 0 | every blocking gate passed | the report's digest holds, the report itself shows every blocking gate passed, its commit is the one checked, and (with `--require-approval`) a signed approval of that `report_digest` verifies against the operator's public key |
| 1 | a blocking gate failed or did not run | the digest, the commit or a signature does not hold, or the report shows a blocking gate that failed or did not run |
| 2 | the manifest is invalid or untrusted, or the usage is wrong | the report or approval file is unreadable or the usage is wrong |
| 3 | not used | `--require-approval` and no approval verifies: none exists, or the only one is unsigned |

### D4. The report

`ract ship report` writes `ract.ship/1`: the commit and whether the tree is dirty, the RACT version and source digest, the manifest digest, each gate's result and duration, the findings (`ract.finding/1`), tool versions, network use per gate, the offline flag, artifact hashes, the time, and `report_digest` (SHA-256 over the canonical report without that field). It is written to the user state folder (`<state>/ship/<repository key>/`) and, with `--out`, to a path the operator names; nothing is written into the workspace otherwise. Findings are parsed through a closed schema; a finding's evidence is a path and line or a digest, never a secret value. Every report ends with one of two fixed sentences. A report whose blocking gates all passed: "These checks passed. This is a record of the checks listed, not a security audit." Any other report: "These checks did not all pass. This is a record of the checks listed, not a security audit." A report never says "passed" when a blocking gate failed or did not run.

### D5. What is signed (the R7 decision)

**Recommendation: the report is unsigned and identified by its digest; the approval is the signed object.**

- The report carries `report_digest` and `signature: unsigned`. Anyone can recompute the digest; signing the report would only prove which machine ran the checks, which the report already states.
- `ract ship approve <report>` is terminal-only. It shows the summary and the gate list, asks for a reason, and writes `ract.ship.approval/1`: `report_digest`, the commit, the reason, the time, the key id, and a signature by the **operator key** through the existing signing path (the passphrase typed at a terminal, never an environment variable). With no operator key the record is written with `signature: unsigned` and says so. **An unsigned approval is a note, never proof: `ract ship verify --require-approval` does not accept it** (exit 3, "approval unsigned"), because any process that can write a file could write one. Approvals are read from the user state folder (`<state>/ship/<repository key>/approvals/`) or from one file the operator names with `--approval <file>`, never found by searching the workspace. The signature, checked against the operator's public key (the one `ract policy` uses, given to a CI job as a file), is what makes the record a person's yes; where the file sits does not.
- `ract ship approve` refuses a report with a blocking failure, a report for a commit that is not HEAD, and a dirty tree.
- **No agent and no model turn can approve.** CI cannot approve either: a CI job runs `check`, then `verify --require-approval` against an approval record a person attached.

### D6. What ship never does

No step of a run, a ship or a session publishes, pushes, tags,
deploys or merges on its own. Any command a run runs that does
is tier 3, off by default, and runs only under a rule the owner
signed that names it. A push is asked every time, and through
the git push tool it also needs a signed approval for that push.
`ract release create` and the owner's release script
(`scripts/github_release.py`) refuse unless a person is at a
terminal; the script's `--dry-run` runs nothing and needs none.
Programs RACT starts on the owner's say, such as the hooks, MCP
servers and ship gates of a repository the owner trusted, the
checks of a `--loop` run, and any program a signed rule names,
are the repository's or the owner's own code: they run with the
owner's rights, and RACT does not check what they do.

RACT itself opens no network connection during a check except
for an adapter gate that declares it and runs with
`--allow-network <adapter>` (never under `--no-network`). A
`command` gate is a program the operator allowed; RACT does not
confine its network use, and the report says so for each command
gate that ran. Under `--no-network`, command gates are
`not_run`.

`ract release create` is a different command, and it does
publish: when a person runs it, it sends a release, its notes
and any asset files to GitHub. Nothing in ship runs it. Its
approval check is opt-in and off by default: when
`release.require_approval: true` is set in the project's
`ract.yaml` or in the user's own `config.yaml`, it runs the
`ract ship verify --require-approval` check on the loaded
project's newest report and stops before any GitHub call unless
it passes; it then pins the release to the checked commit and
refuses a tag that already names another commit, here or on
GitHub. The approval covers the commit and the report, not the
asset files. The user setting is the control and the project
setting is advisory, since a config file outside the project
can name the same repository. The user setting is read from the
user config folder that the environment names (`APPDATA` or
`XDG_CONFIG_HOME`); RACT trusts the environment it runs in, the
same boundary as the tier-3 user rules
(docs/GITHUB_RELEASE_SKILL.md).

## Alternatives Considered

- **Sign the report with the session key:** rejected. It proves only that this machine produced the bytes, and it invites reading "signed" as "safe".
- **Sign the report with the operator key:** rejected as the default. It would need the passphrase on every check (or a key in an environment variable, which the signing rules forbid), and a CI run could never produce a signed report.
- **Let a passing check imply approval:** rejected. A pass is evidence; a yes is a person's decision (spec invariant V7-I4 and the model-never-approves rule).
- **Shell strings in the manifest:** rejected (S-025): argv lists only.

## Consequences

- V7-22 (loader, trust kind `ship`, phase runner, three built-in gates), V7-24 (report, approve, verify) and V7-29 (`command` gates behind `--allow-commands`) get their acceptance from D1 to D6.
- The trust store gains one item kind (`ship`); adapter definitions add another later (V7-26, its own ADR).
- The schemas `ract.ship/1`, `ract.ship.approval/1` and `ract.finding/1` and the verbs `ract ship init|check|report|approve|verify` are pre-approved names (ruling R4).

## Open questions for the operator (answered 2026-11-06 with the defaults, D-205)

1. **D5:** approve the recommendation (report unsigned and digested; approval signed by the operator key, or labeled unsigned when no key exists)? Default: yes.
2. **D2:** `warn` as a fourth gate word for a non-blocking finding, or only `pass`, `fail`, `not_run`? Default: keep `warn`, shown and never counted as a pass of a blocking gate.
3. **D3:** exit 2 for an untrusted manifest (a usage problem), or exit 1 (a failed check)? Default: 2, so CI tells "not configured" from "failed".
4. **D5:** a CI job gets the operator's public key as a file named with `--public-key <file>` (a new flag, so an ESCALATE before V7-24 builds it), or from the repository's `ract policy` public key file? Default: `--public-key <file>`, so a repository cannot supply the key that checks its own approvals.

## Amendment at the 0.7.0 release (2026-12-13)

The decision above stands. Three points were built differently, or not built. Nothing above was rewritten.

- **Headless check.** The decision says a headless check records in its report that commands ran with no person present. The report holds no such field. A check with no person at a terminal is refused on an untrusted project unless `--trust-project` is given, and command gates need `--allow-commands`; neither is written into the report.
- **Provenance gate.** The decision says an unsigned artifact warns. The gate has no such case: a sidecar that does not verify, including an unsigned one, makes the gate fail. `docs/SHIP.md` says so.
- **Public key file.** The approved `--public-key <file>` flag for `ract ship verify` was not built. Verify checks an approval against the operator public key set up on the machine that runs it, so a CI job needs that key there. The flag is not in this release.
