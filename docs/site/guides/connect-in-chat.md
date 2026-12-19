# Connect an account from the chat

A person asks for something that needs an account nobody has connected ("check my mail"). Instead of failing, the run pauses and the chat shows a card: **Sign in to Gmail**. They sign in in a popup, and the same run carries on with their mail. They never leave the chat, and no token ever passes through the chat, the model or your app's browser code.

The dots reference app does exactly this (`reference/apps/dots`, design `design/details/connect-in-chat.md`). Its connect card is the worked example below.

<video controls muted playsinline width="100%" src="../../img/dots/connect-in-chat.mp4"></video>

*The Mail Dot is offered Gmail, Outlook and Work mail, so it asks which; decline once, then sign in to Outlook, and the same run carries on; the next "check my mail" goes straight to Outlook. Then Work mail, which takes an app password: pasted into the chat, it's held rather than sent and saved from the notice instead; disconnected and connected again from the card's own field. Real serve, its real connections server, and fake providers that do real OAuth (PKCE, a consent page, a token only each accepts) or take one app password; the agent's moves are scripted, so the recording needs no model.*

## How the pieces fit

| Step | Who | What |
| --- | --- | --- |
| 1. Ask | the agent | calls a tool on a server whose OAuth credential has no token yet |
| 2. Pause | serve | puts a **connect item** in the review inbox and parks the run; the AG-UI stream ends with an interrupt of `reason: "connect"` |
| 3. Sign in | your app | shows a card; its button starts the login through serve and opens the provider in a popup |
| 4. Return | the provider → your app → serve | the provider sends the popup to your app's `/auth/mcp/callback`, which passes it to serve; serve exchanges the code and stores the token |
| 5. Carry on | your app | the popup reports back; the card resumes the run with `{"action": "connected"}`, and the call runs |

A run started from a chat parks at once, without waiting out `approvals.inline_wait_seconds`, so the card appears as soon as the agent needs the account.

## 1. Declare the connection

```yaml
# workspace.yaml
credentials:
  gmail:
    source: oauth
    label: Gmail        # what the card and the agent call it
    category: mail      # lets an agent find it: see "Which account?" below
    config:
      endpoint: https://gmailmcp.googleapis.com/mcp/v1

mcp_servers:
  - id: gmail
    transport: http
    endpoint: https://gmailmcp.googleapis.com/mcp/v1
    credentials_ref: gmail
    permission: readonly

server:
  # The peers whose X-Forwarded-Host serve believes: your app's server, and nothing else.
  trusted_proxies: [127.0.0.1, "::1"]
```

Nobody has to connect it first. Until someone does, the server waits; the first call that needs it asks.

Google's servers don't let clients register themselves: create one OAuth client in Google Cloud with your app's `{origin}/auth/mcp/callback` as a redirect URI, and register it once with `POST /api/oauth/clients` (`issuer: https://accounts.google.com`). For Outlook, dots runs Softeria's `ms-365-mcp-server` (`docker compose --profile outlook up`), which registers itself with Microsoft.

### Which account?

When the workspace offers more than one mail account, add the bundled connections server and the `connections-list` skill (`reference/skills/connections-list.yaml`):

```yaml
mcp_servers:
  - id: connections
    transport: stdio
    command: [swarmkit, connections-server, --workspace, .]
    permission: readonly
```

It lists the accounts with a `category` and whether the person asking has connected each. The agent asks "Gmail or Outlook?" only when none is connected and several are offered, and never offers a sign-in itself: calling the account's tool is what asks. See [Which accounts an agent can offer](../reference/connections.md#which-accounts-an-agent-can-offer).

## 2. Show the card

The interrupt carries everything the card needs, filled in from the workspace, never from the model:

```json
{
  "id": "connect-9e2a31c5f9c6",
  "reason": "connect",
  "message": "Gmail isn't connected. Agent 'root' needs it to call gmail/search_threads.",
  "metadata": {"credential": "gmail", "label": "Gmail", "endpoint": "https://gmailmcp.googleapis.com/mcp/v1", "kind": "oauth", "jobId": "…"}
}
```

It never carries a token, the credential's owner or the call's arguments. dots builds its card from it in `lib/connect.ts` and `components/chat/connect-card.tsx`.

## 3. Start the sign-in through your server

Your server proxies two routes to serve, with your app's own public address in forwarded headers:

