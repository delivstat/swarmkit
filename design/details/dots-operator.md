---
title: "An Operator Dot: governed desktop tasks from chat"
description: Ask for a task in the dots chat app and a desktop panel opens beside the conversation, showing a sandboxed desktop doing it; approve its gated steps and stop it there, in one flow. Needs the AG-UI v2 subset (tool-call events, interrupt and resume) built on resumable approvals.
tags: [dots, ag-ui, desktops, approvals, design]
status: draft
---

# An Operator Dot: governed desktop tasks from chat

**Status:** design, for review. **Issue:** #1199. **Bug found while designing:** #1198.
**Builds on:** `design/details/ag-ui-protocol.md` (#1016, whose v2 events this builds),
`design/details/dots-app.md` (#1018), `design/details/disposable-desktops.md`,
`design/details/desktop-stacks.md`, `design/details/resumable-approvals.md`.

## Goal

In `reference/apps/dots`, a person types "renew the vendor licence on the portal" to an
**Operator** Dot and:

1. **watches the work without leaving the chat:** when the run creates a desktop, a desktop panel
   opens beside the conversation in the same window, and its screen updates with every action;
2. **approves the steps that need it, in the same place:** a gated call (a desktop profile's
   `approve:` action, a desktop with network, an agent-written stack) arrives as an approval card
   with Approve, Reject and Request changes, showing everything the reviewer would see on the
   portal's Gates page;
3. **can stop it at any time,** which ends the run and destroys its desktops;
4. **can ask first and act later:** a **Guide** variant of the Dot can look and explain but has
   no action tools, so it can't click.

**One flow, no second place to go.** The person never opens another tab or page. They ask in the
chat; the desktop appears next to it when the agent creates one; approvals and Stop are on that
panel; the panel says when the desktop is gone. This works for **any** Dot whose run uses a
desktop, not only the Operator.

This is the governed counterpart to Skydive, Freefall and AgentOne. Those drive the user's own
machine quickly, with the user watching. The Operator Dot drives a throwaway sandbox, and every
step is policy-checked, audited and, where the profile says so, approved by a person. It will be
slower per step, by design.

## Non-goals

- **Not the user's own machine.** Desktops stay disposable sandboxes. Driving the user's real
  computer (for example through Freefall's MCP server) is a separate, later decision: it needs a
  different trust model and `strict` by default.
- **Not voice.** dots v1 excludes voice (dots-app.md); this doesn't change that.
- **Not a live video stream.** Screenshots per action, as the agent sees them. A VNC-style live
  view is possible later; it isn't needed to follow or approve the work.
- **Not new governance.** Approvals are the existing review items and resumable approvals.
  AG-UI is one more surface over them (CLAUDE.md invariant 9: the same services, never a second
  path).
- **Not a new runtime primitive for Dots.** A Dot stays a frontend grouping in
  `dots.config.ts`.

## What exists, and what's missing

| Needed | Exists | Missing |
|---|---|---|
| Stream a run to the chat | `POST /api/ag-ui/run`, text deltas from the job's progress lines (`_routes_ag_ui.py`) | tool-call events; the v1 docstring defers them to v2 |
| Screenshots of each action | `desktop.<action>` audit events carry `screenshots: [{ref, sha256, bytes, media_type}]`; `GET /artifacts/{ref}` returns the image as base64 | a way for the AG-UI stream to point at them |
| Know which tool ran | `skill.executed` events: `skill_id`, `inputs`, `outputs.result` (first 1,000 chars), decision, duration; all carry `run_id`, and `GET /events?run_id=` reads them in order | the same, as AG-UI events |
| A run waiting for a person | resumable approvals: a strict call parks its job (`deferred`), records `<provider>.approval_parked`, and leaves a review item; answering it over HTTP resumes the job (`_routes_review.py:376`) | AG-UI's interrupt outcome and resume, designed in #1016 and never built |
| Stop | `POST /jobs/{id}/stop`; desktops end with their run (#1173) | a button |
| A stream that ends | ends on `completed`/`failed` | **hangs forever** on `stopped`, `deferred`, `interrupted` (#1198) |
| dots approvals pane | a placeholder (`space-view.tsx`: "Follow-up PR") | approval cards |

## Design

Everything below uses AG-UI's own event shapes as of `@ag-ui/core` 1.0.1 (the version dots
installs), so any AG-UI client gets screenshots and approvals without SwarmKit-specific code. Where
#1016 designed something different (its own interrupt shape and a `/resume` endpoint), the
spec has since standardised it, and this follows the spec.

### 1. Tool calls and screenshots, from the audit log

**The job id on the wire.** AG-UI's `runId` is the client's (`body.runId`), so it isn't always
the serve job's id, and stop and reattach need the job. `RUN_STARTED` carries it in
`metadata.jobId`, next to the existing `metadata.topology`; interrupts carry it in their
`metadata`.

`_translate` already polls the job. In the same loop, it reads the run's audit events in order
(the query `GET /events?run_id=<job id>` serves; `run_id == job_id` for serve runs) and emits,
per `skill.executed`:

```text
TOOL_CALL_START   {toolCallId, toolCallName: <skill_id>, parentMessageId}
TOOL_CALL_ARGS    {toolCallId, delta: <inputs as JSON>}
TOOL_CALL_END     {toolCallId}
TOOL_CALL_RESULT  {messageId, toolCallId, role: "tool", content: [...]}
```

`content` is a list of AG-UI content parts: a `text` part with `outputs.result`, and, for a
desktop action, an `image` part per screenshot from the matching `desktop.<action>` event:

```json
{"type": "image",
 "source": {"type": "url", "value": "/api/artifacts/raw/<run>/desktop-screenshots/<sha>.png",
            "mimeType": "image/png"},
 "metadata": {"sha256": "…", "desktopId": "desk-6fe12566"}}
```

- **A URL, never inline data.** A screenshot is 50–300 KB; a long task inline would make a stream
  of megabytes that every reconnect replays. AG-UI's `data` source exists, but the `url` source
  is the right one here.
- **A small raw route.** `GET /artifacts/{ref}` returns JSON with base64 content, which an
  `<img src>` can't use. `GET /api/artifacts/raw/{ref}` returns the decoded bytes with the stored
  media type, under the same auth and the same store lookup. It is a read of the same artifact,
  not a second store.
- **Pairing.** The desktop event and `skill.executed` are recorded by the same call. For a
  tool backed by the desktop server, the translator holds that call's `TOOL_CALL_RESULT` until
  its `desktop.<action>` event is read, or until the next `skill.executed` arrives (then it emits
  text only). A screenshot with no matching call is dropped from the stream; it's still in the
  audit log and on `GET /events`.

**Why read the audit log rather than a new in-process event bus:** it's already the ordered,
durable record that the Gates page and `GET /events` use. Reading it keeps AG-UI a view over the
same facts (invariant 9), survives a reconnect (a cursor, not memory), and needs no change to the
tool loop. The cost is one poll interval (0.3 s), small next to a model call.

### 2. Interrupts and resume, on resumable approvals

When the job parks (`deferred`) on strict calls, `_translate` ends the stream with AG-UI's
interrupt outcome, one interrupt per pending review item of the job (each item carries its
`run_id`):

```json
{"type": "RUN_FINISHED", "threadId": "…", "runId": "…",
 "outcome": {"type": "interrupt", "interrupts": [{
   "id": "mcp-4c76",
   "reason": "tool_approval",
   "message": "agent 'operator' wants to call desktops:desktop_create (permission: strict)",
   "toolCallId": "<the call's toolCallId, when it was emitted>",
   "responseSchema": {"type": "object", "required": ["action"], "properties": {
     "action": {"enum": ["approve", "reject", "request_changes"]},
     "comment": {"type": "string"}}},
   "expiresAt": "<when the desktop's hold ends, if a desktop is held>",
   "metadata": {"jobId": "…", "tool": "desktop_create", "server": "desktops",
                "desktopId": "<the call's desktop_id argument; absent for desktop_create>",
                "arguments": {"profile": "order-desk", "stack": "agent:order-desk@f815…"},
                "details": "<the stack in full: hash, findings, every file>"}}]}}
```

`message` and `metadata.details` are what the Gates page shows, so an agent-written stack shows
"What it will run" in full.

**Resume is a new run, as AG-UI defines it.** The client sends `POST /api/ag-ui/run` again with
`resume: [{interruptId, status, payload}]`. When `resume` is present, the route doesn't start a
new job:

1. It answers each review item **through the same function the review routes use**, so the
   resolver identity is recorded (#1177), and the job resumes exactly as it does after an answer
   on the CLI or the Gates page.
   - `status: "resolved"` with `payload.action`: approve, reject, or request changes. Request
     changes requires `payload.comment`, as everywhere else.
   - `status: "cancelled"`: a rejection with the reason "cancelled from the chat".
2. It streams the resumed job under the new `runId`, with the same `metadata.jobId`.

**Refused with 409:** interrupts from two different jobs in one request, or an item someone
already answered elsewhere. In the second case the job has resumed on its own, and the response
says so; the client reattaches (§4).

### 3. The other ways a run ends (#1198)

| Job state | Stream ends with |
|---|---|
| `completed` | `RUN_FINISHED{outcome: success}` (today) |
| `failed` | `RUN_ERROR` (today) |
| `stopped` | `RUN_FINISHED{outcome: cancelled}` |
| `deferred` on strict calls | `RUN_FINISHED{outcome: interrupt}` (§2) |
| `deferred` with no review item (a funnel gate) | `RUN_ERROR{code: "deferred"}` with the job id, until those interrupts are designed |
| `interrupted` (serve restarted mid-run) | `RUN_ERROR{code: "interrupted"}` |

**Stop needs no new endpoint.** dots calls the existing `POST /jobs/{id}/stop` through its proxy
with `metadata.jobId`. The run ends, its desktops are destroyed (#1173), and the open stream ends
`cancelled`.

### 4. Reattach

A dots tab can close mid-task, or while an approval waits for hours (desktops hold up to
`hold_seconds`). `POST /api/ag-ui/run/attach {threadId, runId, jobId}` streams an existing job the
way `/run` streams a new one: `RUN_STARTED`, then the tool calls replayed from the audit log, then
the job followed to its end or its interrupt. This is a SwarmKit extension; AG-UI has no
reattach yet.

**Not by `threadId`.** `POST /api/ag-ui/run` starts a new job every time, and CopilotKit sends the
same `threadId` for every message in a conversation. Reattaching whenever a thread had a live job
would turn the user's next message into a replay of the last run. Reattach is explicit, by job
id, which dots keeps per chat.

### 5. dots: the desktop panel, inside the chat

The desktop is part of the conversation, not a place the person has to go.

```text
┌───────────────────────────────┬──────────────────────────────────────────┐
│ chat                          │ desktop panel        desk-6fe12566  ● live│
│                               │ ┌──────────────────────────────────────┐ │
│ you: mark 7193 shipped with   │ │                                      │ │
│      tracking 1Z999…          │ │      the latest screenshot,          │ │
│                               │ │      with a marker where the agent   │ │
│ operator: proposing a stack…  │ │      last clicked                    │ │
│  ▸ desktop_stack_propose  ✓   │ │                                      │ │
│  ▸ desktop_create  ⏸ waiting  │ └──────────────────────────────────────┘ │
│    for your approval →        │ [◀ filmstrip of earlier steps ▶]         │
│                               │ ┌ Approval: desktop_create ────────────┐ │
│                               │ │ What it will run: compose.yaml …     │ │
│                               │ │ [Approve] [Reject] [Request changes] │ │
│ [message…]          [Stop]    │ └──────────────────────────────────────┘ │
└───────────────────────────────┴──────────────────────────────────────────┘
```

- **It opens by itself.** The first `TOOL_CALL_RESULT` with an `image` part whose
  `metadata.desktopId` is new opens the panel, keyed by that desktop. Several desktops in one run
  are tabs in the panel. Nothing opens for a run that never uses a desktop.
- **It follows the work.** Each new screenshot replaces the large view; earlier ones go to a
  filmstrip, each with the action that produced it (`desktop_click (1042, 438)`) and a marker
  where it clicked. Clicking a filmstrip frame shows it large, without stopping anything.
- **Approvals happen there.** An interrupt about a desktop shows its approval card in the panel.
  The interrupt's `metadata.desktopId` says which: the call's `desktop_id` argument, or, for a
  `desktop_create` that hasn't made one yet, the panel opens for it in a "starting" state. Server
  ids are workspace-chosen, so the match is on the tool, not the server's name. The card sits
  under the screen it's about, so the person approves while looking at what the click will hit.
  The chat shows a
  one-line pointer ("waiting for your approval"). An interrupt that isn't about a desktop shows
  its card inline in the chat. The buttons come from the interrupt's `responseSchema`; answering
  sends the `resume` run, and both the chat and the panel carry on.
- **Stop is always one click away,** in the panel header and the composer, while a run is
  active.
- **It says when the desktop is gone.** After `desktop_destroy`, or when the run ends (desktops
  end with their run, #1173), the panel shows "desktop ended" over the last screenshot and keeps
  the filmstrip, so the person can review what happened. It closes when they close it or start a
  new task.
- **It survives a closed tab.** dots keeps the job id per chat; reopening the chat reattaches
  (§4) and rebuilds the panel from the replayed tool calls.
- **Narrow screens.** Below a width threshold the panel becomes a sheet over the chat with a
  toggle in the header; the flow is the same.
- **The chat stays readable.** Tool calls are compact rows in the chat (tool, short arguments,
  result) without images; the images live in the panel. A tool call that isn't a desktop action
  shows its result inline as today.
- **Spaces.** The Space view's "Pending approvals" placeholder lists every pending interrupt in
  the Space with the same card; answering there is the same `resume`.
- **The event decoder** (`lib/ag-ui-client.ts`) learns the new event types and the content-part
  list; unknown event types and part types are ignored, not fatal.

**What the panel isn't:** a separate desktops page. An operator's overview of every running
desktop across the workspace (whichever door started the run: chat, CLI, a trigger) would fit
the portal, as its own design later. It isn't part of this flow.

### 6. The Operator Dot and its Guide variant

Two entries in `BUILT_IN_DOTS`, both on dots' `demo-workspace`:

| Dot | Topology | Skills | Can act |
|---|---|---|---|
| Operator | `operator` | `pack:desktops` (reads), create, click, type, key, scroll, destroy, stack-propose | yes, with profiles' `approve:` lists |
| Guide | `operator-guide` | `pack:desktops` only (profiles, list, screenshot, stack-show) | no: it can't hold an action tool |

**Guide is a grant, not a mode.** Freefall's Guide mode is a setting the app honours. Here it
falls out of skills being the only capability: a topology without action skills can't click,
whatever its prompt says. It still needs a desktop to look at, so a person (or the Operator)
creates one; the Guide explains what it sees and where it would click.

The demo workspace gets two profiles: the order desk from `examples/desktop-order-desk`
(`agent_stacks` with `busybox:1.36`), and a plain Firefox profile with `network: allowlist` for
a public site, which waits for approval to create.

## API shape

| Surface | Change |
|---|---|
| `POST /api/ag-ui/run` | emits `TOOL_CALL_*` with image parts, `RUN_FINISHED` with `interrupt` or `cancelled`, `RUN_STARTED.metadata.jobId`; ends on every state (§3, #1198); with `resume`, answers interrupts and streams the resumed job instead of starting one |
| `POST /api/ag-ui/run/attach` | new (SwarmKit extension): streams an existing job by `jobId`, replaying its tool calls first |
| `GET /api/artifacts/raw/{ref}` | new: an artifact's decoded bytes with its media type, for `<img src>` |
| Runtime, schema | no new audit events, no schema change |
| dots | event decoder, the desktop panel (screen, filmstrip, approvals, Stop, reattach), compact tool-call rows, approval cards in the chat and Space, two Dots, demo-workspace profiles |
| Docs | `docs/notes/ag-ui-integration.md` (now emitted: tool calls, interrupts, cancelled), a dots guide section, the desktops guide links it |

## Slices

1. **This note.**
2. **Fix #1198:** the stream ends on every job state (§3's table, except the interrupt, which
   lands in slice 4 and until then ends `RUN_ERROR{code: "deferred"}`). Small; lands first.
3. **Tool calls and screenshots** (§1): `TOOL_CALL_*`, image parts, `metadata.jobId`, the raw
   artifact route, and **reattach** (§4).
4. **Interrupts and resume** (§2): the interrupt outcome and `resume` on `/run`.
5. **dots:** decoder, the desktop panel, approval cards, Stop, the Space pane (§5). Starts by
   upgrading CopilotKit (1.77.0 → 1.93.0) and `@ag-ui/client` (1.0.1 → 1.0.5) **together**:
   CopilotKit pins `@ag-ui/*` exactly (1.77.0 ships 1.0.1, 1.93.0 ships 1.0.5), so bumping one
   alone loads two copies of the protocol. The protocol didn't change between 1.0.1 and 1.0.5
   (`@ag-ui/core`'s `schemas.js` is byte-identical; the client dropped one null check; 1.0.4 made
   `zod` a required peer). The runtime's events from slices 2–4 validate against 1.0.5's schemas
   and pass its `verifyEvents`.
6. **The Operator and Guide Dots,** demo-workspace profiles, a recording, docs (§6).

Slices 2–4 are runtime changes with a version bump each. Slices 5–6 are dots only.

## Test plan

- **#1198:** one test per state (`stopped`, `deferred`, `interrupted`): the stream ends as §3's
  table says, within a poll interval. Each fails on main (the stream never ends).
- **Tool calls:** a run with two scripted tool calls emits two `TOOL_CALL_START…RESULT`
  sequences in order, with the inputs from the audit log; a desktop action's result carries an
  `image` part whose URL returns the stored PNG from the raw route.
- **Interrupt:** a run that parks on a strict call ends with `RUN_FINISHED{interrupt}` carrying
  the review item's id, message, `responseSchema` and `metadata.details`; a `/run` with
  `resume: [{status: resolved, payload: {action: approve}}]` runs the call and streams to
  `RUN_FINISHED{success}` without starting a second job; reject, request-changes and `cancelled`
  deliver their text to the agent as the CLI's do. Resolver identity is the session identity.
- **The same path:** a test asserting `resume` answers through the review routes' function
  (`test_service_layer_boundary.py` style), so the AG-UI door can't drift from the CLI and
  portal.
- **Reattach:** `/attach` on a live job replays its earlier tool calls in order and follows it,
  without starting a second job; `/run` on the same `threadId` still starts a new job.
- **Stop:** a stop mid-run ends the stream with `stopped` and leaves no desktop containers
  (real-Docker, `SWARMKIT_E2E`).
- **dots:** vitest for the event decoder (every new event type and content part; unknown ones
  ignored); the panel opening on the first desktop image and not otherwise; a second desktop
  becoming a tab; an approval about a desktop rendering in the panel and others in the chat; the
  "desktop ended" state after `desktop_destroy` and after `RUN_FINISHED`; rebuilding the panel
  from a reattach replay; the click marker's placement.
- **One flow, end to end:** a Playwright run against dots and a real serve (scripted model, real
  Docker): ask, the panel opens, approve in the panel, the screen updates, Stop; the browser never
  changes page.
- **AG-UI conformance:** every emitted event, and `RunAgentInput` with `resume`, validates against
  `@ag-ui/core` 1.0.1's zod schemas in a test, since CopilotKit
  drops events that don't (the casing lesson in `_routes_ag_ui.py`).

## Demo plan

`just demo-dots-operator`: `swarmkit serve` on the dots demo workspace with Docker, dots on
:3500, and a browser recording of one chat: the person asks the Operator Dot to mark order 7193
shipped; the desktop panel opens beside the chat; the stack's approval card shows every file in
the panel; Approve; the screen updates step by step as the order is marked shipped; then "desktop
ended". A second run shows Stop. Recorded with scripted model moves, like the
desktop-stacks video, so it's repeatable; the guide says so. A live run with a real model is
offered separately (paid).

## Open questions

1. **`RunAgentInput.context` is a dict in SwarmKit and a list in AG-UI.** AG-UI 1.0.1 defines
   `context` as `[{description, value}]`; SwarmKit reads `context.topology` from a dict
   (`_routes_ag_ui.py`). It works with dots, which sends the dict, but a stock CopilotKit client
   sends the list. That's existing drift, out of scope here: #1200.
2. **Polling the audit log at 0.3 s** is fine for one chat. Many concurrent streams would each
   poll; if that shows up in the serve load benchmark, a per-run notification on the event store
   replaces the poll without changing the wire.
3. **Interrupts for funnel gates and multi-party approvals** (not tool calls) use the same
   outcome shape with other `kind`s. They're left for when a Dot needs them.
