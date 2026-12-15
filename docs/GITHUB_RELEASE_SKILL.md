: Rooted by Dr. Lucas Root, Ph.D.
# GitHub Release Skill

The `release` skill lets RACT list and create GitHub releases for a project
configured in `ract.yaml`.

## Status

Implemented in RACT v0.1.2.

## Configuration

Add a `github` section to `ract.yaml`:

```yaml
github:
  owner: LucRoot
  repo: ract
```

The skill reads the `GITHUB_TOKEN` environment variable. The token must have
`repo` scope for private repositories or `public_repo` for public ones. RACT
never prints the token.

## Commands

### List releases

```bash
ract release list
ract release list --config path/to/ract.yaml
```

Prints a table of existing releases with tag, name, and draft status.

### Create a release

```bash
ract release create \
  --tag v0.1.2 \
  --name "RACT 0.1.2" \
  --body "Release notes here"
```

Optional flags:

- `--asset FILE`: upload an asset (repeatable).
- `--draft`: create as a draft release.
- `--prerelease`: mark as a prerelease.

Example with assets:

```bash
ract release create \
  --tag v0.1.2 \
  --name "RACT 0.1.2" \
  --body "See CHANGELOG.md" \
  --asset dist/ract-0.1.2-py3-none-any.whl \
  --asset dist/ract-0.1.2.tar.gz
```

### This command publishes

`ract release create` publishes a release on GitHub when you run
it: it sends the notes and any `--asset` files to GitHub, and
GitHub makes the tag if it does not exist. That tag is a
lightweight tag made by the GitHub API, not an annotated tag. It
sits on the checked commit when the approval check below is on,
and on the default branch's tip when it is off. The command
refuses unless a person is at a terminal. Nothing in RACT runs it on its
own, and a run's command matcher refuses it. The approval check below is
opt-in.

`scripts/github_release.py` is the owner's own script. It refuses
(exit 2, nothing run) unless a person is at a terminal, the same
test `ract release create` uses; only `--dry-run` skips it.
RACT has no step that runs it. A program RACT starts on the
owner's say (a hook, a ship gate run with `--allow-commands`, a
program a signed rule names) could, and RACT does not check
what such a program does.

### Require an approved ship report

This check is off by default. Turn it on in the project's
`ract.yaml`, in your own `config.yaml` in the user config folder
(`%APPDATA%\ract` on Windows, `~/.config/ract` elsewhere), or in
both:

```yaml
release:
  require_approval: true
```

It is on when either file says `true`. A project can turn it on
but never off. A value other than `true` or `false`, an entry
with other keys, or a user file that cannot be read stops the
release with exit 2.

The user setting is the control; the project setting is
advisory. A config file outside the project can name the same
repository with `--config`, and then the project's setting is
not read, so only the user setting holds in every case. The user
setting is read from the user config folder that the
environment names (`APPDATA` on Windows, `XDG_CONFIG_HOME`
elsewhere). RACT trusts the environment it runs in, as it does
for the tier-3 user rules in the same file: whoever can change
that environment can point RACT at another folder.

The project is the folder of the `ract.yaml` that was loaded
(the one `--config` names, or `ract.yaml` in the current
folder). If the project in the current folder turns the check
on and `--config` loads a different file, the release stops
with exit 2 and says why.

With the check on, `ract release create` first runs the check
that `ract ship verify --require-approval` runs, on the newest
ship report of that project and against its HEAD. The report
must be for that commit, its digest must hold, the tree must
have been clean, and a signed approval of it must verify. If any
of that fails, the release stops before any GitHub call:

- exit 2: there is no ship report that can be read, or the check
  itself failed;
- exit 1: the report is stale, changed or made from a dirty tree, or it
  shows a blocking gate that did not pass (the refusal names which);
- exit 3: there is no signed approval that verifies.

GitHub keeps the commit of a tag that already exists, so the
tag is checked too. If the tag exists in this repository, or on
GitHub (one read through the same client), on a commit other
than the checked one, the release stops with exit 1. If that
read fails, the release stops with exit 2; a failed read is
never taken to mean the tag is absent.

Right before the release is sent, the tree is checked again: if
HEAD moved or any file is changed or added, the release stops
with exit 1. The release is then sent with `target_commitish`
set to the checked commit, so a new tag is made on that commit.

The approval covers the commit and the ship report. It does not
cover the `--asset` files: they are read from disk as they are
when you run the command.

The approval check makes no network call; the tag read above is
the only GitHub call before the release is sent. Nothing here
runs `git push` or `git tag`. `ract release list` is not
checked.

## Error handling

Missing `GITHUB_TOKEN`, missing config, or missing `github.owner`/`github.repo`
produce a clear message and exit code `1`. GitHub API errors are surfaced
through `GitHubReleaseError` without leaking the token.