```text
POST /api/connect/login   →  POST {serve}/api/oauth/login  {"credential_id": "gmail", "endpoint": "…"}
GET  /auth/mcp/callback   →  GET  {serve}/auth/mcp/callback?<the provider's query>
```

- **Forward** `X-Forwarded-Host` and `X-Forwarded-Proto` (the address the person's browser used) and `Origin` (the page that started the login). serve builds the redirect URI from them, so the provider sends the popup back to your app, not to serve's internal address.
- **Trust only your server:** serve believes forwarded headers only from a peer in `server.trusted_proxies`. Anyone else's are ignored, since believing them would let a caller choose where a sign-in's code goes. Or set `server.public_url` if your app has one fixed address.
- **Register that address** with the provider as the redirect URI, when it doesn't let SwarmKit register itself.

dots does this in `app/api/connect/login/route.ts` and `app/auth/mcp/callback/route.ts`. In its compose stack, dots reaches serve over a small network of its own, from a fixed address the workspace trusts (`docker-compose.yml`, `dots-proxy`).

## 4. Open the popup, then resume

- **Open the popup inside the click**, before the login call returns, or the browser blocks it. Point it at the provider's URL once your server has it.
- **Listen for the popup's message:** `{swarmkitOAuth: true}` on success, `false` on failure. serve's page posts it only to the page that started the login; check `event.origin` is your app's own.
- **Resume the run** with the AG-UI resume entry `{interruptId, status: "resolved", payload: {"action": "connected"}}`. serve checks a token really is stored: answering `connected` before signing in gets a 409.
- **"Not now"** resumes with `{"action": "declined"}`. The agent is told the person chose not to connect, and not to ask again in this run.

## A key or app password

A provider with no OAuth is declared `source: stored`, with a `config.hint` saying where to find the
key ([Connections](../reference/connections.md#a-key-or-app-password-instead-of-a-sign-in)). Its
interrupt has `metadata.kind: "stored"`, the `hint`, and no `endpoint`.

- **Show a password field, not a sign-in button.** `type="password"`, `autocomplete="off"`, cleared
  once sent. The card's text comes from the interrupt (label, hint), which serve fills from the
  workspace, never from the model.
- **Send it to serve, never to the run:** `PUT /api/connect/{credential}/secret` with
  `{"secret": "…"}`, through your server as with the login. Then resume with
  `{"action": "connected"}`; serve checks the secret is stored, as it checks a token.
- **Catch a key typed into the chat.** People paste keys where they type. Before a message leaves the
  browser, check it for the shapes you can recognise (`sk-…`, `ghp_…`, `xox…`, `AKIA…`, a JWT, a
  private key, or a whole message that's one long mixed token) and hold it: don't send it, take it
  out of the conversation, and offer to save it on the open card, send it anyway, or discard it.
  This catches mistakes; it can't recognise a plain password. dots does it in `lib/secret-guard.ts`
  as an `HttpAgent` subclass, because AG-UI's client refuses any new run while a card is open
  (#1248), before a middleware would see it.

## A provider the workspace doesn't have

Offer catalogue bundles with `connections: addable: [...]` and grant the agent the
`connections-add` skill. When a person names one, the agent calls `connections_add(bundle)` and
the run parks on an interrupt with `reason: "add"`:

```json
{"reason": "add", "id": "connect-38a9ed6cf5ad",
 "metadata": {"bundle": "notion", "label": "Notion", "endpoint": "https://mcp.notion.com/mcp",
              "permission": "readonly", "skills": ["notion-search"]}}
```

Show the address in full, and two buttons:

1. **Add:** your server calls serve's `POST /api/connect/add {"review_id": "<id>"}` with an admin's
   identity (dots answers a non-admin with "Only an administrator can add a provider"), then
   resumes the run with `{"action": "added"}`. The same run usually goes straight on to an ordinary
   connect card for the new account.
2. **Not now:** resume with `{"action": "declined"}`.

![The Mail Dot asking to add Fernmail, showing its server address](../img/dots/add-card.png)

<video controls muted playsinline width="100%" src="../../img/dots/add-a-provider.mp4"></video>

Fernmail, a made-up provider: declined once, then added, signed in to, and read, in one chat.

## A site with no connection at all

Some sites have only a sign-in page: no API, no MCP server. Set `connections.desktop` to a
[desktop profile](../reference/desktops.md) and grant the agent the desktop skills. When nothing in
`connections_list` fits, the agent opens that desktop and works the site itself, and the chat
shows the desktop beside the conversation.

To sign in, the profile lists the password's credential under `secrets:` and the agent calls
`desktop_type_secret`. The chat asks for the password once (the same card as for an app password),
then asks a person to approve typing it, with the page it goes into on screen. The model never sees
the value: the runtime hands it to the desktop server at call time.

![The Mail Dot asking for approval to type the Ledger Post password into the sign-in page](../img/dots/desktop-fallback-card.png)

<video controls muted playsinline width="100%" src="../../img/dots/desktop-fallback.mp4"></video>

Ledger Post, a stand-in webmail site with only a sign-in page: the desktop opens, the chat asks
for the password, then for approval to type it, and the Mail Dot reads the inbox. The agent's
moves are scripted; the desktop, the site and the cards are real. See
[Typing a password](../reference/desktops.md#typing-a-password) and
[A site with no connection](../reference/connections.md#a-site-with-no-connection-a-desktop).

## More than one person

When several people share your app, each "check my mail" should use that person's own account.
Three settings do it:

1. **The accounts are `identity: per-user`** in `workspace.yaml`, so each resolves to the caller's own token.
2. **serve knows who is calling.** Your app signs a short-lived token per request, and serve verifies it:

   ```yaml
   server:
     auth:
       provider: jwt
       config:
         issuer: dots                 # what your app puts in `iss`
         audience: swarmkit
         jwks_url: http://dots-app:3500/api/auth/jwks
   ```

3. **Your app sends it on every call to serve**, not just the chat: the sign-in, the secret, the
   connections list, the stop button. dots does this in one place (`lib/serve.ts`): an ES256 JWT,
   five minutes, `sub` the signed-in person, `scope` `serve:read serve:run` (the owner also gets
   `serve:admin`).

Then a person may connect their own `per-user` accounts from the chat; a shared (`global`) one
needs an administrator. When someone declines, the agent is told who ("bob chose not to connect
Gmail").

<img src="../../img/dots/people-bob-declined.png" alt="bob declines Gmail; the agent is told bob chose not to connect it" width="100%">

**Keep each person's data apart in your app too.** serve keeps accounts apart, but a run's other
inputs are yours: dots derives a chat's files base from the signed-in person, not just the thread id
the browser sends, so nobody reaches another person's uploads by reusing their thread id. serve
doesn't yet limit runs to the person who started them (#1254): a `read` caller can list
everyone's.

## Checking it

- **Without a model or a real account:** `packages/runtime/demos/dots_connect_serve.py` serves dots' workspace with two fake providers in place of Gmail and Outlook and a scripted Mail Dot. `reference/apps/dots/scripts/connect-flow.mjs` checks it asks which account, declines once, signs in to Outlook, checks the same run reads the mail and that the next request doesn't ask again, and scans every response the browser received for the providers' tokens. Then Work mail: the app password pasted into the chat is held and saved from the notice; disconnected, it's connected again from the card's field; and the password was sent only to `PUT /api/connect/work-mail/secret`, twice, and never came back in any response.
- **Two people:** `dots_connect_serve.py --per-person http://127.0.0.1:3500/api/auth/jwks` makes the mail accounts per-user and has serve verify dots' tokens; run dots with `DOTS_SERVE_AUTH=jwt DOTS_USERS="bob=<hash>"`. `scripts/people-flow.mjs` checks serve refuses an unsigned request, the owner connects Outlook, bob is still asked, declines Gmail by name and connects his own Outlook, each Connections page shows only that person's accounts, and the provider issued two different tokens.
- **Adding a provider:** the same demo offers Fernmail, a made-up provider from a one-bundle demo catalogue. `scripts/add-flow.mjs` checks the add card shows its address, "Not now" adds nothing, "Add" grants it to the Mail Dot and the same run goes on to the sign-in card and reads the mail, and the next request shows no card.
- **Untrusted forwarded headers:** a login from a peer not in `trusted_proxies` gets serve's own address as its redirect URI, whatever headers it sends.

## Limits

- **Typing while a card is open fails** (#1248): AG-UI's client refuses a new run until the card is answered. A pasted key is still held; any other message isn't sent.
- **Runs are visible across people** (#1254): accounts are separate, runs aren't yet.
- **Real Gmail and Outlook sign-ins** need your own Google and Microsoft accounts and an OAuth client for Google; the demo uses fake providers.
