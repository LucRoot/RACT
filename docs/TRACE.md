# Run traces

Every run writes a trace: a file with one event per line, each event chained to
the one before it by a hash. It records what the run did. For each model request
it records digests and counts: what went into the request, the digest of the
request body as sent and the digest of the reply as received. The text itself is
left out of the trace (test:
`tests/test_v7_11_model_record.py::test_the_record_holds_digests_and_counts_never_the_text`).

This page says where a trace is kept, what files a run leaves, which command
reads what, and how `ract verify --run` and `ract doctor` report on runs. The
output below is real: it comes from
[a capture of two runs](ux/v07/captures/trace_walkthrough.txt) against the
scripted test server. The capture's header says what in it is made generic:
the temporary folder is `<tmp>`, the run ids are `aaaa...` and `bbbb...`, and
digests and token counts that change from run to run are `xxxx...` and `n`. To
follow the same steps yourself, see
[the walk-through](ux/v07/J12_TRACE_INSPECT_AND_COMPARE.md).

## Where runs live

Traces are kept in your user state folder:

- on Windows, `%LOCALAPPDATA%\ract\`;
- on other systems, `$XDG_STATE_HOME/ract/`, or `~/.local/state/ract/` when
  `XDG_STATE_HOME` is unset or empty.

A run writes its trace there and never in the project folder (test:
`tests/test_trace_docs_claims.py::test_a_run_writes_its_trace_in_the_state_folder_and_none_in_the_project`).

Inside the state folder these files belong to traces:

| Path in the state folder | What it is |
| --- | --- |
| `runs/<repository digest>/` | One folder per repository. The digest is the first 16 hexadecimal characters of the SHA-256 of the full path of the folder that holds the run's `ract.yaml`, with links resolved and, on Windows, the case folded. |
| `runs/<repository digest>/<run id>/events.jsonl` | The trace of one run. The run id is 32 hexadecimal characters. |
| `runs/<repository digest>/<run id>/<run id>.verify.json` | A checkpoint that `ract verify --run` and `ract trace verify` write when the chain verifies, named by the run id you gave. See [the checkpoint](#the-verify-checkpoint). |
| `runs/<repository digest>/run-<time>-<suffix>.json` | The checkpoint of a `ract run` that has not finished. Its name is the session name: `ract run --session run-<time>-<suffix> --resume` reads it. It is removed when the run completes; the trace stays. |
| `prompts/<run id>/<digest>.json` | A kept request body, one file per request, named by its digest, only when the run keeps prompts (see below). |
| `prompts/<run id>/<event id>.reply.json` | The reply to that request, kept beside it and named by the id of the request event it answers, when the run keeps prompts. `ract eval replay` reads the bodies and replies. |
| `keys/<repository digest>/trace/items.key` | The key the trace's digests are made with (HMAC-SHA256), made on first use. A short message cannot be guessed and confirmed from the trace without it (test: `tests/test_trace_keyed_items.py::test_an_offline_guess_at_the_plan_message_does_not_match`). |

Other files in the state folder belong to other parts of RACT: `keys/<id>.pem`
(the session and run signing keys), the other folders under
`keys/<repository digest>/`, `undo/` (the copies `/undo` restores), `ship/` (ship
reports and approvals, see [Ship checks](SHIP.md)), `egress.jsonl` (what left
the machine) and `snapshots/` (below).

A trace can grow to 64 MiB. When a run's trace would pass that size, the run
stops with an error that names the limit. RACT keeps traces and kept bodies
until you remove them by hand (tests:
`tests/test_v7_11_run_trace.py::test_nothing_deletes_a_trace`,
`tests/test_trace_docs_claims.py::test_no_documented_verb_removes_a_file_under_runs_or_prompts`).

### Kept request bodies

A trace keeps digests. To keep each request body as well, run with
`--keep-prompts` (`ract run`, `ract -p`), or set `keep_prompts: true` under
`trace:` in `ract.yaml`. Such a run keeps each reply too, masked the same way.
A run that does not ask keeps no body and no reply (test:
`tests/test_trace_docs_claims.py::test_a_run_without_keep_prompts_keeps_no_body`).

A kept body is the whole request as it was sent: the system text, the task, and
the project files and other context the request carried. Before it is stored,
only secret-shaped values in it are masked (test:
`tests/test_v7_11_model_record.py::test_a_kept_body_has_no_key_in_it`); the
rest of your code and words are stored as they were. A body over 1 MiB is left
out of the store and the trace says why. On Linux and macOS the `prompts/`
folders are readable by your user only (mode 0700; test:
`tests/test_v7_11_model_record.py::test_the_prompts_folder_is_private_on_posix`).
On Windows they get the permissions of your user profile's folder, which RACT
leaves as they are.

A kept body is checked against the digest the trace recorded for it, under the
repository's item key. A body that was changed fails that check. A body that
cannot be checked (the key is missing, or the trace was copied away from its
state folder) is listed as one that could not be checked; it is never counted
as a pass (test:
`tests/test_trace_keyed_digests.py::test_the_body_check_is_unavailable_without_the_key`).

### Working-tree snapshots

Before each turn that can write, RACT copies the project's tree into
`snapshots/<repository digest>/` in the same state folder, for `/rewind`. That
folder holds `snaps/<id>.json` (one record per snapshot: each path and the
digest of its content, and what was left out and why) and `objects/<first two
characters>/<rest of the SHA-256>` (one file per distinct content). When a
snapshot keeps the conversation, the session record and memory arena are
stored there too. The newest 20 snapshots are kept, with the contents they name.

A snapshot copies no file from a `.git` or `.ract` folder into the tree it
records, and no secret file (test:
`tests/test_trace_docs_claims.py::test_a_snapshot_lives_in_the_state_folder_and_copies_no_git_ract_or_secret_file`).
A secret file is known by its name and folder only (such as `.env`, `*.pem` or
`.ssh/`): a secret written inside an ordinary file, such as a key in
`src/settings.py`, is copied into the snapshot with the rest of that file (same
test). `/rewind` reads a snapshot's record and contents, takes a new snapshot
of the tree as it is now, then writes files back into the project. What
`/rewind` does, and the full list of names a snapshot leaves out, is in the
`/rewind` row of
[the session commands in the quickstart](QUICKSTART.md#work-inside-a-session).

## Finding a run

When a `ract run` has opened its trace, it ends by naming the run on stderr,
whether it finished or failed, with two lines from the capture:

```text
run id: run-20260101T000000Z-aaaaaa
inspect it: ract trace inspect run-20260101T000000Z-aaaaaa
```

The name it prints (`run-<time>-<suffix>`, the session name) finds the trace,
and so does the 32-character folder name the trace is kept under (tests:
`tests/test_trace_docs_claims.py::test_ract_run_prints_its_run_id_and_the_inspect_command`,
`tests/test_run_prints_run_id.py::test_a_failed_run_also_ends_with_its_run_id`).
With `--json` stdout stays one JSON document and these lines still go to
stderr (test:
`tests/test_run_prints_run_id.py::test_ract_run_json_keeps_stdout_one_document_and_names_the_run_on_stderr`).
After a hard stop (a second Ctrl-C) it also prints
`hint: ract trace repair <run id> --apply closes this run's trace`, because the
run may have no end event yet (test:
`tests/test_run_prints_run_id.py::test_the_hard_stop_names_the_repair_command`).
Otherwise the folder made last under your repository's
`runs/<repository digest>/` folder (by creation time) is your latest run.

