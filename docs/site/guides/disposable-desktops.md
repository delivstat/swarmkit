# Disposable desktops

An agent can create a sandboxed Linux desktop, operate it through screenshots, clicks and typing,
and destroy it. Use it for work that needs a GUI: an app with no API, a form, or checking what
something looks like on screen. Added in runtime 1.275.0. The design is
`design/details/disposable-desktops.md`.

<video controls preload="none" playsinline muted poster="../../img/desktops/desktop-demo.png" style="width:100%;border-radius:8px">
  <source src="../../img/desktops/desktop-demo.mp4" type="video/mp4">
  <a href="../../img/desktops/desktop-demo.mp4">Download the video (MP4)</a>
</video>

*An agent creates a desktop, clicks into the editor and types a note. Its Ctrl+S is on the
profile's `approve:` list, so it waits until a person runs `swarmkit review approve`; then it names
the file, clicks Save, and the run's end destroys the desktop. Recorded from the desktop's own
screen with `just demo-desktop-video`. The agent's moves are scripted so the recording is
repeatable; everything else (Docker, the desktop server, the runtime, the review inbox and CLI) is
real.*

## How it works

The model never touches the desktop directly. It calls tools, and each tool's result carries a
fresh screenshot:

```text
model → desktop_create(profile="editor-desk")     ← {"id": "desk-2955440f", "screen": "1024x700"} + screenshot
model → desktop_click(desk, x=400, y=300)          ← "Clicked left at (400,300)." + screenshot
model → desktop_key(desk, keys="ctrl+End")
model → desktop_type(desk, text="Order 7193 approved")
model → desktop_key(desk, keys="ctrl+s")           ← screenshot: the title bar lost its "*"
model → desktop_destroy(desk)
```

- **Eyes:** the server captures the desktop's virtual screen and returns it as an image, which
  reaches the model on every provider.
- **Hands:** every click, key and keystroke is an `xdotool` command run inside the desktop. The app
  can't tell it from a person.
- **The loop** is SwarmKit's ordinary tool loop. The tools come from an MCP server SwarmKit ships,
  `swarmkit desktop-server`, so each is an ordinary `mcp_tool` skill with the same policy checks
  and audit as any other.

## Set it up

**1. Declare what a desktop may be** in `workspace.yaml`. The agent picks a profile by id; it never
chooses an image, a mount or a network rule.

```yaml
desktops:
  max_concurrent: 2                 # across the workspace; a create past it is refused
  profiles:
    - id: editor-desk
      description: The Mousepad text editor with notes.txt open. No network.
      image:
        base: debian:bookworm-slim  # Debian or Ubuntu: the desktop layer is installed with apt
        packages: [mousepad]
      start:
        - [mousepad, /home/user/notes.txt]   # an argv, never a shell
      screen: { width: 1024, height: 700 }
      limits: { cpus: 2, memory_mb: 2048, ttl_seconds: 1800, hold_seconds: 7200 }
      network: deny                 # or allowlist, with allow: [host, …]; internet; or host
      on_reject: keep               # after a refused call: keep, destroy, or stop the run
      approve: [type, key]          # these actions wait for a person on this profile's desktops
      files:
        - { from: fixtures/notes.txt, to: /home/user/notes.txt }   # copied in, never mounted
```

**2. Add the server** to `mcp_servers`:

```yaml
mcp_servers:
  - id: desktops
    transport: stdio
    command: ["swarmkit", "desktop-server", "--workspace", "."]
    permission: cautious
```

**3. Give an agent the tools** as `mcp_tool` skills, like any other server's tools. An agent that
should only look gets `desktop_profiles`, `desktop_list` and `desktop_screenshot`, which are marked
read-only.

The first desktop of a profile builds its image locally, which takes a few minutes. After that a
desktop starts in about 3 seconds. Docker or podman is required (`SWARMKIT_DESKTOP_RUNTIME` picks
one).

## The tools

| Tool | Reads or writes | Does |
| --- | --- | --- |
| `desktop_profiles()` | read | Lists the profiles: what's installed, the screen, the network and the time limit |
| `desktop_create(profile, stack="")` | write | Starts a desktop, with a stack the profile lists or an approved agent stack; returns its id, screen size, any stack summary and a screenshot |
| `desktop_stack_propose(profile, name, compose, files)` | write | Checks and stores an agent-written stack; starts nothing; returns its reference |
| `desktop_stack_show(ref)` | read | A proposed stack in full: hash, findings, every file |
| `desktop_list()` | read | This server's desktops and the time each has left |
| `desktop_screenshot(desktop_id)` | read | A PNG of the screen |
| `desktop_click(desktop_id, x, y, button?, double?)` | write | Clicks at screenshot pixels |
| `desktop_type(desktop_id, text)` | write | Types into whatever has focus |
| `desktop_key(desktop_id, keys)` | write | Presses keys: `Return`, `ctrl+s`, `alt+F4`; several separated by spaces |
| `desktop_scroll(desktop_id, dy, dx?, x?, y?)` | write | Scrolls by wheel steps |
| `desktop_destroy(desktop_id)` | write | Destroys the desktop |

