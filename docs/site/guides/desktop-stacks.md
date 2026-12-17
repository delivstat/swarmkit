---
title: "Desktop stacks: how-to recipes"
description: Step-by-step recipes for giving an agent's desktop the services it needs (a seeded database, a web app in a browser, a VPN, a stack pinned by a skill, a stack the agent writes itself), each complete and runnable.
tags: [desktops, stacks, compose, how-to, guide]
status: active
---

# Desktop stacks: how-to recipes

A desktop on its own is an empty machine. Most real tasks need something beside it: the app under
test and its database, an internal web tool, a mock of a third-party API, or the corporate VPN.
These recipes cover each case end to end. Every field and rule they use is in the
[desktops reference](../reference/desktops.md); what desktops are and how agents operate them is in
[Disposable desktops](disposable-desktops.md).

<video controls preload="none" playsinline muted poster="../../img/desktops/desktop-stack-demo.png" style="width:100%;border-radius:8px">
  <source src="../../img/desktops/desktop-stack-demo.mp4" type="video/mp4">
  <a href="../../img/desktops/desktop-stack-demo.mp4">Download the video (MP4)</a>
</video>

*An agent writes an order-desk web app as its own stack. Its first proposal asks for
`privileged: true` and an unpinned image and is refused; it fixes both, and a person approves the
stack with `swarmkit review approve` after reading every file. The desktop comes up with Firefox
on the app, over the stack's internal network with no internet. The agent opens order 7193, types a
tracking number, marks it shipped and checks the order list. The run's end removes the desktop and
the whole stack. Recorded from the desktop's own screen with `just demo-desktop-stack-video`; the
agent's moves are scripted so it's repeatable, and everything else is real.*

## Which recipe

