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
