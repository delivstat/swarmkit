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

## Structure

```
app/
  dots/[dotId]/        # one chat surface per Dot
  api/
    auth/              # reused from reference/apps/dot
    ag-ui/             # proxy → POST /api/ag-ui/run; attach/ → /api/ag-ui/run/attach
    artifacts/raw/     # proxy → a desktop screenshot
    jobs/[id]/stop/    # proxy → POST /jobs/{id}/stop
  login/               # reused from reference/apps/dot
components/
  sidebar/dots-list    # Dot picker
  chat/dot-copilot-chat  # CopilotChat + the desktop panel beside it
  chat/desktop-panel     # screen, filmstrip, approval cards, Stop
lib/
  dots.config.ts       # app-local Dot declarations
  ag-ui-client.ts      # SSE decoder for AG-UI frames
  operator-feed.ts     # AG-UI events → what the desktop panel shows (pure, tested)
  session.ts           # Web Crypto HMAC cookie (shared discipline with DOT)
  password.ts
mocks/
  mock-runtime.mjs     # tiny node http server speaking AG-UI
```

## Not yet shipped

- `<CopilotChat>` from `@copilotkit/react-ui`. Phase 3b after the agent-adapter spike.
- Generative-UI renderers. Phase 3b, via the fenced-JSON stopgap called out in the design.
- Live wire to `swarmkit serve`. Phase 3b.
- Second Dot + provider Dot (GitHub). Phase 4.
- Connections / usage pages. Phase 4b.
