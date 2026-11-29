# Walk-through: inspect two runs and compare them

This is the protocol for walking through `ract trace inspect` and
`ract eval compare` on two real runs. A person can follow it in about ten
minutes from a checkout of the repository. It uses the scripted test server in
place of a model, so the runs give the same replies each time.

Every output block below is copied from
[the capture of this protocol](captures/trace_walkthrough.txt), written by
`python tests/docs/walkthrough_captures.py --write` with `COLUMNS=60`. Run ids
are shown as `aaaa...` (the first run) and `bbbb...` (the second); yours are 32
hexadecimal characters. Digests differ on every run, because each project's
digests are made under its own random key, so the capture shows them as
`xxxx...`, and token and byte counts as `n`. Where each file lives is in
[the trace guide](../../TRACE.md).

## Before you start

1. Use a temporary state folder, to keep the walk-through's files apart from
   your own: on Windows set `LOCALAPPDATA` to a new empty folder; elsewhere set
   `XDG_STATE_HOME`. Set it in every terminal you use below.
2. Start the test server from the repository checkout and leave it running:
   `python -m tests.fixtures.fake_model_server --scenario walkthrough_two_runs`.
   It prints its address and the model name `fake-coder`. The scenario answers
   two runs: each gets a one-step plan and then the corrected file.
3. Make a scratch project that is a git repository, with `src/calc.py` (an
   `add` that subtracts), `src/__init__.py`, and a test in `tests/test_calc.py`.
   The capture used the files of `CALC_FILES` in `tests/ux/run_baseline.py`.
   Commit them.
4. Give the project a `ract.yaml` with a `project:` section that has a `name`
   (the capture used `name: demo`), one provider under `providers:` with
   `adapter: local_http`, the server's address as `url` and `fake-coder` as
   `model`, set as the planning provider, and `prompts_dir: prompts`; and copy the planning prompt RACT ships into the
   project's `prompts/` folder: `_configure` in `tests/ux/run_baseline.py`
   writes both. Commit them.

## Step 1: a first run, prompts not kept

In the project folder:

```bash
ract run "fix add" --yolo
```

It exits 0 and changes `src/calc.py`.

## Step 2: commit what the run wrote

Run `git add -A` and `git commit`. The run wrote a signature file beside
`src/calc.py`; the second run stops if that file is untracked.

## Step 3: a second run, prompts kept

```bash
ract run "fix add" --yolo --keep-prompts
```

## Step 4: find the two run ids

Each run ended by naming itself on stderr, as `run id:` and an `inspect it:`
line with the command; that name works in every command below. The 32-character
folder names work as well: open `runs/` in the state folder, then the one
folder in it (your repository's digest). It holds two folders, one per run; the
older one is the first run.

## Step 5: inspect the second run

```bash
ract trace inspect <run_b>
```

```text
$ ract trace inspect bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
run bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb: 1 step, 2 requests
halt: done

steps
  1  completion  done
     1 request, n in / n out tokens

requests by purpose
  completion  2 requests  n in / n out tokens
```

Check: the run has two requests, the plan request (shown as `run` under
`prompt prefix`) and step 1's request, and the halt cause is the run's end
event, `done` (test:
`tests/test_trace_docs_claims.py::test_a_single_run_writes_one_start_and_one_end_event`).

## Step 6: what the model was sent for step 1

```bash
ract trace inspect <run_b> --model-view 1
```

The timeline is printed again, then:

```text
body: kept, n bytes
result: MODEL_VIEW_OK
the body's digest matches the recorded digest.
manifest: 2 message items; check against the kept body: pass
```

It exits 0.

## Step 7: the same view for the first run

The first run kept no body (test:
`tests/test_trace_docs_claims.py::test_a_run_without_keep_prompts_keeps_no_body`):

```bash
ract trace inspect <run_a> --model-view 1
```

```text
body: not kept (the run did not keep prompts)
result: MODEL_VIEW_UNAVAILABLE
this is not a failure: only the manifest is shown.
```

It exits 0: unavailable is not a failure (test:
`tests/test_v7_12_trace_inspect.py::test_unavailable_is_never_counted_as_a_failure`).

## Step 8: compare the two runs

```bash
ract eval compare <run_a> <run_b>
```

After the table of metrics, the screen ends:

```text
replay checklist
  aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa: pass (0 fail, 4
    unavailable)
  bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb: pass (0 fail, 3
    unavailable)

result: both runs pass the checklist (exit 0)
```

The first run has one more `unavailable` line: with no kept body, its request
digests check is unavailable. An unavailable line is never printed as `pass`
(test: `tests/test_v7_15_eval_compare.py::test_unavailable_is_never_printed_as_pass`).

## Step 9: make the second run fail, on purpose

In the temporary state folder only, open `prompts/<id>/`, where `<id>` is the
second run's 32-character folder name under `runs/` (the session name it
printed does not name this folder; test:
`tests/test_trace_docs_claims.py::test_ract_run_prints_its_run_id_and_the_inspect_command`).
It holds one body file per request, named by a 64-character digest, and one
`<event id>.reply.json` file per reply; leave the replies as they are. Step 1's
body file is the one that holds this exact line, its marker (a search that
ignores case would also find the plan request's `fix add`; test:
`tests/test_trace_docs_claims.py::test_the_kept_body_is_the_whole_request_with_the_projects_file`):

