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
4. Before execution, the plan is validated structurally by `PlanValidator` and checked for dependency cycles by `DependencyGraph`. A step depends on every file of the plan its action names. A plan with a cycle is asked for once more, naming the steps in the circle; if the second plan has one too, its steps run in the order listed (they always do), with one line on screen and, in a loop, a note in `.ract/loop_report.json`. Every gate, tier and write hold applies to each step as usual.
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
  `ask` puts its own question to you at a terminal or in an interactive
  session, which no mode, plan approval or earlier yes answers (where no
  one can be asked, the step is refused), and `allow` changes nothing: the step's
  approval, and the threat-model check where the run has a project folder, run before hooks and are
  never skipped. A policy hook that exits
  non-zero, times out after 30 seconds, prints anything but one such object with a known decision, or prints more than 16 Ki
  characters denies the step.
- A failure denies (V7-R02). A policy hook that crashes, exits non-zero, times out, cannot start or
  prints a malformed or oversized answer denies the step; an MCP server that crashes, times out,
  cannot be reached or answers with something other than a JSON-RPC object with an object result, a
  list of content objects and at most 8 MiB, for the exact id it was sent, denies the tool call. A stdio
  server is read with that cap and stopped, with every process it started, at the cap, after 60
  seconds or when the turn is interrupted; an SSE answer is not read past the cap. Each such denial says why and is
  recorded in the run's trace (`extension.denied`). After a hook failed, an operator at a real
  terminal or in an interactive session is asked "Allow it this once?
  [y/N]" for that one step or request; a yes is recorded
  (`extension.allowed_once`) and is not kept for the next one. No one
  is asked in a headless run,
  and `--yolo` approves tool calls but does not override an
  extension's failure. A clean `deny` is a verdict, not a failure, and is never offered. A failed MCP
  server is never offered either: it gave no usable answer. Verifier
  adapters and a reviewer are not part of this build, so nothing here covers
  them yet. A notify hook (below) cannot deny, so its failure is kept in its
  result and denies nothing.
- Model-request hooks (V7-R22). A hook file whose phase is `before-request` or `after-request`
  (`.ract/hooks/before-request_<name>.json`) runs around each model request of a run. It gets, on
  its stdin as one JSON object and as `RACT_*` names, the request id, the attempt number, the
  provider, the model and the request digest, and after the request the response digest and the
  token usage. Both digests are the trace's keyed ones (HMAC-SHA256 under the project's item key,
  docs/EVENTS.md "Keyed and plain digests"), so a hook cannot confirm a guess at the text with
  them. It never gets the request or reply text unless its `permissions` say
  `"model_body": true`; any other hook or MCP server that declares `model_body` is refused. The
  request is digested before a hook runs and sent as those bytes, and the trace is written by RACT,
  so a hook cannot change the trace, the request or the reply: its output is ignored, except that a
  `before-request` hook with `"can_block": true` is a policy hook and can deny the request (or ask)
  under the rule above. A hook that is still running when the turn is interrupted is stopped and
  the request denied. Any other model-request hook is an observer and is stopped after 5 seconds, so
  it cannot stall a run. Each hook's verdict is recorded (`model.hook`), never its output. A run's requests, and those of
  the threads it starts, meet only that run's hooks; a request made outside its run's context
  while a run is open is denied and recorded. With no such file, nothing
  runs.
