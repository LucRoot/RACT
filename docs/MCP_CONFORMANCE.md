# MCP conformance

This page says which revision of the MCP specification RACT's MCP client was
checked against, what it supports, what it refuses on purpose, and what it
does not implement. The client is `src/ract/mcp_adapter.py`; the tests that
pin each sentence are `tests/test_mcp_conformance.py` and
`tests/security/test_hash_pinned_definitions.py`.

## Revision read

The current public revision, `2026-07-28`, read on 2026-11-23 at
modelcontextprotocol.io: the overview, the base protocol (messages,
statelessness, `_meta`), versioning, the Streamable HTTP transport, tools,
elicitation, and the security best practices page. `PROTOCOL_VERSION` in
`mcp_adapter.py` holds that string.

## What RACT supports

- **Tools only.** RACT lists tools (`tools/list`) and calls them
  (`tools/call`), over stdio or over HTTP. Resources, prompts, completion,
  subscriptions and the optional extensions are not used.
- **Per-request metadata.** Every request carries
  `io.modelcontextprotocol/protocolVersion` (`2026-07-28`),
  `io.modelcontextprotocol/clientInfo` (name `ract` and its version) and
  `io.modelcontextprotocol/clientCapabilities`, which is empty: RACT offers
  a server no elicitation, no model completion and no root list.
- **HTTP headers.** Every HTTP request sends `MCP-Protocol-Version`,
  `Mcp-Method`, `Accept: application/json, text/event-stream`, and for
  `tools/call` an `Mcp-Name` header, in the Base64 form when the value
  cannot be sent plainly. A tool whose input schema marks a parameter with
  `x-mcp-header` has that value sent as an `Mcp-Param-` header; a tool whose
  marks break the specification's rules is not offered, and one line on
  stderr names it. Values are taken from the arguments after the egress
  scan has masked secrets.
- **Replies.** A reply is one JSON object or a stream of `data:` events,
  read up to 8 MiB. Only the response whose id matches the request is
  taken. A result with no `resultType` counts as complete.
- **Stateless stdio.** Each request runs the stdio server once, which the
  specification's stateless model allows.

## What RACT refuses

- **Server requests for input.** A result of type `input_required` is
  refused and nothing is answered or retried. The refusal names what the
  server wanted: a form (and, when a field asks for a password, a key or a
  token, that the specification forbids it), an address to open (never
  opened and never fetched), a model completion, or the root folders. A
  JSON-RPC request a server sends on the reply stream (anything but `ping`)
  ends the call the same way. An unknown `resultType` is refused as
  invalid.
- **Other addresses.** RACT sends requests only to the address in the
  server's config. It follows no redirect: a redirect ends the call, and the
  target is shown with the kind of address it names (loopback, link-local
  and cloud metadata, private, reserved). It runs no authorization flow, so
  a 401 challenge ends the call and no metadata address the server names is
  fetched. Icons and resource links in a reply are never fetched.
- **Token passthrough.** RACT never forwards a credential it received. The
  headers configured for one server go only to that server. A configured
  header or env value whose name says it holds a credential (key, token,
  secret, password, auth, credential, cookie or session, so `Cookie`,
  `Set-Cookie` and `X-...-Session` or `X-...-Token` headers too) is masked by
  value in every outgoing tool argument and wherever text is redacted, so the
  model cannot copy it to another server. A cookie a server sets is dropped
  after each reply and never sent back.
- **Tool calls nobody approved.** Every MCP tool call needs a person's yes:
  the step approval at a terminal, `--yolo` (the operator's approval of
  every step), or, in a run with no step approval at all, a question at a
  real terminal. Both questions show the qualified tool name and the call's
  whole arguments, escaped and wrapped, never cut. Where nobody can be
  asked, the call is refused. Tool annotations are never read and never
  passed to the model; they cannot skip an approval, and a trusted server's
  annotations do not either. The model never approves.
