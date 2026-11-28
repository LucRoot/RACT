# What leaves the machine

RACT records every request it sends to another host in an egress ledger,
and scans every request that carries content for secret-shaped values
before it is sent. This page lists every place a request can leave, what
it carries, and how it is checked.

## The ledger

Each request leaves one line in `egress.jsonl` in the user state directory:

| Platform | Path |
|---|---|
| Windows | `%LOCALAPPDATA%\ract\egress.jsonl` |
| Linux, macOS | `$XDG_STATE_HOME/ract/egress.jsonl`, or `~/.local/state/ract/egress.jsonl` |

`RACT_EGRESS_LEDGER` in the environment names another file. Nothing in a
repository's `ract.yaml` can change where the ledger is written. It lives
outside the workspace, so it is never read into a model's context as one of
the project's files. The file is rotated to `egress.1.jsonl` at 10 MB; only
the newest rotation is kept.

A record holds the time, the process id, the purpose (`plan`, `step 2`,
`health`, or the kind when nothing more specific applies), the kind
(`model`, `mcp`, `web_search`, `github`, `marketplace`, `verifier`, `otel`), the destination
host and port (never a user name or password from the URL), the HTTP status
or the error class, the time taken, the bytes sent and received, and the
input and output tokens when the provider reported them, and which run,
plan step and role the request belongs to (`run`: the session and turn,
`s-0192:3`, or the `--loop` run id; `step`: the plan step number; `role`:
`manager` for the plan, `executor` for a step, `reviewer` for a review;
each empty when it does not apply, and in records written before these
fields existed). It never holds content: no URL path or query, no header, no request
or response body.

Tokens are `null` when the provider did not report them. Some servers send
no token counts for streamed replies; those requests are listed as "not
reported", never estimated.

Read it with:

- `/cost` in the interactive session: this session's requests, tokens and
  bytes, by host, and the model requests by purpose. `/cost --by step` or
  `/cost --by role` groups the model requests by plan step or by role.
- `ract doctor --egress`: the last 7 days by kind and host, the ledger's
  path, and the exempt sites below.
- `ract -p ... --output-format json`: the `cost` field of `ract.result/1`
  holds the same totals for that turn.

If the ledger cannot be written, RACT prints one note and carries on; the
request is not stopped.

## The offline switch

`--no-network` (on `ract run`, a bare `ract "<intent>"`, `ract -p` and the
interactive session) and `RACT_NO_NETWORK` refuse every request to a host
that is not this machine. Any non-empty value of the variable turns it on,
except `0`, `false`, `no` or `off`. Loopback means `localhost`,
127.0.0.0/8 and `::1` only; a model server on the local network is refused,
because the switch is an offline guarantee. The exempt sites below are refused
too.

A refused request never connects. It names its purpose and host
(`refused: --no-network is on and plan would connect to api.example.com`), is
recorded in the ledger with status `refused_no_network`, and the run exits 3.
The switch only tightens: no flag and no `ract.yaml` key turns it off.
`ract doctor --egress` shows `network: allowed` or `network: loopback only`
with what turned it on.

The switch governs the requests RACT makes. A process RACT starts (a stdio
MCP server, a hook) is not confined by it: declared, not enforced.

## MCP calls

Each request to an MCP server over HTTP, `tools/list` and `tools/call`
alike, leaves one ledger record of kind `mcp`, to this machine or to
another host. A stdio MCP server is a local process, not another host,
so its requests have no ledger record. Both are in the run's trace:
`mcp.server.call` or `mcp.server.failed` for each request, and
`mcp.server.started` for each stdio process RACT starts (EVENTS.md).
The trace keeps the size of the reply, never the arguments, a digest
of them, or the result.

## OpenTelemetry

`ract trace export <run> --otel <file>` writes a local file and makes
no request. A path on a network share (`\\host\share`, `//host/share`,
or on Windows a mapped network drive) is refused, because writing
there would send the export to another machine; device and long paths,
reserved device names and the other refusals are listed in EVENTS.md
("OpenTelemetry export"). Its attribute values go through the same
secret scan as a request, and each redaction is named in its notes.

