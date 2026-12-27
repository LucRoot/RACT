# Rooted by Dr. Lucas Root, Ph.D.

# RACT Quickstart Guide

RACT (Root Agentic Coding Tool) gets you from installation to your first agentic coding run in a few minutes.

## What you need

- Python 3.11 or newer
- An LLM endpoint (local or remote). RACT is model-agnostic.

## Install RACT

RACT ships as a pure-Python wheel and runs on Windows, macOS, and Linux.

### macOS / Linux (one-line)

This line works after the release is published. It is not published yet, so
use "From source" below until then.

```bash
curl -sSL https://raw.githubusercontent.com/LucRoot/RACT/main/scripts/install.sh | bash
```

### Any platform (pip)

RACT is not on PyPI yet, so the PyPI name does not install it. Install the
released wheel instead; it works in a fresh virtual environment.

```bash
pip install https://github.com/LucRoot/RACT/releases/download/v0.7.1/ract-0.7.1-py3-none-any.whl
```

### From source

This works now, from a clone of the repository. It needs the network for the
clone and for pip to fetch the dependencies. On Windows, run these lines from
Git Bash or WSL; the activate line for the Windows shell is shown in the
comment.

```bash
git clone https://github.com/LucRoot/RACT RACT
cd RACT
./scripts/install.sh --local --venv        # creates ./.venv
source .venv/bin/activate                  # Windows: .venv\Scripts\activate
```

To check a build without the network, see `scripts/clean_install_check.py`.

On Debian, Ubuntu and other systems that mark the system Python as externally
managed (PEP 668), a plain `pip install` fails. Use `--venv` as above, or
`--venv /path/to/dir` to choose the location.

Verify the installation:

```bash
ract --version
ract --help
```

The CLI will greet you with a short tagline. If you are on macOS, enjoy the same wheel without the fan noise.


## Work inside a session

Run `ract` with no arguments in a terminal to open an interactive session. Type an
intent and press Enter. Lines that start with `/` are commands. For a screen reader
or a log file, add `--plain` (or set `TERM=dumb`): no color, no boxes, and each
line labeled `you:` or `ract:`. A walkthrough of a session, from captured runs, is in
[SESSION_GUIDE.md](SESSION_GUIDE.md).

```text
$ ract
ract> add input validation to the login endpoint
ract> /plan split the config loader into two modules
ract> /set stream on
ract> /doctor --check-providers
ract> /exit
```

The prompt reads `ract>` in a normal terminal. In a plain session (`--plain`,
or `TERM=dumb`, or a screen reader) the same lines carry `you:` and `ract:`
labels instead, so a log of a plain session shows `you:` where this capture
shows `ract>`. Both are the same session.