- Pre-compact hooks (V7-R17). A hook file `.ract/hooks/pre-compact_<name>.json` with
  `"phase": "pre-compact"` runs before an agent loop compacts its conversation (see "Masking and
  compaction" below). It gets, on its stdin as one JSON object and as `RACT_*` names, the reported
  input tokens, the window, the threshold, the number of messages, and the keyed digest of the
  conversation to be replaced with its `_alg` and `key_id`; never the text. A hook with
  `"can_block": true` can only veto: `allow` lets the compaction go on and changes nothing,
  `deny` vetoes it, and `ask` vetoes it too (nobody is asked before a compaction). A failure (a
  non-zero exit, a timeout after 30 seconds, an answer that is not one JSON object with a known
  decision, output past the cap, a file RACT refused) vetoes it (fail closed); there is no
  allow-once question. Nothing a hook prints is put in the conversation. A veto leaves the
  conversation as it was and is recorded in `context.compacted` with each hook's verdict, never
  its words. A hook without `can_block` is an observer, changes nothing and is stopped after 5
  seconds. With no such file, nothing runs.
- Questions in the interactive session. A policy hook's ask, a
  before-request hook's ask, the allow-once question after an extension
  failed, an MCP tool call, MCP tool definitions not yet approved and a
  resume after the provider or model changed are asked in a session the
  way the step and plan questions are: the turn reads your answer at the
  session's terminal. For the yes or no questions only `y` or `yes` (any
  case) approves; any other answer, a closed console or a second Ctrl-C
  is no, and a first Ctrl-C asks again. The MCP definitions question has
  its own answers: `a` or `approve` approves, `s` or `skip` skips, and
  either choice is kept until RACT exits; anything else, an empty
  answer, a closed console or Ctrl-C skips them this time only, and the
  next listing of the server's tools asks again. The notify hooks run
  first, then the input waiting at the console is dropped, so a key
  typed before the question never answers it; with type-ahead on, a
  key read just as the question opens is dropped too, and you type the
  answer again. Each yes or no
  question's answer is written to the run's trace as `policy.decided`
  (the MCP tool call with its tool name and the length of its arguments
  only), and an answer the trace cannot take counts as no. A turn
  already hard stopped (a second Ctrl-C) asks none of these, nor the
  step question; each is denied, and the yes or no ones record that
  deny in the trace as the harness's. A question already waiting when
  its turn is hard stopped is ended on Windows by the same console
  cancel a Ctrl-C uses, and reads as no; elsewhere it keeps the console
  until it is answered. A question asked from outside a run's context
  (a thread started without it) while a run is open is denied without
  being asked, at a terminal as in a session. No session command
  resumes a run from its checkpoint yet, so the resume question is
  reached only by `ract run --resume` today. A headless run asks none
  of these: each is denied and listed in `denials`, with
  `by: unattended`.
- Notify hooks. A hook file `.ract/hooks/notify_<name>.json` with
  `"phase": "notify"` and an `on` key that names one event runs once when
  that event happens. The one event that happens in this build is
  `approval.requested`: each time a run is about to ask you at the
  terminal for an approval, before the question is shown. `RACT_KIND`
  names the question: `plan`, `step`, `tier2`, `tier3`, `git_init`,
  `review` (once per run, at the first hunk asked), `mcp_tools` (new or
  changed MCP tool definitions), `mcp_tool_call`, `policy_ask`,
  `model_request_ask`, `allow_once` (after an extension failed),
  `resume` (the provider or model changed since the run started) or
  `external_content` (an MCP tool call asked because the session holds
  external content).
  `RACT_STEP` is the step number, 0 before the first step, and
  `RACT_SESSION_ID` is the session id, empty when the run has no session.
  Notify hooks run only in a run that loaded its hooks: not in a headless
  run, where nobody is asked, not in an untrusted or minimal run, and not
  for a question outside a run (the trust question, `ract promote`,
  `ract setup`, `ract policy`, `ract mcp` commands and session commands
  such as `/review`). It is loaded and run as every other hook: a
  hooks folder that is a link or junction is not read, a hook with no
  `permissions` is
  not run, and it gets the minimal environment, the names it declares and
  three values, `RACT_KIND`, `RACT_STEP` and `RACT_SESSION_ID`, with empty
  input. The question's text is not passed to it, but it runs in RACT's
  working directory (usually the repository root), as you, so it can read
  what you can, such as the run's state on disk and its parent's command
  line. A notify hook with `"can_block": true` is refused. What holds:
  RACT never takes a hook's output or exit code as an answer. Before each
  question, RACT stops the hook's own process tree (a job on Windows, in
  a console of its own with no window, or a process group on POSIX) and
  drops the input waiting at the console, then prints its own line, "The
  question below is from RACT, not from a notify hook.". All the hooks of
  one question share 5 seconds, the wait for their output included; a
  hook not started by then is skipped, with one note. What does not hold:
  a hook is a program you trusted, running as you. While it runs it can
  write to the screen, escape sequences included, so text above RACT's
  line may be the hook's. A process it starts outside RACT's control,
  such as through the system's own services, can still act on the
  console later, including typing an answer; RACT cannot prevent that.
  Only trust notify hooks you would trust to type at your terminal. A
  hook that does not finish cleanly
  gets one line on stderr. Each hook's result (exit code, and output with
  secrets masked) is returned to the caller; a timeout or a command that
  cannot start is kept in that result as its `failure`, never raised. Only
  a notify hook may have an `on` key, and it must be a plain dotted name.
