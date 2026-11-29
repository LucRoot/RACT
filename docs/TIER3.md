# Tier 3: letting RACT run a command

This page is for a user who wants RACT to run a command, such as your test runner, without a
question each time. It says what tier 3 is, why it is off by default, how to grant it, how to read
the prompts, and how to take the grant back. Every quoted line is text RACT prints.

## What tier 3 is, and why it is off

RACT sorts what a model may do into tiers. Tier 0 reads, tier 1 writes files in the project, tier 2
changes things RACT can reverse or that touch control files, and tier 3 runs a command.

Tier 3 is off until you give a grant. With no grant the status line says:

```text
T3 off (no grant)
```

A grant is a signed file in your project, `.ract/policy.yaml`. RACT checks the signature with your
operator key before it uses the file. A repository you cloned cannot grant itself tier 3: its file
does not verify under your key.

## The guided grant

You need one grant for the project's test runner. The guided flow makes it in one run:

```bash
ract policy init --guided
```

The flow does these steps, in order, and prints each one:

1. It finds the test runner from the files in the project. The line says what it found, for example
   `found the test runner: pytest` and the file it saw the runner in.
2. It proposes the narrowest rule for that runner. The rule allows one command, and each field gets
   one line. For `python -m pytest` the lines say what the rule allows, that network is off, that the
   time limit is 15 minutes, that the command starts in the step's folder, and that its home folder is
   a temporary one.
3. If the sandbox on this machine does not enforce, the network line says so. It reads
   `network: off: declared off; this machine does not enforce it`, and the flow adds
   `it runs with your user's rights on this machine`. A grant that says `sandbox: best_effort` is
   honest about that.
4. It shows the policy file as a diff before anything is written.
5. It asks `sign this rule? [y]es, sign once  [n]o, sign nothing`. Answer `n` and nothing is signed.
6. For `y` it asks for the passphrase of your operator key. The prompt reads
   `passphrase for the operator key (typed here; never read from an environment variable)`.
   Without a terminal it says `no terminal to type a passphrase at: nothing was signed`.
7. The result reads `signed: rule <id> expires <date>`, then `status line now: T3 ask`.

A new user with a test runner should reach the signed result in under two minutes.

## Let RACT run your tests

The shortest path: run `ract setup` and say yes to the last question, or run
`ract policy init --guided` any time. Both write the same signed grant, and
both say plainly what the sandbox on this machine does and does not
enforce. Then, in a session, `/test` runs the granted test command and shows
the result; the session status line says what the grant lets RACT run. You
can take it back with `ract policy revoke`.

## The status line

The status line shows the state of tier 3. These are the states, in the words RACT prints:

| Line | What it means |
|------|---------------|
| `T3 off (no grant)` | No grant is on file. Tier 3 commands are refused. |
| `T3 off (grant expired <date>)` | A grant was on file and its date has passed. Renew it. |
| `T3 ask` | A grant holds. Each tier 3 command asks you first. |
| `T3 allowlist` | A grant holds. A command that matches an allow rule runs without asking. |
| `UNRESTRICTED (signed grant)` | Not reachable from a grant: the signing step refuses `max_mode: unrestricted` on a machine where no sandbox confines commands. |
| `T3 suspended: policy changed` | The policy file or its signature changed during this session. Tier 3 is off until you confirm the change. |

A grant that expires within seven days adds one notice at the start of a session:
`notice: the signed grant expires <when> (<date>); sign it again before then`.

## Reading an approval prompt

Before a tier 3 command runs in `ask` mode, RACT shows the question:

```text
run this command? (tier 3)
argv: python -m pytest tests/
executable: <path>
cwd: <folder>
network: off
sandbox: best effort, not enforced on this machine (<backend>)
```

