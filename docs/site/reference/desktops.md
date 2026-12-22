---
title: Desktops and desktop stacks reference
description: Every field of a workspace's `desktops` block, every desktop tool, the rules for compose stacks (operator-written and agent-written), the reference format, and every error with its fix. Written so a person or an LLM can produce valid desktop config from this page alone.
tags: [desktops, stacks, compose, workspace, mcp, reference]
status: active
---

# Desktops and desktop stacks reference

A **desktop** is a sandboxed Linux desktop (a hardened container with a virtual screen) that an
agent creates, operates through screenshots, clicks and typing, and destroys. A **stack** is a
compose file that brings other services up with the desktop: a database, an app's backend, a mock
API. This page is the complete reference. For worked recipes, see the guides:

- [Disposable desktops](../guides/disposable-desktops.md): what desktops are and how agents use
  them.
- [Desktop stacks: how-to recipes](../guides/desktop-stacks.md): a seeded database, a browser on a
  web app, a VPN, a stack pinned by a skill, stacks agents write.

Versions: desktops arrived in runtime 1.275.0, `network: host` in 1.278.0, operator stacks in
1.279.0 and agent-written stacks in 1.280.0. Requires Docker (or Podman; stacks need
`docker compose`).

## The three pieces

Every desktop setup has the same three pieces. Nothing else is needed.

1. **A `desktops` block** in `workspace.yaml`, declaring profiles. An agent never picks an image,
   a mount or a network; it picks a profile by id.
2. **The desktop MCP server**, `swarmkit desktop-server`, declared under `mcp_servers`.
3. **Skills** that point at the server's tools, granted to the agents that should use them.

### The smallest working workspace

```yaml
apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: desk-demo, name: Desk demo}
mcp_servers:
  - id: desktops                      # the skills below name this id
    transport: stdio
    command: [swarmkit, desktop-server, --workspace, .]
    permission: cautious
desktops:
  profiles:
    - id: editor
      description: The Mousepad text editor. No network.
      image: {packages: [mousepad]}
      start: [[mousepad]]
```

### A skill for each tool

Every desktop tool is an ordinary `mcp_tool` skill. One file per tool, under `skills/`:

```yaml
# skills/desktop-create.yaml
apiVersion: swarmkit/v1
kind: Skill
metadata:
  id: desktop-create
  name: Create a desktop
  description: Start a sandboxed desktop from a profile; returns its id and a screenshot.
category: capability
implementation: {type: mcp_tool, server: desktops, tool: desktop_create}
provenance: {authored_by: human, version: 1.0.0}
```

