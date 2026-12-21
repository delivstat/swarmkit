---
title: Agent-designed desktops
description: The agent works out the desktop a task needs (apps, sites, programs to start) and proposes it as a profile, within a ceiling the operator sets; a person approves it in the chat, and once approved it can be reused. Adds network internet (public hosts only) and wires the dots Operator Dot end to end.
tags: [skills, governance, sandbox, computer-use, networking, dots]
status: draft
---

# Agent-designed desktops

**Scope:** `packages/runtime` (the desktop server, the egress proxy), `packages/schema` (`desktops`),
`reference/apps/dots` (compose, demo workspace, the Operator topology, the chat's approval card)
**Design reference:** §6 (skills), §8.5–§8.7 (governance), §12 (growth through human-approved
authoring), §18 (MCP); `disposable-desktops.md`, `desktop-stacks.md`, `dots-operator.md` §6,
`resumable-approvals.md`
**Issue:** #1271
**Status:** draft

## Goal

In dots, someone says "open the supplier portal and download this month's invoices" or "find three
reviews of this laptop and put them in a spreadsheet". The Operator Dot works out the desktop that
needs: which apps (Firefox, LibreOffice), which sites it must reach, what to start. It proposes
that, the person approves it on a card in the chat, and the Dot gets on with the task. Nobody
writes YAML.

Today that can't happen, for three reasons (#1271):

1. **A desktop is whatever a person wrote.** Its apps, network and approvals come only from a
   `desktops.profiles[]` entry in `workspace.yaml`. `desktop_stack_propose` lets an agent add
   services *around* the desktop, never change the desktop.
2. **Open browsing can't be expressed safely.** `allowlist` is exact host names; `host` is the
   whole host network, LAN included (the NAS, home automation, the router's admin page).
3. **dots isn't wired:** no `operator` topology, no desktop server in its workspace, and serve runs
   in a container that can't start containers.

## Non-goals

- **Agents raising their own limits.** The ceiling is the operator's, written once (by the app, for
  dots); nothing an agent proposes can exceed it, and nothing it proposes skips the person.
- **Arbitrary images.** Agent profiles are apt packages on an operator-listed base, as written
  profiles are today. Anything else is a stack (desktop-stacks.md §3) and stays bounded there.
- **A profile editor in the portal.** The card shows what was proposed; editing is asking the Dot.
- **VMs.** Container backend only, as today.

## 1. The ceiling: `desktops.authoring`

The operator decides once what agents may propose. One block per workspace:

```yaml
desktops:
  max_concurrent: 2
  authoring:
    bases: [debian:bookworm-slim]        # the only base images an agent profile may use
    packages: any                         # or a list: the only apt packages it may install
    network: [deny, allowlist, internet]  # the modes it may choose; host is never offered unless listed
    limits:                               # maxima; a proposal's own limits are clamped to these
      cpus: 2
      memory_mb: 4096
      ttl_seconds: 3600
    approve_at_least: [create, type]      # always in a proposal's approve list, whatever it asks
    secrets: []                           # credentials an agent profile may name for desktop_type_secret
    agent_stacks: { images: [], build: false }   # passed through: what its stacks may run
  profiles: [...]                         # written profiles, unchanged
```

Unset, agents can't propose profiles at all: today's behaviour. **`host` can't be granted to an
agent profile** unless the operator lists it, and even then creating one is approved every time.
A proposal can never remove `create` from approvals, whatever the ceiling says: an agent-designed
desktop always waits for a person before it exists.

## 2. Proposing, approving, reusing

Two new tools on the desktop server, with the same step-wise split desktop-stacks.md §3 gave
stacks (propose is cheap and audited; nothing starts until a person approves):

| Tool | Effect | What it does |
|---|---|---|
| `desktop_profile_propose(name, description, packages, start, network, allow, limits, approve)` | write | Checks the proposal against the ceiling and stores it as a **draft** under `.swarmkit/desktop-profiles/<hash>/`. Returns its id and every reason it was refused, all at once (as stacks do). Starts nothing. |
| `desktop_profile_show(id)` | read | The stored draft, its hash and its status. |

`desktop_create(profile="agent:<id>")` then creates a desktop from it. The first time, that call
waits for a person (the `create` approval is forced). The card shows the whole profile in plain
words: the apps, every site it may reach (or "any public website"), what starts, its time and
memory, which actions will ask first. Approving it marks the draft **approved**: later creates
from the same id follow its own `approve:` list like any written profile. Rejecting it with a
comment goes back to the agent (resumable-approvals.md), which can propose again.

**Content-addressed, so approval can't drift.** The id is the hash of the normalised proposal. A
changed proposal is a new id and a new approval; an approved id can't be edited in place.

**Reuse is growth through authoring (§12).** An approved profile is listed by `desktop_profiles`
alongside written ones, marked as agent-designed, so the next "do it again" reuses it without a
new approval. Promoting one into `workspace.yaml` stays a person's edit (`topologies:modify`), as
the design requires; an operator can delete one with `swarmkit desktop profiles rm`.

Audit: `desktop.profile_proposed`, `desktop.profile_approved`, `desktop.profile_rejected`, each with
the id and hash, plus the existing `desktop.create` carrying the profile id.

## 3. `network: internet`

Any public host, nothing private. Through the existing egress proxy, switched from tinyproxy to
**squid**, which filters on the *resolved destination address* rather than the name:

- refused: loopback, RFC 1918, link-local (including cloud metadata `169.254.169.254`), CGNAT
  `100.64/10`, unique-local and link-local IPv6, and the Docker networks the host has;
- ports 80 and 443 only;
- the proxy resolves and connects itself, so a name that resolves to a private address
  (DNS rebinding) is refused at connect time, not just when first looked up.

`allowlist` keeps its current exact-match meaning on the same proxy. Written profiles may use
`internet` too. It's the default an agent proposes for "browse the web"; a narrower `allowlist` is
preferred when the task names its sites, and the agent is prompted to say why it needs more.

## 4. dots: the Operator Dot, end to end

- **Topology** `reference/apps/dots/demo-workspace/topologies/operator.yaml`: the desktop pack
  (profiles, propose, show, create, screenshot, click, type, key, scroll, destroy, stack tools).
  Its prompt: work out the desktop the task needs, propose the narrowest one, explain it in a
  sentence, then do the task step by step.
- **Workspace:** the `desktops` MCP server (`swarmkit desktop-server`), `desktops.authoring` with Debian, any packages,
  `[deny, allowlist, internet]`, 2 CPUs / 4 GB / 1 hour, `approve_at_least: [create, type]`.
  No written profiles needed.
- **serve can start containers.** An opt-in `docker-compose.desktops.yml` override:
  - mounts `/var/run/docker.sock` and adds the docker CLI to serve's image (root-equivalent on the
    host; that's why it's opt-in, and the README says so plainly);
  - keeps the workspace at the **same path on the host and in the container**
    (`${DOTS_WORKSPACE_DIR:-/srv/dots/workspace}` mounted at that same path, instead of a named
    volume), so the bind mounts in agent stacks resolve on the host's Docker. Without it a stack's
    `./data` would point at a path that exists only inside serve's container.