- Wrap `Harness` in a UI, scheduler, or CI step.

## Masking and compaction

The read-only answer loop and the step agent loop relieve a conversation
that nears the model's window (`src/ract/context_keeper.py`). They do so
only when the window is known and the run keeps a trace; otherwise nothing
is masked or compacted. The window is the `context_window` in `ract.yaml`
of the provider slot the step's model came from; for the planning
provider's slot (and a model of no known slot) the probe's measured window
comes first, since the probe measures that model. The
threshold is the edit budget's `input_target / input_max` share of the
window (two thirds with the shipped defaults), compared with the input
tokens the server reported for the last request; nothing is estimated
from bytes, and a server that reports no usage never reaches it.

1. At the threshold, each stale tool output (not in one of the last two
   tool-result replies, over 1 KiB, from a call that succeeded and whose
   output is data: never a refusal, a denial or RACT's own message) is kept
   whole in the run's offload
   store (`offload/` beside the trace, in the user state folder) and
   replaced by a placeholder: the call id, the action as you were shown it,
   and a handle. The model reads it again with
   `{"tool": "read_masked", "arguments": {"handle": "..."}}`; the handle must
   be one this loop issued, is never a path, and a read returns at most 200
   lines and 16 KiB after the outbound secret scan. Each `read_masked` call
   counts against `max_tool_calls` with the other tool calls, so their sum
   never passes it (a call past it is refused with "the step's tool-call
   budget is spent"), and is judged by the loop detector like any other
   call. `read_masked` is read from replies but not listed in the
   system text, so the system text and the tool list stay the same.
   Recorded as `context.masked`. Masking runs again only after a report
   under the threshold.
2. If the next report is still at the threshold, the conversation between
   the task and the model's last reply is compacted, never while a request
   of RACT's own (answer now, reformat) waits for its answer. A model writes
   a summary as one JSON object with exactly `goal`, `decisions`,
   `open_problems` and `next_step`, each once; any other shape is refused
   and the conversation stays as it was. The summary request asks for up to
   4,096 tokens of reply and is recorded with the purpose `compaction`.
   The summary is put inside a data region: a line names a fresh nonce, the
   region opens with `ract-data-start-<nonce>` and closes with
   `ract-data-end-<nonce>`, and every line inside starts with `| `, so no
   line of model text can be a fence line. The conversation sent for the
   summary is fenced the same way. Before the region RACT puts back, from
   its own copies and never from the summary: the system message (the same
   bytes), the task (the question, for the answer loop), in the step agent
   loop the plan the run executes, the files the step read or wrote (an
   index RACT keeps from the tool calls; a name with a control character is
   left out) and the actions RACT denied in the step, escaped on one line
   each. The to-do calls of the step (their text is the model's) and the
   handles of the masked outputs go inside the region. The model's last
   reply and the tool results it got follow the region, as they were, so the
   model sees its latest result. A `pre-compact` hook may veto it (above).
   Recorded as `context.compacted`, with keyed digests of the replaced
   conversation and of the summary.

Compaction is bounded. It is tried once per crossing of the threshold (a
compaction with nothing between the task and the last reply to replace is
not an attempt): after a vetoed or refused attempt it is tried again only
after a report under the threshold, and never after two such attempts in
one loop. When the first report after a compaction is at the hard edge
(the window less the summary's 4,096 tokens of reply room, and at least
nine tenths of the window), the loop stops and says "the task, the plan
and the latest tool results fill the model's window, even after the
conversation was compacted"; the stop is recorded as `loop.stopped` with
reason `context_filled`. Under the hard edge the loop goes on, and the
kept results are masked once they are no longer among the newest. The
step loop's opening turn (the planning reply) is not taken as a report,
since its usage is the planning request's. The threshold is worked out in
whole numbers, and a window outside 1,024 to 100,000,000 tokens is
treated as unknown, with a line that says so.

The summary request is one more model request, outside the turn count; its
tokens count toward the step's token budget. `ract trace inspect` shows a
note for each masking group and each compaction, with the words
`system and tools unchanged` (or `changed`, read from the event), and
shows the summary request as `summary request, not compared` in its
prompt prefix section, so the loop's next request is compared with the
loop's last one.

## Tool gate

A model's tool call goes through `run_tool` (`src/ract/tools/__init__.py`).
It checks in this order, pinned as `GATE_CHAIN`, and the first stage that
refuses stops the call:

1. live trace: a run whose trace has failed runs no tool;
2. registered tool: the name must be a known tool;
3. argument schema: the arguments must fit the tool's model, which
   forbids extra keys;
4. plan mode: while a plan mode turn runs, `ract.plan_mode.allowed`
   decides (see "Plan mode" below); a call it refuses is denied here;
5. tier: the tool's tier, raised by the paths a write touches; a tier-3
   call outside a step that carries a tier-3 grant is denied here;
6. prepare: the tool reads what a tier-2 question will show, or refuses;
7. approval: a tier-2 call runs only on the operator's own yes (an
   answer of `True`); no answer, a no, or any other value denies it;
8. decision event: the gate's decision is written to the run's trace as
   `policy.decided` before the tool runs, with the arguments recorded by
   length only. Each `run_tool` call adds one trace event, and a tier-3
   call one more (its own command decision); a call refused for its
   name, its arguments or by prepare adds none. A trace that cannot be
   written stops the call, so no tool `run_tool` runs goes without its
   decision on record. Calls that do not pass through `run_tool` write
   no such event: the executor's own tier-2 file writes and MCP tool
   calls;
9. run: the tool runs; a tier-3 tool checks its command against the
   user, project and session rules and asks the operator inside its run;
10. outbound scan and cap: the result passes the outbound scan, is
    capped, and is labeled as untrusted repository content.

The chain has no extension slot and no audit stage: policy hooks run once
per step in the executor, before the step, not once per tool call.

A tool that says it changes nothing (tier 0, or `mutates` false) may not
take an argument the write tools use (`WRITE_FIELDS`); such a tool is
refused when it is defined. The names checked are the ones a model is
shown: aliases count, and so do the fields of nested models, at any
depth. A name inside a default, an example or a const value is data, not
a field, and does not count. The rule covers the tools defined as a
`ToolSpec` only; an MCP server's tools are governed by their own pins
and approval. `schema_digest()` is the SHA-256 of what a
model is shown of the tools: each name and the JSON schema of its
arguments. The command runner and the sandbox backend are not in it.
No run step calls `schema_digest()` yet. It is not the
`tool_schema_digest` of a `model.request` event, which covers the tool
schemas one request sends.

### Plan mode

`/mode plan` in the REPL turns plan mode on. Each turn in plan mode is
sent as a dry run: it is planned and no step runs. While a turn of the
REPL runs in plan mode (`/ask` too), the process holds plan mode
(`ract.plan_mode.held`) and the tool gate applies it to every call that
passes through `run_tool`:

- a tool that changes nothing and is tier 0 (a read tool) runs;
- a write runs only when every path it touches, read as the file system
  reads it (links followed), is a `.md` file directly in the project's
  `plans` folder (`plans/<name>.md`); it then goes on through the rest
  of the chain. The folder name is compared exactly where the file
  system tells cases apart, and without case on Windows and macOS;
- every other write, and every command (a tier-3 tool), is denied, with
  a `policy.decided` deny whose `layer` is `plan_mode` and `rule` is
  `plan mode`.

Plan mode is per process. It is held from the REPL's mode alone, which
only a line the operator types changes, and only in the process of
that REPL: a `ract run` in another process is not held. A hold is a
count: plan mode is on while any hold is open, so a hold that is not
for plan mode inside one changes nothing. A turn's worker thread holds
plan mode itself, so a turn stopped with Ctrl-C whose worker still
runs stays held until the worker ends. Plan mode is applied in
`run_tool` only: the executor's own tier-2 file writes and MCP tool
calls are outside it, and a dry run starts no step, so it makes
neither.

In plan mode the REPL runs only commands on explicit lists, so a
command added later is refused until it is listed:

- session commands that show or set the session (`/help`, `/settings`,
  `/set`, `/mode`, `/diff`, `/cost`, `/checkpoint` and the like) and the
  turn commands, which are held as above; `/undo`, `/redo`, `/review`,
  `/restore`, `/rewind`, `/test` and `/spec` are refused;
- the read-only verbs `status`, `doctor` and `report`, `trace inspect`,
  `trace verify` and `trace diff`, and `config validate` and
  `config diff`. For `trace` and `config` the subcommand must come
  first. Every argument that starts with `-` must be one of that verb's
  listed flags, matched exactly, never by a shortened form: `status`
  takes `--json` and `--markdown`; `report` takes `--last`, `--session`
  and `--format`; `trace` takes `--json`, `--model-view`,
  `--against-workspace` and `--cold`; `config` takes `--config`,
  `--baseline` and `--json`. `doctor` runs only without flags;
- no `!` command.

A refusal says why and how to leave plan mode.

The plan of a successful plan mode turn is written to
`plans/<name>.md` in the project, where `<name>` is the first 16
characters of the plan's hash, the hash its approval is kept under. The
hash is SHA-256 over every field of every step (the action, the target,
the provider hint, the tool call and whether it is an agent step), the
plan's assumption, confidence and whether it was planned, the intent
and the profile. The file shows the full hash and each of those fields
on its own line, with control characters escaped; a tool call shows its
server, tool and arguments, cut at 2000 characters with a note that the
whole of it is in the hash. It is a file, not part of the conversation, so it
survives compaction, and a later turn reads it with the read tools. It
is not part of the project context a step is given: the project's
top-level `plans` folder is skipped there. The whole plan, its profile
and its intent are also kept in the user state folder under the same
name. A dry run outside plan mode (`ract run --dry-run`, or `/plan` in
another mode) writes no plan file.

Approving a plan is the operator's act at a terminal, and it switches
the mode. `/approve <name>` reads `plans/<name>.md` as untrusted input
and refuses it when no plan of that name was planned here, when the
plan kept in the user state folder no longer has the hash it was kept
under, or when the file is not exactly the text of that plan (a plan
file or kept plan changed after planning). It then records the approval
in the user state folder under the plan's full hash, switches to
`default` mode and runs that plan through the plan override, so the
planner is not asked again and the plan that runs is the plan whose
every field the file shows. That run does not ask the plan question
again; each step still asks as `default` mode does. A plan approved
under one profile is refused by a run under another. Without a terminal
`/approve` is refused.

Leaving plan mode without approving is also the operator's act at a
terminal: `/mode default`, `/mode auto-accept` or `/set dry-run off` is
refused when standard input is not a terminal.

## Status

The harness is the primary integration surface and is covered by end-to-end CLI and unit tests. See `docs/ARCHITECTURE.md` for the system boundaries and contracts.

<!-- RACT v0.7.0 - Evidence and Replay -->