Repeat with `tool:` set to each tool you grant (table below). The
[swarmkit-skills catalogue](https://github.com/delivstat/swarmkit-skills) has a ready `desktops`
bundle with every one.

## The `desktops` block

| Field | Type | Default | Meaning |
|---|---|---|---|
| `max_concurrent` | integer, 1–20 | `2` | Desktops running at once across the workspace. A create past it is refused, not queued. |
| `profiles` | list | `[]` | The profiles written here. May be empty when `authoring` is set; one of the two is required. |
| `authoring` | object | none (agents can't design profiles) | Lets agents design their own profiles within these limits. See [Agent-designed profiles](#agent-designed-profiles). |

## Profile fields

| Field | Type | Default | Meaning |
|---|---|---|---|
| `id` | lowercase-kebab id | required | What an agent names in `desktop_create(profile=…)`. |
| `description` | string | required | Shown to the agent when it lists profiles. Say what's installed and what it's for. |
| `backend` | `container` | `container` | Docker or Podman. A VM backend is planned. |
| `image.base` | string | `debian:bookworm-slim` | A Debian or Ubuntu image; the desktop layer is installed with apt. |
| `image.packages` | list of apt package names | `[]` | Extra packages: `mousepad`, `firefox-esr`, `libreoffice-calc`, … |
| `start` | list of argv lists | `[]` | Programs started with the desktop, e.g. `[[firefox-esr, --kiosk, "http://app:8080"]]`. Never a shell string. |
| `screen.width` / `screen.height` | integers | `1280` / `800` | Screen size in pixels (640–3840 by 480–2160). Screenshots are this size. |
| `limits.cpus` | number | `2` | CPU limit (up to 16). |
| `limits.memory_mb` | integer | `2048` | Memory limit, 256–32768. Give a browser 3072. |
| `limits.ttl_seconds` | integer | `1800` | The desktop's time limit, 60–86400. The container enforces it itself. |
| `limits.hold_seconds` | integer | `7200` | While a call waits for a person, the time limit pauses, but never past this many seconds from creation. |
| `approve` | list of `create`, `click`, `type`, `key`, `scroll`, `destroy` | `[]`, or `[create]` when `network` isn't `deny` | Actions on this profile's desktops that wait for a person's approval. An explicit list, even empty, replaces the default. |
| `secrets` | list of credential ids | `[]` | Credentials `desktop_type_secret` may type on this profile's desktops (a password for a site's sign-in page). Each must be declared under the workspace's `credentials:`. See [Typing a password](#typing-a-password). |
| `on_reject` | `keep` \| `destroy` \| `stop` | `keep` | What a rejected or unanswered call does: keep the desktop, destroy it, or stop the whole run. |
| `network` | `deny` \| `allowlist` \| `internet` \| `host` | `deny` | No network; only the hosts in `allow` (through a filtering proxy); any public website and nothing on the local network (through a proxy); or the host's own network, VPN included. |
| `allow` | list of hostnames | `[]` | Required with `allowlist`; an error with `internet` or `host`. |
| `files` | list of `{from, to}` | `[]` | Workspace files copied in at start. `from` is inside the workspace; `to` is an absolute path. Never a mount. |
| `stack` | `{compose, desktop}` | none | The compose file the desktop comes up with by default. `desktop` names the desktop's service (default `desktop`). |
| `stacks` | list of `{compose, desktop}` | `[]` | Other compose files a `desktop_create` call may name. |
| `agent_stacks` | `{images, build}` | none (agent stacks refused) | Lets agents propose their own stacks. `images`: the only images they may run. `build`: may they build from their own Dockerfiles (default `false`). |

**Combinations that are refused when the workspace loads:**

- `network: allowlist` without `allow`.
- `network: internet` or `network: host` with `allow`.
- `network: host` with `stack`, `stacks` or `agent_stacks`.
- A `files`, `stack` or `stacks` path outside the workspace, or one that doesn't exist.
- A `secrets` entry the workspace doesn't declare under `credentials:`.
- A `connections.desktop` that isn't one of the profiles.

## Networks

| `network` | The desktop reaches | With a stack | Create waits for a person by default |
|---|---|---|---|
| `deny` | nothing | the stack's services, on an internal network; nothing outside | no |
| `allowlist` | only the hosts in `allow`, over HTTP(S), through a proxy | the stack's services; only the desktop also gets the proxy | yes |
| `internet` | any public website on ports 80 and 443, through a proxy that refuses private, loopback, link-local (cloud metadata included), CGNAT and other non-public addresses, checked on the address a name resolves to | the stack's services; only the desktop also gets the proxy | yes |
| `host` | everything the host reaches: its routes, DNS and VPN, every port, the host's own `127.0.0.1` | not supported | yes |

`internet` is the one to use for open browsing: a desktop can read any public site, but not
your router, NAS, home automation or anything else on the local network, nor the cloud metadata
address, even through a public name that points at one of them. Use `allowlist` when the task
names its sites, and `host` only for a VPN or intranet.

![A network: internet desktop: Firefox shows example.com](../img/desktops/internet-public-site.png)
![The same desktop: the proxy refuses a page on the local network](../img/desktops/internet-lan-refused.png)

On Docker Desktop (macOS, Windows), "host" is the Docker VM's network, which may not have your VPN.
On WSL with Docker inside the distro, it's the distro's network.

## The tools

All take and return JSON-friendly values. Every input tool returns a fresh screenshot unless
`screenshot: false`. Coordinates are in screenshot pixels.

| Tool | Read or write | Arguments | Returns |
|---|---|---|---|
| `desktop_profiles` | read | none | One line per profile: description, screen, network, time limit |
| `desktop_create` | write | `profile`, `stack` (optional) | `{id, profile, screen, expires_in_seconds, stack?}` and a screenshot |
| `desktop_list` | read | none | This server's desktops and the time each has left |
| `desktop_screenshot` | read | `desktop_id` | A screenshot |
| `desktop_click` | write | `desktop_id`, `x`, `y`, `button` (`left`/`middle`/`right`), `double` | What it did, and a screenshot |
| `desktop_type` | write | `desktop_id`, `text` | What it typed, and a screenshot. Text is typed, never run. |
| `desktop_key` | write | `desktop_id`, `keys`: `Return`, `Tab`, `ctrl+s`, `alt+F4`; several separated by spaces | A screenshot |
| `desktop_scroll` | write | `desktop_id`, `dy` (positive scrolls down), `dx`, optional `x`, `y` | A screenshot |
| `desktop_type_secret` | write, always approved by a person | `desktop_id`, `credential` | `Typed <credential> (N characters).` and a screenshot. The value is never an argument or a result. |
| `desktop_secret_allowed` | read | `desktop_id`, `credential` | Empty if the profile may type it, else why not. The runtime calls it; agents needn't. |
| `desktop_destroy` | write | `desktop_id` | `Destroyed <id>.` |
| `desktop_stack_propose` | write | `profile`, `name`, `compose` (text), `files` (`{relative path: text}`) | `{ref, sha256, findings}`, or an error listing every reason |
| `desktop_stack_show` | read | `ref` | The stack in full: hash, findings, every file |
| `desktop_profile_propose` | write | `name`, `description`, `packages`, `start`, `network`, `allow`, `limits`, `approve`, `base`, `secrets` | `{id, sha256, notes}`, or an error listing every reason |
| `desktop_profile_show` | read | `id` | The design in plain words: packages, starts, network, limits, what asks first, and whether you've approved it |

`desktop_create`'s `stack` is one of:

- **empty:** the profile's `stack`, if it has one;
- **a path** listed in the profile's `stack` or `stacks`, e.g. `stacks/crm/with-mail.yaml`;
- **an agent stack reference**, `agent:<name>@<16 hex>`, from `desktop_stack_propose`.

## Agent-designed profiles

With `desktops.authoring`, an agent can design the desktop a task needs instead of choosing a
written profile. Nobody writes YAML: the agent proposes, the person it's working for approves the
design in the chat, and it's theirs to reuse.

```yaml
desktops:
  authoring:
    bases: [debian:bookworm-slim]          # the only base images (default: this one)
    network: [deny, allowlist, internet]   # the modes it may choose (default); add host to allow it
    limits: {cpus: 2, memory_mb: 4096, ttl_seconds: 3600}   # maxima (defaults shown)
    approve_at_least: [type]               # always asks before these (default: [type])
    secrets: []                            # credentials its profiles may type (default: none)
```

| Field | Type | Default | Meaning |
|---|---|---|---|
| `bases` | list of images | `[debian:bookworm-slim]` | The only base images a design may use. |
| `network` | list of `deny`, `allowlist`, `internet`, `host` | `[deny, allowlist, internet]` | The modes a design may choose. `host` only if listed. |
| `limits` | `{cpus, memory_mb, ttl_seconds}` | `2`, `4096`, `3600` | Maxima. A design asking for more is lowered to them, and told. |
| `approve_at_least` | list of `click`, `type`, `key`, `scroll`, `destroy` | `[type]` | Actions that always ask first on a design's desktops, whatever it asks for. |
| `secrets` | list of credential ids | `[]` | Credentials a design may list for `desktop_type_secret`. Must be declared under `credentials:`. |

**Packages aren't limited.** A design may install any apt package. Instead, every package is
listed on the approval card, and when the desktop is built `desktop.profile_built` records each
package's installed version, the apt sources and the image.

**The flow:**

1. `desktop_profile_propose(...)`: checked against `authoring`, every reason it's refused given
   at once. Stored by content under `.swarmkit/desktop-profiles/`, owned by the person the run
   acts for. Returns `agent:<name>@<16 hex>`. Starts nothing.
2. `desktop_create(profile="agent:…")`: **the first time each person uses a design, it waits for
   that person's approval**, with the whole design on the card. Only they can answer it: not an
   administrator, not another approver, not a local `swarmkit review` (whose identity is the OS
   user). An answer from anyone else is refused with 403.
3. Later creates by the same person don't ask again; the design's own `approve:` list (with
   `approve_at_least`) applies to its desktops.

**Owned and private.** A design belongs to the person it was proposed for. Others don't see it in
`desktop_profiles` and can't show or create from it. A changed design is a new design and a new
approval; a stored design edited on disk is refused. Designs don't expire.

### Sharing a design

The owner can share a design with named people or everyone in the workspace, and unshare it:

- someone it's shared with sees it marked "shared by <owner>" and can create desktops from it.
  **Their first create waits for their own approval**, as the owner's did: the person creating the
  desktop is always the one who approves it;
- they can't change it, share it on or delete it; they can remove it from their own list;
- a running desktop stays with the run that created it. Sharing is about the design.

**When a person leaves**, an administrator says so (SwarmKit can't see someone leave the identity
provider): `swarmkit desktop profiles remove-person <who>` or
`POST /api/desktop-profiles/people/{person}/remove`.

- Designs they shared stay with the people they were shared with, marked "owner removed". Those
  people keep using them (approving their own first use); nobody can share them further. When the
  last of them removes it, it's deleted. One shared with everyone stays until an administrator
  deletes it.
- Designs they never shared are deleted.
- They're taken off everyone else's sharing lists.

| Where | List | Show | Share / unshare | Delete | Remove a person |
|---|---|---|---|---|---|
| HTTP (as the caller) | `GET /api/desktop-profiles?scope=mine\|shared\|all` | `GET /api/desktop-profiles/{id}` | `POST …/{id}/share` `{"people": [...]}` or `{"everyone": true}`; `DELETE …/{id}/share/{person or *}` | `DELETE /api/desktop-profiles/{id}` (owner; someone it's shared with leaves it; an administrator deletes anyone's) | `POST /api/desktop-profiles/people/{person}/remove` (admin) |
| CLI (the administrator, on the workspace) | `swarmkit desktop profiles ls [--owner] [--json]` | `… show <id>` | not in the CLI: sharing is the owner's own act, done as them through serve | `… rm <id>` | `… remove-person <who>` |

The CLI has only the OS user as an identity, and whoever is at that prompt can read the
workspace's files anyway, so its commands are the administrator's. A design's page in dots (the
Desktops page) uses the HTTP routes.