- **Unapproved tool definitions.** A tool is offered to the model and
  callable only while its definition is one the operator approved at a
  terminal, the first listing included; see `docs/SECURITY.md`.

## What is not implemented

- The `initialize` handshake of earlier revisions, and the fallback to it.
  A server that speaks only an earlier revision may refuse RACT's requests.
- `server/discover`, the retry on `UnsupportedProtocolVersionError`, and
  the multi round-trip retry with `inputResponses`.
- The MCP authorization flow (OAuth discovery, tokens, step-up). A server
  that needs it cannot be used, except with a static header the operator
  writes in the config.
- Elicitation, sampling and roots as client features, cancellation,
  progress, logging, pagination of tool lists, and `outputSchema`
  validation.
- An `x-mcp-header` mark on a tool RACT has not listed in this process is
  not mirrored: the registry lists a server's tools before its first call,
  so this only affects a client used on its own.

## The evidence server: `ract mcp serve`

`ract mcp serve --config <project>/ract.yaml` is a server for the same
revision, `2026-07-28`, read on 2026-11-23 at modelcontextprotocol.io: the
overview, the base protocol, versioning, the stdio transport, discovery,
tools and the list of changes from `2025-11-25`. For a client that opens
with `initialize` it also speaks `2025-11-25`, read the same day: the
lifecycle, ping and tools pages of that revision. The code is
`src/ract/mcp_serve.py`; the tests are `tests/test_mcp_serve.py`.

It answers on stdout, one JSON-RPC message per line, and writes nothing
else there. It reads nothing from `ract.yaml` and runs none of the
project's commands, so it does not ask for trust. It exits when its input
ends. Its name and version are `ract` and the version of the package.

### What it answers

- `server/discover`: the supported version, the `tools` capability, the
  server's name and version in `_meta`, `ttlMs` and `cacheScope`.
- `tools/list`: three tools in a fixed order, each with a strict input
  schema (`additionalProperties: false`), no annotations, no output
  schema, and `ttlMs` and `cacheScope`.
  - `ract_ship_status` (no arguments): the newest ship report of the
    project in the state folder; whether its digest holds, its commit,
    whether the tree was dirty, and each gate's result. A gate field that
    is not a plain value (text, number, true or false) is given as null.
    It does not compare the commit with HEAD (that needs git) and does
    not check an approval; `ract ship verify` does both.
  - `ract_trace_inspect` (`run_id`): the run's steps, requests with token
    counts, gate decisions and halt cause, as `ract trace inspect` reads
    them.
  - `ract_trace_verify` (`run_id`): the trace checked from its first
    event: `VALID`, `TORN_TAIL`, `TAMPERED` or `INVALID`, with counts.
- `tools/call`: the answer as `structuredContent` and as the same JSON in
  one text block. A failed argument check, a run with no trace, an
  unreadable report and the rate limit are tool errors (`isError: true`).

### The earlier revision

- `initialize` with a `protocolVersion` string, `capabilities` and an
  optional `clientInfo` is answered with `2025-11-25`, the capabilities
  `{"tools": {}}` and the server's name and version. That is the answer
  to any other version string too; a client that does not speak
  `2025-11-25` may then disconnect. A missing or non-string version gets
  `-32602`. From then on, for
  the life of the process, a request whose `_meta` has no protocol
  version is served as that revision: `tools/list` and `tools/call` give
  the same tools through the same checks, escaping and caps, without
  `resultType`, `_meta`, `ttlMs` or `cacheScope`. A request whose `_meta`
  names a version is still served as `2026-07-28`.
- A second `initialize` gets `-32600`.
- `ping` with no protocol version in `_meta` (or no `_meta`) gets an
  empty result, before or after `initialize`.
  `notifications/initialized` is taken without a reply.

### What it refuses

- A message over 1 MiB, nested more than 64 levels, not UTF-8, not JSON,
  with a key given twice, NaN, a number too large to be finite, or a
  batch. The nesting is measured in one pass whose time grows with the
  length of the line, before the line is parsed.
