# Design notes for the operator's three questions (V7-X1)

Status: design only, no code. Written 2026-11-04 on `next` `06ba7af2`. The operator decides each question
before any code is written. Each section gives the facts from the code, the options, a recommendation, and what
the choice changes in the threat model.

## 1. The `!` shell escape

**What the code does now (`src/ract/repl.py`, `_cmd_shell`).** A line that starts with `!` runs in the project
folder through the system shell, as the user. A plain command of words with nothing waiting at the console runs
unasked: the keystrokes are the consent. Anything else (a bracketed paste, more than one command, or more input
already waiting) asks once before it runs, since pasted text is not keystrokes; a very large or slow paste may
not be recognised as a paste, and the banner says so. The line
prints `running as you, in <folder>: <command>` and a notice that the machine cannot confine the command and
that known keys are masked in the output while other secrets it prints are not. Stdout is printed (at most 60
lines), stderr (at most 20 lines), then the exit
code. The model never reaches this path, and the output is not sent to the model. The command leaves one record
(kind `shell_escape`) in the user state folder's `commands.jsonl`: the line, the folder, the exit code and the
time, never the output.

**Questions the operator decides.**

1. Whose authority? Today: the user's keystrokes, with no grant. Option A keeps that. Option B asks once per
   session when the line looks pasted (a bracketed paste, or a line of more than one command).
2. What is logged? Today: nothing. Option A: keep it unlogged. Option B: append one record to
   `.ract/commands.jsonl` with the command, the folder, the exit code and the time, and no output. Option B is
   a new record kind, so it needs an approved name (it is not on the list of approved names): an ESCALATE is required first.
3. Does the output reach the model? Today: no. Recommendation: keep it that way. A later explicit choice
   (`!!` or a question after the run) would send the output as untrusted data, labelled as the tool result
   labels it.
4. Does it need its own grant tier? Recommendation: no. A tier-3 grant would make the typist ask for consent
   they have already given with the keystrokes, and it would not confine the command either (the notice says so).

**Recommendation.** Option B for the record (one line per escape in `.ract/commands.jsonl`, no output), with the
redaction of the known keys applied to the printed output (the V7-05 known-value redactor; it cannot catch an
unknown secret, and the notice says so). Output stays out of the model. One confirmation for a pasted line.

**Threat model.** A pasted command from a web page runs as the user with the user's rights: that is the main
risk, and the paste confirmation is its answer. The record makes an escape visible in the history afterwards.
Printed output can carry a secret that the redactor does not know; the notice already says that.

## 2. Allow for this session, in the approval prompt

**What the code does now.** The tier-2 and tier-3 prompts offer `s for this session`. The choice is stored as an
exact key (the exact argv for a command, the exact path for a write) for the rest of the session. It is not
written to the signed grant. The largest mode is shown by `/permissions`.

**Options.**

- A. Keep exact matching, and make the prompt say what the choice covers (`covers this exact command only`).
  This matches the network prompt, which already says `this URL only`.
- B. Prefix matching (for example `python -m pytest *`). More convenient, and a wider grant: a model can reuse
  any argument that starts the same way.
- C. Per tool category for the session. The widest; it hides what is allowed.

**Recommendation.** Option A, with its scope written in the prompt, and `/permissions` listing the session
choices with a way to drop one. It answers "how discoverable and how safe" for the common case without widening
what a model may run. The prompt wording is a string change, and the list is a screen change; neither needs a
new config key.

**Threat model.** Exact matching keeps the set of commands fixed by the user's own answer. Prefix matching would
let a model extend that set without asking, which the signed grant is meant to prevent. The session choice is
memory only: a new session asks again.

## 3. A mid-turn interrupt at the next checkpoint

**What the code does now.** The QUICKSTART says Ctrl-C during a running turn takes effect only when the turn ends
(the "Known limits in this release" line). The executor already has an interrupted-step state: an interrupted
step is skipped and recorded as such.

**Options.**

- A. Keep: the interrupt waits for the turn to end.
- B. The first Ctrl-C sets a flag that the loop checks between steps and between tool calls; the step in hand
  finishes, the next one does not start, and the transcript shows `interrupted at the next checkpoint`. A second
  Ctrl-C ends the wait at once.
- C. B, and additionally close the model's HTTP stream at once when the flag is set (no state change: the reply
  is discarded and the step is marked interrupted), and stop a running tool's whole process tree (on Windows with
  `taskkill /T`, as the process-tree rule requires).

**Recommendation.** Option C, in two stages. Stage one is B: the flag and the checkpoint, which is safe because
writes already happen per file. Stage two closes a stream and stops a tool tree, which needs its own tests on
Windows and POSIX. The interrupted step must be recorded as interrupted, never as done.

**Threat model.** The risk is a half-applied change. Per-file writes are atomic and the step's state records
the interruption, so a change is either applied with its record or not applied. A process that keeps running
after the interrupt would be an orphan: the tree stop in stage two is what prevents it, and it must be tested
on both platforms before it ships.

## What the operator needs to answer

1. `!`: option A or B for the record; approve the record name if B (ESCALATE first).
2. Session allow: option A, B or C.
3. Interrupt: option A, B or C.