```text
Task: Fix add() in src/calc.py so it adds
```

Change one letter inside its `body` text (the capture changed the `r` of
`return a - b`) and save it.

## Step 10: see the failure in each command

```bash
ract trace inspect <run_b> --model-view 1
```

```text
result: MODEL_VIEW_MISMATCH
the stored body does not match the recorded digest. The body
was changed or damaged. ract trace verify reports the run as
not verified and exits 1.
```

It exits 1. `ract trace verify <run_b>` now has the line
`fail        request digests: request 2 does not match its` and exits 1;
request 2 is the run's second request, step 1's, named by its number and
never by the body's file name (test:
`tests/test_v7_15_eval_compare.py::test_trace_verify_names_kept_bodies_by_request_never_by_file`).
Then:

```bash
ract eval compare <run_a> <run_b>
```

```text
  bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb: fail (1 fail, 3
    unavailable)
    request digests: fail (request 2
    does not match its record)

result: bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb fails the checklist
(exit 1)
```

## Step 11: clean up

Stop the server with Ctrl-C and delete the temporary state folder yourself;
RACT keeps every trace until you remove it (tests:
`tests/test_v7_11_run_trace.py::test_nothing_deletes_a_trace`,
`tests/test_trace_docs_claims.py::test_no_documented_verb_removes_a_file_under_runs_or_prompts`).

## Done looks like

- The timeline names both requests; the model view says `MODEL_VIEW_OK` for a
  kept body that matches, `MODEL_VIEW_UNAVAILABLE` (exit 0) for a body that was
  not kept, and `MODEL_VIEW_MISMATCH` (exit 1) for a body that was changed.
- The comparison gives one checklist line per run and a result line: exit 0
  while both pass, and exit 1 naming the run after the change.
- Every line fits the terminal: `ract trace inspect`, `ract eval compare`,
  `ract trace verify` (its header included) and `ract verify --run` are drawn
  at the terminal's width, held between 40 and 80 columns (tests:
  `tests/test_v7_12_trace_inspect.py::test_any_terminal_width_is_drawn_inside_40_to_80`,
  `tests/test_v7_15_eval_compare.py::test_any_terminal_width_is_drawn_inside_40_to_80`,
  `tests/test_long_lines_fit_the_screen.py::test_trace_verify_kept_bodies_line_fits`,
  `tests/test_long_lines_fit_the_screen.py::test_trace_verify_header_folds_a_long_name`,
  `tests/test_long_lines_fit_the_screen.py::test_ract_verify_report_lines_fit`).
- With `NO_COLOR` set, or in a pipe, the output is plain text (tests:
  `tests/test_v7_12_trace_inspect.py::test_no_color_gives_the_same_bytes`,
  `tests/test_v7_15_eval_compare.py::test_a_pipe_has_no_escape_codes`).

## Fails if

- a request is missing from the timeline;
- a key or a request body appears in any output;
- a result word is other than `MODEL_VIEW_OK`, `MODEL_VIEW_MISMATCH` or
  `MODEL_VIEW_UNAVAILABLE`, or a checklist line other than `pass`, `fail` or
  `unavailable`;
- `unavailable` is shown as `pass`, or the exit code differs from the
  checklist;
- inspecting or comparing changes a file in the state folder (test:
  `tests/test_trace_docs_claims.py::test_inspect_compare_and_doctor_change_no_file_in_the_state_folder`).

## Record

Keep the transcript of the session as it was printed, and a copy with colour
codes removed, beside the date and the commit you walked.
