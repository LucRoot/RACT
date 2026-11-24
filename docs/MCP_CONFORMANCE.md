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
tools and the list of changes from `2025-11-25`. The code is
`src/ract/mcp_serve.py`; the tests are `tests/test_mcp_serve.py`.

It answers on stdout, one JSON-RPC message per line, and writes nothing
else there. It reads nothing from `ract.yaml` and runs none of the
project's commands, so it does not ask for trust. It exits when its input
ends.

### What it answers

- `server/discover`: the supported version, the `tools` capability, the
  server's name and version in `_meta`, `ttlMs` and `cacheScope`.
- `tools/list`: three tools in a fixed order, each with a strict input
  schema (`additionalProperties: false`), no annotations, no output
  schema, and `ttlMs` and `cacheScope`.
  - `ract_ship_status` (no arguments): the newest ship report of the
    project in the state folder; whether its digest holds, its commit,
    whether the tree was dirty, and each gate's result. It does not
    compare the commit with HEAD (that needs git) and does not check an
    approval; `ract ship verify` does both.
  - `ract_trace_inspect` (`run_id`): the run's steps, requests with token
    counts, gate decisions and halt cause, as `ract trace inspect` reads
    them.
  - `ract_trace_verify` (`run_id`): the trace checked from its first
    event: `VALID`, `TORN_TAIL`, `TAMPERED` or `INVALID`, with counts.
- `tools/call`: the answer as `structuredContent` and as the same JSON in
  one text block. A failed argument check, a run with no trace, an
  unreadable report and the rate limit are tool errors (`isError: true`).

### What it refuses

- A message over 1 MiB, nested more than 64 levels, not UTF-8, not JSON,
  with a key given twice or a number JSON does not allow, or a batch.
- An id that is null, not a string or an integer, a string over 256
  characters, or an integer outside the safe range. The error then has a
  null id.
- A request without the required `_meta` fields (`-32602`), or for
  another revision (`-32022`, naming the supported one). `initialize` and
  any other method it does not have get `-32601`.
- Params it does not know, a `cursor` it never gave, and arguments that
  are not an object (`-32602`). An unknown tool is `-32602`.
- A `run_id` that is not a plain name: letters, digits, dot, dash and
  underscore, starting with a letter or digit, at most 128. A path in any
  spelling is refused. The trace is looked up only in the state folder,
  under the digest of the id, and a link, a junction or a file over the
  trace cap is not read.
- More than 30 tool calls in 10 seconds.

A notification and a response from the client get no reply; one line on
stderr says it was not acted on.

### What it sends

Every string in an answer goes through the trace printer: control,
direction and hidden characters are escaped, line breaks fold to spaces,
and the string is capped at 300 characters with the cut counted. A list
holds at most 200 rows and says how many were left out. An answer over
8 MiB, the client's cap, is replaced by an error (`-32603`). No answer
names the state folder.

### What it does not do

No tool writes a file, starts a process or opens a socket; a test runs
every tool under a Python audit hook and fails on any of them. The server
never sends a request, never returns `input_required`, sends no
notifications, has no resources or prompts, and does not paginate. It
has no `initialize` fallback, so a client that speaks only an earlier
revision cannot use it.

## Editor configuration: `ract mcp config`

`ract mcp config --target <name> --config <project>/ract.yaml` prints a
JSON block that starts `ract mcp serve` for one editor, and on stderr the
project file to merge it into. It writes nothing. The block names the
absolute path of the `ract` program (or of Python, with `-I -m
ract.cli`) and of the project config, sets `"type": "stdio"`, and has no
`env` block.

| `--target` | File in the project | Key |
| ---------- | ------------------- | --- |
| `claude` | `.mcp.json` | `mcpServers` |
| `cursor` | `.cursor/mcp.json` | `mcpServers` |
| `vscode` | `.vscode/mcp.json` | `servers` |

The file names and keys were read on 2026-11-23 in each editor's own
documentation for project scoped stdio servers. A user level file is not
printed.
