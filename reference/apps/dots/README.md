# dots — Phase 3 scaffold

Multi-Dot chat reference app on CopilotKit + AG-UI. See
[`design/details/dots-app.md`](../../../design/details/dots-app.md) for the full design.

**Phase 3 scope (this commit):** scaffold + one Dot (Morning Brief) streaming end-to-end
against a mock AG-UI runtime. No real `swarmkit serve` wire yet — that's Phase 3b.

## Prereqs

```bash
cd reference/apps/dots
pnpm install

export SESSION_SECRET="$(openssl rand -hex 32)"
export DOTS_OWNER_PASSWORD_HASH="$(node scripts/hash-password.mjs 'change-me')"
```

## Standalone demo (mock runtime, no Python)

Two terminals:

```bash
# terminal 1
pnpm mock-runtime

# terminal 2
SWARMKIT_URL=http://127.0.0.1:4100 pnpm dev
```

Open http://localhost:3500, log in with your owner password, and chat with the Morning Brief
Dot. The mock streams a canned brief back one token at a time over AG-UI SSE.

## Against a live swarmkit serve (Phase 3b)

```bash
# terminal 1 — in the main repo
cd ../../..
SWARMKIT_PROVIDER=mock uv run swarmkit serve examples/hello-swarm/workspace

# terminal 2
SWARMKIT_URL=http://127.0.0.1:8000 pnpm dev
```

## The Operator Dot: a desktop beside the chat

Ask the Operator Dot for a task and a desktop panel opens beside the conversation: each screenshot the agent takes, a filmstrip of its steps, the approvals it waits for (with every file of a stack it wrote), and Stop. Nothing changes page. Reloading the tab reconnects to the run and rebuilds the panel from the job. Design: [`design/details/dots-operator.md`](../../../design/details/dots-operator.md) §5.

To try it without paid model calls, serve the order-desk example with scripted moves (needs Docker):

```bash
# terminal 1 — in the main repo
uv run python packages/runtime/demos/dots_operator_serve.py --port 8199

# terminal 2
SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
```

Open the Operator Dot and ask it to mark order 7193 shipped. The agent's stack is refused once, then fixed; approve it in the panel and watch Firefox work the order desk.

`scripts/operator-flow.mjs` drives that flow in a browser and checks it: the approval in the panel, the screenshots, a reload mid-run, the desktop ending, and that the page never changed. `--shots <dir>` saves a screenshot per step.

```bash
SESSION_SECRET=<the dev server's> APP_URL=http://127.0.0.1:3500 node scripts/operator-flow.mjs
```

With `SESSION_SECRET` set it signs its own session cookie instead of typing a password. That avoids a Next.js quirk: a value in the environment whose key also appears in `.env.local` has its `$…` expanded, which mangles a scrypt password hash.

The panel reads the same AG-UI stream as the chat (`lib/operator-feed.ts`); screenshots, Stop and reattach go through three proxy routes (`/api/artifacts/raw/*`, `/api/jobs/<id>/stop`, `/api/ag-ui/attach`), so the browser never talks to serve directly.

### The Operator Dot designs the desktop

In the demo workspace, nobody writes a desktop profile. The Operator Dot works out the desktop a task needs (packages, the programs to open, network, limits) and proposes it within the limits the workspace sets under `desktops.authoring`: Debian, at most 2 CPUs, 4 GB and an hour, and `deny`, `allowlist` or `internet` for the network. `internet` reaches any public site and nothing on your local network. The first time each person creates a desktop from a design, the run waits for that person to approve it: the card in the chat shows the design, every package, and anything the workspace lowered. Design: [`design/details/agent-designed-desktops.md`](../../../design/details/agent-designed-desktops.md).

The **Desktops** page in the sidebar lists your designs and the ones shared with you: what each installs (with the versions from its last build), opens and reaches, its limits, what asks first, and the desktops made from it. The owner can share a design with named people or everyone, stop sharing, or delete it; someone it's shared with can take it off their list. It's the same list serve gives over `/api/desktop-profiles`.

To try it without paid model calls (needs Docker):

```bash
# terminal 1 — in the main repo
uv run python packages/runtime/demos/dots_designed_desktop_serve.py --port 8199

# terminal 2
SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
```

| The card in the chat | The Desktops page |
| --- | --- |
| ![](docs/screenshots/designed-desktop-card.png) | ![](docs/screenshots/designed-desktop-page.png) |

