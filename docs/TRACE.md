# Run traces

Every run writes a trace: a file with one event per line, each event chained to
the one before it by a hash. It records what the run did. For each model request
it records digests and counts: what went into the request, the digest of the
request body as sent and the digest of the reply as received (the text is left
out; test: `tests/test_v7_11_model_record.py::test_the_record_holds_digests_and_counts_never_the_text`).

This page says where a trace is kept, what files a run leaves, which command
reads what, and how `ract verify --run` and `ract doctor` report on runs. The
output below is real: it comes from
[a capture of two runs](ux/v07/captures/trace_walkthrough.txt) against the
scripted test server, with the temporary folder shown as `<tmp>` and the run
ids shown as `aaaa...` and `bbbb...`. To follow the same steps yourself, see
[the walk-through](ux/v07/J12_TRACE_INSPECT_AND_COMPARE.md).

## Where runs live

Traces are kept in your user state folder:

- on Windows, `%LOCALAPPDATA%\ract\`;
- on other systems, `$XDG_STATE_HOME/ract/`, or `~/.local/state/ract/` when
  `XDG_STATE_HOME` is not set.

A run writes its trace there and never in the project folder (test:
`tests/test_trace_docs_claims.py::test_a_run_writes_its_trace_in_the_state_folder_and_none_in_the_project`).

Inside the state folder these files belong to traces:

| Path in the state folder | What it is |
| --- | --- |
| `runs/<repository digest>/` | One folder per repository. The digest is the first 16 hexadecimal characters of the SHA-256 of the resolved full path of the folder that holds the run's `ract.yaml`. |
| `runs/<repository digest>/<run id>/events.jsonl` | The trace of one run. The run id is 32 hexadecimal characters. |
| `runs/<repository digest>/<run id>/<run id>.verify.json` | A checkpoint that `ract verify --run` and `ract trace verify` write when the chain verifies, named by the run id you gave, so the next `ract trace verify` can start where the last one stopped. `ract trace verify --cold` reads the whole trace without it. |
| `runs/<repository digest>/run-<time>-<suffix>.json` | The checkpoint of a `ract run` that has not finished; `ract run --session <name> --resume` reads it. It is removed when the run completes; the trace stays. |
| `prompts/<run id>/<digest>.json` | A kept request body, one file per request, only when the run keeps prompts (see below). |
| `keys/<repository digest>/trace/items.key` | The key the trace's digests are made with (HMAC-SHA256), made on first use. A short message cannot be guessed and confirmed from the trace without it (test: `tests/test_trace_keyed_items.py::test_an_offline_guess_at_the_plan_message_does_not_match`). |

The other folders under the state folder (`undo/`, the other folders under
`keys/`, `egress.jsonl`) belong to other parts of RACT, and so does
`snapshots/`, below.

### Working-tree snapshots

Before each turn that can write, RACT copies the project's tree into
`snapshots/<repository digest>/` in the same state folder, for `/rewind`. That
folder holds `snaps/<id>.json` (one record per snapshot: each path and the
digest of its content, and what was left out and why) and `objects/` (one file
per distinct content, named by its SHA-256). When a snapshot keeps the
conversation, the session record and memory arena are stored there too. The
newest 20 snapshots are kept, with the contents they name.

A snapshot copies no file from a `.git` or `.ract` folder into the tree it
records, and no secret-shaped file (test:
`tests/test_trace_docs_claims.py::test_a_snapshot_lives_in_the_state_folder_and_copies_no_git_ract_or_secret_file`).
`/rewind` reads a snapshot's record and contents, takes a new snapshot of the
tree as it is now, then writes files back into the project. What `/rewind`
does, and the full list of what a snapshot leaves out, is in the `/rewind` row
of [the session commands in the quickstart](QUICKSTART.md#work-inside-a-session).

A trace can grow to 64 MiB. When a run's trace would pass that size, the run
stops with an error that names the limit. RACT does not delete traces or kept
bodies; remove old runs by hand (test:
`tests/test_v7_11_run_trace.py::test_nothing_deletes_a_trace`).

### Kept request bodies

A trace keeps digests. To keep each request body as well, run with
`--keep-prompts` (`ract run`, `ract -p`), or set `keep_prompts: true` under
`trace:` in `ract.yaml`. Each body is redacted before it is stored. A body over
1 MiB is left out and the trace says why. A run that does not ask keeps no body
(test: `tests/test_trace_docs_claims.py::test_a_run_without_keep_prompts_keeps_no_body`).

A kept body is checked against the digest the trace recorded for it, under the
repository's item key. A body that was changed fails that check. A body that
cannot be checked (the key is missing, or the trace was copied away from its
state folder) is listed as one that could not be checked; it is never counted
as a pass (test:
`tests/test_trace_keyed_digests.py::test_the_body_check_is_unavailable_without_the_key`).

## Finding a run

Each run's folder name is its run id. The newest folder under your
repository's `runs/<repository digest>/` folder is your latest run. A `ract run`
that stops early prints a resume hint with its name (`run-<time>-<suffix>`); that
name finds the same trace.

Every command below takes a run id. `ract trace` and `ract eval compare` find
the repository from the current folder, or the nearest folder above it that
holds a `ract.yaml`. `ract verify --run` uses the current folder, or the folder
you give with `--repo`. Each then looks in the state folder first, then under
`evals/runs/<run id>/events.jsonl` (`--runs-root` changes that folder). The
`ract trace` verbs and `ract eval compare` also take a path to an events file
or to a run folder. A trace reached through a link or a junction, or one over
64 MiB, is refused: the `ract trace` verbs and `ract eval compare` exit 2, and
`ract verify --run` reports it and exits 1.

## What each command reads

| Command | Reads | Writes |
| --- | --- | --- |
| `ract trace inspect <run_id>` | the trace; with `--model-view`, the kept body and the item key; with `--against-workspace`, the project files the request named | no file |
| `ract eval compare <run_a> <run_b>` | both traces, their kept bodies and the item key | no file |
| `ract verify --run <run_id>` | the trace, its kept bodies and the item key | the `.verify.json` checkpoint |
| `ract trace verify <run_id>` | the same, and with `--anchor` the anchor file | the `.verify.json` checkpoint |
| `ract trace anchor <run_id> <file>` | the trace | the new file you name; an existing file is refused |
| `ract trace export <run_id> --otel <file>` | the trace | the file you name |
| `ract trace repair <run_id>` | the trace | with `--apply`, close events appended to the trace and a torn last line trimmed |
| `ract trace to-test <run_id> --out <file>` | the trace | the test file you name |
| `ract trace replay`, `ract trace diff`, `ract trace fork` | the trace (replay also asks git for the project's HEAD) | no file |
| `ract doctor` | for the runs report, the sizes of `runs/` and `prompts/` | no file |

The test for the "no file" rows of inspect, compare, replay, diff, fork and
doctor is
`tests/test_trace_docs_claims.py::test_inspect_compare_and_doctor_change_no_file_in_the_state_folder`;
for the verify rows it is
`tests/test_trace_docs_claims.py::test_verify_adds_only_the_verify_checkpoint_beside_the_trace`.
None of inspect, compare, verify and doctor opens a network connection (test:
`tests/test_trace_docs_claims.py::test_the_read_verbs_open_no_socket`).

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
trace: valid (10 events; status VALID)
```

