# Release notes for RACT 0.7.2

RACT v0.7.2 - Evidence and Replay. A patch release on 0.7.1.

## What changed

This release has one security fix. It adds no feature and changes no command,
flag, config key or file format. Nothing needs migrating: see
`docs/UPGRADING.md`.

- **Fixed:** `ract run --loop`, `ract whisper`, `ract fence inspect`,
  `ract provider health`, `ract router health`, `ract retrieval search` and
  `ract doctor --check-providers` read the repository's settings before the
  folder-trust check. In a repository you had not trusted, `--loop` could
  start its configured MCP server; `--loop`, `whisper` and `fence inspect`
  could run its provider command; and each could send a request to a model or
  search host the repository names. They now decide trust first, for the
  config they read. Affected: 0.6.0, 0.7.0 and 0.7.1. Upgrade, and until then
  avoid these commands in a repository you have not trusted.
- In a trusted repository, the loop's planning request now meets the
  repository's before-request and after-request hooks, as every other model
  request does, so a policy hook can refuse it.
- At a terminal, `--loop` in an untrusted repository asks one question for its
  tests and the repository's own commands, and a loop that ran without them
  ends by repeating the `ract trust` hint.
- In a repository not trusted, `ract whisper` and `ract fence inspect` stop
  with exit 1 and one line naming `ract trust`, instead of an empty brief.

## Install

```
pip install https://github.com/LucRoot/RACT/releases/download/v0.7.2/ract-0.7.2-py3-none-any.whl
```

RACT is not on PyPI yet.

## Known limits

The known limits listed in `docs/release/RELEASE_NOTES_0.7.1.md` still apply.
