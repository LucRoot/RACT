# Release checklist

Work through this list before a release is cut. Each item names the command
or the file that shows the result. RACT does not tag, push or publish the
release. The owner does that, after the last item below.

## Version and changelog

- Set the version to the release number in `VERSION`, `pyproject.toml` and
  `src/ract/__init__.py`. `test_version_matches_across_files` in
  `tests/test_release_surface.py` holds the number it expects; change it with
  them.
- In `CHANGELOG.md`, turn the `[Unreleased]` section into a section with the
  release number and the date.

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
  run and the result line says `result: pass (exit 0)`. Record any gate that
  says `not_run`, and why.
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

## Last steps

Do these in this order, after every check above has passed.

- Lock the source digest once, last: `ract source-digest --lock`. Any change
  under `src/ract` after this needs the lock again.
- Run the closed-term tests and see zero hits (they fail on any hit):

  ```bash
  python -m pytest tests/test_closed_terms_hashed.py -q
  python -m pytest tests/test_release_surface.py -q \
    -k test_no_closed_ip_terms_in_tracked_files
  ```

- Run `git status` and see a clean tree. Commit the lock if it changed
  `src/ract/source_digest.py`.
- Before any push, make an archive snapshot clone of the repository in a
  folder outside it (`git clone <repository> <archive folder>`).
- The owner pushes, tags and publishes. RACT does none of these. Nothing in
  this list needs the owner's signing key; an unsigned artifact is labelled
  unsigned.