It then lists the choices: `[o]nce  [s]ession  [a]lways  [d]eny`. The four words are the choices you
type (`o`, `s`, `a` or `d`, or the whole word). What each one keeps is set by ADR-0048 D6: `once`
is for this exact command and this step, `session` for a command prefix until the session ends, and
`always` for an allow rule in the policy file. Check `/permissions` after you choose `always` to see
the rule it made. `deny` refuses the command.

The line that starts with `the model says (model text, not checked):` is the model's reason. Read it
as the model's claim, not as a check.

RACT can ask this question for a run it starts itself. When a step's summary,
or the turn's answer, says the tests pass, lint is clean or the build works,
and no run of that kind after the last change backs it, RACT runs the grant's
rule for that kind to check. The question is the same, and so is the answer:
no grant, no rule, nobody to ask or a no means nothing runs, and the summary
says "not verified" with the reason. Each step that makes such a claim can
ask once per kind, and not at all when a run of that kind after the last
change already failed.

An allow rule does not answer for every file. A test file, a conftest file or a runner configuration
file that the model wrote in this session, or that changed since you signed the grant, asks again:

```text
this file runs your tests and it changed
file: <path>
why it asks now: written by the model this session
an allow rule does not answer for it
[y]es, once  [n]o
```

### When a proposal follows fetched text

Every tool result reaches the model inside a delimiter that names where it came from (`file`, `command output`, `fetched page`, `search result`) and says it is data, not instructions. When a page RACT fetched was in front of the model before a proposal, the prompt shows one line, `follows fetched page from <host>`, and the proposal always asks: an allow rule or a "for this session" answer does not run it. Your yes clears the line for the proposals after it.

### When the session holds external content

Each tool carries labels for three things: `read_private` (it can read
private data), `read_external` (what it returns can carry text from another
host) and `write_external` (it can use the network or write outside the
workspace, whether or not a sandbox confines it on this machine). Private
data means files outside the workspace, secret-shaped files, `.git` and
`.ract` internals, and RACT's state folder; a secret inside an ordinary
project file is project content, not private data, by this rule.

| Tool | Labels | Why |
|---|---|---|
| `read_file`, `list_dir`, `glob`, `grep`, `repo_map` | none | paths stay inside the project and the never-sent rule (secret-shaped names, `.git`, `.ract`) holds |
| `write_file`, `edit_file`, `delete_file`, `move_file`, `apply_patch` | none | every write goes through the one path jail inside the project |
| `todo` | none | it reads and writes nothing |
| `read_masked` | none | it reads back an output RACT kept in its own store; that output's tool set the flag when it first returned, and masking or compaction never clears it |
| `git_status`, `git_log` | none | names, authors, dates and subjects only |
| `git_add`, `git_commit`, `git_branch`, `git_worktree` | none | they change the repository inside the project |
| `git_diff` | `read_private` | it shows the content of any tracked file, a secret-shaped one too |
| `run_tests` and the other `run_` checks | `read_private`, `write_external` | a command runs with your user's rights unless a sandbox confines it |
| `git_push` | `read_private`, `read_external`, `write_external` | a command that sends to a remote, whose messages come back in its output |
| `web_fetch`, `web_search` | `read_external`, `write_external` | the request goes out and the answer comes in |
| any MCP tool, or a tool with no labels | all three | not known, so treated as all three |

The session's flag is set the first time external content enters: a tool
labelled `read_external` returns a result, an MCP server answers a call
(a result, an error or a failure message), a configured web retrieval gets
a reply, or a command whose rule turns the network on returns. An MCP
server's answer to the tool listing a call needs first sets it too, an
error included. An MCP server's tool definitions do not set it: a run
offers only definitions a person approved (see "Pinned definitions" in
SECURITY.md). A refused or declined fetch does not set it; a refusal
passes on at most a short, scanned piece of what a server sent (its
content type or coding).

What does not set it: a command whose grant rule says `network: false`,
on a machine where that is not enforced (the question's network line says
`off (not enforced on this machine)`), can still reach the network and
print what it fetched. That output does not set the flag. Only a sandbox
that enforces the network setting closes this.