Ask the Operator Dot to open example.com. It designs Firefox with public-only internet and 8 GB, which the workspace lowers to 4 GB; approve the design in the panel and the desktop loads the page. `scripts/designed-desktop-flow.mjs` drives the whole flow, then checks the Desktops page: the design, its installed versions, sharing, unsharing and deleting.

#### Desktops in the compose stack

Serve runs in a container, so it can only create desktops if it can reach Docker. That's opt-in:

```bash
docker compose -f docker-compose.yml -f docker-compose.desktops.yml up -d --build
```

`docker-compose.desktops.yml` builds serve's image with the docker CLI and mounts this machine's Docker socket into its container. **Whoever controls that container can then do anything Docker can, which on most machines means root.** The desktops themselves are hardened (no capabilities, no privilege gain, limited processes, no network unless the design asks for it, never your local network with `internet`), and each person approves a design before its first use. Without the file, the Operator Dot can't create desktops and every other Dot works the same.

Compose stacks that an agent writes for a desktop (`agent_stacks`) aren't covered by this file: they bind-mount their files by path, which would need the workspace at the same path on the host and in the container. Agent-designed profiles have no files or mounts, so they work as is.

## The Files Dot: answers from files you attach

Attach files with **+** in a chat (PDFs, Office files, images, recordings) and ask about them. Each chat's files go to a [simple-kb](https://pypi.org/project/simple-kb/) base of its own, `dots-` plus 16 hex characters of the chat's hash, which simple-kb reads with its extras installed (`simple-kb[serve,formats,ocr,media]`): fdoc for PDFs, Docling for Office files, OCR for images, transcripts for recordings. The agent searches only that base and cites the file and where in it. Design: [`design/details/dots-files.md`](../../../design/details/dots-files.md); a guide for any chat app: [Answer from files attached in a chat](../../../docs/site/guides/files-in-a-chat.md).

Files are on when dots' server has `SKB_URL` and `SKB_TOKEN` (or `SKB_TOKEN_FILE`, a file holding it). The token is made with `skb token create dots --create-prefix dots-`: it can create and manage only the bases dots makes, and nothing else on that simple-kb. A Dot can opt out with `files: false` in `lib/dots.config.ts`.

How a file gets to the agent:

- **Upload:** `POST /api/files?dotId=&threadId=` puts it in the chat's base with simple-kb's resumable upload and starts its build. The base is derived from the Dot and the thread; the browser never names it. `DOTS_MAX_FILE_MB` (default 200) caps a file.
- **The message:** the file travels as an AG-UI part whose metadata names the base and path. A small image (5 MB or less) is also sent inline, so the model sees it.
- **The agent:** the proxy sets `context.kb` server-side, overwriting anything the browser sent. The workspace's `chat-files` MCP server reaches `<simple-kb>/mcp/{run.context.kb}`, so a run can only ever read its own chat's base.

**In the compose stack** (`docker compose up --build`), a `skb` service runs simple-kb with nothing published to the host. On its first start it makes dots' token in the `skb-token` volume, which `swarmkit` and `dots-app` read, and downloads fdoc and the speech engine in the background. Every caller needs a token (`--auth proxy` with no trusted proxy), so the scoped token is the only way in. Its image reads PDFs, Office files, images and recordings; `SKB_EXTRAS=serve docker compose up --build` builds a much smaller one that reads text and Markdown only. The engines download about 700 MB on the first start (fdoc, and Parakeet for speech) into the `skb-data` volume.

To try it without paid model calls, serve the demo workspace with a real simple-kb and a scripted Files agent:

```bash
# terminal 1 — in the main repo; starts simple-kb (via uvx) and makes the token
uv run python packages/runtime/demos/dots_files_serve.py --port 8199 --env-out /tmp/dots-files.env

# terminal 2
set -a; . /tmp/dots-files.env; set +a
SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
```

The demo installs `simple-kb[serve]` only, which reads Markdown and text. Open the Files Dot, attach `scripts/fixtures/q3-report.md` and ask "What was the Q3 total?". `scripts/files-flow.mjs` drives and checks that flow (`SESSION_SECRET=… node scripts/files-flow.mjs [--shots <dir>]`).

## Connecting an account from the chat

