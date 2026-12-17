# Desktop order desk: an agent's own stack, approved, then operated in a browser

The workspace behind the video in
[Desktop stacks: how-to recipes](../../docs/site/guides/desktop-stacks.md) (recipe 5). An agent
writes the web app its desktop needs as a compose stack, a person approves it, and the agent
operates the app in Firefox: it opens an order, types a tracking number and marks it shipped.

```text
desktop-order-desk/
├── workspace/                      # the workspace (run commands in this folder)
│   ├── workspace.yaml              # the desktop server + the order-desk profile
│   ├── topologies/order-clerk.yaml # one agent, its prompt carries the stack rules
│   ├── skills/desktop-*.yaml       # one mcp_tool skill per desktop tool
│   └── desktop-files/ff/user.js    # Firefox prefs: no first-run pages
└── proposed-stack/                 # what the agent proposes (sent as tool arguments)
    ├── compose.yaml                # a desktop service + busybox httpd on :8080
    └── app/cgi-bin/                # orders, order, ship, _page.sh (shared HTML)
```

## What's where

- **The profile** (`workspace.yaml`): Firefox full-screen on `http://orders:8080`, no internet,
  `approve: []`, and `agent_stacks: {images: ["busybox:1.36"]}`, so the agent's stack may run that
  image and nothing else.
- **The stack** (`proposed-stack/`): never read from disk by the runtime. The agent sends the
  compose file and scripts as `desktop_stack_propose` arguments; the server stores them by content
  under `.swarmkit/desktop-stacks/<hash>/`, and that copy is what a person approves and what runs.
  The copy here is what the agent in the video proposes.
- **The approval**: a desktop from an agent's stack always waits for a person, whatever `approve:`
  says. Answer it with `swarmkit review show <id>` and `swarmkit review approve <id>`, or on the
  portal's Gates page under **What it will run**.

## Run it

The recorded version scripts the agent's moves, so it's repeatable and calls no model. Needs Docker;
the first run builds the desktop image, which takes a few minutes:

```bash
just demo-desktop-order-desk     # records docs/site/img/desktops/desktop-stack-demo.mp4
```

With a real model, from `workspace/` (needs a vision model with tool calling; the topology names
Kimi K3 on OpenRouter, and `OPENROUTER_API_KEY` set):

```bash
cd examples/desktop-order-desk/workspace
swarmkit run order-clerk "Mark order 7193 shipped with tracking number 1Z999AA10123456784."
# in another terminal, when the desktop_create call waits:
swarmkit review list .
swarmkit review show <id> .
swarmkit review approve <id> .
```

The model writes the stack itself from its prompt, so its stack differs from `proposed-stack/`.
Expect a refusal or two first; every refusal lists all its reasons.