Every input tool returns a screenshot unless it's called with `screenshot: false`.

## What keeps it contained

- **The sandbox:** each desktop is a container with all capabilities dropped, no privilege
  escalation, a process limit, the profile's CPU and memory limits, and a non-root user.
- **The network:** `deny` means none at all. `allowlist` reaches only the listed hosts, through
  the same egress proxy as the executor container sandbox. `internet` reaches any public website
  and nothing on the local network, through a proxy that checks the address each name resolves
  to. `host` is the exception; see
  [Reaching a VPN](#reaching-a-vpn-network-host).
- **No host directories:** `files` are copied in, and must come from inside the workspace.
- **Typing is never a command:** every guest command is an argv. A model that types
  `; rm -rf / $(id)` puts that text in the editor and nothing runs.
- **Nothing outlives its time limit.** A desktop is removed when the agent destroys it, when its
  server exits, or when its `ttl_seconds` passes. The desktop keeps that limit itself: its
  container stops and removes itself at the limit, along with an allowlisted desktop's proxy, even
  if the server was killed and nothing else is running.
- **Waiting for a person doesn't use up its time.** While a call to a desktop waits in the review
  inbox (a `strict` tool, see [approvals that wait](../reference/workspace.md#approvals-that-wait)),
  its `ttl_seconds` clock is paused, so the agent comes back to the desktop it left with the working
  time it had. Never past `hold_seconds` from creation (default 7200, at most 86400): that is the
  hard deadline no desktop outlives, held or not.
- **A parked run keeps its desktop.** If the run parks and its server exits (a CLI run), a desktop
  someone is deciding about isn't removed: it stays up, until its deadline at most, and the next
  desktop server for the workspace (the resumed run's) adopts it with its remaining working time.
  Every other desktop is removed at exit, as before.
- **A desktop ends with its run.** Each call to the server carries its run, and the desktop is
  labelled with it. When the run completes, fails or is stopped, the runtime tells the server and
  that run's desktops are destroyed, even under `swarmkit serve`, where the server outlives runs.
  A run that parks keeps them.

## Actions that wait for a person

A profile's `approve:` lists the actions that need a person's approval on its desktops: `create`
(for `desktop_create` with this profile), `click`, `type`, `key`, `scroll`, `destroy`. Each such
call waits in the review inbox with its arguments, exactly as if the tool were `strict`, and can
park the run (see [approvals that wait](../reference/workspace.md#approvals-that-wait)). It only
adds approvals: a server that is `strict` stays strict for every call, and `readonly` still refuses
writes. For a whole server, or a tool on every profile, `permission: strict` and
`permission_overrides` still work.

## When a person says no

What a refused call does depends on the answer, and for a desktop on its profile's `on_reject`:

| Answer | The call | The desktop |
| --- | --- | --- |
| Approved (with or without a comment) | runs; the agent sees any comment | stays |
| Changes requested | doesn't run; the agent is told what to change | stays, for the retry |
| Rejected, or nobody answered in time | doesn't run; the agent is told why | `keep` *(default)*: stays. `destroy`: destroyed, and the agent is told not to use it again. `stop`: the run stops (job status `stopped`) and its desktops are destroyed |

A container shares the host's kernel. It's suitable for local apps and known sites, not for hostile
content. A VM backend for that is planned.

## Reaching a VPN: `network: host`

For work behind a VPN (an intranet, an internal app, a database or an RDP host), a profile can use
the host's own network:

```yaml
    - id: intranet-desk
      description: Firefox on the corporate network (the host's network, VPN included).
      image: { packages: [firefox-esr] }
      start: [[firefox-esr, https://wiki.corp.example]]
      network: host
```

- **What it gives:** the host's routes and DNS, VPN included, on every port and protocol, not just
  the web.
- **What it costs: isolation from the host's network.** The desktop can reach anything the host
  can, including services listening on the host's own `127.0.0.1` (`swarmkit serve`, databases)
  and everything on the VPN. `allow:` doesn't apply, and setting it with `host` is an error.
- **Still contained otherwise:** the desktop is still a non-root container with no capabilities,
  no host directories and its time limit. Its screen is its own: the display's socket is a file
  in the container, so two host-network desktops never share a screen.
- **Approval:** creating one waits for a person by default, like any desktop with a network. A
  profile can drop that with an explicit `approve:` list; don't, unless you mean it.
- **Where "host" is:** on Linux with Docker installed natively, it's the machine's network. On
  Docker Desktop (macOS, Windows) it's the Docker VM's network, which may not have your VPN. On WSL
  with Docker inside the distro, it's the distro's network, which follows Windows' VPN in mirrored
  networking mode.

Only a profile sets this, never an agent. For something narrower than the whole host network,
use `allowlist` for web hosts.

## A desktop with the services it needs: stacks

> **Recipes and the full rules:** [Desktop stacks: how-to recipes](desktop-stacks.md) has complete,
> runnable setups (a VPN, a seeded database, a web app in Firefox, a stack pinned by a skill, a
> stack the agent writes), and the [desktops reference](../reference/desktops.md) has every field,
> rule and error message.

When the app on the desktop needs other things running (a database with seed data, the app's own
backend, a mock API), a profile can name a compose file that brings them up with the desktop:

```yaml
    - id: crm-desk
      description: A desktop with the CRM it tests. No network.
      stack: { compose: stacks/crm/compose.yaml }      # desktop: <service> if it isn't "desktop"
      stacks: [{ compose: stacks/crm/with-mail.yaml }] # others a call may name
```

```yaml
# stacks/crm/compose.yaml
services:
  desktop:                       # the desktop: only depends_on and environment are yours
    depends_on: [crm]
    environment: { CRM_URL: http://crm:8080 }
  crm:
    image: example/crm:2.4
    volumes: ["./seed:/seed:ro"]
```

- **The desktop service is the server's.** Its image, user, limits and time limit come from the
  profile; the file only says what it depends on and adds environment. Anything else set on it
  is refused.
- **Networks are the profile's.** Every service's `networks`, `network_mode` and `ports` are
  replaced: under `deny` the stack shares one internal network and nothing reaches out; under
  `allowlist` only the desktop also gets the egress proxy. `network: host` with a stack isn't
  supported yet.
- **Paths stay in the stack's folder:** build contexts, bind mounts, `env_file`, `secrets` and
  `configs`. `container_name` is dropped so two desktops from one file don't collide.
- **Everything else is yours.** You wrote the file and can already run anything on the host, so
  the rest of compose works. What it asks for (privileges, capabilities, devices…) is listed in
  `desktop_create`'s result and in the `desktop.create` audit event, with the file's hash.
- **Choosing a stack:** `desktop_create(profile, stack="")` uses the profile's default; a call may
  name any stack in `stacks`, nothing else. To give an agent one particular stack without letting
  it choose, pin it in a skill:

  ```yaml
  implementation:
    type: mcp_tool
    server: desktops
    tool: desktop_create
    arguments: { profile: crm-desk, stack: stacks/crm/with-mail.yaml }  # the model can't change these
  ```

- **It all goes together.** Destroying the desktop, its time limit, its run ending and the startup
  sweep run `docker compose down -v` on the stack, volumes included.
- **The one gap:** the desktop container still stops itself at its time limit with no SwarmKit
  process alive, but the stack's other services can't, because stopping them needs the Docker
  API. They're removed by the next desktop server's startup sweep, so a crash followed by no
  server at all leaves them running.

`just demo-desktop-stack` brings one up on Docker and shows the summary above.

## Stacks an agent writes

A profile can let agents write their own stacks: a test database seeded the way this task needs,
a mock of an API, a service built from a Dockerfile. Generating a stack and running it are
separate steps, and a person approves every one before it runs.

```yaml
    - id: lab-desk
      description: A desktop plus the services the agent proposes. No network.
      agent_stacks:
        images: [postgres@sha256:…, busybox@sha256:…]   # the only images it may run
        build: false                                     # may it build from its own Dockerfiles?
```

1. **Propose.** `desktop_stack_propose(profile, name, compose, files)` checks the stack against
   the profile and stores it, starting nothing. `files` carries what the compose file uses (seed
   SQL, a page, a Dockerfile), as `{relative path: text}`. It returns a reference,
   `agent:<name>@<hash>`, that names exactly that content.
2. **A person approves.** `desktop_create(profile, stack=<reference>)` always waits for a person,
   whatever the profile's `approve:` list says; no setting turns that off. The approval shows the
   whole stack: its hash, what it asks for, and every file. In the portal it's under **What it
   will run**; in the CLI, `swarmkit review show <id>`.
3. **It runs exactly that.** At start the server hashes the stored files again and refuses if
   anything changed since the reference was made.

![The Gates page showing a desktop_create waiting for approval, with the agent's whole stack under "What it will run"](../img/desktops/portal-agent-stack.png)

**What an agent's stack can't do.** A Dockerfile step or a startup script runs inside a container,
so it can only reach the host through how the container is run. That's what's refused, with every
reason at once so the agent can fix them all:

- **Settings:** only a closed list of everyday service settings (image, build, command,
  environment, volumes, healthcheck, user and the like). `privileged`, `cap_add`, `devices`,
  `pid`, `ipc`, `network_mode`, `security_opt`, `extends` and anything else are refused by name.
- **Images:** only those the profile pins; `build:` only if the profile allows it.
- **Mounts:** binds only from the stack's own folder, which holds only what the agent proposed,
  so not the Docker socket or anything on the host. Named volumes must be plain ones.
- **Top level:** `services`, plain `volumes`, file-only `secrets` and `configs`; no `include`.
- **Networks:** the profile's, as for any stack. Agent stacks under `network: host` are refused.

`swarmkit desktop-stacks -w <workspace>` lists what agents proposed; `--show <reference>` prints
one in full. `just demo-desktop-agent-stack` runs the whole flow on Docker: a refused proposal,
the fixed one, the approval through `swarmkit review approve`, and the desktop reading the
agent's seeded service.

## What the audit log shows

Every call to a desktop tool is an audit event, `desktop.<action>` (`desktop.create`,
`desktop.click`, `desktop.type`, …), alongside the usual `skill.executed`:

- **What happened:** the desktop, the action, the call's inputs, and the outcome: `ok`, `error`,
  or `denied` (refused by policy, a tier, or a person).
- **Screenshots by reference.** Each screenshot a call returned is stored once in the workspace's
  artifact store (`storage.artifacts`: the database by default, or a directory or S3), as
  `<run>/desktop-screenshots/<sha256>.png`. The event carries the reference, the hash and the size,
  never the image.
- **Typed text** follows the typing skill's own audit rules. To keep it out of the log, give the
  skill `audit: {redact: ["$.text"]}`; `log_inputs: none` drops a call's inputs altogether.
- **`desktop.rejected`** records what `on_reject` did after a refused call, and
  **`desktop.run_ended`** names the desktops a run's end destroyed.

```yaml
# skills/desktop-type.yaml
implementation: { type: mcp_tool, server: desktops, tool: desktop_type }
audit: { log_inputs: full, redact: ["$.text"] }   # the event shows "text": "[REDACTED]"
```

A profile whose `network` isn't `deny` needs approval to **create** unless it sets its own
`approve:` list (even an empty one).

## Not yet

These come in later slices of the design:

- **Lifecycle events from the server itself** (a desktop held for a person, or adopted by the next
  server) are in the server's log, not yet the audit log.
- **Numbered on-screen elements**, running commands, and reading or writing files.
- **Watching a desktop live**, and the VM backend.

## Try it

```bash
just demo-desktop                 # scripted over MCP: create, click, type, save, destroy
just demo-desktop-agent           # a real model does the same task (openrouter, moonshotai/kimi-k3)
```

```text
 1. desktop_profiles({}) -> editor-desk: The Mousepad text editor with notes.txt open, …
 2. desktop_create({"profile": "editor-desk"}) -> {
 3. desktop_screenshot({"desktop_id": "desk-2955440f"}) -> 1024x700 screen
 4. desktop_click({"desktop_id": "desk-2955440f", "x": 400, "y": 300}) -> Clicked left at (400,300).
 5. desktop_key({"desktop_id": "desk-2955440f", "keys": "ctrl+End"}) -> Pressed ctrl+End.
 6. desktop_type({"desktop_id": "desk-2955440f", "text": "Order 7193 approved"}) -> Typed 19 characters.
 7. desktop_key({"desktop_id": "desk-2955440f", "keys": "ctrl+s"}) -> Pressed ctrl+s.
 8. desktop_screenshot({"desktop_id": "desk-2955440f"}) -> 1024x700 screen
 9. DONE: The task is complete. …
model=moonshotai/kimi-k3 time=32s cost=$0.0188
notes.txt in the desktop: 'Notes\nOrder 7193 approved'
desktops left running after the server exited: 0
PASS
```
