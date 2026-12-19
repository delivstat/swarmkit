---
title: Connect an account from the chat
description: A person asks a Dot to check their mail; if mail isn't connected, the Dot asks which provider, the person signs in from a card in the chat, and the same run carries on. The token goes from the provider to serve's encrypted store and never through the chat or the model.
tags: [dots, ag-ui, oauth, credentials, design]
status: accepted
---

# Connect an account from the chat

Issue: #1230.

## Goal

The chat is the only screen a task needs. A person says "check my mail":

1. The Dot finds mail isn't connected and asks which provider: Gmail, Outlook, or another.
2. The person picks one. A card in the chat says **Sign in with Google**.
3. The provider's login opens in a popup. The person signs in, and the popup closes.
4. The card turns to "Connected as you@gmail.com", and **the same run carries on** and checks the mail. Nobody asks twice.

The Connections page stays, listing the same connections with a Disconnect button, for anyone who wants to look. It's no longer the only way in.

## Non-goals

- **The model handling credentials.** No token, password or key ever passes through a chat message, the model's context, the run's input or the audit log. The agent learns "mail is connected", nothing more.
- **Agents adding servers.** An agent may offer only providers the workspace already declares. A new one needs a person's approval, which happens in the chat too (§4), but the agent can't add one by itself (CLAUDE.md invariant 6: `mcp_servers:deploy` is reserved for a person).
- **Embedding the provider's login page in the chat.** Google and Microsoft refuse to be shown inside another site, so the login is a popup the card opens.
- **Registering an app with a provider from the chat.** Some providers don't let an app register itself (§7). For those the operator registers SwarmKit once in the provider's console; every person then connects from the chat.

## What exists, and what's missing