Every command below takes a run id, and looks for it in the state folder first,
then under `evals/runs/<run id>/events.jsonl`; `ract trace --runs-root` and
`ract verify --runs-root` change that second folder, and the other commands
always use `evals/runs`. `ract trace` and its verbs (`inspect` among them) and `ract eval`
(`compare` and `replay`) find the repository from the current folder, or the
nearest folder above it that holds a `ract.yaml`, so they work from a
subfolder of the project (test:
`tests/test_trace_docs_claims.py::test_the_trace_verbs_find_the_repository_from_a_subfolder`).
`ract verify --run` uses the current folder, or the folder you give with
`--repo`.

The `ract trace` verbs and `ract eval compare` also take a path to an events
file or to a run folder. A trace reached through a link or a junction, or one
over 64 MiB, is refused: the `ract trace` verbs and `ract eval compare` exit 2,
and `ract verify --run` reports it and exits 1 (tests:
`tests/test_v7_11_run_trace.py::test_an_oversized_or_junctioned_trace_is_not_read`,
`tests/test_v7_11_run_trace.py::test_a_junction_in_the_trace_path_is_refused`,
`tests/test_v7_12_trace_inspect.py::test_an_over_cap_trace_is_refused_before_reading`).

## What each command reads

| Command | Reads | Writes |
| --- | --- | --- |
| `ract trace inspect <run_id>` | the trace; with `--model-view`, the kept body and the item key; with `--against-workspace`, the project files the request named | no file (test: `tests/test_trace_docs_claims.py::test_inspect_compare_and_doctor_change_no_file_in_the_state_folder`) |
| `ract eval compare <run_a> <run_b>` | both traces, their kept bodies and the item key | no file (test: `tests/test_trace_docs_claims.py::test_inspect_compare_and_doctor_change_no_file_in_the_state_folder`) |
| `ract verify --run <run_id>` | the whole trace, its kept bodies and the item key | the `.verify.json` checkpoint (test: `tests/test_trace_docs_claims.py::test_verify_adds_only_the_verify_checkpoint_beside_the_trace`) |
| `ract trace verify <run_id>` | the whole trace (and its checkpoint, as a cross-check), the kept bodies and the item key, and with `--anchor` the anchor file | the `.verify.json` checkpoint (test: `tests/test_trace_docs_claims.py::test_verify_adds_only_the_verify_checkpoint_beside_the_trace`) |
| `ract eval replay <run_id>` | the trace, its kept bodies and replies, the item key and the current `ract.yaml`; it sends nothing to a model (test: `tests/test_eval_replay.py::test_the_replay_reaches_no_socket_and_makes_no_http_client`) | a run trace of its own under a new run id, and `prompts/<its run id>/` with a copy of the kept bodies and replies it used; then it prints the `ract eval compare` command for the pair (test: `tests/test_trace_docs_claims.py::test_eval_replay_adds_only_its_own_trace_and_its_copy_of_bodies_and_replies`) |
| `ract trace anchor <run_id> <file>` | the trace | the new file you name; an existing file is refused (test: `tests/test_trace_anchor.py::test_an_anchor_is_never_overwritten`) |
| `ract trace export <run_id> --otel <file>` | the trace | the new local file you name, outside the project and RACT's state folders (tests: `tests/trace/test_otel_export.py::test_an_existing_file_is_refused_and_kept`, `tests/trace/test_otel_export.py::test_a_target_inside_a_protected_folder_is_refused`, `tests/trace/test_otel_export.py::test_a_network_path_is_refused`) |
| `ract trace repair <run_id>` | the trace | with `--apply`, close events appended to the trace and a torn last line trimmed |
| `ract trace to-test <run_id> --out <file>` | the trace | the test file you name |
| `ract trace replay`, `ract trace diff`, `ract trace fork` | the trace (replay also asks git for the project's HEAD) | no file (test: `tests/test_trace_docs_claims.py::test_inspect_compare_and_doctor_change_no_file_in_the_state_folder`) |
| plain `ract doctor` | for the runs report, the sizes of `runs/` and `prompts/` | no file (test: `tests/test_trace_docs_claims.py::test_inspect_compare_and_doctor_change_no_file_in_the_state_folder`) |

The same tests also check that the project folder and its `.git` folder, the
user configuration folder and the home folder are left as they were. Plain
`ract doctor` here means with no option: `--check-providers` contacts each
provider, `--prune-step-branches` deletes branches, and `--adapters
--allow-commands` starts the repository's tools to read their versions, and
never while the network is off (test:
`tests/test_v7_26_verifier_adapters_round3.py::test_doctor_does_not_start_a_repository_tool_with_the_network_off`).
Inspect, compare, the two
verify commands and plain `ract doctor` open no network connection (test:
`tests/test_trace_docs_claims.py::test_the_read_verbs_open_no_socket`).

### The verify checkpoint

The `.verify.json` checkpoint records how far the chain was last verified.
Every `ract trace verify` and `ract verify --run` walks the whole chain from
the first event; when a checkpoint is there, `ract trace verify` also checks
the events just before it against it, as a cross-check, and never skips an
event because of it (tests:
`tests/test_trace_verify_never_trusts_the_checkpoint.py::test_an_edit_100_events_before_the_checkpoint_is_caught`,
`tests/test_trace_verify_never_trusts_the_checkpoint.py::test_a_checkpoint_rewritten_to_match_does_not_hide_the_edit`,
`tests/test_trace_docs_claims.py::test_trace_verify_with_a_checkpoint_still_finds_an_early_edit`).
`ract trace verify --cold` leaves the checkpoint out of the check. The
checkpoint sits beside the trace, so anyone who can change the trace can change
it too: it is no protection. To tell later whether a trace was
cut short or rewritten, record it with `ract trace anchor` and keep the anchor
on another disk.

```bash
ract trace anchor <run_id> <file>            # a new file; an existing one is refused
ract trace verify <run_id> --anchor <file>   # exit 2 when the trace was cut short or rewritten since
ract trace export <run_id> --otel <file>     # a new local file outside the project and RACT's state folders
```

## `ract verify --run`

```bash
ract verify --run <run_id>
```

It checks the trace's hash chain from the first event, then each kept body
against its digest:

```text
$ ract verify --run aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
ract verify
run: aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
trace: valid (11 events; status VALID)
```

A last line follows, the same for every run: it says that command records are
kept in the user state folder and are not signed. Every line is folded to the
terminal's width, held between 40 and 80 columns (test:
`tests/test_long_lines_fit_the_screen.py::test_ract_verify_report_lines_fit`).