**What a design may hold:** `name`, `description`, `packages`, `start` (argv lists), `network`,
`allow` (only with `allowlist`), `limits`, `approve`, `base`, `secrets`. No `files`, stacks or
mounts: nothing that reads the workspace.

## Compose stacks: the rules every stack follows

A stack is an ordinary compose file with one special service, the desktop.

### The desktop service

- Named `desktop` unless the profile's `stack.desktop` says otherwise.
- **It may set only `depends_on` and `environment`.** Its image, user, capabilities, limits and
  time limit come from the profile. Any other key on it is refused.
- Its container is named after the desktop's id, so every tool reaches it as usual.

### What the server changes in every stack

| In the file | What runs |
|---|---|
| any service's `networks`, `network_mode`, `ports` | removed; the profile's network instead (table above) |
| any service's `container_name` | removed, so two desktops from one file don't collide |
| top-level `networks` | replaced by the profile's |
| top-level `name` | replaced; the compose project is the desktop's id |
| relative paths (build contexts, bind mounts, `env_file`, `secrets`, `configs`) | resolved inside the stack's folder; a path outside it is refused |

Services reach each other by service name (`http://web:8080`, `db:5432`). Use `depends_on` on
the desktop service so they start first; healthchecks are waited for.

### Operator stacks: written by a person, referenced by path