| You need | Recipe | Who writes the compose file |
|---|---|---|
| the desktop to reach a service on your network or VPN | [1. Reach a VPN](#1-reach-a-vpn-or-the-hosts-network) | nobody: `network: host` |
| a database or backend beside the desktop | [2. A desktop with a seeded database](#2-a-desktop-with-a-seeded-database) | you |
| an agent to use a web app in a browser | [3. A web app in a browser](#3-a-web-app-in-a-browser) | you |
| different topologies to get different setups | [4. Pin a stack with a skill](#4-pin-a-stack-with-a-skill) | you |
| the agent to build whatever it needs for a task | [5. Let the agent write the stack](#5-let-the-agent-write-the-stack) | the agent, approved by a person |

Every recipe assumes the desktop server is declared once in `workspace.yaml`:

```yaml
mcp_servers:
  - id: desktops
    transport: stdio
    command: [swarmkit, desktop-server, --workspace, .]
    permission: cautious
```

and that agents are granted skills for the desktop tools (`desktop_create`, `desktop_click`,
`desktop_type`, `desktop_key`, `desktop_screenshot`, `desktop_destroy`, …). The
[swarmkit-skills](https://github.com/delivstat/swarmkit-skills) `desktops` bundle has them all.

## 1. Reach a VPN or the host's network

When the desktop must reach an intranet, an internal app, or anything on your VPN:

```yaml
desktops:
  profiles:
    - id: intranet-desk
      description: Firefox on the corporate network (the host's network, VPN included).
      image: {packages: [firefox-esr]}
      start: [[firefox-esr, "https://wiki.corp.example"]]
      limits: {memory_mb: 3072}
      network: host
```

- **What it gives:** the host's routes and DNS, VPN included, on every port.
- **What it costs:** no isolation from the host's network. The desktop reaches anything the host
  can, including services on the host's own `127.0.0.1`.
- **Approval:** creating one waits for a person by default. Keep it that way unless you're sure.
- **Check it:** `just demo-desktop-host-network` shows a host-network desktop reaching a host-only
  service that a `deny` desktop can't.

For something narrower, use `network: allowlist` with `allow: [wiki.corp.example]`: web traffic to
those hosts only.

## 2. A desktop with a seeded database

The desktop runs an app that needs Postgres with known data. Put the stack in a folder of its own:

```text
stacks/crm/
├── compose.yaml
└── seed/
    └── 01-customers.sql
```

```yaml
# stacks/crm/compose.yaml
services:
  desktop:                      # the desktop: only depends_on and environment are yours
    depends_on: [db]
    environment:
      PGHOST: db
      PGUSER: postgres
      PGPASSWORD: lab-only
  db:
    image: postgres:16-alpine
    environment: {POSTGRES_PASSWORD: lab-only}
    volumes: ["./seed:/docker-entrypoint-initdb.d:ro"]   # inside the stack's folder
    healthcheck:
      test: [CMD, pg_isready, -U, postgres]
      interval: 2s
      retries: 20
```

```yaml
# workspace.yaml
desktops:
  profiles:
    - id: crm-desk
      description: A terminal and psql, with the CRM database seeded. No network.
      image: {packages: [xterm, postgresql-client]}
      start: [[xterm]]
      stack: {compose: stacks/crm/compose.yaml}
```

- **The database stays internal.** The stack shares one internal network: the desktop reaches
  `db:5432`, and nothing reaches the internet. You don't need `ports:` (it would be removed anyway).
- **Healthchecks are waited for**, so the desktop starts once the database is ready.
- **It all goes together.** Destroying the desktop runs `docker compose down -v`: every service and
  volume goes, so each desktop starts from the seed.
- **The password is fine inline.** It never leaves the stack's internal network and the volume is
  deleted with it. Real credentials never belong in a stack.

## 3. A web app in a browser

The agent operates a web app through Firefox, the way a person would. The app runs in the stack;
Firefox opens it full-screen at start.

```yaml
# stacks/orders/compose.yaml
services:
  desktop:
    depends_on: [orders]
  orders:
    image: ghcr.io/acme/orders:2.4      # your app's image
    environment: {DATABASE_URL: "postgres://postgres:lab-only@db/orders"}
    depends_on: [db]
  db:
    image: postgres:16-alpine
    environment: {POSTGRES_PASSWORD: lab-only, POSTGRES_DB: orders}
```

```yaml
# workspace.yaml
desktops:
  profiles:
    - id: orders-desk
      description: Firefox on the orders app, full screen. No internet.
      image: {packages: [firefox-esr]}
      start: [[firefox-esr, --kiosk, --profile, /home/user/ff, "http://orders:8080/"]]
      files: [{from: desktop-files/ff/user.js, to: /home/user/ff/user.js}]
      limits: {memory_mb: 3072}
      stack: {compose: stacks/orders/compose.yaml}
```

```js
// desktop-files/ff/user.js: no first-run pages, so the app is the first thing on screen
user_pref("browser.aboutwelcome.enabled", false);
user_pref("browser.startup.homepage_override.mstone", "ignore");
user_pref("datareporting.policy.dataSubmissionEnabled", false);
user_pref("toolkit.telemetry.reportingpolicy.firstRun", false);
user_pref("trailhead.firstrun.didSeeAboutWelcome", true);
user_pref("browser.shell.checkDefaultBrowser", false);
```

- **`--kiosk`** fills the screen with the page, so screenshot pixels are page pixels and clicks
  land where the model sees them.
- **Give a browser memory:** `limits.memory_mb: 3072`.
- **Large, clearly labelled controls help weaker models.** If you own the app, an obvious button
  beats a small icon.

## 4. Pin a stack with a skill

Different topologies need different setups: the support team's agent gets the CRM with mail, the
billing agent gets the CRM with invoices. List every stack on the profile, then give each team a
skill that pins its own:

```yaml
# workspace.yaml
desktops:
  profiles:
    - id: crm-desk
      description: The CRM in Firefox, with one of its stacks.
      image: {packages: [firefox-esr]}
      start: [[firefox-esr, --kiosk, "http://crm:8080/"]]
      limits: {memory_mb: 3072}
      stack: {compose: stacks/crm/compose.yaml}               # the default
      stacks:
        - {compose: stacks/crm/with-mail.yaml}
        - {compose: stacks/crm/with-invoices.yaml}
```

```yaml
# skills/create-support-desktop.yaml
apiVersion: swarmkit/v1
kind: Skill
metadata:
  id: create-support-desktop
  name: Create a support desktop
  description: Start the CRM with its mail server, seeded for support tasks.
category: capability
implementation:
  type: mcp_tool
  server: desktops
  tool: desktop_create
  arguments: {profile: crm-desk, stack: stacks/crm/with-mail.yaml}   # the model can't change these
provenance: {authored_by: human, version: 1.0.0}
```

```yaml
# topologies/support.yaml (excerpt)
agents:
  root:
    id: support-agent
    skills: [create-support-desktop, desktop-click, desktop-type, desktop-key, desktop-destroy]
```

The model sees `create-support-desktop` with no arguments at all: the profile and stack are fixed,
recorded in the audit log, and can't be swapped.

## 5. Let the agent write the stack

For tasks where the agent should build what it needs (a database seeded for this test, a mock of
an API, a small app), the profile opts in and says what it may use:

```yaml
desktops:
  profiles:
    - id: lab-desk
      description: Firefox plus whatever services you propose. No internet.
      image: {packages: [firefox-esr]}
      start: [[firefox-esr, --kiosk, "http://app:8080/"]]
      limits: {memory_mb: 3072}
      approve: []
      agent_stacks:
        images:
          - postgres:16-alpine@sha256:…    # pin by digest in real use
          - busybox:1.36
        build: false
```

Grant the agent `desktop_stack_propose` and `desktop_stack_show` as well as the usual tools. Then
it works in three steps:

1. **It proposes.** `desktop_stack_propose(profile: lab-desk, name: orders-lab, compose: "…",
   files: {"app/cgi-bin/orders": "…"})`. If anything breaks a rule, every reason comes back at
   once:

   ```text
   ERROR: this stack can't run as written:
   - service 'orders': 'privileged' isn't allowed in an agent's stack
   - service 'orders': image 'nginx:latest' isn't one the profile pins (busybox:1.36)
   Fix every item and propose it again.
   ```

   A good proposal returns a reference: `{"ref": "agent:orders-lab@f815db98362cb299", …}`.
2. **A person approves.** `desktop_create(profile: lab-desk, stack: agent:orders-lab@…)` waits,
   always. The person reads the whole stack in the portal's **Gates** page under **What it will
   run**, or with `swarmkit review show <id>`, then runs `swarmkit review approve <id>` (or
   rejects it with a reason the agent reads).
3. **It runs exactly that.** The desktop starts from the approved content; if a stored file changed
   since, it's refused.

**Tell the agent the rules in its prompt.** A model writes a valid stack first time far more often
when its system prompt carries the short version:

```text
To run services beside your desktop, call desktop_stack_propose with a compose file that has a
service named "desktop" (it may set only depends_on and environment) and the services you need.
Use only these images: busybox:1.36, postgres:16-alpine. No privileged, cap_add, devices,
network_mode, ports or security_opt. Mount only ./ paths you pass in `files`; files aren't
executable, so copy and chmod scripts in the service's command. Services reach each other by
name. Then call desktop_create with the returned ref; a person approves it before it starts.
```

The video at the top of this page is this recipe. Its workspace is
[`examples/desktop-order-desk/`](https://github.com/delivstat/swarmkit/tree/main/examples/desktop-order-desk):

- `workspace/workspace.yaml`: the `order-desk` profile above, with `agent_stacks` pinning
  `busybox:1.36`;
- `workspace/topologies/order-clerk.yaml`: the agent, whose prompt carries the stack rules;
- `proposed-stack/`: the compose file and four CGI scripts the agent proposes.

Run it with a real model from that folder, or re-record the scripted version with
`just demo-desktop-stack-video`.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| the app isn't on screen yet in the first screenshot | the service is slow to start | add a `healthcheck` to it; the stack waits for healthy services |
| Firefox shows "Unable to connect" to `localhost` | services aren't on the desktop's `localhost` | use the service name: `http://orders:8080` |
| `ports:` in your file "did nothing" | ports are replaced by the profile's network | nothing is needed; reach the service by name |
| a stack service is still running after a crash | only the desktop stops itself at its time limit | start any desktop server for the workspace; its startup sweep removes it |
| `doesn't list the stack` | the path isn't in the profile's `stack`/`stacks` | add it to the profile |
| an agent's stack keeps being refused | its prompt doesn't carry the rules | add the short rules above to its system prompt |

Every error message, word for word, with its fix, is in the
[reference's error table](../reference/desktops.md#errors-and-what-to-do).

## Try it

```bash
just demo-desktop-stack            # an operator stack: desktop + a stand-in CRM, no network
just demo-desktop-host-network     # network: host reaches what deny can't
just demo-desktop-agent-stack      # an agent's stack: refused, fixed, approved with the CLI, run
just demo-desktop-stack-video      # records the video above (needs Docker; takes a few minutes)
```