- An id that is null, not a string or an integer, a string over 256
  characters, or an integer outside the safe range. The error then has a
  null id.
- A request without the required `_meta` fields (`-32602`), or for
  another revision (`-32022`, naming `2026-07-28` and `2025-11-25`; the
  second is reached only through `initialize`). A
  method it does not have, and `ping` whose `_meta` names a protocol
  version, get `-32601`.
- Params it does not know, a `cursor` it never gave, and arguments that
  are not an object (`-32602`). An unknown tool is `-32602`.
- A `run_id` that is not a plain name: letters, digits, dot, dash and
  underscore, starting with a letter or digit, at most 128. A path in any
  spelling is refused. The trace is looked up only in the state folder,
  under the digest of the id. A trace whose file, run folder, repository
  folder or runs folder is a link or a junction is not read, nor is one
  over the trace cap; the refusal says which.
- A ship report whose folder, or the folder above it, is a link or a
  junction; a report that is a link, leaves its folder, is over 8 MiB,
  is not JSON or is not a ship report.
- More than 30 tool calls in 10 seconds.

A notification and a message with no method (a response, whatever its
id) get no reply; a line on stderr says so. Past 20 lines of one kind,
stderr gets one line saying the rest are counted, and the totals when
input ends, so an unread stderr pipe cannot fill up.

### What it sends

Every string and every key in an answer goes through the trace printer:
control, direction and hidden characters are escaped, line breaks fold
to spaces, and the text is capped (300 characters for a value, 60 for a
key) with the cut counted. Every list holds at most 200 items and ends
with a note of how many were left out, and so does every object with
more than 200 keys. An answer over 8 MiB, the client's cap, is replaced
by an error (`-32603`). No answer names the state folder.

### What it does not do

No tool writes a file, starts a process or opens a socket; a test runs
every tool under a Python audit hook and fails on any of them. The server
never sends a request, never returns `input_required`, sends no
notifications, has no resources or prompts, and does not paginate.

## Editor configuration: `ract mcp config`

`ract mcp config --target <name> --config <project>/ract.yaml` prints a
JSON block that starts `ract mcp serve` for one editor, and on stderr the
project file to merge it into. It writes nothing. The block sets
`"type": "stdio"` and has no `env` block.

The block holds absolute paths: the `ract` program (or Python, with
`-I -m ract.cli`) and the project config. The project file it goes into
is often committed, so those paths, which name this machine's folders,
would be shared with everyone who clones the project. Keep the file out
of version control, or put the entry in the editor's user level file
instead.

| `--target` | File in the project | Key | User level file |
| ---------- | ------------------- | --- | --------------- |
| `claude` | `.mcp.json` | `mcpServers` | `~/.claude.json` |
| `cursor` | `.cursor/mcp.json` | `mcpServers` | `~/.cursor/mcp.json` |
| `vscode` | `.vscode/mcp.json` | `servers` | the profile's `mcp.json` |

The file names and keys were read on 2026-11-23 in each editor's own
documentation for stdio servers. `ract mcp config` prints only the
project block; it never writes either file.

## Importing an editor's servers: `ract mcp import`

`ract mcp import --from <file> --config <project>/ract.yaml` reads the
one file it is given, in the formats in the table above: `mcpServers`
in `.mcp.json` and `.cursor/mcp.json`, `servers` in `.vscode/mcp.json`.
It never looks for a file itself. It prints each entry as a diff
against the `mcp_servers` section of ract.yaml, then writes only what a
person at a terminal confirms.

The file is read as hostile input. A link is refused, and so is a file
in the project whose real place is outside it, also when the project
itself is reached through a link or junction. A file over 64 KiB, a
file that is not UTF-8, that is not plain JSON (comments and trailing
commas are not read), that gives a name twice, that holds both keys or
neither, or that lists more than 32 servers is refused whole.