| Command | What it does |
|---------|--------------|
| `<text>` or `/run <intent>` | Plan and execute the intent. |
| `/plan <intent>` | Plan only; no step runs. In plan mode the plan is also written to `plans/<name>.md`. |
| `/approve <name>` | At a terminal, in plan mode: approve `plans/<name>.md`, switch to `default` mode and run exactly that plan. |
| `/ask <question>` | Answer a question. No plan, and nothing is written. |
| `/cost [--by purpose\|step\|role]` | Requests, tokens and bytes this session sent off the machine; `--by` groups the model requests by purpose, plan step or role. |
| `/mode plan\|default\|auto-accept` | `plan` proposes, runs no step and writes only the plan, to `plans/<name>.md`, and runs only read-only commands (leaving it needs a terminal); `default` (the starting mode) asks before each change; `auto-accept` applies changes without asking. The mode is in the status line. |
| `/undo`, `/redo` | Reverse the last turn's file changes, or the last undo. |
| `/checkpoint`, `/restore N` | List the checkpoints, numbered, newest first; go back to checkpoint N by reversing every later turn, newest first. A file you changed since is skipped and named, and the walk stops there. |
| `/rewind [N] [--code\|--conversation\|--both] [--yes]` | Before each turn that can write (a `--loop` run: its first iteration only), RACT snapshots the whole tree into your user state folder (never into any `.git` folder), so a file a shell command changed goes back too. `/rewind` lists the snapshots newest first, with the session and what you asked; pick one and whether to put back the code, the conversation (this session's record and memory arena; another session's is never touched) or both, read what goes back and what it cannot undo, and type y to rewind. A snapshot never copies files git ignores, links and junctions, files over 8 MiB, any `.git` or `.ract` folder at any depth, or secret files: secret-shaped files (such as `.env`, `*.pem`, `*.key`, `*.p12`, `.netrc` and `.pypirc`), the folders `.ssh`, `.aws`, `.gnupg`, `.docker`, `.kube`, `.azure` and `.config/gcloud` at any depth, and the names `credentials`, `credentials.json`, `local.settings.json`, `.npmrc`, `.htpasswd`, `.pgpass`, `kubeconfig`, `kubeconfig.*`, `*.kubeconfig`, `ract.yaml`, `ract.yml`, `.yarnrc`, `.yarnrc.*`, `*.tfvars`, `*.tfvars.json`, `*.tfstate`, `*.tfstate.backup`, `*.ovpn`, `*.p8`, `secrets.json` (and `.yaml`, `.yml`, `.toml`, `.ini`, `.env`, `.txt`), `*service*account*key*.json`, `*service*account*cred*.json`, `*service?account.json`, `*serviceaccount.json`, `*firebase-adminsdk*.json`, `client_secret*.json`, `*accesskeys.csv`, `*credentials.csv`, `deploy_key`, `*private_key`, `*secret_key`, `*api_key`, `*ssh_key`, `id_dsa`, `id_ecdsa`, `id_ecdsa_sk`, `id_ed25519`, `id_ed25519_sk`, `id_rsa` and `id_xmss` with or without an extension, the data files (`.txt`, `.json`, `.yaml`, `.yml`, `.toml`, `.ini` or `.env`) named `credentials`, `credentials.*`, `credentials-*`, `credentials_*`, `*_credentials`, `*-credentials`, `secrets`, `secrets.*`, `secrets-*`, `secrets_*`, `secret`, `.secrets`, `*.secret`, `key`, `keyfile`, `sa-key`, `sa_key`, `*-sa-key`, `*_sa_key`, `*apikey`, `*api-key`, `*secret-key`, `*private-key`, `*access_key`, `*access-key`, `*api_keys`, `*api-keys`, `*access_keys`, `*secret_keys`, `*private_keys`, `token`, `auth`, `*access_token`, `*access-token`, `*auth_token`, `*auth-token`, `*refresh_token`, `*refresh-token`, `*api_token`, `*api-token`, `*bot_token`, `*bot-token`, `*id_token`, `*id-token`, `password`, `passwords`, `*_password`, `*-password`, `*_passwords` or `*-passwords`, the `.txt` and `.env` files named `*_key`, `*-key`, `*_token` or `*-token` (not `*public_key` or `*public-key`), and every data file in a folder named `secrets`, each also with `.bak`. A rewind removes only files a snapshot would list, so it never removes those, and it never writes into a `.git` or `.ract` folder, a secret file or a path through a link. Before it writes, a rewind checks every copy it will use and snapshots the tree as it is now (named by its id, so you can rewind the rewind); if either fails, nothing is changed. Just before each write or removal it checks the file still matches that snapshot's copy, so a file is overwritten or removed only when that snapshot holds it; any other is kept and named, and so is a file made since when the project changed between git and no git. Ctrl-C during a rewind stops it and says what was done. The request of that turn is shown whole and sent again only if you type y, as a new turn asked for as the mode asks, and never when part of it was masked as a secret or cut. A tree over 256 MiB or 20000 files is not snapshotted and the turn says so. Without a terminal nothing is asked: the rewind is refused unless `/rewind N --code --yes` (or `--conversation`, `--both`) names it all, and the request is never sent again. With no snapshot recorded, it goes back over the turns RACT's own writers saved (without a terminal, `/rewind N --yes`). Esc Esc at the prompt runs it where the prompt uses readline (not in the Windows console, where Esc clears the line). |
| `/review` | Go through the last turn's changes hunk by hunk: `a` accept, `r` reject (the turn's saved copy of that hunk comes back), `e` edit, `s` skip, `A` or `R` for the rest of the file. `/undo` still reverses the whole turn afterwards. |
| `/loop <intent>` | Run the quality-anchored loop. |
| `/set dry-run\|stream on\|off` | Change how turns run. `/set task` and `/set iterations` also work. File changes are set with `/mode`, tier-3 commands with `/permissions ask\|allowlist`. |
| `/settings`, `/session [new\|id]` | Show settings, or restart or switch the session that carries context. |
| `/model [name]` | Show the configured models, or switch the manager for this session. |
| `/diff` | Show the last turn's changes, from the copies it saved. |
| `/context` | What the last request sent, and the room the model has. |
| `/sessions`, `/resume <id\|latest>` | List recent sessions (id, time, turns, cost, last request), or switch to one and show its last request. |
| `/queue [drop <n>]` | List the lines typed during a turn; `drop <n>` withdraws one. |
| `/permissions [ask\|allowlist]` | Show what RACT may change or send, in one screen; `ask` and `allowlist` set the tier-3 mode, up to the grant's largest mode. |
| `/clear`, `/help` | Clear the screen, or show the list of commands. |
| `/providers`, `/config`, `/doctor`, `/report` | Inspect the setup and the last run. |
| `/<verb>` | Any other RACT verb, for example `/whisper` or `/fence`. |

