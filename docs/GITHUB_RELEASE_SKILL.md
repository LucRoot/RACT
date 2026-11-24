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

### Require an approved ship report

This setting is off by default. Turn it on in `ract.yaml`:

```yaml
release:
  require_approval: true
```

With it on, `ract release create` first runs the check that
`ract ship verify --require-approval` runs, on the newest ship
report for the project (the nearest folder above the current
one that holds a `ract.yaml`). The report must be for the
current commit, its digest must hold, the tree must have been
clean, and a signed approval of it must verify. If any of that
fails, the release stops before any GitHub call, with the exit
code of that check: 2 when there is no report, 1 when the
report does not hold, 3 when the approval is missing, unsigned
or does not verify. A value other than `true` or `false`, or a
`release` entry that is not a mapping, stops it with exit 2.

The check itself makes no network call and runs no `git push`
or `git tag`. `ract release list` is not checked. When the
check passes, `ract release create` goes on as before and
sends the release to GitHub.

## Error handling

Missing `GITHUB_TOKEN`, missing config, or missing `github.owner`/`github.repo`
produce a clear message and exit code `1`. GitHub API errors are surfaced
through `GitHubReleaseError` without leaking the token.