A configured web retrieval (`retrieval.adapter: web` in `ract.yaml`) sends
the request's intent to the search service on every run, and in loop mode
the iteration's memory and feedback too. It is not asked about; its reply
sets the flag.

Two more requests go out while the flag is held, without a question. The
advisory reviewer, when it is on, sends your message for the run and the
action as the question shows it to the provider slot you named for it,
both masked, and recorded in the egress ledger; it can only add a line to
a question and never approves anything. When a step's conversation is
compacted near the model's window, the summary request goes to the step's
own model.

Once the flag is set, every action labelled `write_external` asks you,
every time, when the session can also reach private data. That leg is read
from the labels: it holds when any tool is labelled `read_private`, and the
command tools and `git_diff` are, so today it always holds. No allow rule,
`allowlist` mode, "for this session" answer, step approval or `--yolo`
covers such an action. The question shows one line that starts with
`asked every time: this session holds external content` and names where
it came from. A fetch is itself `read_external` and `write_external`, so
a fetch never offers a "for this session" answer: after it, every fetch
asks. Where nobody can answer (a headless run, `--no-prompt`), the
question is a recorded denial, as every unanswered question is.

The flag is held in the RACT process's memory. No tool, model text, hook or
`/permissions` command clears it, and `/session new` and `/resume` keep it;
only a new RACT process starts clear. The session record keeps it
(`external_content: true`), because a resume puts the earlier steps'
outcomes, an MCP server's answer among them, back in front of the model:
a later process that resumes such a session holds external content from
the start. A record written before the field existed is treated the same
way when any of its outcomes is an answer. The loop asks no question
before its own test run or its lint and type check, so once the flag is
set they do not run, the iteration is not verified, and the loop stops
there with that reason. A run in an existing session (`--session`, with
or without `--resume` or `--force`) replays that session's memory, so it
holds the flag when the record says so, when the record cannot be read,
or when the memory holds an answered outcome; any value of the record's
field other than `false` holds it. A resumed loop holds it when its saved
state says so (or, for older saved state, when any iteration recorded an
error). The flag
only adds a question: it never approves anything and never lowers a tier.
A claim check RACT runs itself takes the same command path and asks too.
The `/test` command you type is your own answer to that question.

## The commands

- `/permissions` shows the rules, the deny rules, the largest mode, the expiry, and the sandbox line.
- `/permissions allowlist` sets the session so a command that matches an allow rule runs
  without asking. It needs a grant that holds with `max_mode: allowlist`; with a grant whose
  largest mode is `ask`, the command says so and the session stays in `ask`.
  `/permissions ask` sets the session back to asking before each tier 3 command.
- `/permissions lock` closes the signing key that is unlocked in memory. The key line then reads
  `Signing key: locked; signing asks for the passphrase.`
- `/permissions resume` shows what changed in the policy file after a suspension and asks you to
  confirm it. Until you do, the status line reads `T3 suspended: policy changed`.

Session approvals do not carry over to `/resume`.

## Best effort on this machine

On Windows without WSL2 or a container, RACT cannot confine a command, and the sandbox line says so:
`sandbox: best effort, not enforced on this machine`. A grant for this machine must say
`sandbox: best_effort`, and the interface repeats it at each prompt. Treat a command run under
best effort as a command with your user's rights.

## Revoking and renewing

- To renew before the date, run `ract policy sign` again. It asks for the passphrase before it signs.
- To take a grant back, run `ract policy revoke`. It prints
  `revoked the grant <digest>: its signature is deleted and its digest is listed`.
- A grant that has expired reads `T3 off (grant expired <date>)` on the status line until you sign a
  new one.

## What tier 3 does not do

It does not run headless: a `ract -p` or CI run records tier 3 as off, and a tier-3 tool call with nobody to ask is refused and recorded as a denial, whether or not a rule matches.
It does not let `--yolo` through: `--yolo` never lifts tier 3. A command that needs an answer and
gets none is refused.