Each turn after the first resumes the same session, so a follow-up like "now add a test for
it" has the earlier work as context.

Run your own command: `!command` in a session runs what you type, as you, in the
project. A plain command of words with nothing waiting runs unasked; anything that
looks pasted asks once. Known keys are masked in its output; other secrets it prints
are not. A very large or slow paste may not be recognised as a paste; type only
commands you mean to run. The model never reaches this path, and the model's
own commands still go through the ask screen (see "Let RACT run your tests" below).

Project instructions: before each request RACT puts whole project files into the
request context, in front of the model, which may be a cloud provider. Only
`.json`, `.md`, `.py`, `.txt`, `.yaml` and `.yml` files are read, at any depth.
Files whose name contains a word of the request longer than three letters come
first, then files under `src` (or `source`) and `tests` (or `test`), then other
`.py` files; files with equal scores are not ordered further. A file named
`AGENTS.md`, `CLAUDE.md`, or `ract.md` is read this way, with no extra weight;
keep it short and plain. Files are taken in that order while they fit the budget,
`context_budget_tokens` in `ract.yaml`: 4096 tokens when it is not set (`ract
init` writes 4096 for a local server and 8192 for a cloud one); a file that does
not fit is skipped. In a git repository git lists the files, so a file git
ignores is never sent, and nested repositories and submodules are not listed;
outside git the folder is walked. Links and junctions are never followed. Always
left out: `ract.yaml` and `ract.yml`, the planning prompt file, the prompts
folder, the top-level `plans` folder, the `.git`, `.ract`, `.venv`,
`node_modules`, `_BUILD`, `htmlcov`, `__pycache__`, `.pytest_cache` and
`.ruff_cache` folders inside the project (in any letter case), held-out checks,
files that are not UTF-8, files over 100 KB (100000 bytes), and secret-shaped
names by the rule a `/rewind` snapshot uses (such as `credentials.json`,
`api_key.txt`, `token.json`, `id_rsa.txt` and the `.aws` folder; `secrets.py` is
source and is sent). If git cannot list the files in a repository, RACT walks the
folder with the same rules and says once that `.gitignore` was not applied. If
the enclosing repository ignores the project folder, no file is sent and RACT
says so once.

Fetching web pages is a tier-3 tool (see `docs/TIER3.md`): it asks before every fetch,
only over https, and only to domains a grant names; with no grant it never runs.
With nobody to answer the question, headless runs and `--yolo` never fetch.

Known limits in this release: Ctrl-C at the prompt clears the line. Ctrl-C during a
running turn stops it at the next checkpoint (the call in hand finishes and is kept); a
second Ctrl-C stops it at once. Line history and tab completion work on
Linux and macOS, where Python has `readline`; on Windows the session has neither yet.
Ctrl-D or `/exit` leaves. Scripts and CI use `ract -p '<intent>' --accept-edits`, or `ract run '<intent>' --yolo`: with no terminal to ask, a run without one of those flags does not change files.

## Let RACT run your tests

RACT can run your tests when you ask, for example with `/test` in a session
or when the model needs them. Setup asks once at the end (say yes, or run
`ract policy init --guided` later). What RACT prints:

```text
One more thing. RACT can run your tests when you ask, for example with
/test in a session or when the model needs them. It would run one command,
the test runner this setup found.
Let RACT run your tests when you ask? [Y/n]
```

