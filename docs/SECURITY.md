# RACT security

This page says what has been checked, by whom and when, what RACT trusts, and where each input is checked. It does not claim confinement the backend does not give.

## Audit status

| Record | Date | What it covers | Status |
|--------|------|----------------|--------|
| Grand audit of the v0.6 workstream | 2026-10-22 | the journeys J1 to J10 on the scripted model server, the outbound request inventory, the commit sites, the diff applier, the secret scanner | findings recorded on the project board; the open ones are gated |
| Builder audit | 2026-10-22 | dead code, skipped tests, platform assumptions, the repository-supplied execution and egress inventory (S-025) | S-025 is marked done on the board, with its open leaves listed there |
| Gate economics | 2026-10-22 | the test gate's cost on the development machine | evidence only |

Open at the time of writing (each is a board finding, gated where the board says so):

- Nothing has run on Linux or macOS in the record; the POSIX path of the terminal driver is untested (G-06).
- A tier-2 action that requires a handshake is treated as allowed and no handshake is created (S-004).
- The handshake file is not signed and is not locked (S-005).
- Sandbox confinement is not enforced on Windows without WSL2 (see below).

The audit records are kept in the project's coordination folder, which is not part of this repository. Each finding has an identifier on the project board. The board is the source of truth for status; this page is updated when a finding is closed.

## What is trusted

- The user at the terminal, and the files the user owns in the project.
- The configuration the user wrote in `ract.yaml` and in the user state directory.

## What is not trusted

- A repository's files, including files a clone brings in and any `.ract/` or `.rack/` folder it ships.
- Model output, tool output and hook output.
- Text in a file the model reads, which is repository content and reaches the model as untrusted input.

## Where each input is checked

| Input | Check |
|-------|-------|
| A file a step writes | the write gate (`src/ract/write_gate.py`): parse of new Python, the diff against the old file, the byte-order rule |
| A path in a plan or a reply | the workspace path jail (`src/ract/workspace_path.py`): a path that leaves the workspace, a Windows device name, an alternate stream, or (for a write) a hard link is refused |
| A file the operator did not write | the untrusted file reader (`src/ract/untrusted_file.py`): a link is refused, the size is capped, the real path must stay under the root |
| An extension or an instruction file from a repository | the trust store (`src/ract/trust.py`): untrusted until the user runs `ract trust`; see "Pinned definitions" below |
| A playbook or role | read only from RACT's own package (`src/ract/roles/loader.py`, `src/ract/playbooks/loader.py`); none is read from a repository |
| An MCP server's tool definitions | the approved definitions (`src/ract/mcp_tool_pins.py`): a changed or new tool is not offered or callable until approved |
| An MCP server's reply | the MCP client (`src/ract/mcp_adapter.py`): capped, matched to the request, requests for input refused; see [MCP_CONFORMANCE.md](MCP_CONFORMANCE.md) |
| Text printed to a terminal | `safe_text` (`src/ract/session_events.py`): control and bidirectional characters are shown escaped |
| Text sent to a provider | the egress scan (`src/ract/egress_scan.py`) and the egress ledger (`src/ract/egress_ledger.py`); credentials are redacted (`src/ract/redaction.py`) |
| A sandboxed command | the sandbox backend. Where the backend does not enforce, the run records `sandbox.unenforced` and the page says "declared, not enforced". |

A key or token RACT resolves (a provider key, a search key, the GitHub release token) is masked
by its exact value wherever text is redacted, including the body a server sends back in an
error: a server that echoes the key in a 401 shows it masked (B-165). Masking by value needs at
least eight characters; a shorter secret is not masked by value, only by the secret patterns.

## Pinned definitions

What a repository names is hashed when the operator approves it, and a change
makes it inert until the operator approves it again.

- **Commands and endpoints.** Hook files (their bytes), every MCP server
  entry (byte for byte, in canonical form), an internal provider command, the
  coverage and mutation gate commands, a model or search endpoint the
  repository chose, and the sandbox allowlist are trust items. A change to any
  of them makes the repository untrusted until `ract trust` or a "run once"
  answer at a terminal; the prompt lists every item, escaped.
