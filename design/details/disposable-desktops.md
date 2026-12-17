---
title: Disposable desktops
description: A governed skill set an agent uses to create a sandboxed desktop, operate it through screenshots and input, and throw it away, every action policy-checked and audited.
tags: [skills, governance, sandbox, computer-use]
status: draft
---

# Disposable desktops

**Scope:** `packages/runtime` (a bundled MCP server, executors' sandbox code, governance), `packages/schema` (the `desktops` block)
**Design reference:** §6 (skills), §8.5–§8.7 (governance), §18 (MCP integration); `executor-container-sandbox.md`, `command-packs.md`, `getting-an-image-to-a-model.md`
**Issue:** #1155. Unblocks #1148 (provider-native computer use) and #1149 (the reference workspace).
**Status:** draft

## Goal

An agent can, inside one run:

1. **create** an isolated Linux desktop from a profile the workspace declared;
2. **operate** it: take a screenshot, list what's on screen as numbered elements, click, type, press keys, scroll, run a command, read or write a file;
3. **destroy** it, and it is destroyed anyway when the run ends or its time runs out.

Every step is a skill call: policy-checked, audited, and gateable by a person. Any model with tool
calling can drive it. Vision models read the screenshot, and cheaper or text-only models pick from
the numbered elements instead of guessing pixels.

## Non-goals

- **The host's own desktop.** Never. A desktop is always a fresh sandbox the runtime created.
- **Windows or macOS guests** in v1. The backend seam allows them later.
- **Hosted VMs (cloud providers, E2B and similar)** in v1. Same seam, as data, later.
- **A VM orchestration product.** Desktops are short-lived tools for one run, not machines people keep.
- **Speed.** A governed desktop agent is slow on purpose; Skydive-style speed comes from an
  unguarded loop with a person watching, which is not what SwarmKit is for.

## The shape: three pieces, no new primitive

```text
workspace.yaml  desktops.profiles[]          what a desktop may be (data)
      │
swarmkit desktop-server  (bundled MCP server, stdio)
      │   desktop_create / screenshot / elements / click / type / key / scroll / exec / files / destroy
      │
skills  (ordinary mcp_tool skills, granted per agent)   ← policy, approval gates, audit
      │
backend  container (docker/podman)  │  vm (QEMU/KVM, slice 6)
```

- **Desktops are data.** A profile in `workspace.yaml` says what a desktop may be. Agents choose a
  profile by id; they never pass an image, a mount or a network rule.
- **The hands are a bundled MCP server**, `swarmkit desktop-server`, the same precedent as
  `swarmkit docs-server`. Every action is therefore an `mcp_tool` skill (invariant 2), and goes
  through `governed_mcp_call` like any other MCP tool. No parallel capability path.
- **The backend is a seam inside the server**, not something agents see. The container backend
  ships first. The VM backend gives stronger isolation for untrusted content, and comes later.

## API shape

### Workspace declaration

```yaml
desktops:
  max_concurrent: 2            # across the workspace; create refuses past it
  profiles:
    - id: browser-desk
      description: Firefox and a text editor on a 1280x800 screen. No network.
      backend: container        # container (the VM backend comes in slice 6)
      image:                    # built locally, content-addressed (SwarmKit publishes no image)
        base: debian:bookworm-slim
        packages: [firefox-esr, mousepad]
      start:                    # started once the desktop is up, each an argv, never a shell
        - [mousepad, /home/user/form.txt]
      screen: { width: 1280, height: 800 }
      limits: { cpus: 2, memory_mb: 2048, ttl_seconds: 1800 }
      network: deny             # deny | allowlist (the executor sandbox's _egress)
      allow: []
      files:                    # copied in at create; never a bind mount of a host directory
        - { from: fixtures/form.txt, to: /home/user/form.txt }
      watch: true               # slice 7: a noVNC view on localhost, so a person can watch
      approve: [create, exec]   # slice 3: actions that wait for a person (see Governance)
```

**As built in slice 2 (1.275.0):** `image` is a Debian or Ubuntu `base` plus apt `packages`, each
checked to be a package name and nothing else. The server adds the desktop layer on top: Xvfb, a
small window manager, `xdotool`, a screenshot tool and the accessibility bus. Limits are whole
numbers in the schema's own units (`memory_mb`, `ttl_seconds`), matching `timeout_seconds`
elsewhere in `workspace.yaml`. `watch` and `approve` are added to the schema with the slices that
implement them, so a workspace can't declare a promise nothing keeps. The three build front-ends of
the executor sandbox (an inline Dockerfile or a Dockerfile path) can follow if a profile needs more
than packages.

### The tools

| Tool | Effects | Does |
| --- | --- | --- |
| `desktop_profiles()` | read | The profiles, one line each: what's installed, screen, network, time limit |
| `desktop_create(profile)` | write | Starts a desktop and returns its id, screen size and, with `watch`, the noVNC URL |
| `desktop_list()` | read | Lists this run's desktops |
| `desktop_screenshot(id)` | read | Returns an MCP `ImageContent` PNG, plus its size as text |
| `desktop_elements(id)` | read | Numbered elements from the accessibility tree: `12: button "Save" (640,410)` |
| `desktop_click(id, x, y \| element, button?, double?)` | write | Clicks a point or a numbered element |
| `desktop_type(id, text)` | write | Types text into the focused element |
| `desktop_key(id, keys)` | write | Presses a key or a combination: `ctrl+s`, `Return` |
| `desktop_scroll(id, dx, dy, x?, y?)` | write | Scrolls |
| `desktop_exec(id, argv)` | write | Runs a command in the guest. Argv only, never a shell (the command-packs rule) |
| `desktop_read_file(id, path)` / `desktop_write_file(id, path, text)` | read / write | Reads or writes a guest file |
| `desktop_destroy(id)` | write | Destroys the desktop |

Every input tool returns a fresh screenshot by default (`screenshot: false` turns it off), so a model
sees the effect of its action without spending a turn on it.

### Skills

The reference library ships a `desktop` skill set: one `mcp_tool` skill per tool, each with its
`effects`. A workspace grants the set, or part of it, to an agent like any other skills. An agent
that may only look gets `desktop_screenshot` and `desktop_elements`, and nothing else.

## How control works

The model never touches the desktop directly. It sees the screen and acts through tool calls, in
SwarmKit's ordinary tool loop:

```text
Task: write 'Order 7193 approved' in the open editor and save it as /home/user/note.txt

model  → desktop_screenshot(d1)                ← PNG of the screen: an empty Mousepad window
model  → desktop_click(d1, x=600, y=300)       server: xdotool mousemove 600 300 click 1
                                               ← screenshot: the text area has focus
model  → desktop_type(d1, "Order 7193 approved")    server: xdotool type -- '…'
model  → desktop_key(d1, "ctrl+s")             ← screenshot: the Save As dialog
model  → desktop_type(d1, "/home/user/note.txt")
model  → desktop_click(d1, x=1143, y=765)      ← screenshot: the title bar reads ~/note.txt
model  → desktop_read_file(d1, "/home/user/note.txt")   ← "Order 7193 approved"
```

- **Eyes.** The server captures the virtual screen inside the guest (`import -window root`) and
  returns it as `ImageContent`, which reaches the model on every provider (1.274.2).
- **Hands.** Each input tool becomes an `xdotool` command inside the guest, which sends real X input
  events to the virtual screen. The app can't tell it from a person.
- **Elements.** The server walks the accessibility tree (AT-SPI, what screen readers use) and
  returns visible controls with their centres: `1: menu "File" (339,179)`. A model that's weak at
  reading pixels clicks by number.
- **The loop** is the runtime's tool loop, unchanged: tool calls, then the results with the latest
  screenshot. Governance sits on every call, so a gated action waits for a person before the server
  runs it.

**Spike (2026-12-16, `examples/desktop-spike/`).** `moonshotai/kimi-k3` on OpenRouter did the task
above through six such tools: 8 turns, 23 s and $0.04. It ran against a Debian container with no
network, no capabilities and a non-root user, and nothing was left running afterwards. It used the
screenshots alone and never asked for `elements`.

## Lifecycle: nothing outlives its run

- **Leases.** Each desktop carries its lease as container labels: `swarmkit.desktop=<id>`, the
  workspace, the owning server (`host:pid`), the profile, and the expiry time.
- **How it ends:**
  - the agent calls `desktop_destroy`;
  - the TTL passes. **The desktop enforces this itself** (#1159): the guest's session script ends
    at `ttl_seconds`, which stops the container, and it was created with `--rm`, so it's also
    removed. An allowlisted desktop's proxy runs under the same limit, also `--rm`. No SwarmKit
    process has to be alive. The server's reaper (every 15 s) does the same as a backstop;
  - the server that created it exits, and removes everything it owns;
  - the server was killed instead, and the next server started for the workspace removes every
    desktop whose owner process is gone (on this host) or whose time is up;
  - **slice 3:** the run that created it ends, however it ends. This needs the runtime to pass the
    run id to the server with each call and to tell it when a run ends. Until then, in
    `swarmkit serve`, where one MCP server outlives many runs, the TTL is the bound.
- **Orphans.** Because the lease and the time limit live with the container, cleaning up never
  depends on one process's memory. A killed server's desktop goes at its time limit with nothing
  else running (tested with `kill -9`, no sweep). The startup sweep removes it sooner, and also
  removes the internal network an allowlisted desktop leaves behind, which Docker never removes
  on its own. The reaper belongs outside the process that took the lease: credit to the comment on
  #1155.
- **Limits.** `max_concurrent` per workspace. `create` past it is refused with the reason, not queued.

## Governance

- **Scopes.** Three new scopes: `desktops:create`, `desktops:operate` (input, exec, file writes) and
  `desktops:observe` (screenshots, elements, file reads). None is reserved for humans, because agents
  need them. They are granted explicitly, never by default.
- **Effects label actions.** Reads are `read`; everything that changes the guest is `write`. The
  four permission tiers (`open`, `cautious`, `strict`, `readonly`) apply to the server as to any MCP
  server: a `readonly` grant can look but never touch.
- **Approval gates are structural.** A profile's `approve: [...]` makes those actions wait for a
  person through the existing approval path, whatever the prompt says (invariant 6). Defaults:
  `create` needs approval when `network` is not `deny`, and `exec` always does unless the profile
  says otherwise.
- **Audit.** Every action is an audit event: the desktop id, the action and its arguments, and the
  outcome. Typed text goes through the workspace's redaction rules. Screenshots are stored through
  `ArtifactService` and the audit event carries the reference and hash, not the image (invariant 9).

  *As built (runtime 1.276.0):* the desktop server has no governance provider, so the **runtime**
  records `desktop.<action>` after each call (outcome `ok`, `error` or `denied`), plus
  `desktop.rejected` and `desktop.run_ended`. `ArtifactService` turned out to manage workspace YAML,
  not blobs, so screenshots go to the **artifact store** that `StorageService` resolves
  (`storage.artifacts`: database, filesystem or S3), keyed `<run>/desktop-screenshots/<sha256>.png`,
  stored once per run. "The workspace's redaction rules" are the typing skill's own `audit:` block
  (`redact: ["$.text"]`); the event carries the skill id so they apply. Events about holds and
  adoption stay in the server's log, since the server can't write audit events. The default
  approval for a networked `create` is built; `exec` doesn't exist yet.
- **Secrets.** v1 never types a secret: a model that needs a password asks for approval. Injecting a
  credential through `CredentialService` without the model seeing it is an open question below.

## Isolation

**Container backend (first):**
- a non-root user, `--cap-drop ALL`, `no-new-privileges` and a read-only root filesystem except the
  user's home and `/tmp`;
- the profile's CPU and memory limits;
- network `deny` by default, and `allowlist` through the executor sandbox's egress proxy;
- no host mounts: `files` are copied in;
- gVisor (`--runtime runsc`) used when it's installed.

A container shares the host's kernel. That's fine for operating local apps and known sites, and not
enough for hostile content.

**VM backend (slice 6):** QEMU/KVM from a cloud image with cloud-init, the same desktop layer, input
and screenshots through the same in-guest tools, and the same lease and reaper. Use it for
untrusted downloads and unknown sites. It needs `/dev/kvm`, so it isn't available everywhere.

## Watching

With `watch: true`, the desktop serves noVNC on `127.0.0.1` with a one-time token, and
`desktop_create` returns the URL. A person can watch and, if the profile allows it, take over. The
portal's job page links it (slice 7). CLI ↔ portal parity: `swarmkit desktops list | destroy <id>`
and the same on the portal.

## Models

- **Vision models** read the screenshot `ImageContent`, which reaches every provider (1.274.2).
- **Cheaper or text-only models** use `desktop_elements` and click by number. That closes most of the
  gap on pixel accuracy, and the reference workspace (#1149) measures it per model, with provenance.
- **Provider-native computer use** (#1148) becomes a mapping: OpenAI's and Anthropic's action formats
  translate onto these same tools, so there is one set of hands and one audit trail.

## PR slices

1. **This note.**
2. **The container backend and the server core** (shipped, 1.275.0): profiles, create, list,
   screenshot, click, type, key, scroll, destroy; leases, TTL, reaper and the orphan sweep;
   `deny` / `allowlist` network. The `desktops` block in the schema.
3. **Governance:** scopes, effects, approval gates, audit events, screenshots through
   `ArtifactService`, and ending desktops with their run. The approval mechanism exists since
   #1157 (`design/details/strict-tier-approval.md`): `strict` on the server, or per tool through
   `permission_overrides`, already makes each call wait in the review inbox, under every
   provider. Slice 3 is designed in `design/details/resumable-approvals.md` (#1165): a pending
   approval parks the run and resumes it at the same call, the desktop is held (not destroyed)
   while it's awaited, every reviewer answer (approve, approve with a comment, request changes,
   reject, no answer) has a defined effect on the flow and the desktop (`on_reject`), run-end
   cleanup, and per-profile `approve:` lists. It ships as three PRs.
4. **Elements, exec and files.**
5. **The reference workspace (#1149):** a form filled and saved behind an approval, with the same
   topology run on a frontier model and a cheap one, results recorded.
6. **The VM backend.**
7. **Watching:** `swarmkit desktops`, and the portal's desktops list and live view.

## Test plan

- **Unit, with a fake backend:**
  - each tool's arguments and results;
  - lease bookkeeping, TTL expiry, the reaper and the orphan sweep;
  - `max_concurrent` refusals;
  - argv-only `exec`, so `; rm -rf /` stays one inert argument;
  - the effects labels.
- **Governance:**
  - a `readonly` grant can screenshot but every input tool is refused;
  - `approve: [create]` blocks until approved;
  - audit events carry a screenshot reference, not the bytes;
  - typed text is redacted.
- **Real docker, gated on an env var:**
  - create a desktop, type into the editor, save, `desktop_read_file` shows the text, destroy;
  - `network: deny` blocks a dial from the guest;
  - killing the server mid-run and starting it again destroys the orphan.
- **Live model, opt-in:** a real provider fills a two-field form through the tools.

## Demo plan

`just demo-desktop`:
1. creates `browser-desk`, with the noVNC URL printed;
2. drives it with a fixed script: open the editor, type, save;
3. reads the file back;
4. shows the audit events;
5. destroys it;
6. shows `docker ps` with nothing left.

No model is needed. `just demo-desktop-agent [provider] [model]` runs the same task with a real model.
The reference workspace (#1149) is the full demo.

## Open questions

1. **Default isolation.** Should a profile that allows network default to the VM backend when
   `/dev/kvm` is present? This note says no: the profile states its backend, and nothing switches
   silently.
2. **Credentials.** Should `desktop_type` accept a `{{credential:name}}` placeholder that the server
   resolves through `CredentialService`, so the model never sees the secret? It's useful for logins,
   but it lets a model put a secret wherever it can click. It's deferred until there's a real case.
3. **Elements on apps without accessibility support.** AT-SPI covers GTK and Firefox well, and other
   toolkits less. Is set-of-marks (boxes drawn on the screenshot from a detector) worth adding as a
   fallback?
4. **Taking over.** Should a person's input through noVNC be audited as theirs? It should, if
   take-over is allowed at all. v1 makes the view read-only.