The grant names one command. The network stays off where this machine can
enforce it, each run has a time limit, and you can take it back any time:
`ract policy revoke`. In a session, `/test` runs the granted command and
shows the result; the next turn can act on a failure.

At the ask screen, `y` runs the command once. Where the question offers it,
`s` remembers that command for the rest of the session and stops asking
about it.

One honest limit: in a session the model cannot run your tests by itself.
RACT's loop (`/loop`) runs your test command, and tier 3 lets a signed
grant run commands under your rules; the model can also tell you the command
to run.

## Set up a project

In the directory you want to work in:

```bash
ract setup
```

Setup checks the machine (memory, disk, git), looks for a model server
already running on its default port, and otherwise asks local or cloud. For a
local model it then asks you to start the server and press Enter to look again,
or type `skip` to write a config for Ollama's address; a second look that still
finds nothing writes no config and exits 6. It
asks at most four questions in the common path, writes `ract.yaml` and
`prompts/manager.txt`, runs one tiny request to prove the config works, and
prints what to run next. When that request shows a server that speaks the
chat format, setup also sends one tool-calling request, the same kind
`ract doctor --check-providers` sends, with its own token limit and wait.
A model that answers with a tool call gets `agent.step_tools: true` in
`ract.yaml`, so the step agent loop is on and the headline run
`ract -p --accept-edits "fix the failing test"` can plan. Otherwise the
loop stays off and setup says how to turn it on. After the health check, setup
prints one line about the loop, and waits up to 2 minutes for the tool
reply. It sends that request after a first-setup reply that shows a chat
server that answered something (also one cut at the check's small limit,
or with reasoning text only), never for `ract setup --add-provider`.
`ract config init-provider <preset>` only writes a starter `ract.yaml` and `prompts/manager.txt`; it makes no request.
Setup never downloads a model and never asks for an
API key: the config refers to the key's environment variable. An existing
`ract.yaml` is never overwritten; `ract setup --reconfigure` writes
`ract.yaml.draft` and shows the difference.
To add a second endpoint to an existing `ract.yaml`, run `ract setup --add-provider`:
the same questions, the difference shown before anything is written, the same one-request
check on the new provider, and the manager provider left as it is. `ract doctor
--check-providers` then checks every provider in the file.

| Situation | Command |
|---|---|
| No terminal (CI, scripts) | `ract setup --answers answers.yaml` |
| Answers template | `ract setup --print-defaults` |
| Take every default | `ract setup --yolo` |

## Scaffold your first project

To start from a built-in template instead:

```bash
ract init --template python-package --provider local
```

This creates `ract.yaml`, `prompts/manager.txt`, starter source under `src/`,
tests, a `README.md`, and a built-in skill. You can also use `--provider openai`,
`--provider glm`, or any other preset.

## Create your first project manually

If you prefer to set up by hand, create a project directory and add a configuration file:

```bash
mkdir my_project
cd my_project
```

Create `ract.yaml`:

```yaml
project:
  name: my_project

manager_provider: local

providers:
  local:
    adapter: local_http
    url: http://127.0.0.1:11434/v1
    model: my-local-model

context_budget_tokens: 4096
```

If you are using a remote OpenAI-compatible API, use the `openai` adapter instead:

```yaml
providers:
  openai:
    adapter: openai
    url: https://api.openai.com/v1
    api_key: ${OPENAI_API_KEY}
    model: gpt-4o-mini
```

See `PROVIDER_SETUP.md` for more provider configurations.

## Run your first task

```bash
ract run "write a hello-world Python script" --config ract.yaml
```

RACT will:

1. Load the configuration.
2. Curate project context within the token budget.
3. Ask the manager model to produce a plan.
4. Execute each step through the configured provider.
5. Print the results and a quality score.

## Dry-run a plan

To see the plan without executing it:

```bash
ract run "add a test for the hello-world script" --config ract.yaml --dry-run
```

The output includes the assumption, confidence, steps, and quality score.

## Use a session

Sessions let RACT remember prior work across runs.

```bash
ract run "write a hello-world Python script" --config ract.yaml --session demo
ract run "add a test for it" --config ract.yaml --session demo --resume
```

The second call resumes the session: the stored intent is the one that runs (an intent typed on the command line is not used), and the run opens with a short summary of the prior outcomes and artifacts.