When a Dot needs an account nobody has connected ("check my mail"), the run pauses and the chat shows a card: **Sign in to <account>**, or **Not now**. Signing in opens the provider in a popup; when it closes, the same run carries on by itself. "Not now" tells the agent to carry on without it. Design: [`design/details/connect-in-chat.md`](../../../design/details/connect-in-chat.md); a guide for any chat app: [Connect an account from the chat](../../../docs/site/guides/connect-in-chat.md).

- **The card** (`components/chat/connect-card.tsx`) is built from the AG-UI interrupt's metadata (`lib/connect.ts`), which serve fills from the workspace, never from the model.
- **The sign-in** goes through dots: `POST /api/connect/login` starts it at serve, and the provider sends the popup back to dots' `/auth/mcp/callback`, which passes it to serve. serve stores the token; dots and the browser never see it.
- **The return address:** dots sends its own public address in `X-Forwarded-Host`. serve believes that only from the workspace's `server.trusted_proxies`: loopback for `pnpm dev`, and `172.31.249.10`, dots' fixed address on the `dots-proxy` network in `docker-compose.yml`. That subnet is fixed, so one dots stack per host.

- **The Mail Dot** checks mail and calendar. The workspace offers Gmail, Google Calendar and Outlook, each with a `label` and a `category`; the bundled `swarmkit connections-server` tells the agent which exist and which you've connected, so it asks "Gmail or Outlook?" only when it has to.
- **Gmail and Google Calendar** are Google's own MCP servers. Google needs one OAuth client: create it in Google Cloud with `http://localhost:3000/auth/mcp/callback` (your dots origin) as a redirect URI, then register it once:
  `curl -X POST http://localhost:8000/api/oauth/clients -H 'content-type: application/json' -d '{"issuer":"https://accounts.google.com","client_id":"…","client_secret":"…","client_type":"web"}'`
- **A key or app password** (a provider with no OAuth, `source: stored`) gets a password field on the card instead of a sign-in. It goes to serve's encrypted store through `/api/connect/<credential>/secret`, never into the chat. A key pasted into the chat box by mistake is held before it's sent (`lib/secret-guard.ts`), with the choice to save it on the card, send it anyway, or discard it.
- **Outlook** is Softeria's `ms-365-mcp-server`, read-only, mail and calendar only: `docker compose --profile outlook up`. It registers itself with Microsoft; for anything beyond a local try, register your own Entra app with dots' callback and set `MS365_MCP_CLIENT_ID`.

**More than one person.** dots signs in its owner (`DOTS_OWNER_USERNAME`, `DOTS_OWNER_PASSWORD_HASH`) and anyone in `DOTS_USERS` (`alice=<hash>;bob=<hash>`, each hash from `scripts/hash-password.mjs`). For each to have their own accounts, serve has to tell them apart:

- set `DOTS_SERVE_AUTH=jwt` for dots. Every call it makes to serve then carries a five-minute ES256 token naming the signed-in person (`lib/serve.ts`); the owner's also carries `serve:admin`. The key is `DOTS_JWT_PRIVATE_KEY` (PKCS#8 PEM) or the file `DOTS_JWT_KEY_FILE` (default `.dots/serve-jwt.pem`; in compose, the `dots-keys` volume), created on first use. The public key is at `/api/auth/jwks`.
- in the workspace, set `server.auth` to `provider: jwt` with `issuer: dots`, `audience: swarmkit` and `jwks_url: http://dots-app:3500/api/auth/jwks`, and make the accounts `identity: per-user`.