A compose file in the workspace, named by a profile's `stack` or `stacks`, or pinned by a skill.
Beyond the rules above, **any compose feature is allowed**: the operator who wrote the file can
already run anything on the host. What the file asks for (`privileged`, `cap_add`, `devices`,
`pid`, `ipc`, `userns_mode`, `security_opt`, `sysctls`, `volumes_from`, `cgroup_parent`) is
reported in `desktop_create`'s result and in the audit log, never hidden.

### Agent stacks: written by an agent, approved by a person

Allowed only where the profile has `agent_stacks:`. The flow is three tool calls:

1. `desktop_stack_propose(profile, name, compose, files)`: checked, stored by content, nothing
   started. Returns `agent:<name>@<hash16>`.
2. `desktop_create(profile, stack=<that reference>)`: **always waits for a person**, whatever the
   profile's `approve:` says. The person sees every file and the hash.
3. On approval, the desktop starts from exactly that content. If any stored file changed after the
   proposal, the create is refused.

**An agent's stack may use only these service settings.** Anything else is refused by name:

| Allowed service keys |
|---|
| `image`, `build`, `command`, `entrypoint`, `environment`, `env_file`, `depends_on`, `healthcheck`, `volumes`, `working_dir`, `user`, `tmpfs`, `labels`, `restart`, `stop_signal`, `stop_grace_period`, `ulimits`, `init`, `read_only`, `shm_size`, `hostname`, `expose`, `stdin_open`, `tty`, `mem_limit`, `cpus`, `secrets`, `configs` |
| Also accepted but replaced by the profile's network: `ports`, `networks`, `container_name` |