Each entry is mapped to the `mcp_servers` schema and checked by the
same code that checks ract.yaml. An entry is refused, with the reason
in the diff, when:

- it has a key other than `type`, `command`, `args`, `env`, `cwd`,
  `url`, `headers` and `timeout` (for example `envFile`);
- its type is not `stdio` or `sse`, or it has a `url` and no type;
- it is an `sse` server whose address is not `http` or `https` with a
  host;
- its name is not a plain name, or a string in it holds a control or
  invisible character;
- it uses `${...}` anywhere RACT would pass it on as written; RACT
  does not expand it;
- it holds a value that looks like a secret, by name or by pattern.
  The name rule splits a name into word segments (on `_`, `-`, other
  punctuation and case changes). A name is a credential's when a
  segment is, or ends in, pass, passwd, password, passphrase, passcode,
  pwd, secret, token, key, auth, cookie, credential or session (or their
  plural), unless its last segment is name, file, path, dir,
  parallelism or another word that names a reference (such as id, url
  or env). So `PGPASSWORD`, `API_KEY` and `SESSION_SECRET` are refused,
  and `TOKENIZERS_PARALLELISM`, `GIT_AUTHOR_NAME`, `SESSION_DIR` and
  `--key-file` are not. In `env` and `headers` a literal value with
  such a name is refused, and so is any `Authorization`,
  `Proxy-Authorization` or `Cookie` header and any header name that is
  not ASCII. A `name=value` pair inside a value (a connection string,
  an options string) whose name passes the rule is refused, in `env`,
  `headers`, `args`, `command` and `cwd`. A `url` with a user part, a
  query string or a fragment is refused. In `args`, the value of an
  option with such a name, the value of `-p` unless it is a port (digits
  and colons), a credential header given to `--header` or `-H`, the same
  two written joined (`-pVALUE`, `-HName: value`), and `user:password@`
  are refused. RACT's secret patterns are run on the `env`, `headers`,
  `command`, `cwd` and `url` values and on each argument, alone and
  joined to the next one. The value is never shown. For an `env` value
  the reason says to write `${NAME}` instead. It cannot catch every
  secret: a value with no telling name or shape passes;
- the schema check refuses it, for example an `env` name that can load
  code into the process.

An `env` value that is exactly `${NAME}` (or `${env:NAME}`) for its own
name is not copied. The name becomes one the server receives from your
environment once it is declared under `permissions` `env`.

Editor files have no `permissions`, and RACT does not start a server
without them. The diff says so. RACT then shows a minimal declaration
for each server (`executes: true` and the `env` names for a stdio
server, the address's host under `network` for an sse server) and
writes it only if you answer yes.

Lines the diff shows, from ract.yaml or from the file, are masked
first: the value of a `key: value` line whose key passes the name rule
or is a credential header is replaced by `[redacted]`, and RACT's
secret patterns run on every line, so a secret already in ract.yaml is
shown masked when its name or shape gives it away. Before the last
question the diff shows the exact blocks that will be written, with
any declaration.

A server whose name is already in ract.yaml is replaced only when you
type its name; any other answer keeps the old one. Without a terminal
the diff is printed and nothing is written; the command exits 1 and
says why. It has no `--json` output.

ract.yaml is edited as text. New entries go after the last entry of the
`mcp_servers` section, a replaced entry's lines are swapped, and a
missing section is added at the end; every other byte stays, newlines
included. If the section is written in a form RACT cannot add to that
way (a one-line mapping, for example), or the result does not read back
as exactly the old config with these servers set, nothing is written.
If ract.yaml changed after the diff was shown, nothing is written.

A written server changes the repository's trust digest, so the
repository is untrusted, its old servers with the new, until you run
`ract trust` again. Until then a run at a terminal asks before it starts
them (run once, trust, or skip), and a run without one skips them
unless it is given `--trust-project`.
