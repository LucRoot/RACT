# AGENTS.md: what an automated contributor must know

This file is for any automated contributor working on this repository from an issue. Read it before you start, and again before you open a pull request.

## How work is organised
- One issue is one branch and one pull request. The branch is `agent/<issue-number>-<slug>`.
- The pull request goes into the integration branch the issue names (the "Integration branch" field; at present that is `main`, the default branch). Never open one into `next` unless the issue says so.
- Do not push to `next`, to `v7/*` or to any branch you did not create. Do not force push. Do not delete branches.
- The issue is the specification. If it is unclear or cannot be done as written, stop and comment on the issue. Do not guess.

## Tests come first
- Write the acceptance tests the issue names first, and see them fail for the right reason before you change any code.
- The acceptance tests in the issue are the definition of done. Do not rename them; if you must, say why in a comment.
- Set up the environment once per workspace before any test: `python -m pip install -e ".[dev]"` (Python 3.11 or later). `pytest` is not on the path by default, so always run `python -m pytest ...`, never a bare `pytest`. If the installation or a test cannot run in your workspace, say exactly what failed in your final comment; do not report tests as run when they were not.
- Run only the narrow tests the issue names (its "Command and expected count"), plus `python scripts/ci_parity.py`. Do not run the whole suite or the continuous-integration command with coverage (`pytest -q -o addopts="" --cov=src/ract/core ...`) unless the issue says so.
- Report the exact commands and the counts (passed, skipped, expected failures) in your final comment.

## Claims of absence need a test
Every sentence in code, comments or documents that says the product "does not" load, call, write or send something needs a construction-site test: a test at the place where the thing is created that fails if it is created. A test that only reads the documentation does not count.

## Hostile input
A repository file, a run folder, a manifest, a trace or a lockfile may have been written by someone else. The tool must never hang on it, must never skip it silently, and must never print it raw. Concretely:
- Read files with a size cap and a bounded time; refuse links that leave the project.
- A file that cannot be read is reported as unread, never as passing.
- Anything taken from such a file and shown to a person has control and bidirectional characters escaped.
- Bytes that are not valid text, numbers that are not finite, torn endings and missing newlines are all expected inputs. None may raise an unhandled error.

## Commits and pull requests
- The commit author and committer are the project owner, as already configured in the repository. Do not change the git identity and do not add co-author lines or tool credits.
- Write a plain sentence for the subject. Do not put issue numbers, ticket ids or the names of automation in a commit message, a file, a comment or a label.
- Keep one change per commit where you can, and do not rewrite history that is already pushed.
- Fill in the pull request template: what changed, tests run with counts, hostile-input and "does not" checks, and what you did not do.

## Reserved: do not touch
- Never loosen `RACT_TIER_3_ENABLED`. It stays off.
- Do not edit the trust store, signing keys, grants or the egress ledger code paths unless the issue is labelled `area:senior` and names the file.
- Do not touch `VERSION`, tags or release files.
- Do not add a network call to the product. Nothing leaves the machine.
- Do not add a configuration key, command-line flag or event kind unless the issue contains its exact text first.
- Do not install anything or download anything in the product's code or tests. Do not add a dependency.

## Working environment
- Python 3.11 or later. The project's checks are ruff (lint and format) and mypy, run for you by `python scripts/ci_parity.py`.
- Tests must never write to the real user state folder. Point `LOCALAPPDATA`, `APPDATA`, `HOME`, `USERPROFILE`, `XDG_STATE_HOME` and `XDG_CONFIG_HOME` at a temporary folder when you run a script or a driver by hand; the test suite already does this for tests.
- Use the fake model server in the tests for anything that would call a model. No test calls a real model or a real network.
- Do not start or stop any model server, and do not touch any process you did not start.

## Writing style
- Text a person reads (messages, help, documents) is in plain words, with no long dashes and no jargon the reader has not been given.
- Anything that fits a screen fits 80, 60 and 40 columns, and is plain when `NO_COLOR` is set or output is piped.
- A statement in a document is checked against the code at the tip you are working from, not remembered.

## Labels you will see
- `area:senior` means a second reader is required before it lands (trust, signing, the tool gate, loaders, the shell path in `repl.py`).
- `state:blocked` or `state:held` means do not start.
- `agent:go` is set only by the project owner; without it, do not start work.

## Before you finish
1. `python scripts/ci_parity.py` passes.
2. The issue's acceptance tests pass, and you ran them from a clean checkout of your branch.
3. No file outside the issue's scope changed. `git status` is clean.
4. Your final comment on the issue says what changed, which tests ran with their counts, and anything you did not do or could not satisfy.
<!-- RACT v0.7.2 - Evidence and Replay -->