**And these rules:**

- **Images:** every service's `image` must be one the profile pins in `agent_stacks.images`,
  written exactly the same (pin by digest: `postgres@sha256:…`).
- **Builds:** `build:` only when `agent_stacks.build: true`. Build keys allowed: `context`,
  `dockerfile`, `dockerfile_inline`, `args`, `target`. The context must be inside the stack.
- **Mounts:** bind mounts only from the stack's own folder, which holds only the files the agent
  proposed. Named volumes must be declared at the top level, as plain volumes (`labels` only).
- **Top level:** only `services`, `volumes`, `networks`, `secrets`, `configs`, `name` and `x-*`.
  `include` is refused. `secrets` and `configs` only as `{file: …}` inside the stack.
- **Files:** up to 64, 1,000,000 bytes in all, relative paths without `..`, written by the server
  as plain (not executable) files. A script that must be executable is copied and `chmod`ed by the
  service's own `command`.
- **Name:** lowercase letters, digits and `-`, starting with a letter, up to 41 characters.

### Checklist for writing an agent stack

An LLM writing a stack for `desktop_stack_propose` should check each of these before calling:

1. There is a service named `desktop` with only `depends_on` and/or `environment`.
2. Every other service uses an image from the profile's `agent_stacks.images`, or `build:` only if
   the profile allows building.
3. No `privileged`, `cap_add`, `devices`, `pid`, `ipc`, `network_mode`, `security_opt`,
   `extends`, `gpus`, `deploy` or other key outside the allowed list.
4. Every bind mount starts with `./` and points at a file or folder passed in `files`.
5. Scripts that must run are copied and made executable by the service's `command`, since stored
   files aren't executable.
6. The app listens on a port the desktop reaches by service name; no `ports:` are needed.
7. Secrets for a throwaway service are fine inline (it never leaves the internal network); real
   credentials never go in a stack.

## Pinning a stack with a skill

A skill's `implementation.arguments` are fixed: the model can't see or change them. Pin a profile
and stack to give an agent exactly one setup:

```yaml
# skills/create-crm-desktop.yaml
apiVersion: swarmkit/v1
kind: Skill
metadata:
  id: create-crm-desktop
  name: Create a CRM desktop
  description: Start a desktop with the CRM and its seeded database.
category: capability
implementation:
  type: mcp_tool
  server: desktops
  tool: desktop_create
  arguments: {profile: crm-desk, stack: stacks/crm/with-mail.yaml}
provenance: {authored_by: human, version: 1.0.0}
```

The stack must still be listed in the profile's `stack` or `stacks`.

## Lifecycle

| Event | What happens to the desktop and its stack |
|---|---|
| `desktop_destroy` | removed, with every stack service, network and volume (`compose down -v`) |
| the time limit | the desktop container stops itself, even with no SwarmKit process alive; the stack's other services are removed by the next desktop server's startup sweep |
| the run completes, fails or is stopped | its desktops are destroyed |
| the run parks waiting for a person | its desktops are kept, with the time limit paused up to `hold_seconds` |
| the desktop server exits | its desktops are removed, except those a person is deciding about |

## Typing a password

Some sites have no API and no connector: only a sign-in page. A desktop can sign in to one without
the model ever seeing the password.

```yaml
credentials:
  ledger-post:
    source: stored          # a person enters it once, from the chat's card
    label: Ledger Post
    config: {hint: The password you sign in to Ledger Post with.}
desktops:
  profiles:
    - id: webmail
      description: Firefox on Ledger Post.
      image: {packages: [firefox-esr]}
      start: [[firefox-esr, --kiosk, "http://ledger-post:8080/login"]]
      stack: {compose: stacks/ledger-post/compose.yaml}
      secrets: [ledger-post]
```

The agent clicks the password field, then calls `desktop_type_secret(desktop_id, credential:
ledger-post)`:

1. **The runtime checks the profile allows it** (`desktop_secret_allowed`). A credential the
   profile doesn't list is refused before anyone is asked.