- **Instruction files.** RACT puts two kinds of repository file in front of
  the model as instructions: the planning prompt (`<prompts_dir>/manager.txt`)
  and the skill the config names (`.ract/skills/<name>.json`). A planning
  prompt that differs from RACT's own, and a named skill, are trust items
  covering the file's bytes, and the prompt shows what they change against
  RACT's own text as a diff, with control, direction, zero-width, format and
  tag characters shown as escapes; a direction or tag character in the
  file refuses the item. Untrusted, RACT's own planning prompt is
  used and no skill is added; one line says so. `prompts_dir` must be one
  plain folder name inside the repository, and a prompt that is a link, is
  over 64 KiB or lies outside the repository is never used, trusted or not:
  RACT's own prompt is used and one line says so, and the rest of the trust
  decision is not held up by it. A run never copies a skill from a legacy
  `skills/` folder into `.ract/skills`; only `ract skills` commands and
  `ract init` do. RACT does not read files such as `RACT.md` or `AGENTS.md`
  as instructions. Like any project file, such a file (and a legacy skill
  file) can be sent to the model as project content, inside the context
  block, in a trusted or untrusted run.
- **MCP tool definitions.** A tool is offered to the model and callable only
  while its definition (name, description, input schema and annotations, in
  canonical JSON) is one the operator approved at a terminal. The first
  listing of a server's tools is shown in full; a later change, or a new
  tool, is shown as a diff against the approved definition; every hidden
  character is shown as an escape, and a definition with a direction or tag
  character is refused, never put up for approval. A long review is shown in
  pages of at most 4000 lines, each approved or skipped on its own; a single
  definition longer than a page is refused. With nobody to ask (a headless run, a
  session's event stream) the tools are refused, and one line names them and
  says to run `ract mcp list` at a terminal. Approvals of a trusted
  repository are stored in the user state folder by trust record and server
  entry, under a file lock; after a "run once" answer an approval lasts for
  the process, and the stored approvals still apply. A store RACT cannot read
  approves nothing and is set aside, never written over; every later review
  names the set-aside file. An approval given under "run once" is never
  written to the store. Each decision is
  recorded as `mcp.tool_definitions.decided` in the run's trace.
  `ract trust --remove` drops the approved definitions with the trust.
- **Before trust.** In an untrusted repository no command it names is run,
  and no endpoint only it chose is contacted (a loopback address, or a host
  the operator chose, is not an item). Its instruction files are hashed for
  the trust decision and shown to the operator, escaped, in the trust prompt;
  none reaches the model as instructions.

## Declared, not enforced

On Windows without WSL2, the sandbox backend does not enforce confinement. The stub backend emits `sandbox.unenforced` into the event log when it runs a command. Read every sandbox claim in this page and in the other documents as a declaration of intent unless the run record shows `sandbox.granted`.

## Commands under a grant

A command runs only under a signed tier-3 grant and, in `ask` mode, only after you answer its prompt (ADR-0048 D5, D6). It never runs through a shell; its environment is the scrubbed allowlist plus the rule's `env_extra`, with no `RACT_*` name except `RACT_RUN_ID`; its home folders are a temporary folder of the step. No backend confines commands yet on any platform, so the process, memory and CPU limits and "network off" are not enforced; the wall-clock timeout is. Each run is recorded in the project's `commands.jsonl` in the user state folder: command records are in the trace; they are not part of the signed Rootknot. Each record also keeps `started`, when the command started (ISO 8601 UTC, from the wall clock), `test_counts`, the passed, failed and skipped counts of a test run read from the last summary line of its output (null otherwise), `changed_files`, the files in the worktree the command changed, from a comparison of the tree before and after it (a tracked file always counts; untracked caches, environments, build and coverage output are left out), and `changes_unknown`, why that comparison was not possible (empty when it was; such a run backs no claim). The counts are for display only, because code the run executes can print such a line; the verdict reads the exit code. A changed file counts as a change after the run, so the run is no receipt for it. A record written before these fields existed has none of them, and reads the same.

`RACT_FAKE_RUNNER` names a JSON script of results that answers each command instead of running it. It exists for RACT's own tests and walkthroughs, which never run a command; every result it gives says `runner: fake`, and a fake run never makes a turn verified.

## Which rule decides

Rules come from three layers, highest first: your user configuration
(`config.yaml` in the user config folder), the project's signed policy, and
the approvals you gave in this session. A deny beats an allow in every layer,
whatever order the rules are written in, and a lower layer can only narrow
what a higher one set: a project allow never lifts a user deny, and a session
approval counts only after the project's rule has matched. A rule names the
program by its plain name (`git`, not a path); the program is compared by
that name however the command spells it (`bin/git.exe` is `git`), and a deny
rule's next word must come after only options and their values, and its
remaining words in order anywhere after that, so `[git, push]` also covers
`git -C . push` and `[git, push, --force]` covers `git push origin --force`.
An interpreter's clustered options are read as it reads them (`python -mpip`
is `python -m pip`). Option aliases are not folded (`-f` is not `--force`),
and a program name is matched as written apart from case, `.exe` and a
python version (`pip3` is not `pip`): deny each spelling you mean. Rules
never match the raw command text.