A resumed run checks what changed since it started. If RACT's minor or major version changed, `--resume` stops, because a version change can change what a step does. Add `--accept-version-change` to resume anyway. The same flag also accepts a provider or model change, which otherwise waits for an answer in a terminal, and is refused where no terminal can answer. A changed platform or settings gives a notice, and the run continues. Without `--resume`, the flag has no effect and RACT says so.

A run can take `--profile minimal`. It starts no hooks, no MCP servers and no retrieval adapter, so nothing the repository
names runs before the first step. Every safety check stays on. The profile is a flag you pass; the model cannot choose it.

## Use a project document

Create `project.json`:

```json
{
  "goal": "Build a small CLI greeting tool",
  "notes": ["Use argparse", "Keep it under 100 lines"]
}
```

Then run:

```bash
ract run "implement the greeting tool" --config ract.yaml --project-doc project.json
```

## Run modes

- **default**: normal execution.
- **documentation**: rewrite the intent to prioritize docs before code.
- **git**: stage and commit produced artifacts after a successful run.
  Git mode is off until you enable it: add `git_mode: true` to ract.yaml.

```bash
ract run "document the greeting tool" --config ract.yaml --mode documentation
ract run "commit the greeting tool" --config ract.yaml --mode git
```

## Other useful commands

- `ract --welcome`: show the branded Root-Knot welcome screen.
- `ract report --last` / `--session ID`, view a structured run summary.
- `ract handshakes list/approve/reject/defer`: review high-risk milestones the loop deferred.
- `ract mcp list`: inspect tools exposed by configured MCP servers.
- `ract mcp config --target vscode`: print the block that lets an editor
  start `ract mcp serve`, a read-only evidence server over stdio (see
  docs/MCP_CONFORMANCE.md).
- `ract mcp import --from .vscode/mcp.json`: show an editor's MCP
  servers as a diff against ract.yaml and, at a terminal, write the
  ones you confirm. They stay untrusted until `ract trust`.
- `ract retrieval search <query>`: preview what context RACT retrieves before planning.
- `ract diff apply --patch <path> [--dry-run]`: apply a unified-diff patch surgically.
- `ract novelty scan [--json]`: preview compression-based novelty scores (local, no model call).
- `ract whisper --intent "..."`: get a Legacy Whisperer dialect/history brief.
- `ract auction list [--min-age-days N]`: review old, unreferenced modules.
- `ract fence inspect --file <path>`: ask Chesterton's Fence why legacy code exists.
- `ract load-bearing list`: list annotated load-bearing regions.
- `ract refactor --old <name> --new <name> [--dry-run]`: AST-guided symbol rename.
- `ract openapi generate-client|generate-server --spec <path> --output <path>`: OpenAPI generators.
- `ract plan export --session <id> --output <path>` / `replay --plan <path>`, deterministic plan replay.
- `ract doctor [--check-providers]`: run config and project diagnostics.

The MCP commands above, and the two doctor reports on what a repository
brings with it:

```bash
ract mcp config --target vscode --config ract.yaml   # print the block that starts the evidence server
ract mcp serve --config ract.yaml                    # an editor starts this; it waits on stdin
ract mcp import --from .vscode/mcp.json --config ract.yaml   # diff, then write what you confirm
ract doctor --extensions                             # each hook and MCP server, and what this machine enforces
ract doctor --adapters                               # each verifier adapter; installs nothing
```

## Run the self-recursing loop

For tasks that need multiple iterations of plan/execute/verify, use `--loop`. The loop plans a goal into milestones, saves the plan, resumes at the first open milestone, applies changes you can undo, and stops in plain words; finishing a large goal with a real model is not yet reliable: it depends on the model, on its provider timeout (raise timeout in the provider block for a model that thinks), and on whether a plan edits existing test files, which an unattended run cannot approve. Each iteration runs one milestone and then your test command.

```bash
ract run "add input validation to the login endpoint" --config ract.yaml --loop --yolo --max-iterations 10
```

The loop says what it is doing. It prints one line when each iteration
starts, `iteration 2 of 3: <the milestone>`, cut to 40 columns
(`_say_iteration` in `src/ract/loop_controller.py`). While a model call runs
longer than 2 seconds it prints the same `... waiting on model (N s)` line a
single run prints, then one every 10 seconds (`_heartbeat`, which reuses
`Heartbeat` in `src/ract/session_events.py`). When it stops it prints why and
one next step, before the path of `loop_report.json` (`stop_lines` in
`src/ract/loop_controller.py`):