serve's own portal then needs a token too, so it stops working as a page you open directly. Runs aren't yet limited to the person who started them (#1254).

To try it without real accounts or paid model calls, serve the demo workspace with fake providers standing in for Gmail and Outlook (real OAuth: PKCE, a consent page, a token only each accepts), a third, Work mail, that takes an app password (added to the demo's copy only), a fourth, Fernmail, that the workspace doesn't have but offers to add (from a one-bundle demo catalogue), and a scripted Mail Dot:

```bash
# terminal 1 — in the main repo
uv run python packages/runtime/demos/dots_connect_serve.py --port 8199

# terminal 2
SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
```

Open the Mail Dot and ask "Check my mail". `scripts/connect-flow.mjs` drives and checks the whole flow, including that no token reached the browser and that Work mail's app password went only to the secret route. With two people (`--per-person`, below the flow's header), `scripts/people-flow.mjs` checks each gets their own (`SESSION_SECRET=… node scripts/connect-flow.mjs [--shots <dir>] [--video <dir>]`). Ask "Check my Fernmail" to add a provider from the chat; `scripts/add-flow.mjs` checks it.

A site with no connection at all falls back to a desktop (`connections.desktop`). Serve the demo workspace with Ledger Post, a stand-in webmail site that has only a sign-in page, run as a desktop stack (needs Docker):

```bash
uv run python packages/runtime/demos/dots_desktop_fallback_serve.py --port 8199
SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev -p 3500
```

Ask the Mail Dot "Check my Ledger Post mail". The desktop opens beside the chat; the chat asks for the Ledger Post password (type `lp-Demo-4417`), then for approval to type it; the Dot signs in and reads the inbox. `scripts/desktop-fallback-flow.mjs` drives and checks it, including that the site saw the sign-in and that the password went only to the secret route.

**Adding a provider.** The demo workspace offers `gmail` and `google-calendar` from the [skill catalogue](https://github.com/delivstat/swarmkit-skills) under `connections: addable`. When a person names one the workspace doesn't have, the Mail Dot shows an "Add …?" card with its server address; only an administrator (the owner) can add it, which writes its server, skills and credential and grants it to the Mail Dot. The run then goes on to the sign-in card.

## On a phone, a tablet or a wide screen

The layout works from a 390 px phone up:

- **Phone (below 768 px):** the sidebar is a drawer behind the menu button at the top left. Following a link, pressing Escape or tapping outside it closes it.
- **Tablet and up:** the sidebar sits beside the chat. The button at its top collapses it to an icon rail (each icon keeps its name as a tooltip); the choice is remembered in a cookie, so a reload keeps it.
- **The desktop panel:** beside the chat from 1024 px up. Narrower, it's a sheet over the chat: a bar under the chat opens it, it opens by itself when a desktop approval arrives, and its close button goes back to the chat.

`scripts/responsive-flow.mjs` checks all of it at 390, 820 and 1440 px: that no page scrolls sideways, the drawer, the rail and the desktop sheet. It replays a canned run into the Operator Dot, so it needs no runtime or desktop. `--shots <dir>` saves screenshots.

```bash
SESSION_SECRET=<the dev server's> APP_URL=http://127.0.0.1:3500 node scripts/responsive-flow.mjs
```

| Phone | Phone, menu open | Wide screen, collapsed |
|---|---|---|
| ![](docs/screenshots/responsive-phone-chat.png) | ![](docs/screenshots/responsive-phone-drawer.png) | ![](docs/screenshots/responsive-desktop-rail.png) |

## Structure

```
app/
  dots/[dotId]/        # one chat surface per Dot
  desktops/            # the desktops the Operator Dot designed, and ones shared with you
  api/
    auth/              # reused from reference/apps/dot
    ag-ui/             # proxy → POST /api/ag-ui/run; attach/ → /api/ag-ui/run/attach
    artifacts/raw/     # proxy → a desktop screenshot
    desktop-profiles/  # proxy → /api/desktop-profiles (list, show, share, unshare, delete)
    jobs/[id]/stop/    # proxy → POST /jobs/{id}/stop
  login/               # reused from reference/apps/dot
components/
  sidebar/app-shell    # the frame: phone drawer, collapsible rail (cookie: lib/sidebar-state.ts)
  sidebar/dots-list    # Dot picker
  chat/dot-copilot-chat  # CopilotChat + the desktop panel beside it (a sheet over it when narrow)
  chat/desktop-panel     # screen, filmstrip, approval cards, Stop
lib/
  dots.config.ts       # app-local Dot declarations
  ag-ui-client.ts      # SSE decoder for AG-UI frames
  operator-feed.ts     # AG-UI events → what the desktop panel shows (pure, tested)
  desktop-profiles.ts  # the Desktops page's types, id checks and wording (tested)
  session.ts           # Web Crypto HMAC cookie (shared discipline with DOT)
  password.ts
mocks/
  mock-runtime.mjs     # tiny node http server speaking AG-UI
```

## Not yet shipped

- Generative-UI renderers. Phase 3b, via the fenced-JSON stopgap called out in the design.
- Live wire to `swarmkit serve`. Phase 3b.
- Second Dot + provider Dot (GitHub). Phase 4.
- Connections / usage pages. Phase 4b.