The user file may hold:

```yaml
commands:
  deny:
    - [git, push]
tier3: disabled        # or enabled (the default)
max_mode: ask          # or allowlist (the default): a ceiling on the session mode
```

It is read with a size cap and parsed in a bounded child process. A user
file that cannot be read, is reached through a link, or holds anything else
refuses tier 3 (commands and web fetch) for every project until it is fixed,
and says why. Each tier-3 decision is recorded in
the run's trace as `policy.decided`, naming the layer and the rule. There is
no organisation layer above the user in this release.

## Commands that delete or overwrite

A command the model proposes runs as a list of words, never through a shell,
so nothing expands `$HOME`, `~` or `%USERPROFILE%`, and a `*` or `[id]` is a
literal file name. For these programs every word that can name a place (each
operand, each option's value such as `-o ../x` or `--target=/etc`, and the
path part of an option cluster such as `-t/etc`) must be a plain path inside
the workspace. RACT does not try to tell which word a program writes to: it
judges them all, so copying from outside the workspace with one of these
programs is refused too (copy such files in yourself). The programs:

- delete or wipe: `rm`, `rmdir`, `del`, `erase`, `rd`, `unlink`, `shred`,
  `srm`, `trash`, `trash-put`, `gio trash`, `rimraf`, `wipefs`, `mkfs`,
  `format`, `cipher /w`, `find -delete` (and `find -exec rm`),
  `git clean -f`, `git worktree remove`;
- move or overwrite: `mv`, `move`, `ren`, `cp`, `copy`, `install`, `ln`,
  `robocopy`, `xcopy`, `rsync`, `dd`, `truncate`, `tee`, `sort -o`;
- download or extract into: `curl -o`, `wget -O`, `tar -C`, `unzip -d`,
  `7z -o`, `python -m zipfile -e`, `find -fprint`;
- change permissions or owner: `chmod`, `chown`, `chgrp`, `chattr`,
  `takeown`, `icacls`.

The same programs run through `busybox`, `toybox`, `npx` and the like are
covered. A word with `$`, a backtick, a leading `~` or `%NAME%`, an empty
word, a remote target (`host:path`), the filesystem root, a whole drive,
your home folder, the workspace root for a delete, and any path outside the
workspace are refused, whatever rule allows the program, and so is `tar -P`.
`GIT_DIR` and `GIT_WORK_TREE` set for a `git clean` are judged too. Other
programs are not guarded by this check. It reads the command's words only: a script the
model writes and then runs does whatever its code says, and no check of
command text sees inside it. The sandbox, where one enforces, is the real
boundary; on a platform without one nothing confines it.

## Commands on Windows

On Windows no backend confines a command yet. A tier-3 command (`run_tests`,
the verifiers, `git push`) runs with your user's rights, in the step's
worktree, with the environment allowlist, a wall-clock timeout, and network
off asked of the command through its proxy settings, not enforced. Every
grant on Windows says `sandbox: best_effort`, the tier-3 prompt says "best
effort: not enforced on this machine", and `ract doctor --sandbox` says the
same. WSL2, a container backend and a low-integrity experiment are card
B-028; nothing is installed for them. On Linux, a tier-3 command runs inside
bubblewrap only after its self-test proves that a write outside the
workspace and a network connection are refused (B-114); `ract doctor
--sandbox` runs that self-test and reports it.
