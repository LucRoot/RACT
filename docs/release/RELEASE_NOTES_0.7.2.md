# Release notes for RACT 0.7.2

RACT v0.7.2 - Evidence and Replay. A patch release on 0.7.1.

## What changed

This release has two security fixes. It adds no feature, command, flag, config
key or file format. Two commands can now exit 1 where they printed an empty
brief, a loop at a terminal in an untrusted repository asks a new question, a
loop that ran without the repository's commands ends with one more line, and a
number field holding `true` or `false` is refused; each is below.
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
- **Fixed:** when `ract.yaml`, the user config or another YAML file RACT read
  did not parse, RACT showed the parser's own words. Those words quote the
  broken line, or, when a value was written as an alias (`*...`), a tag (`!...`)
  or a tag handle, the value itself; a value its tag could not convert (`!!int
  ...`) stopped most commands with a traceback that quoted it; and a few
  commands (`ract infer`, `ract coverage status`, `ract config diff`) stopped
  with a traceback that showed the line. A setting RACT could not use did the
  same: a key written in a number field (a provider's `timeout`,
  `coverage_gate.min_percent`, `context_budget_tokens` and others) or in a
  provider's `adapter` field was shown in the error. So a key in that file could
  be shown on the terminal, and `ract run --loop` also wrote it into
  `.ract/loop_report.json` in the project folder. Each such error now names the
  line, column and a fixed description of the problem, or the field, never text
  or a value from the file; one no command caught ends with that line and exit
  code 2, not a traceback; and the loop report's error, reflection and summary
  are redacted before they are written, which hides the key shapes RACT knows
  and the keys it read in that run. Fields that hold a name or a path (a
  provider, a skill, a project, a model, an owner, a repository, a channel, a
  path, a URL) are shown by design, so do not write a key there.

  Tested versions, with a key in `ract.yaml`: on 0.4.1, 0.5.0, 0.5.1, 0.5.2,
  0.6.0, 0.7.0 and 0.7.1, each shape tested showed the key on the terminal: an
  alias, a tag, a tag handle, a merge (`<<: *...`), a value its tag could not
  convert (`!!int ...`) and a key in a provider's `timeout`. The first four also
  wrote it to `.ract/loop_report.json` on each of those versions; the `timeout`
  shape wrote it there on 0.6.0, 0.7.0 and 0.7.1, and the `!!int` shape on none.
  Earlier versions were not all tested.

  If you ran one of these versions on such a file, revoke that key at the
  provider and make a new one: deleting the report does not remove a key already
  shown in terminal scrollback, logs or CI output, so check those too. Then
  delete `.ract/loop_report.json` in that project. In a git repository, `ract
  run` (with or without `--loop`) adds `.ract/` to `.git/info/exclude`, a local
  file git reads, not to `.gitignore`; a folder that is not a git repository, a
  fresh clone or a copy of the project has no such entry, so check `git status`
  before you commit, and do not commit `.ract/`.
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
- A number field in `ract.yaml` that holds `true` or `false` (a provider's
  `timeout`, `context_budget_tokens` and the like) was read as 1 or 0; it is now
  refused, naming the field. Write the number instead. An empty or `null` number
  field is still read as before where 0.7.1 read it, and is refused, naming the
  field, where 0.7.1 stopped with a traceback or refused it.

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