2. **If nobody has stored it yet,** the run asks for it: the chat shows a card with a password
   field, the same card as for any `stored` credential ([Connections](connections.md#a-key-or-app-password-instead-of-a-sign-in)).
3. **A person approves typing it,** every time, whatever `approve:` says. The card shows the
   desktop's screen, so they see where it will go.
4. **The runtime reads the value at call time** and passes it to the desktop server in the MCP
   request's `_meta` (`swarmkit/secret`), never as an argument. The server types it.

The model, the chat, the audit log and the trace see only the credential's name and
`Typed ledger-post (12 characters).` The screenshot after typing shows the field as the site
masks it.

## Audit events

| Event | Carries |
|---|---|
| `desktop.<action>` (`desktop.create`, `desktop.click`, …) | desktop id, inputs, outcome, screenshots by reference |
| `desktop.create` with a stack | also the stack's file, sha256 and summary |
| `desktop.stack_propose` | the reference, sha256 and findings |
| `desktop.type_secret` | the desktop and the credential's name, never its value |
| `desktop.rejected`, `desktop.run_ended` | what a rejection or the run's end did |
| `desktop.profile_proposed` | an agent's design: its inputs, id, sha256 and what was changed to fit |
| `desktop.profile_approved` | a person's first create from a design, which they approved |
| `desktop.profile_built` | each package's name, installed version and summary; the apt sources; the image |
| `desktop.profile_rejected` | a person refused to create a desktop from a design |
| `desktop.profile_shared`, `desktop.profile_unshared` | the design, who was added or removed, and who did it |
| `desktop.profile_deleted` | the design, who deleted it, and whether as an administrator |
| `desktop.profile_orphaned` | the person removed: which of their designs were kept and for whom, which were deleted, which they were taken off |

## Errors and what to do

Errors are returned to the agent as `ERROR: …` text, word for word as below.

| Error (start of the message) | Why | Fix |
|---|---|---|
| `no desktop profile 'x'; the profiles are: …` | the profile id is wrong | use one of the listed ids |
| `N desktops are running, the workspace's limit (desktops.max_concurrent: N)` | too many desktops | destroy one, or raise `max_concurrent` |
| `profile 'x' doesn't list the stack '…'; its stacks: …` | the stack path isn't in `stack`/`stacks` | list it in the profile, or use a listed one |
| `profile 'x' doesn't take agent-written stacks (no agent_stacks:)` | an agent stack on a profile without `agent_stacks` | add `agent_stacks:` to the profile, or use another profile |
| `this stack can't run as written:` followed by `- service 'web': 'privileged' isn't allowed…` | the agent stack breaks a rule; every reason is listed | fix every listed item and propose again |
| `service 'web': image 'x' isn't one the profile pins (…)` | an unpinned image | use one of the listed images exactly |
| `service 'web': this profile doesn't allow building images` | `build:` without `agent_stacks.build: true` | use a pinned image instead |
| `… bind mount '…' is outside the stack's folder (…)` | a mount from outside the stack (`../`, `/var/run/docker.sock`, `~`) | mount only `./` paths passed in `files` |
| `compose.yaml: the desktop service's image and settings come from the profile; it may only set depends_on and environment, not …` | the desktop service set something else | remove those keys from the desktop service |
| `compose.yaml: has no service 'desktop', the desktop's` | no desktop service | add one (or set the profile's `stack.desktop`) |
| `stack agent:… changed after it was proposed (now …); it won't run.` | a stored file was edited after the proposal | propose again and have the new reference approved |
| `stack agent:… was proposed for profile 'a', not 'b'` | a reference used with another profile | create it with the profile it was proposed for |
| `no proposed stack agent:…; propose it with desktop_stack_propose` | an unknown reference | propose first, use the returned `ref` |
| `file '…': use a relative path inside the stack, without ..` | a bad path in `files` | use paths like `app/index.html` |
| `profile 'x' doesn't allow typing 'y'` | `desktop_type_secret` with a credential the profile's `secrets` doesn't list | add it to the profile's `secrets`, or use another profile |
| `could not start a <profile> desktop: …` | Docker failed (image pull, compose up) | read the rest of the message; nothing was left behind |

## See also

- `swarmkit desktop-server --workspace .`: runs the MCP server.
- `swarmkit desktop-stacks -w . [--show <ref>]`: lists stacks agents proposed, or shows one.
- `swarmkit review show <id>` / `approve` / `reject` / `request-changes`: answers a waiting call.
- Design notes: `design/details/disposable-desktops.md`, `design/details/desktop-stacks.md`.
