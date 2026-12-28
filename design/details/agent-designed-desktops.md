---
title: Agent-designed desktops
description: The agent works out the desktop a task needs (apps, sites, programs to start) and proposes it as a profile, within a ceiling the operator sets; only the person creating the desktop approves it, the profile is theirs and can be shared. Adds network internet (public hosts only) and wires the dots Operator Dot end to end.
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
**Status:** slices 1–4 built (#1273–#1275, #1278, and the dots wiring); slice 5 (guide and recording) next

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
    network: [deny, allowlist, internet]  # the modes it may choose; host is never offered unless listed
    limits:                               # maxima; a proposal's own limits are clamped to these
      cpus: 2
      memory_mb: 4096
      ttl_seconds: 3600
    approve_at_least: [type]              # always in a proposal's approve list, whatever it asks
    secrets: []                           # credentials an agent profile may name for desktop_type_secret
    agent_stacks: { images: [], build: false }   # passed through: what its stacks may run
  profiles: [...]                         # written profiles, unchanged
```

Unset, agents can't propose profiles at all: today's behaviour. **Packages aren't limited**: a
proposal may install any apt package. Instead every package is shown to the person before the
desktop exists and audited with its installed version (§2). **`host` can't be granted to an
agent profile** unless the operator lists it, and even then creating one is approved every time.
Creating a desktop isn't in `approve_at_least`: it's handled by its own rule, which the ceiling
can't change. The first create from a design by each person waits for that person (§2); after
that, the design's `approve:` list applies. As built, `approve_at_least` takes `click`, `type`,
`key`, `scroll` and `destroy`.

## 2. Proposing, approving, owning, sharing

Two new tools on the desktop server, with the same step-wise split desktop-stacks.md §3 gave
stacks (propose is cheap and audited; nothing starts until a person approves):

| Tool | Effect | What it does |
|---|---|---|
| `desktop_profile_propose(name, description, packages, start, network, allow, limits, approve)` | write | Checks the proposal against the ceiling and stores it as a **draft** owned by the person the run acts for. Returns its id and every reason it was refused, all at once (as stacks do). Starts nothing. |
| `desktop_profile_show(id)` | read | The draft or profile, its content hash, owner and status, if the caller may see it. |

### Approval: only the person creating the desktop

`desktop_create(profile="agent:<id>")` creates a desktop from it. A draft's first create waits for
approval (forced; the ceiling can't remove it), and **only the person the run acts for may
answer it**: the person who asked for the desktop. Nobody else can approve it on their behalf,
an administrator included; `approvals:resolve` alone isn't enough. (An administrator can still
stop the run.) The review item carries its owner, and resolving it checks the resolver is that
owner, on every path: the chat card, `swarmkit review`, the portal's Gates page.

The card shows the whole profile in plain words: **every package it will install**, every site
it may reach (or "any public website"), what starts, its time and memory, and which actions will
ask first. Approved, the draft becomes the owner's **profile**: later creates follow its own
`approve:` list like a written profile. Rejected with a comment, the comment goes back to the
agent (resumable-approvals.md), which can propose again.

**Content-addressed, so approval can't drift.** A profile records the hash of its normalised
content. A changed proposal is a new draft and a new approval; an approved profile can't be
edited in place.

### Packages: unlimited, so shown and audited

Building an agent profile runs `apt-get` against Debian's mirrors at build time, whatever the
profile's own network mode. Nothing limits which packages, but nothing is hidden:

- the approval card lists every package by name, with Debian's one-line description;
- after the build, `desktop.profile_built` records each package's **installed version**, the apt
  sources used and the image digest, and the profile page shows the same list.

### Ownership and sharing

**A profile belongs to the person who created it.** It's private: other people don't see it in
`desktop_profiles`, can't show it and can't create from it. The owner can **share** it with
named people (or everyone in the workspace) and unshare it later:

- a person it's shared with sees it marked "shared by <owner>" and can create desktops from it;
- they can't change, share on or delete it;
- **the first time they create from it, they approve it themselves**, on the same card: the person
  creating the desktop is always the one who approves it. After that it follows its `approve:`
  list for them too.

A **live desktop** stays with the run that created it, as today: other people's runs can't
operate it. Sharing is about the design, not someone's running session.

**No expiry.** An approved profile stays until its owner deletes it. Reuse is growth through
authoring (§12): the next "do it again" picks the owner's profile without a new approval.
Promoting one into `workspace.yaml` stays a person's edit (`topologies:modify`).

### Where people see their profiles

A **Desktops** page in dots, and the same through the API and CLI (CLI ↔ portal parity):

- **Mine** and **Shared with me**, each profile with its packages and installed versions, sites,
  limits, which actions ask first, when it was approved, who it's shared with, and the desktops
  created from it (who, when, which run);
- the owner's actions: **Share**, **Unshare**, **Delete**.

Audit: `desktop.profile_proposed`, `desktop.profile_approved`, `desktop.profile_rejected`,
`desktop.profile_built`, `desktop.profile_shared`, `desktop.profile_unshared`,
`desktop.profile_deleted`, `desktop.profile_orphaned`, each with the id, content hash and the acting person, plus the
existing `desktop.create` carrying the profile id and its creator.

## 3. `network: internet`

Any public host, nothing private. Through the egress layer's same shape (an internal network whose
only way out is a proxy), with **squid** as the proxy, which filters on the *resolved destination
address* rather than the name:

- refused: loopback, RFC 1918, link-local (including cloud metadata `169.254.169.254`), CGNAT
  `100.64/10`, unique-local and link-local IPv6, and the Docker networks the host has;
- ports 80 and 443 only;
- the proxy resolves and connects itself, so a name that resolves to a private address
  (DNS rebinding) is refused at connect time, not just when first looked up.

`allowlist` keeps tinyproxy and its exact-match meaning, unchanged, since the executor sandbox
uses it too. Written profiles may use
`internet` too. It's the default an agent proposes for "browse the web"; a narrower `allowlist` is
preferred when the task names its sites, and the agent is prompted to say why it needs more.

## 4. dots: the Operator Dot, end to end

- **Topology** `reference/apps/dots/demo-workspace/topologies/operator.yaml`: the desktop pack
  (profiles, propose, show, create, screenshot, click, type, key, scroll, destroy, stack tools).
  Its prompt: work out the desktop the task needs, propose the narrowest one, explain it in a
  sentence, then do the task step by step.
- **Workspace:** the `desktops` MCP server (`swarmkit desktop-server`), `desktops.authoring` with Debian, any packages,
  `[deny, allowlist, internet]`, 2 CPUs / 4 GB / 1 hour, `approve_at_least: [type]`.
  No written profiles needed.
- **serve can start containers.** An opt-in `docker-compose.desktops.yml` override:
  - mounts `/var/run/docker.sock` and adds the docker CLI to serve's image (root-equivalent on the
    host; that's why it's opt-in, and the README says so plainly);
  - keeps the workspace at the **same path on the host and in the container**
    (`${DOTS_WORKSPACE_DIR:-/srv/dots/workspace}` mounted at that same path, instead of a named
    volume), so the bind mounts in agent stacks resolve on the host's Docker. Without it a stack's
    `./data` would point at a path that exists only inside serve's container.

  As built (slice 4), the override keeps the named `dots-workspace` volume. Agent-designed
  profiles have no files or mounts (the egress proxy's config is copied in with `docker cp`, #1278),
  so only agent *stacks* need the same path, and moving the live workspace off its volume would
  have been a data migration for a feature dots doesn't use yet. The README says stacks aren't
  covered by the override.
- **The card:** the chat's approval card gets a profile view (every package, sites, limits, what
  asks first) for `desktop_create` with an `agent:` profile. It's in the desktop panel's flow, so
  on a phone it's on the sheet that opens itself.
  As built, the card needed no new view: the desktop server's approval details already return the
  design's text (`desktop_profile_show`), which the card shows under "The desktop it designed".
- **The Desktops page** (§2), in the sidebar under Connections.
- **Per person:** ownership needs to know who each person is, which connect-in-chat slice 5 gave
  dots (dots-signed tokens, one identity per person).

## API shape

- Schema: `desktops.authoring` (above); `desktop_profile.network` gains `internet`.
- Tools: `desktop_profile_propose`, `desktop_profile_show`; `desktop_create` accepts `agent:<id>`;
  `desktop_profiles` adds the caller's own and shared agent profiles with `"source": "agent"`.
- HTTP (all scoped to the caller):
  - `GET /api/desktop-profiles` (`?scope=mine|shared`), `GET /api/desktop-profiles/{id}`;
  - `POST /api/desktop-profiles/{id}/share` `{"people": [...]}` or `{"everyone": true}`,
    `DELETE /api/desktop-profiles/{id}/share/{person}`;
  - `DELETE /api/desktop-profiles/{id}` (owner only).
- CLI: `swarmkit desktop profiles ls|show|rm|remove-person`. As built (slice 3), the CLI is the
  administrator's: a local CLI's only identity is the OS user, and whoever is at that prompt can read
  the workspace's files anyway. Sharing and unsharing are the owner's own acts, done as them
  through serve, so they aren't CLI commands.
- Removing a person is an administrator's action (`POST /api/desktop-profiles/people/{person}/remove`,
  `swarmkit desktop profiles remove-person`): SwarmKit can't see someone leave the identity provider.
- Review items gain an `owner`; resolving an owned item checks the resolver is its owner.
- Audit: the eight `desktop.profile_*` events.

## Slices

1. **`network: internet`**: squid egress with the address filter; written profiles can use it.
2. **Agent-designed profiles**: `desktops.authoring`, propose/show, `agent:<id>` on create with
   the forced approval answerable only by its owner, package audit, reuse, audit events.
3. **Ownership and sharing**: per-person profiles, share/unshare, the HTTP routes and CLI.
4. **dots wiring**: the compose override, the Operator topology and workspace ceiling, the
   profile card in the chat, the Desktops page.
5. **Docs and demo**: a guide ("Let an agent design its desktop"), the reference, `llms.txt`,
   the swarmkit-skills desktops entry, a recording.

## Test plan

- **internet:** a desktop reaches a public site; it's refused for `127.0.0.1`, `10.x`, `192.168.x`,
  `169.254.169.254`, a Docker bridge address, and a test name resolving to a private address;
  ports other than 80/443 are refused. Real Docker, gated like the existing e2e desktop tests.
- **ceiling:** every field out of bounds is refused with its reason, all at once; limits are
  clamped; `create` can't be dropped; `host` is refused unless listed; no `authoring` block means
  propose is refused.
- **approval:** a first create from a draft parks and shows the profile with every package;
  approve marks it approved and a second create doesn't ask; reject returns the comment; an edited
  proposal is a new draft. **Someone other than the owner can't approve it** (chat, CLI, Gates
  page), an administrator included.
- **packages:** any package is accepted; `desktop.profile_built` lists each with its installed
  version, the apt sources and the image digest.
- **ownership:** another person can't list, show or create from a private profile; once shared
  they can, and their first create waits for *their* approval; unsharing removes it; only the
  owner can share, unshare or delete. Removing the owner keeps a shared profile usable by the
  people it was shared with (marked "owner removed", not shareable), and deletes an unshared one.
- **dots:** a browser flow: "open example.com and tell me its heading" → proposal card →
  approve → desktop panel shows Firefox on the page → answer, then a reuse with no new card; the
  Desktops page shows the profile with its packages and versions; share it with a second person,
  who sees it under Shared with me and approves their own first use.

## Demo plan

A recording in dots on the live compose stack: the person asks for a task on a public site, the
Operator proposes "Firefox, any public website, 1 hour", the card is approved, the desktop does
the task, and a follow-up request reuses the profile. A second clip: a proposal asking for `host`
is refused with its reason.

## Decisions

Taken on review (#1272):

1. **Packages aren't limited.** Every package is shown before the desktop exists and audited with
   its installed version.
2. **Profiles don't expire.** People see theirs on the Desktops page and delete them there.
3. **Only the person creating the desktop approves it.** Not an administrator, not another
   holder of `approvals:resolve`.
4. **A profile belongs to its creator** and is private until they share it; someone it's shared
   with approves their own first use.
5. **A removed person's profiles stay with the people they were shared with.** When someone is
   removed from the workspace:
   - a profile they shared stays shared with the same people, marked "owner removed"; each of them
     can keep creating desktops from it (approving their own first use, as before) and can remove
     it from their own list;
   - nobody can share it further or change it, and the last person it's shared with removing it
     deletes it; an administrator can delete it outright;
   - a profile they never shared is deleted with them.
   `desktop.profile_orphaned` records which profiles were kept and for whom.