| Piece | Today | Missing |
| --- | --- | --- |
| Signing in | `POST /api/oauth/login` returns a popup URL with PKCE; `/auth/mcp/callback` stores the token encrypted and posts `{swarmkitOAuth: true}` to the opener (`server/_routes_oauth.py:304`, `:118`) | the redirect URI comes from the request (`:312`), so behind dots' proxy it names serve's internal address |
| Whose token | `identity: per-user` keys tokens by the caller; `global` by a named owner | dots calls serve without saying who is signed in |
| A missing token | `CredentialError` when the tool is called: "Connect it on the Connections page" (`credentials/_service.py:255`) | it fails the call; it can't park the run |
| Waiting for a person | a `strict` call parks the job and AG-UI ends with an interrupt; answering it resumes the job (#1204) | an interrupt that means "connect this", not "approve this" |
| The chat | dots renders interrupts as approval cards (Operator Dot) | a connect card, a provider picker, a secret field |
| Providers | `reference/workspaces/dot` declares Gmail and Google Calendar | dots' own workspace declares none |
| A secret that isn't OAuth | `env` and `file` sources: the same bytes for everyone | a per-person store, and a way in that isn't a chat message |

## Design

### 1. A missing connection parks the run

When a tool's credential resolves to no token, `CredentialService` raises **`NotConnected`**, a `CredentialError` subclass carrying the credential id and the owner. Every caller that catches `CredentialError` today behaves as before. The skill executor catches `NotConnected` and, instead of failing the call, **parks the run exactly as a `strict` call does**:
- it records a review item of kind `connect`, naming the credential and the provider;
- it records the audit event `credential.connect_parked`;
- the job becomes `deferred`.

Because it reuses resumable approvals, everything already there applies:
- **The inline wait:** `approvals.inline_wait_seconds`, default 60 s, holds the call open first, so a quick sign-in doesn't even park.
- **The hold:** a desktop held by the run is kept while it waits.
- **Resuming:** the run resumes when the item is answered.

**Answering a `connect` item.** It's answered with `connected` or `declined`; `approve` and `reject` don't apply.
- **`connected`:** the runtime checks that a token now exists for that credential and owner. If it doesn't, it refuses with 409 "not connected yet", so a person who closed the popup early can try again. If it does, it re-runs the call that parked.
- **`declined`:** the call fails with "the person chose not to connect <provider>", and the agent carries on without it.

**Where it applies.** Wherever a `strict` call can ask for approval, because it's the same mechanism: an AG-UI chat, a `POST /run`, and a CLI run, which parks and prints how to resume (connect with `swarmkit connect`, then resume). Where there is no inbox to ask through (an MCP front door, the harness gateway) it fails as today, naming the credential. *As built in slice 1a; this paragraph first said CLI and trigger runs would fail, but a special case there would make a connect behave differently from an approval on the same run.*

### 2. The interrupt, and the card

AG-UI ends the stream with the standard interrupt outcome (#1204), with a new `reason`:

```json
{"id": "conn-9f2a", "reason": "connect",
 "message": "Files needs access to your Gmail to check your mail.",
 "responseSchema": {"type": "object", "required": ["action"], "properties": {
   "action": {"enum": ["connected", "declined"]}}},
 "metadata": {"jobId": "…", "credential": "gmail", "provider": "Google", "kind": "oauth",
              "loginPath": "/api/connect/gmail/login",
              "scopes": ["gmail.readonly"]}}
```

The message, provider name and scopes come from the workspace's declaration, never from the model, so a card can't be phrased by a prompt-injected email. dots renders it as a card:
- **The heading:** "Files wants to read your Gmail"; read-only scopes show as "read only".
- **Sign in with Google:** opens the popup.
- **Not now:** answers `declined`.

When the popup posts `{swarmkitOAuth: true}`, the card answers `connected` by itself (a `/run` with `resume`) and shows "Connected". The person does nothing more.

### 3. Which provider: the agent asks, the workspace answers

"Check my mail" names no provider. So the agent needs to know which mail providers the workspace offers and which are connected. A **built-in read-only skill**, `connections-list`, returns them, without secrets:

```json
[{"credential": "gmail", "provider": "Google", "label": "Gmail", "category": "mail", "connected": false},
 {"credential": "outlook-mail", "provider": "Microsoft", "label": "Outlook", "category": "mail", "connected": false}]
```

The agent asks the person in plain chat ("Gmail or Outlook?"), or skips the question when only one is connected or only one is offered. It then calls that provider's tool. The tool parks on the missing connection (§1), and the card appears. **There's no "connect" tool for the agent:** connecting happens only when a real tool call needs it, so an agent can't open login cards for anything it isn't about to use.

The workspace's credential entries gain two optional fields for this: `label` (what a person reads) and `category` (`mail`, `calendar`, `files`, …). Their schema change follows `docs/notes/schema-change-discipline.md`.

### 4. Another provider, approved in the chat

"Another provider" isn't something an agent can add. If the person names one the workspace doesn't declare, the Dot says so and offers to add it. It doesn't add it itself.

**Revised for slice 6 (#1257).** Writing `mcp_servers/{id}` alone isn't enough: agents call tools only through skills, a skill names one tool on one server, and a Dot's topology lists the skills it may use. So a provider the Dot can add is a whole **catalogue bundle**, and adding it grants it to the agent that asked.

**6a. Pre-built providers (built in slice 6).**
- **A provider is a catalogue bundle** (`swarmkit-skills`): its server, its skills and, new, the `credential` it needs (`source`, `label`, `category`, `identity`, `config.endpoint`). `apply_add` writes that credential too, if the workspace doesn't declare it.
- **The workspace says which bundles may be offered:** `connections.addable: [notion, linear, …]`. Nothing is offered unless listed, so a prompt-injected agent can't name an arbitrary server: the list and the catalogue's entries are the only sources of an address.
- **The Dot learns what it could add:** `connections-list` returns, beside the declared accounts, `addable` entries for the category it asked about: listed bundles not yet in the workspace, with their label, server address and skills.
- **The Dot asks to add one** with the `connections-add` skill (input: the bundle id). The runtime never sends that call to a server: it parks the run on an **add a provider** item (`reason: "add"` in the AG-UI interrupt), like a sign-in. The card shows the provider's name, the server address in full, its permission (`readonly` or not) and the skills it brings.
- **A person approves it on the card.** dots calls `POST /api/connect/add` with the item id, which needs `serve:admin` (adding a server is reserved for people, invariant 6). serve, through the same services as `swarmkit skill add`: writes the bundle (skills, server, credential), grants `server:<id>` to the agent that asked in its topology, reloads the workspace and resolves the item. A non-admin's card says only an administrator can add it. **Not now** declines, as for a sign-in.
- **The same run carries on.** A resume compiles the topology afresh, so the agent now holds the new skills; the parked call returns "added X; its tools are …", the agent calls one, and the sign-in card (§1–2) appears.

**6b. A desktop when there's no direct way (slice 6b).** Revised while building it: the Dot works the desktop itself, in the same run, rather than handing the task to an Operator topology as a child run. A child job has its own id, so its desktop screenshots and approval cards would not reach the parent's chat without new plumbing, while a run that uses a desktop already gets the chat's desktop panel and its approval cards (`dots-operator.md`).

- **The workspace names a fallback profile:** `connections: desktop: <profile id>`, one of its `desktops.profiles`. The Dot's topology grants the desktop skills it may use.
- **`connections_list` says so:** a last row `{fallback: "desktop", profile, label, description}`, whatever the category. Absent when the setting is unset or names no declared profile.
- **The Dot decides:** when nothing declared or addable fits what the person named, it says it will use a desktop and calls `desktop_create(profile)`. The rest is an ordinary desktop run: every action is audited, and the profile's `approve:` list decides what waits for a person.

**6c. Signing in on the desktop (slice 6c).** `desktop_type_secret(desktop_id, credential)` types a credential's value into the focused field.

- **Only credentials the profile lists:** `secrets: [ids]` on the desktop profile. Any other is refused, so a model can't type the GitHub token into a page because a mail told it to.
- **The model never sees the value.** The runtime answers the call: it resolves the credential through `CredentialService` for whoever is asking, and passes the value to the desktop server, which types it. What the model gets back is "Typed N characters" and a screenshot; the audit log records the credential's name, never the value.
- **Not stored yet:** the run parks on the ordinary connect card for that credential (a password field for `source: stored`, §5), then carries on.
- **Every use waits for a person,** whatever the profile's `approve:` list says. The approval card names the credential, and the chat's desktop panel shows the page it will be typed into.

**Later, as a note: any server address.** The card takes an address the person gives; after sign-in, the Author Dot drafts skills from the server's tool list and a person approves them (`swarmkit skill` authoring). Covers anything, but each server's skills are authored per workspace, so it waits for a need the catalogue doesn't meet.

The address is shown in full on every card, so the person can see where their login will go.

### 5. A secret that isn't OAuth

Some providers have no OAuth, only an API key or an app password: a self-hosted mail server, a small SaaS. For those:
- **A new credential source, `stored`:** a secret per credential and owner, kept encrypted in the same store as OAuth tokens and with the same key (`.swarmkit/oauth.key` or `SWARMKIT_OAUTH_KEY`). It works with `identity: per-user`, which `env` and `file` can't.
- **The card has a password field,** not a chat message. It posts to `PUT /api/connect/{credential}/secret` on serve, through dots' proxy, and never to the AG-UI run. The field is `type="password"`, `autocomplete="off"`, and is cleared once sent.
- **A key pasted into the chat by mistake:** dots checks outgoing messages for the shapes it can recognise (`sk-…`, `ghp_…`, `xox…`, a long single-token string where a sentence was expected). If one matches, it holds the message and offers "This looks like a key. Store it securely instead?"; the message isn't sent unless the person insists. This catches mistakes; it's not a guarantee.

### 6. Whose account

**dots today has one person,** its owner, so per-person tokens aren't needed for one person to connect from the chat: dots' credentials can be `identity: global` with the owner as `config.owner`. That's the first slice.

For more than one person, the run must carry who is signed in:
- **dots signs a short-lived JWT** per request: ES256, five minutes, `sub` = the dots user. It publishes its public key at `/.well-known/jwks.json`.
- **serve runs `auth: jwt`** with dots as the issuer. serve already verifies OIDC JWTs against a JWKS.
- **Credentials become `identity: per-user`,** so each person's run uses their own account.

The design keeps both: slice 1 is single-person; the JWT slice makes it per person without changing the chat flow.

### 7. Signing in through dots

The browser only talks to dots, so the login has to as well:
- **The login:** `/api/connect/{credential}/login` on dots proxies `POST /api/oauth/login` (with the credential and dots' identity) and returns the popup URL.
- **The callback:** the provider sends the browser to **dots'** `/auth/mcp/callback`, and dots forwards it to serve. That needs serve to build the redirect URI from the public address, not its internal one. serve will take it from `X-Forwarded-Host` and `X-Forwarded-Proto` **only from a trusted proxy** (`server.trusted_proxies`, a new list; the A2A card reads the same headers today, `_routes_a2a.py:61`), or from a configured `server.public_url`.
- **The popup's message** names the opener's origin instead of `"*"`: `_close_window` sends it to the origin that started the login, recorded with the pending login.

**Providers that won't let an app register itself:** Microsoft's sign-in, for one, may require an app registered in its portal. The operator does that once and stores its id with `POST /api/oauth/clients` (which exists). The redirect URI they register is dots' callback. After that, every person connects from the chat.

### 8. Rules that hold throughout

- **Neither secrets nor tokens enter:**
  - a message;
  - the model's context;
  - the run's input;
  - the audit log;
  - an AG-UI event.

  The interrupt carries the credential's id and display name only.
- **The card is built from the workspace's declaration,** not from the model's words: provider, scopes and server address.
- **A `connected` answer is checked,** not trusted: the token must exist.
- **Every connect is audited:** parked, connected, declined, the secret stored (without the value), and the identity that did it.

## API shape

| Where | What |
| --- | --- |
| runtime | `NotConnected(CredentialError)`; a parked call's review item of kind `connect`; answers `connected` and `declined` |
| AG-UI | interrupt `reason: "connect"` with `metadata.credential`, `provider`, `kind` (`oauth` or `secret`), `scopes`, `loginPath` |
| serve | `PUT /api/connect/{credential}/secret` (`stored` source); `server.trusted_proxies` and `server.public_url` for the callback; the popup message to the login's origin |
| schema | credential `label` and `category`; source `stored` |
| skill | `connections-list` (read only): declared providers, label, category, connected |
| dots | connect card; secret card; add-a-connection card; `/api/connect/*` and `/auth/mcp/callback` proxies; the pasted-key check; later, a JWT and JWKS |
| dots workspace | Gmail, Google Calendar, Outlook mail and calendar, declared and not connected |

## Test plan

- **Runtime unit:**
  - a missing token raises `NotConnected` and the call parks, with a review item of kind `connect`;
  - `connected` without a token is refused with 409, and with one it re-runs the call;
  - `declined` fails the call with that reason;
  - a CLI or trigger run fails as today;
  - no token or secret appears in the audit log, the interrupt or the stream (asserted by searching them for the value).
- **serve:**
  - the redirect URI comes from the forwarded host only when the proxy is trusted;
  - the popup's message names the login's origin;
  - a `stored` secret round-trips encrypted and is never returned by any route.
- **dots unit:** the connect card's states; the automatic `connected` answer on the popup's message; the secret card posts to serve and never to the run; the pasted-key check holds a message.
- **End to end:** a fake OAuth provider, with discovery, dynamic registration, an authorize page that signs in at once, and a token endpoint. "Check my mail": the card, the popup, the same job resumed, the mail tool called with the token. Plus Not now, and closing the popup early.

## Demo plan

A browser test and a recording in one chat, with no paid model calls:
1. A scripted Mail Dot and the fake provider.
2. "Check my mail": the Dot asks Gmail or Outlook; pick Gmail; the card; the popup signs in; the card shows Connected.
3. The same run lists three messages.

One real check is left for slice 5: connecting real Gmail, which needs a Google account and is done by hand.

## Slices

1. **Park on a missing connection** (split in two):
   - **1a (done, runtime 1.285.0):** `NotConnected` and the `connect` item; the AG-UI interrupt;
     connected checked against the token store; a server waiting at boot stays configured, and is
     connected before its tools are judged (a `readonly` server would otherwise deny every call of
     unknown effect before anyone was asked). Demo: `just demo-connect-in-chat`.
   - **1b (done, runtime 1.286.0, schema 1.62.0):** `server.public_url` and
     `server.trusted_proxies` build the redirect URI; the popup's message goes to the login's
     origin. Found on the way and fixed on its own: the callback page didn't escape its message
     (#1233).
2. **The connect card in dots (done):** the `/api/connect/login` and `/auth/mcp/callback` proxies;
   the card and its automatic resume; a fake provider doing real OAuth, the browser test
   (`scripts/connect-flow.mjs`) and the recording; dots' compose stack reaching serve from a fixed
   address its workspace trusts. Single person (`identity: global`). Found and fixed on its own:
   `trusted_proxies` from `workspace.yaml` was never matched (#1236), and a chat run waited a dead
   minute before its card appeared (#1238). Guide: `docs/site/guides/connect-in-chat.md`.
3. **Which provider (done, runtime 1.289.0, schema 1.63.0):** `label` and `category` (one kind or
   a list) on credentials; the bundled `swarmkit connections-server`, told the caller in MCP
   `_meta` only when it is that command over stdio; the `connections-list` reference skill; dots'
   workspace declaring Gmail, Google Calendar and Outlook (Softeria's `ms-365-mcp-server`, compose
   profile `outlook`) and a Mail Dot that asks "Gmail or Outlook?" only when it has to. Found and
   fixed on their own: OAuth discovery missed RFC 9728's path-specific metadata, which is all
   Google's servers publish (#1242), and AG-UI sent progress lines as the answer's text (#1244).
4. **Secrets (done, runtime 1.290.0, schema 1.64.0):**
   - the `stored` source, kept in the OAuth token store (provider `stored`), so `per-user`,
     forgetting and the inbox's `connected` check work unchanged; `PUT /api/connect/{credential}/secret`,
     `run` tier like disconnecting, audited as `credential.secret_stored` without the value;
   - the secret card: the interrupt carries `kind: "stored"` and the workspace's `config.hint`;
   - the pasted-key check. **Found:** AG-UI's client refuses any run while an interrupt is pending,
     first thing in `runAgent`, so a middleware never sees a message typed while a card is open.
     dots checks in an `HttpAgent` subclass instead. Typing anything else then fails (#1248).
5. **More than one person (done, runtime 1.291.0):**
   - dots' JWT and JWKS: ES256, five minutes, `sub` the signed-in person, from one helper every
     serve call goes through (`lib/serve.ts`), on only with `DOTS_SERVE_AUTH=jwt`. The JWKS is at
     `/api/auth/jwks`, not `/.well-known/jwks.json`: dots' login check already exempts
     `/api/auth/*`, and serve takes `jwks_url` anyway. `DOTS_USERS` adds people besides the owner;
     the owner's token carries `serve:admin`, everyone else's `read` and `run`;
   - `auth: jwt`, opt-in in the workspace (serve's own portal then needs a token too);
   - per-user credentials. Signing in and storing a key are `run` for a `per-user` account and
     `admin` for a shared one;
   - a real Gmail connection, checked by hand: **not done**, it needs a Google account.
   **Found:** serve dropped every per-user server at startup (#1251, fixed in 1.290.1); a chat
   needed `serve:admin` (#1253); dots' Connections page read a shape serve never returned, and its
   pages called dots' API without the session, so it was always empty; a chat's files base came
   from the browser's thread id alone, so it now includes the person. serve doesn't scope runs to
   people yet (#1254).
6. **Another provider (#1257):**
   - **6a (built, #1257).** Pre-built providers from the catalogue: bundle credentials, `connections.addable`, `addable` in `connections-list`, `connections-add` parking on an add card, `POST /api/connect/add` granting the bundle to the agent, and dots' card.
   - **6b (built, #1257).** The desktop fallback: `connections.desktop` names a profile, `connections_list` lists it, and the Dot works the desktop itself in the same run.
   - **6c (built, #1257).** `desktop_type_secret`: only credentials the profile lists in `secrets:`, the value resolved by the runtime and never shown to the model, a connect card when it isn't stored yet, and a person's approval every time.
   - Building 6c found #1264: a resumed call that parks again (connected, then needing approval) failed the run; fixed separately.
   - **Later:** any server address, with authored skills.

## Decisions on the open questions

Decided 2026-12-19, on the recommendations below.

1. **Outlook's server:** slice 3 probes the Microsoft 365 MCP servers for mail and calendar, and whether Microsoft's sign-in lets SwarmKit register itself. If there's no remote server, dots declares a local one (`stdio`) with a `stored` or OAuth token. If Microsoft needs a registered app, the operator registers it once (`POST /api/oauth/clients`) and the docs say how.
   **Found (2026-12-19):** Microsoft hosts no general Outlook MCP server (Agent 365 is preview and needs a Copilot licence). Softeria's `ms-365-mcp-server` (MIT) in HTTP mode publishes OAuth metadata and accepts dynamic registration, then hands the browser to Microsoft with the client's own redirect URI; SwarmKit's discovery, registration and login URL work against it unchanged. Its built-in Microsoft app suits a local try; for real use the operator registers an Entra app with dots' callback (`MS365_MCP_CLIENT_ID`). Google's servers publish metadata but no registration endpoint, so Google needs one registered client (`POST /api/oauth/clients`, issuer `https://accounts.google.com`).
2. **How long a connect waits:** the same settings as approvals. `approvals.inline_wait_seconds` (default 60 s) holds the call open, which covers most sign-ins; after that the run parks until someone answers. No separate setting until a real need shows up.
3. **Scopes the provider only shows at sign-in:** the card says "the provider will show what it asks for", and lists the scopes when the workspace declares them.
