# Rooted by Dr. Lucas Root, Ph.D.

# RACT Harness

The harness is the runtime container. It loads configuration, instantiates the provider router, management LM, planner, executor, and support modules, and exposes a single `run(intent)` method.

## Configuration

`ract.yaml`:

```yaml
project:
  name: my-project

manager_provider: local

providers:
  local:
    adapter: local_http
    url: http://127.0.0.1:11434/v1
    model: local-model
  openai:
    adapter: openai
    url: https://api.openai.com/v1
    model: gpt-4o-mini
    api_key: ${OPENAI_API_KEY}

prompts_dir: prompts

verify:
  held_out:
    - tests/acceptance
    - tests/test_contract.py
```

The `project.name` field is required. `PreflightValidator` checks for it before the harness starts.

`verify.held_out` (optional) is a list of project paths, each a file or a
folder with everything under it, that the model is never shown. `held_out`
is the only key under `verify`. Held-out files must be untracked and
ignored by git, so a step's worktree never holds them; the read and write tools and the context files given to a model
leave them out, and the model's `run_tests` and verifier tools cannot name
them (with pytest, each one is also passed as `--ignore`). Only the
harness's own check runs them, in its copy. An unknown key under `verify`,
an entry that is not a relative path inside the project, a held-out path
git tracks or does not ignore, or a `ract.yaml`
that cannot be read stops the run before it starts, with the reason. See
`SECURITY.md` ("Protected files and the step check") for what is and is
not covered.

## Lifecycle

1. `PreflightValidator(config_path).is_valid()` confirms the config exists and contains required fields.
2. `Harness.from_config_path(path)` loads YAML, instantiates the router, and returns an `Assumed[Harness]`.
3. `Harness.run(intent)` plans and executes in one call.
4. Before execution, the plan is validated structurally by `PlanValidator` and checked for dependency cycles by `DependencyGraph`.
5. `Executor` runs each step through the provider `Router`, applies `SafetyGuardrail` checks, and records provenance and artifacts.
6. Every step returns an `Assumed` result; failures short-circuit with a clear assumption.
7. A finished turn reports what changed in the turn summary and, headless, in the `ract.result/1` object (see `EVENTS_SESSION.md`); there is no separate report enricher to wrap.

## Local Provider Note

Local servers often reject an `Authorization` header even when the key is empty. Use `adapter: local_http` for llama-server, vLLM, or any local OpenAI-compatible proxy. These slots force `api_key` to `no-key` and omit the auth header on every request.

## Error Handling

Every harness operation returns a `Rooted` result. Common failure modes:

- Missing or unreadable `ract.yaml` → init failure.
- Missing `project.name` → preflight failure.
- Unconfigured `manager_provider` slot → init failure.
- Missing `prompts/manager.txt` → init failure.
- Provider timeout or HTTP error → execution failure with the violated assumption.
- Model returns non-JSON or low-confidence plan → planning failure.
- Forbidden pattern detected by `SafetyGuardrail` → execution blocked before files are written.

## Context Curation

`TokenBudget` ranks candidate context files by relevance and includes whole files only while staying under a configurable token budget. The harness can reserve tokens for the system prompt and task description before selecting context files.

## User Customization

- Replace `prompts/manager.txt` to change management LM behavior.
- Add provider adapters via `register_adapter(name, AdapterClass)`.
- Register skills in `.ract/skills/` via `SkillRegistry` (the harness loads that directory at construction).
- Register pre/post-step hooks via `HookManager`. A hook is a file `.ract/hooks/<phase>_<name>.json` with
  `phase`, `name`, `command` (a list of words, never a shell string) and `permissions`; it loads only for a
  project you trusted. A hook with no `permissions` is not run. It gets a minimal environment, its
  context and the `env` names it declares; its declared reads, writes and hosts are not enforced.
  A hook registered with `register` gets a declaration with no `env` names.
  The file is read as untrusted input (a plain name, no link, at most 16 KiB, no unknown key); a file that
  fails is reported as not run. A failed pre-step file denies the step unless it is plainly an observer's
  (one JSON object, in UTF-8 or UTF-8, UTF-16 or UTF-32 with a byte order mark, with no `can_block` or
  `"can_block": false`), and a hooks folder that is a link denies every step and runs nothing. A hook is
  an observer: its exit code and output are recorded, with secrets masked, and it cannot stop or approve a
  step. A hook gets empty input, a session of its own on Linux and macOS and no console on Windows,
  and keys typed before a policy question are dropped, so a hook's output or a stray key does not
  answer that question. A hook runs as you and is not a sandbox: these steps stop accidents, not a
  hook written to attack you. When it ends, times out or prints past the cap on either stream, its
  process group (Linux, macOS) or job (Windows) is stopped, with every process still in it.
- A pre-step hook with `"can_block": true` is a policy hook. It prints one JSON object,
  `{"decision": "allow" | "deny" | "ask", "reason": "..."}`. `deny` stops the step and shows the reason,
  `ask` puts its own question to you at a terminal, which no mode, plan approval or earlier yes answers
  (where no one can be asked, the step is refused), and `allow` changes nothing: the step's
  approval, and the threat-model check where the run has a project folder, run before hooks and are
  never skipped. A policy hook that exits
  non-zero, times out after 30 seconds, prints anything but one such object with a known decision, or prints more than 16 Ki
  characters denies the step.
- Wrap `Harness` in a UI, scheduler, or CI step.

## Status

The harness is the primary integration surface and is covered by end-to-end CLI and unit tests. See `docs/ARCHITECTURE.md` for the system boundaries and contracts.

<!-- RACT v0.6.0 - Interactive Session -->
