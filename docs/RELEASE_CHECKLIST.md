# Release checklist

Work through this list before a release is cut. Each item names the command
or the file that shows the result. No step of this list tags, pushes or
publishes. The owner does that, after the last item below.

## Version and changelog

- Set the version to the release number in `VERSION`, `pyproject.toml` and
  `src/ract/__init__.py`. Two tests in `tests/test_release_surface.py`
  (`test_version_matches_across_files` and
  `test_ract_version_cli_reports_aligned_identity`) hold the number they
  expect; change them with these.
- Change the version text a reader of the release sees: in `README.md` the
  version badge (line 7), the section "What 0.7.0 is" (lines 11 to 41,
  rewritten for the release, not only its heading), and the CHANGELOG,
  release-notes, migration and instruction-file links (lines 33 to 38); in
  `SECURITY.md` the sentence at lines 33 to 36 that says the audit records
  do not cover "the later part of 0.6.0 and all of 0.7.0"; in
  `docs/SECURITY.md` the sentence at line 24 that says the same; and in
  `docs/SHIP.md` the sample `RACT version:` line (line 360).
  `tests/test_readme_version.py` checks the README number, and that the
  release name in `VERSION` is in the README section "What 0.7.0 is".
- These keep the old number on purpose: the 0.6.0 section of `CHANGELOG.md`,
  `docs/release/RELEASE_NOTES_0.6.0.md` and other history, and the dates in
  `LICENSE`. The stamp line `RACT v0.6.0 - Interactive Session` in comment
  footers, in `README.md` line 356 and in the `.ract-version` files is
  not read by any code or test; change it only if you want it to name the new
  release.
- In `CHANGELOG.md`, the section for the release already has its number and
  date; check both, and keep an empty `[Unreleased]` section above it.

## Release gate

The release gate checks the severity-1 journey defects. A severity-1 defect
blocks the journey, loses data or loses trust.

Run the gate from the repository root:

```bash
python scripts/release_gate.py
```

The script reads every `docs/ux/*/defects.md` table. It lists each
severity-1 row that is not closed, with its id and its journey. It exits 0
only when every severity-1 row has one of these statuses:

- `fixed (<commit subject or card id>)`, with the commit or card that fixed it
- `accepted (OPERATOR)`, when the OPERATOR accepts the defect for this release

Every other status holds the gate. These are `open`,
`blocked (<card id>, gated)` and `not testable today (<card id>)`. A table
with a missing or unknown status also fails the gate, and the message names
the row.

The script checks only that the parentheses of a `fixed` status name
something. Before you accept it, check that the commit or card named has a
test for the defect.

The gate reads files only. Pass `--root <path>` to check another tree.

## Ship and trace checks

Run these from the repository root before a release is cut. Each one shows
what the release claims about ship checks and run traces. The ship steps need a
`ract.ship.yaml` at the root. Where the project has none, record that the ship
checks did not run here, and do not claim a pass.

- `ract ship check --trust-project` (needs `ract.ship.yaml`): the built-in gates
  run and the result line says `result: pass (exit 0)`. Command, coverage and
  mutation gates and a repository's adapters run only with `--allow-commands`;
  without it a blocking one is `not_run` and the result is `fail (exit 1)`.
  Record any gate that says `not_run`, and why.
- `ract ship report --trust-project`, then `ract ship verify` (both need
  `ract.ship.yaml`): the report holds and the exit code is 0.
- `ract ship verify --require-approval` (needs `ract.ship.yaml` and the report
  from the step above): exits 3 when the report holds but no signed approval
  exists. That is the expected result for an unsigned release. A stale report,
  a dirty tree or a blocking failure exits 1 before the approval is checked.
- `ract verify --run <run_id>` on a run made against a local model: prints
  `trace: valid`, and exits 0.
- `ract doctor --extensions`: lists each repository extension, or says that
  there are none.

## Clean install check

Nobody has used RACT from a built wheel until this passes. Run it on each
platform you release for, from a Python that does not see the tree (not an
editable install of it, no `PYTHONPATH` entry for it):

```bash
python scripts/clean_install_check.py --wheelhouse <folder of wheels>
```

It builds a wheel, makes a fresh virtual environment, installs the wheel
with no network, and runs the installed `ract` from a folder outside the
tree: `--version`, `--help`, `setup --print-defaults`, `doctor` and one
`-p --ask` against the fake model server. It then compares the installed
files (code and data) with the tree. It exits 0 only when every required
step passed: build wheel, fresh venv, install wheel, version, help, setup
defaults, doctor, ask and files match. Building the sdist is optional; it is
skipped, and says so, when the `build` package is missing, and that skip
does not change the exit code. It exits 1 when a step failed, a required
step was skipped or the temporary folder could not be removed, and 2 when
it could not run or a required step never ran.

It needs two things already on the machine, because it downloads nothing:
the build tool `hatchling`, and a folder with a wheel for every dependency
of the wheel (and their own dependencies). Exit 2 names what is missing.
An exit 2 is not a pass: record that the check did not run here. It is
not part of `scripts/release_gate.py`, which must stay usable on machines
without those wheels.

## Last steps

Do these in this order, after every check above has passed.

- Lock the source digest once, last: `ract source-digest --lock`. Any change
  under `src/ract` after this needs the lock again.
- Add any new files to git, then run the closed-term tests and see them
  pass (they fail on any hit in a tracked file):

  ```bash
  python -m pytest tests/test_closed_terms_hashed.py -q
  python -m pytest tests/test_release_surface.py -q \
    -k test_no_closed_ip_terms_in_tracked_files
  ```

- Commit the lock if it changed `src/ract/source_digest.py`. Then run
  `git status` and see a clean tree.
- Before any push, make an archive snapshot clone of the repository in a
  folder outside it (`git clone <repository> <archive folder>`).
- The owner pushes, tags and publishes. `ract release create` and
  `scripts/github_release.py` are there for the owner to run; no step above
  runs them.
  Nothing in this list needs the owner's signing key; an unsigned artifact is
  labelled unsigned.