A last line follows, the same for every run: it says that command records are
kept in the user state folder and are not signed.

- Exit 0: the chain is valid and every kept body that could be checked matches.
- Exit 1: the chain is broken, the trace holds events of another run, the trace
  is empty, or a kept body does not match (test:
  `tests/test_v7_11_model_record.py::test_ract_verify_fails_on_a_tampered_kept_body`).
  A changed body is named by its
  request number, as in
  `trace: valid (10 events; status VALID); kept bodies: request 2 does not match its record`.
- Exit 2: no trace was found for the run (`trace: none recorded for this run`)
  and no commit range was given.

A kept body that could not be checked is listed under "could not check" and
leaves the exit code as it is.

## `ract doctor`'s runs report

When `ract doctor` finds and reads `ract.yaml`, its `trace_storage` row counts
the runs (each run folder under `runs/`) and the runs with kept prompts, gives
their size, and names both folders. The row always passes. From the capture
(`ract doctor --json`):

`Run traces: 2 runs, 0.0 MiB in <tmp>\state\ract\runs; kept prompts: 1 run, 0.0 MiB in <tmp>\state\ract\prompts. RACT never deletes them; remove old runs by hand.`
The test that holds RACT to that last sentence is
`tests/test_v7_11_run_trace.py::test_nothing_deletes_a_trace`.

## What this version records

- A single `ract run` (as in the capture) writes no end event, so `ract trace
  inspect` shows the halt cause as not recorded and the replay checklist shows
  the termination check as `unavailable`.
- `--model-view` takes a step number. The plan request comes before step 1 and
  has no step number, so the model view does not show it; `ract verify --run`
  and the replay checklist check its kept body (test:
  `tests/test_trace_docs_claims.py::test_the_model_view_counts_only_numbered_steps`).