- **The card:** the chat's approval card gets a profile view (apps, sites, limits, what asks
  first) for `desktop_create` with an `agent:` profile. It's in the desktop panel's flow, so on a
  phone it's on the sheet that opens itself.

## API shape

- Schema: `desktops.authoring` (above); `desktop_profile.network` gains `internet`.
- Tools: `desktop_profile_propose`, `desktop_profile_show`; `desktop_create` accepts `agent:<id>`;
  `desktop_profiles` lists approved agent profiles with `"source": "agent"`.
- CLI: `swarmkit desktop profiles [ls|show|rm]`.
- Audit: the three `desktop.profile_*` events.

## Slices

1. **`network: internet`**: squid egress with the address filter; written profiles can use it.
2. **Agent-designed profiles**: `desktops.authoring`, propose/show, `agent:<id>` on create with
   the forced approval, reuse, CLI, audit.
3. **dots wiring**: the compose override, the Operator topology and workspace ceiling, the
   profile card in the chat.
4. **Docs and demo**: a guide ("Let an agent design its desktop"), the reference, `llms.txt`,
   the swarmkit-skills desktops entry, a recording.

## Test plan

- **internet:** a desktop reaches a public site; it's refused for `127.0.0.1`, `10.x`, `192.168.x`,
  `169.254.169.254`, a Docker bridge address, and a test name resolving to a private address;
  ports other than 80/443 are refused. Real Docker, gated like the existing e2e desktop tests.
- **ceiling:** every field out of bounds is refused with its reason, all at once; limits are
  clamped; `create` can't be dropped; `host` is refused unless listed; no `authoring` block means
  propose is refused.
- **approval:** a first create from a draft parks and shows the profile; approve marks it approved
  and a second create doesn't ask; reject returns the comment; an edited proposal is a new id.
- **dots:** a browser flow: "open example.com and tell me its heading" → proposal card →
  approve → desktop panel shows Firefox on the page → answer, then a reuse with no new card.

## Demo plan

A recording in dots on the live compose stack: the person asks for a task on a public site, the
Operator proposes "Firefox, any public website, 1 hour", the card is approved, the desktop does
the task, and a follow-up request reuses the profile. A second clip: a proposal asking for `host`
is refused with its reason.

## Open questions

1. **Package mirrors.** Building an agent profile runs `apt-get` with network at build time, not
   under the profile's own network mode. Fine for Debian's mirrors; should the ceiling also limit
   build-time sources?
2. **Who may approve.** In dots today the owner approves everything. With multiple people
   (connect-in-chat slice 5), should approving an agent profile need `approvals:resolve` *and* an
   admin role, since it grants a new capability?
3. **Expiry.** Should an approved agent profile expire (say 30 days unused), so reuse stays a
   recent decision?
