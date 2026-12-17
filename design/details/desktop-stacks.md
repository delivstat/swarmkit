---
title: Desktop stacks and host networking
description: A desktop that reaches the host's network (and its VPN), or that comes up with the infrastructure it needs from a compose file referenced by a skill, with agent-written compose split into separately governed steps.
tags: [skills, governance, sandbox, computer-use, networking]
status: draft
---

# Desktop stacks and host networking

**Scope:** `packages/runtime` (the desktop server, the skill executor's pinned arguments, governance), `packages/schema` (the `desktops` block, `network: host`)
**Design reference:** §6 (skills), §8.5–§8.7 (governance), §18 (MCP); `disposable-desktops.md`, `resumable-approvals.md`, `executor-container-sandbox.md`
**Issue:** #1183
**Status:** draft

## Goal

A desktop today is one container with no network or an allowlist of web hosts. Two kinds of work
don't fit:

1. **Work behind a VPN.** A corporate app, an intranet, a database or an RDP host. The allowlist
   proxy only carries HTTPS, internal DNS often doesn't reach containers, and some VPN clients block
   Docker's networks.
2. **Work that needs infrastructure beside the desktop.** The app under test with its database, a
   mock API, a seeded CRM. Today that infrastructure has to be baked into the desktop's image, or
   doesn't exist.

This note adds:

- **`network: host`** on a profile: the desktop uses the host's network, routes and DNS, VPN
  included.
- **Stacks:** a desktop that comes up from a compose file together with the services it needs, and
  goes down with them. The compose file is a **reference**, not an inline block.
- **Agent-written stacks**, split into steps that are each audited and can each wait for a person:
  the agent proposes a compose file, a person can approve it, and only then can a desktop start
  from it.

## Non-goals

- **Inline compose in `workspace.yaml`.** A compose file is long. Inlined into the workspace it
  buries the settings that matter, so a stack is always a file referenced by path.
- **A per-desktop VPN client.** A WireGuard or OpenVPN sidecar whose config comes from
  `CredentialService` is the stronger version of `network: host`. It's possible later as a stack (a
  VPN service the desktop's network goes through), and needs nothing new from this note.
- **Kubernetes, swarm mode, remote Docker hosts.** Local Docker or podman only, as today.
- **Pretending a static file is a security boundary against its author.** An operator who writes a
  compose file can already do anything on the host. The boundary this note draws is around what
  the **agent** can make happen.

## 1. `network: host`

```yaml
desktops:
  profiles:
    - id: intranet-desk
      description: Firefox on the corporate network (host networking, VPN included).
      image: { packages: [firefox-esr] }
      start: [[firefox-esr, https://wiki.corp.example]]
      network: host
```

- **What it does:** `docker run --network host`. The desktop sees what the host sees: VPN routes,
  internal DNS, every port and protocol.
- **What it costs:** isolation. The desktop can reach services on the host's own localhost
  (`swarmkit serve`, databases, the fleet panel) and everything on the VPN. `allow:` doesn't apply,
  and setting both is an error.
- **Who can set it:** only a profile, never a tool argument. `create` needs a person's approval by
  default, which is already the rule for any network other than `deny` (#1176). An explicit
  `approve:` list without `create` is allowed and is the operator's call.
- **Platforms:** on Docker Desktop and WSL, "host" is the Linux VM's network, not the machine's.
  WSL with Docker inside the distro shares the distro's network, VPN included. The guide says which
  setups behave which way.
- **Ports:** the desktop's X display is already on a Unix socket inside the container, and nothing
  listens on a TCP port, so host networking exposes nothing new from the desktop. It's still
  documented, because a profile's own `start` programs may listen.

*As built (runtime 1.278.0):* building it found that Xvfb listened only on an **abstract** Unix
socket, and abstract sockets belong to the network namespace. Under `host`, a second desktop's X
server failed to start, and its programs drew on the **first** desktop's screen. Every desktop's
display is now a file socket in its own `/tmp/.X11-unix` (`-nolisten local`), so the screen stays
the desktop's own under any network mode. The session and accessibility buses still use abstract
sockets with random names. They don't collide, but under `host` they share a namespace with the
host's, which the guide's "isolation" caveat covers.

## 2. Stacks: a desktop plus its infrastructure, by reference

### Where the reference lives

A stack is a compose file in the workspace, referenced by path. It's named in either of two places:

**A profile names a default stack:**

```yaml
desktops:
  profiles:
    - id: crm-desk
      description: The CRM under test with a seeded Postgres. No network.
      stack: { compose: stacks/crm/compose.yaml, desktop: desktop }   # the desktop's service
      network: deny
      approve: [create]
```

**A skill pins the stack**, so different topologies and archetypes get different stacks by being
granted different skills, and `workspace.yaml` stays short:

```yaml
# skills/create-crm-desktop.yaml
apiVersion: swarmkit/v1
kind: Skill
metadata: { id: create-crm-desktop, name: Create a CRM desktop, description: … }
category: capability
implementation:
  type: mcp_tool
  server: desktops
  tool: desktop_create
  arguments:                       # pinned: the model can't set or change these
    profile: crm-desk
    stack: stacks/crm/compose.yaml
```

A topology or archetype then lists `create-crm-desktop` like any skill. Nothing new is added to
those schemas: the reference travels through the skill, which is the one extension primitive.

**Pinned arguments are a general feature this needs.** `implementation.arguments` has been in the
skill schema for `mcp_tool` since 1.2.48, but the runtime never applies it. Slice 1 makes it real:

- **Applied:** pinned arguments are merged into every call, and win over anything the model sent.
- **Hidden:** they're removed from the input schema the model sees, so it isn't asked for them.
- **Audited:** they're recorded like any other input.

That's useful well beyond desktops: a search skill pinned to one index, or a file skill pinned to
one folder.

*As built (runtime 1.277.0):* applied on the model path and the harness gateway. A pinned skill
is exposed on the gateway under its own id (`<server>__<skill>`), so two skills pinning one tool
differently stay two tools. `skill.executed` records the merged arguments on both paths; recording
the model's alone would have shown a value the call never used.

### What a stack file may hold

An ordinary compose file. The desktop server owns one service in it, the one `desktop:` names:

- **Image and settings come from the profile.** The desktop service's image is the profile's, built
  as today, and its user, capabilities, limits and time limit are the profile's too. The file only
  places it among the other services; anything the file sets for that service beyond `depends_on`,
  `environment` and its networks is refused.
- **Paths stay inside the stack's folder:** the compose file, build contexts and any bind mounts
  resolve relative to it, and must stay inside it.
- **Operator-authored stacks** may use any other compose feature. The operator who wrote the file
  can already run anything on the host, so the runtime doesn't second-guess them. It does report
  what the file asks for (see §4) in the approval and the audit, so a reviewer sees it.

### Lifecycle

- **Up:** `docker compose -p <desktop-id> up -d --wait`, with every service labelled with the
  desktop, run and workspace, as single desktops are today.
- **Down:** `docker compose -p <desktop-id> down -v --remove-orphans` on destroy, at the time limit,
  at the run's end, and in the startup sweep. Volumes go with the stack, so nothing survives.
- **The gap:** a single desktop now enforces its own time limit with no SwarmKit process alive
  (#1159). A stack's other services can't do that, because stopping them needs the Docker API,
  which nothing inside the stack should have. They're removed by the next desktop server's sweep,
  so a crashed run with no later server leaves them running. The guide says so, and an open
  question asks whether a small reaper outside the stack is worth adding.
- **Pausing:** a pending approval pauses the stack's clock the way it pauses a desktop's (#1172);
  the clock lives in the desktop service.

*As built (runtime 1.279.0):*
- **The stack must be listed.** A call names a stack by path, and it runs only if the profile
  lists it in `stack` or `stacks`. A pinned skill argument alone isn't enough: an agent that can
  write files into the workspace could otherwise point an unpinned call at a file it wrote, which
  is §3's job, with its own approval.
- **Up and down:** the rewritten file goes to `docker compose -f -` on stdin, with
  `--project-directory` the stack's folder, so nothing is written to disk. The desktop service's
  container is named the desktop's id, so every other tool reaches it unchanged. Removal looks for
  containers labelled `swarmkit.stack-of=<id>` and runs `compose down -v` if there are any, so the
  reaper, the sweep and process exit handle stacks without knowing about them.
- **Not yet:** `network: host` with a stack (the table's last row) is refused at load.

### Network modes for a stack

| Profile `network` | The stack's network |
|---|---|
| `deny` | an `internal: true` compose network: services reach each other, nothing reaches out |
| `allowlist` | the internal network, plus the existing egress proxy as one more service |
| `host` | the desktop service on the host network; other services on an internal network the desktop reaches through published ports on 127.0.0.1 |

The stack's own `networks:` are replaced by these, so a file can't take a network the profile
didn't give it.

## 3. Agent-written stacks, in steps

A stack the agent writes is the risky case: a compose file is the most powerful thing you can hand
Docker. So generating one and using one are separate tool calls, each audited and each able to wait
for a person:

1. **Propose:** `desktop_stack_propose(name, compose, files?)`. The server validates the content
   (§4) and stores it under `.swarmkit/desktop-stacks/<run>/<name>/`, keyed by hash. It returns a
   reference and the findings. It's a write, and it never starts anything. Build contexts and
   startup scripts the file needs come in `files`, stored the same way.
2. **Review:** when the profile allows agent stacks, `create` with an agent-written stack always
   waits for a person. This is structural: it doesn't depend on the profile's `approve:` list, and
   can't be configured off. The approval shows the rendered file, the files beside it, the
   findings, and the hash.
3. **Create:** `desktop_create(profile, stack=<reference>)` starts **exactly** what was approved.
   The server compares the stored content's hash with the approved one, and refuses if anything
   changed between approval and start.

A profile opts in, and says what an agent's stack may contain:

```yaml
    - id: lab-desk
      description: A desktop plus whatever services the agent proposes. No network.
      agent_stacks:
        images: [postgres@sha256:…, redis@sha256:…, ghcr.io/acme/mock-api@sha256:…]
        build: true        # may the agent's file build images from its own Dockerfiles?
      network: deny
```

### On "it can be circumvented anyway"

The point is fair: a startup script or a Dockerfile in a build context can do whatever it likes,
so checking the compose file's keys alone proves little. The design doesn't rely on key checks
alone:

- **A build or a startup script runs inside containers.** `RUN` steps run in the build container
  and entrypoints in the service's container, not on the host. They can only escape through how
  the container is run: privileged mode, host mounts, the Docker socket, host namespaces, devices,
  capabilities. That's the compose file's runtime configuration, which the server controls.
- **For agent-written stacks the server enforces that configuration,** not just reports it:
  - **Refused outright:** `privileged`, `cap_add`, `devices`, `pid`/`ipc`/`network_mode` set to
    `host`, `security_opt` that disables confinement, `userns_mode: host`, and the Docker socket.
  - **Bind mounts:** only from the stack's own folder.
  - **Images and builds:** images only from the profile's pinned list, and `build:` only if the
    profile allows it.
  - **Networks:** replaced by the profile's (§2), so a script can reach only what the profile
    allows.
- **The person sees all of it.** The approval includes every file the stack will use, not just the
  compose file, and their hash is pinned.

Within those limits an agent can customise images and services as much as it likes, which is the
point of letting it write stacks.

*As built (runtime 1.280.0):*
- **Propose takes the profile:** `desktop_stack_propose(profile, name, compose, files)`, because
  what's allowed is the profile's. A reference runs only under the profile it was proposed for.
- **Stored by content:** `.swarmkit/desktop-stacks/<first 16 of the hash>/`, the hash covering
  the compose file and every file beside it. Proposing the same content again returns the same
  reference. Files are written by the server as regular files, so a stack can't carry a symlink.
- **A closed list, not a deny list:** an agent's service may use only listed settings (image,
  build, command, entrypoint, environment, volumes, healthcheck, user, …); anything else is
  refused by name. That covers `privileged`, `cap_add`, `devices`, host namespaces, `extends`,
  and whatever compose adds next. Top-level `include`, driver-backed volumes and non-file
  secrets are refused too.
- **The structural approval is decided twice:** the runtime treats `desktop_create` with an
  `agent:` stack as strict before asking the server, and the server's own `desktop_approval` says
  so too. The review item carries the stack's full text as `details`, shown by
  `swarmkit review show`, `GET /review` and the portal.
- **Audit:** `desktop.stack_propose` records the reference, hash and findings (named after the
  tool, like every other desktop event); `desktop.create` records the stack it ran.
- **CLI:** `swarmkit desktop-stacks -w <ws> [--show <ref>]`.

## 4. Findings

The validator reports what a file asks for, in words, in every approval and audit event:

```text
stacks/crm/compose.yaml (sha256 3f9a…):
  services: desktop (the desktop), postgres (postgres@sha256:…), api (build: ./api)
  mounts: ./seed → postgres:/docker-entrypoint-initdb.d (read-only)
  network: internal only (profile: deny)
  asks for: nothing beyond the defaults
```

For an operator stack the findings are information. For an agent stack, anything in §3's refused
list fails `desktop_stack_propose` with the reason, so the agent can fix the file and propose
again.

## API shape

- **Schema:**
  - `desktops.profiles[].network` gains `host`;
  - `desktops.profiles[].stack: {compose, desktop}`;
  - `desktops.profiles[].agent_stacks: {images, build}`;
  - skill `implementation.arguments` documented as pinned.
- **Tools:**
  - `desktop_create(profile, stack?)`;
  - `desktop_stack_propose(name, compose, files?) -> {ref, findings}`, a write;
  - `desktop_stack_show(ref)`, a read, so an agent or person can see a proposed stack.
- **Audit:**
  - `desktop.stack_proposed` (ref, hash, findings);
  - `desktop.create` carries the stack ref and hash;
  - `desktop.stack_down`.
- **CLI:** `swarmkit desktop stacks <ws>` lists proposed stacks and their findings.

## Slices

1. **Pinned skill arguments** (general): merged, hidden from the model, audited. Its own PR.
2. **`network: host`:** schema, backend flag, docs on platform differences.
3. **Operator stacks:** `stack:` on a profile or pinned by a skill; compose up and down; the
   network table; findings in approvals and audit; sweep and run-end cleanup.
4. **Agent-written stacks:** `desktop_stack_propose` and `desktop_stack_show`; the enforced
   refusals; the structural approval; hash pinning at create.

## Test plan

- **Pinned arguments:**
  - the model's value is overridden;
  - the argument is absent from the schema the model sees;
  - it appears in the audit.
- **`network: host`:**
  - a real-Docker test reaches a service on the host's loopback that `deny` can't;
  - `host` together with `allow:` is refused.
- **Operator stacks** (real Docker):
  - a desktop plus Postgres comes up, the desktop reaches Postgres, and nothing reaches out under
    `deny`;
  - destroy, the time limit and the run's end each leave no container, network or volume;
  - a file setting the desktop service's image is refused.
- **Agent-written stacks:**
  - each refused key, the Docker socket and an outside bind mount fail the proposal, with the
    reason;
  - a changed file after approval is refused at create;
  - create always waits for a person, even with `approve: []`.
- **Sweep:** a stack left by a killed server is removed by the next one.

## Demo plan

- **`just demo-desktop-stack`:** an agent gets a CRM desktop from a pinned skill, with a seeded
  Postgres beside it and no network. It looks up a record in the app, and destroying the desktop
  takes the whole stack down.
- **`just demo-desktop-agent-stack`:**
  1. The agent proposes a stack with `privileged: true`; it's refused with the reason.
  2. It fixes the file and proposes again.
  3. A person approves it with `swarmkit review approve`, and the desktop starts from exactly that
     file.
- **`network: host`:** a transcript of a desktop reaching a host-only service that a `deny` desktop
  can't.

## Open questions

1. **A reaper outside the stack.** Should a stack's services be stopped at its time limit even with
   no SwarmKit process alive? That needs something with Docker API access outside the stack, a
   small labelled watcher container or a systemd timer. This note leaves it to the sweep.
2. **`network: host` without approval.** Should an operator be able to drop the `create` approval
   for a host-network profile? This note says yes, explicitly, through `approve:`, because the
   operator chose host networking for a reason; the guide recommends against it.
3. **Agent stacks under `network: host`.** Refused in this note: an agent-written stack on the
   host's network is a person approving arbitrary code on the corporate network. Revisit with a
   real case.