- Exit 0: the chain is valid and every kept body that could be checked matches.
- Exit 1: the chain is broken, a trace in the state folder's `runs/` holds
  events of another run (the check is made only there), the trace is empty, or
  a kept body does not match (tests:
  `tests/test_trace_docs_claims.py::test_a_trace_in_the_state_folder_with_another_runs_events_fails_verify`,
  `tests/test_v7_11_model_record.py::test_ract_verify_fails_on_a_tampered_kept_body`).
  A changed body is named by its request number, as in
  `kept bodies: request 2 does not match its record`.
- Exit 2: no trace was found for the run (`trace: none recorded for this run`)
  and no commit range was given (test:
  `tests/test_trace_docs_claims.py::test_verify_run_with_no_trace_and_no_range_exits_2`).

A kept body that could not be checked is listed under "could not check" and
leaves the exit code as it is (test:
`tests/test_trace_kept_body_checks.py::test_a_copied_trace_lists_its_kept_bodies_as_not_checked`).

## `ract doctor`'s runs report

When `ract doctor` finds and reads `ract.yaml`, its `trace_storage` row counts
the runs (each run folder under `runs/`) and the runs with kept prompts, gives
their size, and names both folders. The row always passes. From the capture
(`ract doctor --json`, the `trace_storage` check only):