It writes only a new file, so it never replaces one. A path inside the
workspace is refused; the workspace is the nearest folder above the
current one that holds a `ract.yaml` or `.git`, and with neither above
the current folder there is no workspace refusal.

`OtlpExporter` (`src/ract/trace/otel.py`) sends a run's spans to an
OTLP/HTTP endpoint. It is opt-in and off: nothing in RACT installs it,
and no `ract.yaml` key or flag names an endpoint. A caller that
installs it names the endpoint itself. Each send is one protobuf POST
through the ledger's client, kind `otel`, recorded like any other
request; with the offline switch on, a send to a host that is not this
machine is refused and recorded as `refused_no_network`. The attribute
values are scanned before they are sent.

A send carries the resource attribute `service.name`, the scope name
`ract.trace`, and for each span its name, kind, start and end time,
the trace and span ids the OpenTelemetry SDK makes, and the attributes
listed in EVENTS.md ("OpenTelemetry export"): the model, the provider,
the token counts, the finish reason and the tool name. It never
carries a prompt body, a tool argument, a result or a digest. Headers
the caller gives are sent and never recorded.

A send that fails, is refused or gets a status that is not 2xx is
noted on stderr (`[ract] OpenTelemetry export: ...`), masked and then
cut, and the run carries on. Nothing is retried. When the exporter
shuts down it counts the spans the endpoint took (`delivered`); it
returns false, with a note of how many of the spans made were
delivered, when any send failed or was refused or a span was made but
never handed to a send.

## Every outbound site

All network requests go through one httpx client factory
(`ract.egress_ledger.client`); a test fails if any module makes a client
or request any other way. RACT runs no git command that talks to a remote
and does not call `gh`.

| Site | Carries | Scanned before sending | Reached from |
|---|---|---|---|
| Model provider, chat completion (plain and streamed) | the prompt: intent, file contents, retrieved snippets | yes, every string in the payload | every turn |
| Internal provider command | the last message, on stdin | yes | a turn with `adapter: internal`, trusted repositories only |
| Web search | the search query | yes | a turn with `retrieval.adapter: web`, trusted repositories only; `ract retrieval search` |
| MCP server over HTTP, `tools/list` and `tools/call` | tool arguments written by the model | yes, every string in the request | turns in trusted repositories with MCP servers; `ract mcp list`, `ract mcp invoke` |
| MCP server over stdio | the same, to a local process | yes | as above |
| GitHub release notes | the release body | yes | `ract release create` |
| GitHub release assets | whole files | a text asset holding a secret-shaped value is refused | `ract release create --asset` |
| OTLP/HTTP endpoint (`OtlpExporter`) | span names, times and the attributes above | yes, every attribute value | only a caller that installs it; nothing in RACT does |

## Exempt sites

These send no content, so there is nothing to scan. They are still
recorded in the ledger when RACT makes the request itself.

| Site | Why exempt |
|---|---|
| Provider health check (`GET /models`) | sends only the API key, to the provider it belongs to |
| GitHub release list | sends only the token |
| GitHub tag read (release approval) | sends only the token and the tag |
| Skill marketplace catalog and skill downloads | downloads only |
| Embedding model download (`ract memory`, only with `RACT_EMBED_ONLINE=1`) | made by the sentence-transformers library, not recorded |
| Language-server downloads (`ract memory` graph build) | made by the multilspy library, not recorded |

Hooks, a repository's own MCP servers and the internal provider command
are programs the repository supplies. RACT does not see what they send. They
run only in a repository you trusted (`ract trust`); see THREAT_MODEL.md.

A verifier adapter (VERIFIER_ADAPTERS.md) runs an outside checking tool as a
ship gate. RACT makes no request for it. An adapter whose definition says it
needs the network runs only with `ract ship check --allow-network <adapter>`,
never under `--no-network`, and each such run leaves one ledger record of
kind `verifier` with the adapter's name and no host: RACT does not see the
tool's own connections, and does not confine them.
