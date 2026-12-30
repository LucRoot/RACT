:warning: This file is project documentation, not part of the source code.

# Security Policy

## Supported versions

| Version | Supported |
|---------|-----------|
| 0.7.x   | ✅         |
| < 0.7   | ❌         |

## Reporting a vulnerability

RACT executes user-provided intents, writes files, and can run shell commands. We take security seriously.

If you discover a security vulnerability — including prompt injection, arbitrary file write/escape, sandbox escape, credential leakage, MCP tool abuse, or any issue that could compromise a user's machine or data — please report it privately.

- **Email:** security@lucasroot.com
- **Subject:** `[RACT Security] <short description>`
- **PGP:** `security@lucasroot.com` key fingerprint is published at `https://lucasroot.com/pgp/security.asc`. Please encrypt sensitive details.

Please include:
- A clear description of the vulnerability.
- Steps to reproduce, if applicable.
- The version of RACT you are using.
- Any suggested mitigation or fix.

We will acknowledge receipt within 72 hours and share a timeline for a fix. We will publicly disclose the issue with appropriate credit once a patch is available, unless you request otherwise.

## Audit status

What has been checked, by whom and when, and what is still open, is in
[docs/SECURITY.md](docs/SECURITY.md), "Audit status". The records listed there
are dated 2026-10-22. They do not cover any change made after that date,
which includes the later part of 0.6.0 and all of 0.7.0, 0.7.1 and 0.7.2, the
release this file ships with (see CHANGELOG.md).

## Security-related design notes

- RACT classifies every action into a capability tier (T0–T3) and refuses T3 actions by default.
- RACT writes artifacts only within the configured project directory; absolute paths and paths resolving outside the workspace are refused.
- RACT refuses reads of sensitive files (`.env`, `*.pem`, `*.key`, `~/.ssh/**`, etc.).
- RACT refuses a model's command that names one of six publish commands (`twine upload`, `npm publish`, `cargo publish`, `poetry publish`, `uv publish` and `gh release`). Other publish commands, such as `pnpm publish`, `yarn publish` and `docker push`, are not on that list: they ask, or run only under a rule the owner signed. RACT also refuses `rm -rf` on untracked paths, and full-workspace uploads above the chunk threshold.
- `--yolo` lets a run change files without asking. It does not open tier 3 and does not turn off the safety checks. No flag opens tier 3: it stays off unless the operator signs a grant for the project (`.ract/policy.yaml`), and `RACT_TIER_3_ENABLED` stays `False` in the source.
- Provider API keys should be provided via environment variables or secure config, never committed to version control.
- A run's trace records these digests as an HMAC-SHA256 under a key kept for each project in the user state folder (`keys/<project digest>/trace/items.key`), not as a plain SHA-256, so a short text cannot be guessed and confirmed from a trace: each model message, the system text (`template_digest`), the prompt prefix (`prefix_digest`), the request body (`request_digest`; for the internal provider that is the user's last message), the kept body (`body_digest`) and the reply (`response_digest`). Each is marked `hmac-sha256/v1` in a field next to it. Two stay plain SHA-256: `context_digest`, of the item list whose message digests are keyed, and `tool_schema_digest`, which can confirm a guess at the tool schemas a request offered. No digest in these events is signed or checked away from this machine. The key is 32 random bytes made on first use and written whole or not at all; on POSIX its folder is `0700` and the file `0600`, and on Windows the folder gets a protected access list for the user of the running process only (when that fails RACT says so and the folder keeps its inherited rights). It is never written to a trace or shown. Anyone who can read that folder can check guesses against the project's traces. A trace written before this change holds plain digests, and those can confirm a guess at the text they cover.
- A run's trace is in the user state folder. The write tools refuse it, and any path in the state folder or the user config folder (the operator key and its pin) when the workspace holds it. A command that runs code is not confined on a machine without an enforcing sandbox and can write it. `ract trace anchor <run_id> <file>` writes the trace's head (hash, event count, time, key id) to a file you name, signed with the operator key when one exists and labelled unsigned otherwise; `ract trace verify <run_id> --anchor <file>` fails a trace cut short, rewritten or deleted since, and refuses an unsigned anchor while an operator key is pinned. Events added after the anchored head are not covered. RACT never sends the anchor anywhere; copying it off the machine is your step. See docs/SECURITY.md, "The trace and the agent's own tools".
- The `SafetyGuardrail` blocks known dangerous patterns, but it is not a substitute for reviewing generated code before execution.

## License

RACT is licensed under the PolyForm Noncommercial License 1.0.0.

---

*Dr. Lucas Root, Ph.D.*

<!-- RACT v0.7.2 - Evidence and Replay -->