`Run traces: 2 runs, 0.0 MiB in <tmp>/state/ract/runs; kept prompts: 1 run, 0.0 MiB in <tmp>/state/ract/prompts. RACT never deletes them; remove old runs by hand.`
The tests that hold RACT to that last sentence are
`tests/test_v7_11_run_trace.py::test_nothing_deletes_a_trace` and
`tests/test_trace_docs_claims.py::test_no_documented_verb_removes_a_file_under_runs_or_prompts`.

## What this version records

- A single `ract run` writes one `run.started` event and one end event
  (`run.completed`, or `run.aborted` for a run that did not finish), so
  `ract trace inspect` and `ract eval compare` show its halt cause and the
  replay checklist checks it (tests:
  `tests/test_trace_docs_claims.py::test_a_single_run_writes_one_start_and_one_end_event`,
  `tests/test_single_run_end_event.py::test_a_run_that_did_not_finish_ends_with_run_aborted_and_its_word`).
  A trace written by an earlier version, with no end event, still verifies
  (test:
  `tests/test_single_run_end_event.py::test_an_old_trace_with_no_end_event_still_verifies`);
  its halt cause reads not recorded.
- `--model-view` takes a step number. The plan request comes before step 1 and
  has no step number, so the model view does not show it; `ract verify --run`
  and the replay checklist check its kept body (test:
  `tests/test_trace_docs_claims.py::test_the_model_view_counts_only_numbered_steps`).
