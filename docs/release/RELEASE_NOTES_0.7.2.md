# Release notes for RACT 0.7.2

RACT v0.7.2 - Evidence and Replay. A patch release on 0.7.1.

## What changed

This release has one security fix. It adds no feature, command, flag, config
key or file format. Two commands can now exit 1 where they printed an empty
brief, a loop at a terminal in an untrusted repository asks a new question, and
a loop that ran without the repository's commands ends with one more line; each
is below.
Nothing needs migrating: see `docs/UPGRADING.md`.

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
- In a repository not trusted, when the manager provider is the repository's
  own command or a model host only the repository names, `ract whisper` and
  `ract fence inspect` stop with exit 1 and one line naming the `ract trust`
  command to run, instead of an empty brief. With a model on this machine or a
  host you chose, they run as before.
- A model host whose name ends in `.localhost` now needs trust, like any other
  host a repository names; `localhost` and loopback addresses still do not.

By design, `ract mutation run`, `ract coverage --run`, `ract --self-test`, a
loop's test step and a run's verification tests still run the repository's own
tests and scripts, as running them yourself would; see `docs/SECURITY.md`.

## Install

```
pip install https://github.com/LucRoot/RACT/releases/download/v0.7.2/ract-0.7.2-py3-none-any.whl
```

RACT is not on PyPI yet.

## Known limits

The known limits listed in `docs/release/RELEASE_NOTES_0.7.1.md` still apply.