```text
stopped: planning failed; the model's
  plan could not be used
next: check that the model can produce a
  plan, then run again
loop report written to .ract/loop_report.json
```

The other stops read the same way: `the iteration limit was reached`, with
`--max-iterations`; `the novelty budget ran out`, with `novelty_budget.budget`
in `ract.yaml` and `--allow-novelty-overrun`; `the token budget for this run
ran out`, with `token_budget` in `ract.yaml`; a plan that used a tool that is
not set up names `agent.step_tools`; `a model reply was refused`, with
what was refused; `the plan guard held step N`, with the file and the way
out, when a step would change an existing test or control file that nobody
can approve; `step N changed no file`, when a step ended without writing
its file (ask again naming the file, or run the step alone with
`ract -p`); `the tests failed`, with the test command to run;
`refactor tax: added 8 lines, kept 2 (more than 3 to 1)`, with
`--allow-debt` for a feature that only adds code;
`<provider> did not answer in time`; and `the goal is done`, with where the
work is. The exit codes and the `halt:` line do not change.

A loop stops for quality only when its tests get worse: fewer tests pass
than in the iteration before, or a test that passed now fails. A project
with no tests yet is not failing: when pytest collects no tests (its exit
code 5) the loop prints `tests: none yet`, judges the milestone on its own
acceptance and goes on. A milestone that is about tests is not done
until tests pass, and a loop whose goal is about tests does not end as
complete while none are collected. A milestone finished in the last
iteration is saved. Tests that were passing and are no longer collected
do count as worse. With a test command that is not pytest, exit
code 5 stays a failure. A lower
quality score alone never stops it. The refactor tax is not charged while
the loop runs the milestones of its own plan, since a plan to add
features adds code; a breach is written as a note in the iteration's
reflection and in `loop_report.json`. A resumed plan counts as its own only
when the repository does not ship `.ract/backlog.json`; a shipped one
keeps the tax, and the loop says so in one line. A loop that runs without
a plan keeps the tax, and stops with the words above. When a stop block lists
applied files, a failed step is named (`step 2 did not apply its change`)
instead of saying that nothing was applied.

If a provider call hangs, the loop enforces a per-iteration timeout (default 900s, configurable in code) and feeds the previous iteration's error, test output, and any missing Rootknot sidecars into the next prompt.

## Use built-in skills

RACT ships skill templates for common tasks (they are not signed):

```bash
ract skills list
ract skills install python-package
ract skills install-all
```

Shipped project templates: `python-package`, `cli-tool`. Skill packages under `ract skills` are catalogued separately from the `ract init --template` project scaffolds; run `ract skills list` for the shipped skill set.

## View run reports

After a loop or single run, inspect what happened:

```bash
ract report --last --config ract.yaml
```

The report shows the final decision, summary, handshake milestones, and per-iteration test results.

## Find a run's trace

Every run writes a trace: a file with one event per line. It records what the run did, and it holds digests and counts of the model requests and replies, not their text. The trace is kept in your user state folder, never in the project folder:

