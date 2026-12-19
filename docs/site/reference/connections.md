# Connections: credentials, remote MCP servers and OAuth

How a swarm reaches a service that needs a secret — and, for remote MCP servers that speak OAuth,
how a person logs in once from the portal and runs keep working afterwards. The design is in
[credential-service.md](https://github.com/delivstat/swarmkit/blob/main/design/details/credential-service.md)
and [mcp-oauth.md](https://github.com/delivstat/swarmkit/blob/main/design/details/mcp-oauth.md).

## One credential service, every entry point

A `credentials` entry in `workspace.yaml` is a **reference**, never a literal:

```yaml
credentials:
  github:
    source: env
    config: { env: GITHUB_TOKEN }
  linear:
    source: oauth
    config: { endpoint: https://mcp.linear.app/mcp }

mcp_servers:
  - id: linear
    transport: http
    endpoint: https://mcp.linear.app/mcp
    credentials_ref: linear
```

Every entry point — `swarmkit run`, `swarmkit serve`, the MCP client, a command pack's environment
— resolves a reference through the **same `CredentialService`**, at the point of use. That is the
whole reason it is a service: before it, each entry point assembled its own resolution and a
credential declared in YAML could fail to reach the server it was declared for.

| `source` | Resolves to | Notes |
|---|---|---|
| `env` | the named environment variable | `config.env` |
| `file` | the file's contents | `config.path` |
| `oauth` | a token from the runtime's encrypted store | obtained by logging in from the portal; refreshed automatically — below |
| `stored` | a key or app password from the same encrypted store | entered once by a person, per owner (`PUT /api/connect/{credential}/secret`); for providers with no OAuth — [below](#a-key-or-app-password-instead-of-a-sign-in) |
| `hashicorp-vault`, `aws-secrets-manager`, `gcp-secret-manager`, `azure-key-vault`, `plugin` | — | accepted by the schema, **refused at resolution** with a message naming the missing `SecretsProvider`. Declaring one does not make it work. |

A resolved secret reaches an MCP server as `Authorization: Bearer <token>` on an `http` transport, or
through `env`/`headers` templates (`{credential.<ref>}`) where the server wants it somewhere else.
Values are never written to the audit log or returned over HTTP.

## Logging in to a remote MCP server

For a server that speaks OAuth (the MCP authorization spec), the portal's **Connections** page does
the flow:

1. Add the server (`transport: http`, its endpoint) and a credential with `source: oauth` — from the
   Connections page or by editing `workspace.yaml`; the portal writes the same file
   (`PUT /api/workspace/config/{section}/{entry_id}`).
2. `GET /auth/mcp/probe?endpoint=…` asks the server whether it speaks OAuth and where its
   authorization server is.
3. **Connect** (`POST /api/oauth/login`) discovers the provider's metadata, registers SwarmKit as a
   client dynamically when the provider allows it (otherwise pass a `client_id` you registered), and
   opens the provider's login page in a popup with a PKCE challenge.
4. The provider sends the browser back to `GET /auth/mcp/callback`; the runtime exchanges the code
   for tokens and stores them.

Discovery follows the MCP authorization spec: the `resource_metadata` a 401 names, then the
protected-resource document at its well-known address (RFC 9728, with the endpoint's path inserted,
then at the root), then the authorization server's own metadata (RFC 8414). **Google's MCP servers**
(`https://gmailmcp.googleapis.com/mcp/v1`, `https://calendarmcp.googleapis.com/mcp/v1`) are found
this way but don't let clients register themselves: create one OAuth client in Google Cloud, with
`{public origin}/auth/mcp/callback` as a redirect URI, and register it once with
`POST /api/oauth/clients` (`issuer: https://accounts.google.com`). Every Google server in the
workspace uses it.

**Behind a proxy, or an app that forwards the callback** (dots does: the provider sends the browser
to dots, and dots passes the callback to serve), serve's own address isn't the one people reach.
The redirect URI is then built from, in order:

1. `server.public_url` (scheme and host, no path), when set;
2. `X-Forwarded-Host` and `X-Forwarded-Proto`, **only** when the request comes from an address in
   `server.trusted_proxies` (addresses or CIDR ranges; empty by default);
3. the request's own base URL.

A forwarded header from anyone else is ignored: believing it would let a caller choose where a
person's authorization code is sent. The popup's "done" message goes only to the page that started
the login (its `Origin` header, else serve's public origin), never to `"*"`; a callback that matches
no login tells nobody.

What is stored, and where: tokens live in `.swarmkit/state/oauth.db`, **encrypted** with a key from
`SWARMKIT_OAUTH_KEY` or, when that is unset, one generated into `.swarmkit/oauth.key` on first use
(back it up: losing it means logging in again). `GET /api/oauth/credentials` lists **metadata only**
— provider, owner, expiry, scopes, whether a refresh token exists. **No endpoint returns a token.**

## Whose token it is

A token obtained in a browser belongs to **the person who logged in** — the authenticated identity
`serve` already resolves (`GET /whoami`). Tokens are keyed by `(credential, owner)`, so one person's
GitHub access does not silently become the workspace's.

Which owner a *run* uses is declared on the credential, with `identity`:

```yaml
credentials:
  # Global — set up once, used by every run. The default.
  github:
    source: env
    config: { env: GITHUB_TOKEN }

  # Per-user — each run uses the token of whoever authenticated it.
  google-calendar:
    source: oauth
    identity: per-user
    config: { endpoint: https://mcp.example.com/google }
```

| `identity` | Which token a run uses |
|---|---|
| `global` (default) | One connection for everyone. `config.owner` names whose token; with no owner named, the sole logged-in owner is used, and with several `config.owner` must say which. |
| `per-user` | The token belonging to the **authenticated caller of that run**. One deployed agent therefore serves a whole organisation, each person reaching their own calendar or mailbox. |

`global` is the default because it has to be: `serve` can run with `auth: none`, the CLI has no
caller, and a trigger has no human. A per-user default would make the ordinary deployment
un-runnable. One workspace mixes both freely — a shared machine token for GitHub, a personal
connection for a calendar.

**`per-user` never falls back.** If the caller has no token of their own, the run is refused with a
message telling them to connect — it does not quietly use a designated owner's token, or the sole
stored one. That refusal is the point: without it, a workspace that worked in development would,
deployed with auth on, serve every caller from the developer's token. It also requires a source that
can key a secret by owner (`oauth` or `stored`; `env` and `file` are the same bytes for everyone), an
authenticated caller, and no literal `config.owner` — which the schema refuses outright, since
naming an owner contradicts deriving one.

**If you connected but runs still say you have no token**, the identity recorded at login differs
from the one your API token presents — some providers consent as an opaque `sub` while their JWT
carries `email`. Compare `GET /whoami` with what the Connections page shows; the operator's log says
whether other identities are stored. Changing which claim identifies a user after people have
connected orphans their tokens.

Per-user connections keep one MCP session **per caller** rather than one per server, so nobody is
ever handed somebody else's open session. Those sessions are bounded and idle-swept —
`SWARMKIT_PER_USER_SESSION_MAX` (default 64), `SWARMKIT_PER_USER_STDIO_SESSION_MAX` (default 8, as
a per-user `stdio` server is a subprocess per user) and `SWARMKIT_PER_USER_SESSION_IDLE_S` (default
900). Global connections keep their single warm session, unchanged.

Design: [per-caller-credential-delegation.md](https://github.com/delivstat/swarmkit/blob/main/design/details/per-caller-credential-delegation.md).

## Refresh happens before a run, not during one

A run that would fail at minute eight because a token expired at minute three should have been
dealt with at minute zero. At run start the runtime refreshes every OAuth credential the topology
may use whose access token would expire inside the run's window — `SWARMKIT_OAUTH_RUN_WINDOW_S`,
900 s by default — silently, in one round trip, before the run makes many.

A refresh the provider refuses is **`ConsentRequired`**: the refresh token was revoked, expired or
its scope changed, and only a person in a browser can fix it. It is not retried; the run fails
naming the credential and the owner. The runtime can also tell which refresh tokens are nearing
their own end (`swarmkit_runtime.oauth.expiring_soon`: a week out, and a day out) — detection exists;
**nothing announces it yet**, so a scheduled run whose refresh token has lapsed fails with
`ConsentRequired` at its start, and someone logs in again.

## When nobody has connected yet

A call whose OAuth credential has no stored token for its owner raises **`NotConnected`** (a
`CredentialError`). A run with a person to ask doesn't fail on it: it asks that person to connect,
the same way a `strict` call asks for approval (`design/details/connect-in-chat.md`).

1. The runtime puts a **connect item** in the review inbox (`output.kind: connect`, with the
   credential, its owner, the server's endpoint and the credential's `label`) and audits
   `credential.connect_requested`.
2. It waits inline for `approvals.inline_wait_seconds` (60 s by default). If a token appears in that
   time — the person signed in on the Connections page — the call goes on at once. A run started
   from a chat skips this wait and parks straight away, so the chat shows its card at once.
3. Otherwise the run **parks**, like a `strict` call (`credential.connect_parked`). A chat app
   shows a sign-in card for it: see [Connect an account from the chat](../guides/connect-in-chat.md). Over AG-UI the
   run ends with an interrupt of `reason: "connect"`; its metadata names the credential, label and
   endpoint (what `POST /api/oauth/login` takes) and never a token or the call's arguments.
4. The answer is **connected** or **declined**. "Connected" is recorded as an approval and checked
   against the token store first: answering it before the sign-in finished is a 409. "Declined" is
   recorded as a rejection.
5. On resume, connected makes the call; declined doesn't, and the agent is told in fixed words that
   the person chose not to connect it and not to ask again in this run.

A connect answer is never an approval: a `strict` call on that server is still asked about on its
own. A run with no inbox to ask through fails with the old message, naming the credential.

A server that can't start at boot because nobody has connected it stays configured: its tools are
learned on the first call after connecting.

## Which accounts an agent can offer

"Check my mail" names no provider. Give each account a person connects for themselves a `label`
(what the card and the agent call it) and a `category` (one kind, or a list when one account is
several), and run the bundled **connections server**:

```yaml
credentials:
  gmail:
    source: oauth
    label: Gmail
    category: mail
    config: { endpoint: https://gmailmcp.googleapis.com/mcp/v1 }
  outlook:
    source: oauth
    label: Outlook
    category: [mail, calendar]
    config: { endpoint: https://outlook.example.com/mcp }

mcp_servers:
  - id: connections
    transport: stdio
    command: [swarmkit, connections-server, --workspace, .]
    permission: readonly
```

Its one tool, `connections_list(category?)`, returns each account with a `category`:
`{credential, label, categories, kind, connected}`. Machine tokens (no `category`) aren't listed.
Use it through the reference skill `reference/skills/connections-list.yaml`.

- **`connected` is for whoever is asking**, by the same rule a real call uses: a `global` account is
  connected once its owner has signed in; a `per-user` account only for the person whose token it
  is, and never when nobody is calling. `null` means the source can't tell without fetching the
  secret (a vault).
- **The runtime tells it who is asking** in the call's MCP `_meta` (`swarmkit/principal`), and only
  when the server is `swarmkit connections-server` started over stdio. A server that merely names a
  tool `connections_list` is never sent it.
- **It only reads.** There's no "connect" tool: an account is connected when a call needs it and
  the person signs in, so an agent can't open sign-in cards for something it isn't about to use.
- Its answer is never cached: it changes whenever someone signs in.

An agent's prompt then decides: one connected, use it; none connected and one offered, call it (the
chat asks the person to sign in); none connected and several offered, ask which. dots' Mail Dot
(`reference/apps/dots/demo-workspace/topologies/mail.yaml`) is the worked example.

## Adding a provider from the chat

A person may name a provider the workspace doesn't have yet. List the ones they may add, by
[skill-catalogue](https://github.com/delivstat/swarmkit-skills) bundle id:

```yaml
connections:
  addable: [gmail, google-calendar]
```

- **The bundle carries everything:** its MCP server, its skills, and a `credential:` block (the
  same fields as a `credentials:` entry, plus an optional `id`, which defaults to the server's
  `credentials_ref`). A bundle without a `credential:` block, or whose credential the workspace
  already declares, isn't offered.
- **`connections_list` lists them too**, as rows with `addable: true`, `bundle`, `label`,
  `categories`, `endpoint` and `permission`; `connected` is always false. The category filter
  applies.
- **Asking is a tool call:** `connections_add(bundle)` (reference skill
  `reference/skills/connections-add.yaml`). The runtime answers it, never the server: a bundle not
  in `addable` is refused; otherwise the run parks on an **add card** (review item kind `add`, id
  `connect-…`; AG-UI interrupt `reason: "add"`, answers `added` or `declined`). The card's
  provider name, server address, permission tier and skills come from the catalogue, not from the
  agent's arguments, so a prompt injected into a mail can't send a person's sign-in elsewhere.
- **Adding is a person's act:** `POST /api/connect/add {review_id}` (admin). It writes the bundle's
  credential, server and skills to the workspace, grants `server:<id>` to the agent that asked
  (in its topology's `skills`, or `skills_additional` when it has an archetype), and reloads. Then
  resume with `added`; serve refuses that answer (409) until the server really is there.
- **The run carries on with the new skills:** a resume compiles the topology afresh, so the agent
  is told "{label} was added. Its skills are yours now: …" and its next call can use them. That
  call usually needs a sign-in, so the next card is the ordinary connect card.
- **Declined:** the agent is told it wasn't added and not to ask again in this run. Nothing is
  written.
- **Any address the agent names isn't supported.** Only catalogue bundles can be added this way;
  an arbitrary server would need a skill authored for it first (a later slice in
  `design/details/connect-in-chat.md`).

## A site with no connection: a desktop

Some providers have no MCP server and no catalogue bundle, only a web page. Name a
[desktop profile](desktops.md) as the fallback:

```yaml
connections:
  desktop: webmail
```

- **`connections_list` ends with a fallback row**, whatever the category:
  `{fallback: "desktop", profile: "webmail", label: "a disposable desktop", connected: true}`. An
  agent that finds nothing else that fits uses it: it creates a `webmail` desktop and works the
  site's pages itself, in the same run, so the chat shows the desktop beside the conversation.
- **The agent needs the desktop skills** (`desktop-create`, `desktop-click`, `desktop-type`,
  `desktop-key`, `desktop-screenshot`, and `desktop-type-secret` for a sign-in). Without them the
  row is a dead end, so grant them with the fallback.
- **A sign-in uses `desktop_type_secret`:** the profile lists the credential in `secrets:`; the
  chat asks for it once if it isn't stored, then a person approves typing it. See
  [Typing a password](desktops.md#typing-a-password).
- **It's slower and less reliable than a connector.** A page that changes breaks it, and every step
  costs a screenshot. Prefer a bundle (`addable`) when one exists.

## More than one person

With `identity: per-user`, each person's runs use their own account: the credential resolves to the
token of whoever started the run, and a run's session to the server is keyed to them. That needs
serve to know who each caller is (`server.auth.provider: jwt` or `api_key`).

- **Who may connect what.** Signing in (`POST /api/oauth/login`) and storing a key
  (`PUT /api/connect/{credential}/secret`) are the `run` tier for a `per-user` account: the token is
  stored under the caller and can't be anyone else's. A shared (`global`) account, or one the
  workspace doesn't declare, needs `serve:admin` (403 otherwise): its first stored owner is the one
  every run uses, so a `run` caller setting it would put their account behind everybody's runs.
- **Each person's list.** `GET /api/oauth/my-credentials` answers for the caller only, with each
  account's `label`; `GET /api/oauth/credentials` (every owner) is `admin`.
- **At startup** serve leaves a `per-user` server unconnected, since nobody is calling yet; it
  connects at each caller's first call.
- **Runs aren't scoped to people yet.** Accounts are separate, but a `read` caller can list
  everyone's runs and their answers (#1254).
- **A chat app** signs each person's requests itself: dots mints a five-minute ES256 JWT per
  request and serve verifies it against dots' JWKS ([Connect an account from the
  chat](../guides/connect-in-chat.md#more-than-one-person)).

## A key or app password instead of a sign-in

Some providers have no OAuth, only an API key or an app password: a self-hosted mail server, a small
SaaS. Declare them `source: stored`:

```yaml
credentials:
  work-mail:
    source: stored
    label: Work mail
    category: mail
    config:
      hint: An app password from your mail server's settings, under Security, App passwords.

mcp_servers:
  - id: work-mail
    transport: http
    endpoint: https://mail.example.com/mcp
    credentials_ref: work-mail
    permission: readonly
```

- **A person enters it once,** and it's kept encrypted in the same store as OAuth tokens, with the
  same key (`.swarmkit/oauth.key` or `SWARMKIT_OAUTH_KEY`), per owner. So it works with
  `identity: per-user`, which `env` and `file` can't.
- **`PUT /api/connect/{credential}/secret`** with `{"secret": "…"}` stores it for the caller: a
  `per-user` credential as the caller's own; a `global` one as its `config.owner`, else the caller,
  who becomes its sole owner (the same rule as a sign-in). For a `per-user` credential it's the
  `run` tier, like disconnecting: a person's own account. A shared (`global`) one needs an
  administrator (403 otherwise), since its first stored owner is the one every run uses. It answers `{"credential", "connected": true}`, and
  refuses an undeclared credential (404), one that isn't `stored`, and an empty value or one over
  8,192 characters (422).
- **Nothing returns it.** The credentials listing shows it as a stored row (provider `stored`)
  without the value; the audit log records `credential.secret_stored` with the credential, owner and
  who stored it, never the value; `DELETE /api/oauth/credentials/{credential}` forgets it.
- **A call that needs it and finds none** asks a person, as a missing sign-in does: the AG-UI
  interrupt has `metadata.kind: "stored"` and the workspace's `hint`, and no `endpoint`. A chat shows
  a password field that posts to that route, never to the run ([Connect an account from the
  chat](../guides/connect-in-chat.md#a-key-or-app-password)).
- **It reaches the server** the way any credential does: `Authorization: Bearer <secret>` over
  `http`, or `{credential.work-mail}` in `headers` or a stdio server's `env` where the server wants it
  somewhere else.

## Forgetting a token

`DELETE /api/oauth/credentials/{credential_id}` removes the stored token for the caller as its owner
and revokes it upstream where the provider supports revocation. The store is keyed by credential id
and owner, independently of `workspace.yaml`: edit the entry and the token stays; delete the token
and the entry stays.

## Invoking a tool without a topology run

**`POST /api/mcp/{server_id}/invoke`** (from runtime `1.260.0`) lets an external client — a
first-party app on top of the runtime, a small script, a scheduled trigger that just needs one
call — invoke an MCP tool with per-user credential resolution done by the runtime. Same
credential path an LLM tool-call inside a topology takes; the difference is only that no
topology has to be started, so no LLM tokens burn on tool-selection scaffolding.

```
POST /api/mcp/gmail/invoke
Authorization: Bearer <runtime-client-token>
X-Owner: srijith@delivstat.com
{ "tool": "search_threads", "arguments": { "query": "is:unread newer_than:1d" } }

→ { "result": { "content": [...], "isError": false, "structuredContent": {...} } }
```

`X-Owner` names the identity whose stored credentials should be resolved. Omitting it defaults
to the calling identity — the natural per-user case. Naming a *different* identity requires the
new `mcp:invoke:any-owner` admin scope; a mismatch without it is a 403. Widening is deliberate,
scope-gated, and audited via the calling identity so the trail records who acted on whose
behalf.

The response body carries the tool's own result and nothing else — no session id, no transport
detail, and never the resolved OAuth token. A caller who wants direct-tool access without
holding provider credentials is exactly the use case this endpoint exists for.

## Remote agents (A2A)

A remote agent is not a server entry: it is an `agent` skill with a `card_url`
([skills](skills.md#another-agent-as-a-skill-implementationtype-agent)). The Connections page lists
them next to servers and sinks with the same status column — a card that asks for a bearer and a
skill with no `credentials_ref` reads as *needs credential*, because the refusal would otherwise
come from the far side. Two reads back it:

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/a2a/probe?card_url=…` | Fetch a remote Agent Card through the runtime and report its name, skills and whether it wants a bearer; `supported: false` carries the reason (a 404 usually means A2A is off over there). Reads nothing local, writes nothing. |
| `GET` | `/api/a2a/agents` | Every `agent` skill with a `card_url`: id, card, skill, credential, `on_unanswerable`, tier. |

Adding one writes the skill through `PUT /api/skills/{id}` — the same path as any skill — so the
file is the record and the portal holds no state of its own.

## See also

- [Workspace artifact](workspace.md) — the `credentials` and `mcp_servers` fields.
- [HTTP API](http-api.md) — every `/api/oauth/*` and `/auth/mcp/*` route.
- [Environment variables](cli.md#environment-variables) — `SWARMKIT_OAUTH_KEY`, `SWARMKIT_OAUTH_RUN_WINDOW_S`.