- on Windows, `%LOCALAPPDATA%\ract\`;
- on other systems, `$XDG_STATE_HOME/ract/`, or `~/.local/state/ract/` when `XDG_STATE_HOME` is not set.

Inside that folder, `runs/` holds one folder for each repository (named by a hash of its full path), and inside that one folder for each run. Each run folder holds `events.jsonl`.

A trace can grow to 64 MiB. When a run's trace would pass that size, the run stops with an error that names the limit. RACT does not delete traces; remove old runs by hand.

To check a run's trace:

```bash
ract verify --run <run_id>
```

Run it from the project folder the run used, because a trace is found by the repository's path. It prints how many events the trace has and whether the chain is valid, and it exits 0 when the trace is valid.

A trace keeps digests, not the text of the prompts. To keep each request body as well, use `ract run --keep-prompts`, or set `keep_prompts: true` under `trace:` in `ract.yaml`. Each kept body is redacted and at most 1 MiB; the bodies go in the `prompts/` folder beside `runs/`. This is off by default.

`ract doctor` reports how many runs and kept prompts there are, how large they are, and where the folders are.

[Run traces](TRACE.md) lists every file a run leaves in the state folder and what each command reads, and [the walk-through](ux/v07/J12_TRACE_INSPECT_AND_COMPARE.md) inspects and compares two runs step by step.

## Inspect a run

`ract trace inspect` reads a run's trace and prints its timeline: each step, the model requests by purpose with their token counts, the gate decisions, and why the run stopped. Under `prompt prefix` it lists each request with the first 12 characters of its prefix digest and whether the system text and tools are unchanged from the last request to the same provider and model (`first for this model`, `system and tools unchanged`, `system and tools changed`, or `not recorded`). The digest covers only the system text and the tool schemas, not the context, the files or what you typed, so a changed context still reads `system and tools unchanged`. The tool descriptions of configured MCP servers are text from those servers, and they do reach the plan request's system message, so they are in the digest too. The trace holds no provider cache counts, so the screen never says that a cache was hit. Give it the run id, as for `ract verify --run`:

```bash
ract trace inspect <run_id>
```

`ract run` ends, whether the run finished, failed or raised, with two lines on stderr: `run id: <run_id>` and the `ract trace inspect <run_id>` command that reads it. A run refused before its trace was opened prints neither. After a second Ctrl-C it also prints `ract trace repair <run_id> --apply`, which closes a trace the stop left open. `ract run --json` keeps stdout for its one JSON document and prints the same lines on stderr, with the trace's 32-character id.

A run that has no end event says so: the halt cause is shown as not recorded. To see what the model was sent for one request, add `--model-view`, which takes a step number, or `STEP.N` for request N of that step (request 1 by default):

```bash
ract trace inspect <run_id> --model-view 1
```

The model view prints the request's digest, and whether a body was kept (a body is kept only when prompts are kept: `--keep-prompts` or `keep_prompts: true` under `trace:`). It checks the kept body against the digest and prints one result word: `MODEL_VIEW_OK` when they match and the trace's hash chain verifies; `MODEL_VIEW_MISMATCH` otherwise, which exits 1; and `MODEL_VIEW_UNAVAILABLE` when no body was kept. Unavailable is not a failure. Add `--json` to either form to print one JSON document instead.

## Compare two runs

`ract eval compare` reads two runs, found by their run ids as for `ract trace inspect`, and prints them side by side: tool calls, requests by purpose, tokens in and out, gate denials, halt cause, step verdicts, verification and wall time. Then it prints each run's replay checklist result, `pass` or `fail`, with how many checks failed and how many were unavailable, and names each failing check. Verification reads `verified` when no check of the run fails.

```bash
ract eval compare <run_a> <run_b>
```

Tool calls count every call asked for, a refused one and one that ran without the tool gate (`tool.invocation.bypassed`) included. Gate denials count each refused tool call and each time the sandbox refused to enter a step (`sandbox.denied`). A milestone a person rejects is not a refused tool action and is not counted. A run with no end event shows `not finished`; a trace cut short by whole lines reads the same way, so to catch a cut, record the run with `ract trace anchor` and check it with `ract trace verify --anchor`. When both arguments name the same trace, the screen says so.

It exits 1 when either run fails a check, and names that run. A tool that ran without the tool gate fails the replay checklist's gate check. An unavailable check (nothing to check, such as a run with no retrieval) is never counted as a pass and never makes it exit 1. A run that cannot be read is refused with exit 2. Add `--json` to print one JSON document instead.

## Replay a run without a model

A run recorded with `--keep-prompts` (or `keep_prompts: true` under `trace:`) keeps each request body and each reply. `ract eval replay` builds that run's model requests again with the current provider code and the providers in your current `ract.yaml`, and answers each one from the recording, matched by its request digest. Nothing is sent to a model, and the offline switch is on while it runs.

```bash
ract eval replay <run_id>
```

It covers the provider side of a request: how the payload is built, the output cap, the reasoning effort, the secret scan and the reply parsing. The planner, the steps and the tools do not run, so no tool is called and nothing is approved. The first request that is not in the recording is a divergence: the screen names its request number and step, and it exits 1. A recorded request the current code no longer makes (a retry it skips, a request it refuses before sending, a provider no longer in `ract.yaml`) is a divergence too, and so is a reply the current code reads differently. A run that kept no bodies or replies, whose project item key is missing, or whose kept files no longer match the trace, is refused with exit 2, as is a `ract.yaml` whose providers cannot be built. The replay writes a run trace of its own, keeps a copy of the bodies and replies under its run id, and prints the `ract eval compare` command that reads the two side by side. Add `--json` to print one JSON document instead.

## Check your project before you ship

`ract ship` runs the gates listed in `ract.ship.yaml` at the project root.

```bash
ract ship init
ract ship check
ract ship report
ract ship verify
```

- `ract ship check` runs the gates and prints one line per gate. It ends with `result: pass (exit 0)` or `result: fail (exit 1)`. An invalid, missing or untrusted manifest exits 2. A gate that could not run says `not_run`, and that is never a pass.
- The manifest must be trusted first: run `ract trust`, or pass `--trust-project` for one run. Changing `ract.ship.yaml` makes the repository untrusted again until you run `ract trust`.
- A gate that runs a command from the repository's configuration needs `--allow-commands`: a command gate in the manifest, the coverage and mutation gates, which run `coverage_gate.command` and `mutation_gate.command` from `ract.yaml`, and an adapter gate whose definition is the repository's own (`.ract/verifiers/`). Without it that gate says `not_run`. With the network off (`--no-network` or `RACT_NO_NETWORK`) these gates say `not_run` too.
- `ract ship report` writes a report with the commit, the gate results and a digest, into the state folder, and also to the path you give with `--out`. The report is unsigned.
- `ract ship approve` records your approval at a terminal, and it is refused when there is no terminal. With the operator's key set up, the approval is signed. Without the key it is a note, and a note is not proof.
- `ract ship verify` checks the report against its commit. With `--require-approval` it exits 3 unless a signed approval of the report exists and verifies. A changed or stale report, a dirty tree or a blocking gate that did not pass exits 1 before that check is made.
- Each `ract ship` command takes `--json` and prints one JSON document.

RACT's own ship code never deploys, publishes, pushes, tags or merges. A
command gate runs the program its manifest names, and only with
`--allow-commands`.

[Ship checks](SHIP.md) says what each gate checks, why a gate says `not_run`, and what a pass means.

## Make a change as a sketch

```bash
ract sketch "add a retry to the fetch helper" --config ract.yaml
ract promote <id> --config ract.yaml
ract promote <id> --drop
```

- `ract sketch` runs one turn whose change is held, not reviewed or applied. Your files are not touched. The change is kept under `refs/ract/held/<id>` and listed in the user state folder with the label `unverified`, so `ract ship check` fails while it is held. Without a terminal it is refused unless you pass `--yolo`, and the change is still held.
- `ract promote <id>` runs the built-in gates of your trusted `ract.ship.yaml` on a clone of the repository, once on the held change and once on its base, and counts only what the change adds. Command gates, repository adapter gates and the coverage and mutation gates are not run, so they leave the change unverified. When the gates pass, the change is applied through the per-hunk review, and only onto the base it was made on.
- A change whose gates did not pass is applied only with `--accept-unverified --reason "<text>"` at a terminal. That is refused without a terminal and under `--yolo`, and it is recorded before anything is applied.
- `ract promote <id> --drop` removes the held change, its ref and any claim on it, and applies nothing.

## Operator handshakes

High-risk milestones (e.g., destructive operations) do not pause the loop. Instead, they are queued as handshakes for operator review:

```bash
ract handshakes list
ract handshakes approve <milestone-id>
ract handshakes reject <milestone-id>
ract handshakes defer <milestone-id>
```

## Toggles

- `--yolo`: execute without per-step approval (off by default; `--loop` refuses to run without it).
- `--auto`: prompt for approval before each step.
- `--reload`: run the intent again after a successful first run.
- `--stream`: stream provider responses to stdout as they are generated.
- `--self-test`: run pytest in the current folder and report the result. It
  runs that folder's tests, not a check of RACT itself. It needs pytest and
  times out after 300 seconds. It does not start when `sandbox.strict` is on.
  A folder with no tests gives a non-zero result (pytest exit 5).

## Next steps

- Read `ARCHITECTURE.md` to understand the runtime.
- Read `PROVIDER_SETUP.md` to connect your preferred LLM.
- Read `SKILL_AUTHORING.md` to create reusable skill templates.

<!-- RACT v0.7.1 - Evidence and Replay -->
