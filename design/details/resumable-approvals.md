---
title: Resumable approvals, and what a reviewer's answer does to the flow
status: shipped (runtime 1.276.0), slices 1–4
issue: "#1165"
---

# Resumable approvals, and what a reviewer's answer does to the flow

Part of disposable desktops, slice 3 (#1155). Builds on the `strict` tier's approvals (#1157,
`design/details/strict-tier-approval.md`).

## Goal

A `strict` call today waits in-process for 300 s, then becomes a denial. Make an approval work
whenever it arrives, and make every answer a reviewer can give have a defined effect:

1. **Park and resume.** When the short wait passes, the run parks. When the review item is
   resolved, the run resumes **at the same tool call**, without repeating any model call.
2. **Keep the sandbox.** A desktop that a pending approval is about stays alive, exactly as the
   agent left it, until the approval is answered or a per-profile cap passes. That holds across a CLI
   run that exits while parked.
3. **Every answer changes the flow in a defined way:** approved, approved with a comment, changes
   requested, rejected, and no answer.
4. **Cleanup.** A run's desktops are destroyed when the run completes, fails or is stopped, but
   not while it's parked.

## Non-goals

- **Snapshot and restore.** Suspending a desktop to disk and restoring it later needs the VM
  backend (slice 6). Containers can't reliably checkpoint a live GUI. Here a desktop is *held*,
  running, not saved.
- **The runtime re-running a rejected run on its own.** A rejection is a person saying no;
  spending again is their decision (the same rule as `gate-state-and-deferring-approval.md`).
- **Multi-party approval of tool calls.** One resolver, as in #1157.
- **Portal changes.** The review page already lists, shows, approves and rejects items. A
  "request changes" button and a desktop preview on the item come in slice 7, with screenshots.

## Why resume needs its own mechanism

LangGraph checkpoints at node boundaries, and a parked node is re-run from its start on resume.
The funnel's approve layer makes its node re-entrant by keeping the artifact on the gate
(`gate-state-and-deferring-approval.md`, "resume re-runs the node"). For a tool call, the node is
the agent's whole model loop: re-running it would repeat every model call before the parked one,
and the model could then ask for a different call from the one the person approved, so the
approval would no longer match anything.

So the tool loop saves its place when it parks, and resumes from it.

## Design

### 1. The wait, then park

```text
strict call ──policy──► allowed ──► inbox item ──► wait inline (approvals.inline_wait_seconds)
                                                      │ answered → apply the answer (§3)
                                                      │ no answer, run can park → PARK
                                                      └ no answer, run can't park → denial (today)
```

- **The inline wait** defaults to 60 s, so a person watching the run answers without a park.
- **A run can park** when it has a run id, a checkpointer and a review inbox: a serve job, or
  `swarmkit run` with a workspace. Anything else (a bare call, a test harness) keeps today's
  bounded wait and denial, with the wait the workspace sets.
- **Parking** saves the loop's place (below), then raises `ToolApprovalDeferredError`, a subclass
  of `HITLDeferredError`, so serve marks the job `deferred` and the CLI prints the resume steps,
  with no change to either.

**Workspace configuration** (schema change, `workspace.yaml`):

```yaml
approvals:
  inline_wait_seconds: 60      # 0 parks at once; the bounded wait for runs that can't park
  park: true                   # false keeps the in-process wait and denial
```

### 2. Saving and restoring the loop's place

When a tool call parks, the agent's node writes a **parked turn** to
`.swarmkit/parked/<run_id>/<agent_id>.json`, next to the review inbox it waits on. *(As built: the
note first said `StorageService`, which resolves store targets but has no blob API; the parked turn is
workspace state like the inbox, so it lives beside it. One file per agent per run is all a run can
have parked, and it's deleted before the resumed call runs, so a crash can't run that call twice.)*

```json
{
  "review_id": "mcp-6f824c5753d0",
  "messages": ["… the loop's messages so far, images as stored references …"],
  "response": "… the assistant turn whose tool calls are being run …",
  "done": [{"tool_use_id": "t1", "result": "…"}],
  "parked": {"tool_use_id": "t2", "tool": "desktop_click", "arguments": {"…": "…"}},
  "rest": ["t3"]
}
```

- **`done`:** the results of the calls in that turn that already ran, so they are never run twice.
  Their side effects (a click, a file write) happened once.
- **`parked`:** the call waiting for the person.
- **`rest`:** the calls after it in the same turn, which haven't run yet.

On resume, the agent's node checks for a parked turn **before its first model call**. If there is
one, it restores the messages and continues from `parked`. No model call before the park is repeated:
the conversation and the call are exactly what the person approved. Then it runs `rest`, each of which
may itself park, and the loop carries on.

Screenshots in the messages are stored as references through `ArtifactService`, not inline, so a
parked turn stays small and an image is stored once. *(As built: a parked turn still holds its
images inline. The audit log stores screenshots by reference (slice 4), but the parked turn's
messages don't yet; a parked desktop turn is a few hundred KB on disk.)*

**Re-entry rules for the parked call**, the same shape as the funnel gate's:

| Item status on resume | What happens |
| --- | --- |
| approved | The call runs. The policy is checked again first, since it can have changed while the run was parked. The person isn't asked again |
| rejected / changes requested | The call doesn't run; the agent gets the answer (§3) |
| still pending | The run parks again; nothing runs |
| item gone (purged) | Treated as no answer (§3), with a log line |

**Resuming:**
- **Serve:** resolving the item through the portal or the API resumes the job, through the
  `_resume_parked_job` path gates already use, and `gates.auto_resume: false` opts out as it does
  there.
- **CLI:** `swarmkit review approve <id>`, then `swarmkit run --resume`, as for gates today.

### 3. What each answer does

The tool result the agent sees is fixed text the runtime writes, so a model can't mistake an
approval for an instruction it invented.

| Answer | The call | What the agent is told | The desktop |
| --- | --- | --- | --- |
| **Approved** | runs | the tool's result, plus `(approved by <who>)` | hold released; back to its normal limit |
| **Approved with a comment** | runs | the result, plus `Reviewer <who> approved this call and added: "<comment>". Follow it in what you do next.` | as above |
| **Changes requested** (comment required) | doesn't run | `Not run. <who> asked for changes: "<comment>". Change the call as asked and try again; a new call is reviewed again.` | kept, for the retry |
| **Rejected** | doesn't run | `Not run. <who> rejected this call: "<comment>". Don't repeat it as it was.` | per the profile's `on_reject` |
| **No answer by the hold cap** | doesn't run | `Not run. No one answered within <cap>; the request expired.` | per `on_reject` |

- **Changes requested** is the existing `changes-requested` review status. The CLI gains
  `swarmkit review request-changes <id> -m "…"`, and `POST /review/{id}/request-changes` is the
  same call over HTTP. A comment is required: a change request with no change named isn't one.
- **An approval's comment is guidance, not a condition.** The runtime doesn't parse or enforce
  it; the agent sees it in the next turn. Something that must hold belongs in policy, or in the
  next call's own approval.
- **`on_reject`** in a desktop profile decides what happens to the desktop after a rejection or
  expiry:
  - `keep` *(default)*: the desktop stays, under its normal limit, and the agent can try something
    else.
  - `destroy`: the runtime destroys the desktop and says so in the tool result, so the agent
    doesn't try to use it again.
  - `stop`: the run stops (`RunStoppedError`, job status `stopped`) and its desktops are destroyed.
    For work where a rejection means the whole task is off.
- **MCP servers, command packs and agent skills that aren't desktops** get the same answers and
  messages; `on_reject` applies only to desktops, and other tools behave like `keep`.

### 4. Holding a desktop while it's awaited

- **The guest keeps an expiry it can be told about.** The session script ends at the time in
  `/run/desktop/expires`, re-read every few seconds, instead of sleeping `ttl_seconds`. The
  container still stops and removes itself (`--rm`, #1159) when that time passes, with no SwarmKit
  process alive.
- **The server holds what's awaited.** Every 15 s, the desktop server's reaper reads the
  workspace's review inbox. For each pending item about one of its desktops (a `desktop_*` tool
  whose arguments name the desktop), it extends that desktop's expiry by another interval, never
  past `created + limits.hold_seconds` (a new profile field, default 7200, at most 86400).
- **Nothing extends forever.** Once the cap passes, the item expires (§3) and the desktop ends.
- **A parked CLI run keeps its desktop.** At exit, the server removes only desktops nobody is
  waiting on. A held desktop stays up under its own held expiry, and the next server started for
  the workspace **adopts** it: the same sweep that removes a dead owner's desktops now adopts those
  that a pending item still refers to.

The desktop server reads the inbox, not a new API, because it already knows the workspace root and
the inbox is the record of what's awaited. The runtime doesn't have to tell it anything.

*As built (runtime 1.276.0):*

- **A hold pauses the clock rather than extending it by an interval.** Each reaper pass adds the
  time a person was deciding, so after an approval the agent has the working time it had when it
  asked, instead of a desktop that passed `created + ttl` while it waited and ends the moment the
  hold lifts. A held desktop always has at least four reaper passes left.
- **The cap is `created + max(ttl_seconds, hold_seconds)`**, and it's a label (`…deadline`) that
  never changes: another process can remove a desktop past it without asking anyone. The moving
  expiry lives in the guest, in `/tmp/desktop.expires` (the session user can't write `/run`). An
  allowlisted desktop's egress proxy is bounded by the deadline too, so a hold keeps its network;
  destroying the desktop removes the proxy as before.
- **Kept at exit** means the guest's clock is moved to the deadline and marked with the working
  time left (`/tmp/desktop.held`). Adoption needs that mark: it is how the next server tells a
  desktop kept for a parked run from one orphaned by a killed server, which is still removed. By
  the time the run resumes, its item is answered and no longer pending, so the mark, not the
  inbox, is what carries the desktop across.

### 5. Ending a desktop with its run

- **Each call carries the run.** The MCP call's `_meta` carries `swarmkit/run_id`, and the desktop
  is labelled with it at create.
- **When a run ends,** the runtime calls the server's `desktop_end_run(run_id)`. This is a
  lifecycle call from the runtime, not an agent action: it isn't offered to agents and is audited as
  `desktop.run_ended`. A completed, failed or stopped run ends its desktops; a **deferred** run
  doesn't, since it's coming back.

*As built (runtime 1.276.0), §3 and §5:*

- **The run travels only to desktop servers.** The MCP client adds `_meta: {"swarmkit/run_id": …}`
  only to a server that offers `desktop_end_run`; every other server's calls are unchanged.
- **The two lifecycle calls are tools** (`desktop_rejected`, `desktop_end_run`), described as the
  runtime's. `desktop_end_run` takes no arguments and ends the *calling* run's desktops, so if a
  workspace did offer it to an agent, the agent could only do what `desktop_destroy` already lets
  it. Neither needs a skill.
- **`stop` is a `RunStoppedError`** (`RunStoppedByAnswerError`, carrying the reason), so serve and
  the CLI report `stopped` with no new handling, and a stop counts as an ending: the run's
  desktops are destroyed. The server's `desktop_rejected` destroys nothing for `stop`; the run's
  end does.
- **`on_reject` applies to `rejected` and `expired` only**, inline and on resume. Ending is called
  before the servers close, so it also runs under `serve` and chat, where they outlive the run.

### 6. Per-profile approvals

A profile's `approve: [type, key, click, …]` marks those tools `strict` for desktops of that profile,
without the workspace author writing `permission_overrides` per tool. It is sugar over the same
mechanism: the server reports the profile's tools as needing approval, and the call goes through
§1–§3.

*As built (runtime 1.276.0):* when a call to a desktop server isn't already `strict`, the
governed-call check asks the server's `desktop_approval(tool, desktop_id, profile)`, which answers
from the desktop's profile (or, for `desktop_create`, the profile named). `"strict"` raises the
call to strict; nothing lowers a tier, and `readonly` is decided first. A server that can't be
asked fails closed: the call waits for a person. Only desktop servers are asked, and never about
the runtime's own lifecycle calls. Actions: `create`, `click`, `type`, `key`, `scroll`, `destroy`.

## API shape

| Surface | Change |
| --- | --- |
| `workspace.yaml` | `approvals: {inline_wait_seconds, park}`; desktop profile `limits.hold_seconds`, `on_reject`, `approve` |
| CLI | `swarmkit review request-changes <id> -m "…"`; `swarmkit run --resume` resumes a parked tool call |
| HTTP | `POST /review/{id}/request-changes`; resolving a tool-approval item resumes its job |
| Desktop server | `desktop_end_run(run_id)` (runtime only); the hold and adoption, no new agent tool |
| Audit | `<provider>.approval_parked`, `<provider>.approval_resumed`; `desktop.held`, `desktop.adopted`, `desktop.run_ended` |

## Slices

1. **This note.**
2. **Park and resume** (§1–§3, without the desktop parts): the parked turn, re-entry, the answers
   and their messages, `request-changes`, serve auto-resume, `approvals` in the schema.
3. **Desktops:** the guest's expiry file, holds, adoption and `hold_seconds` (§4), then
   `on_reject` and run-end cleanup (§3, §5). Shipped.
4. **Per-profile `approve`** (§6), audit events for desktop actions, and screenshots through
   the artifact store. Shipped; see disposable-desktops.md, "Audit", for what was built.

## Test plan

- **Park and resume:**
  - A `strict` call with no inline answer parks; the job is `deferred`.
  - Approving resumes at the same call, and the model is called **zero** times for the turns before
    the park (a counting provider).
  - Calls in the same turn before the parked one aren't re-run; calls after it run once, after.
  - Resuming while still pending parks again, and runs nothing.
  - The policy is re-checked on resume: a policy that now denies stops the approved call.
- **The answers:** each row of §3 gives its message. Approval comments reach the next model call,
  and a change request without a comment is refused by the CLI and the API.
- **Desktops:**
  - A pending item extends the expiry; the cap ends it.
  - A held desktop survives its CLI server exiting and is adopted by the next one.
  - `on_reject: destroy` and `stop` do what they say.
  - Run end destroys the run's desktops; deferral doesn't.
  - Real-Docker e2e: park on a click, kill the server, approve, resume, the click lands on the same
    screen.

## Demo plan

`just demo-desktop-approval`: an agent fills a form on a desktop whose profile has
`approve: [key]`.
1. Pressing Enter parks the run, and the job shows `deferred`.
2. The desktop stays up while the CLI exits.
3. `swarmkit review approve` and `swarmkit run --resume` press Enter on the same form, with no
   model call repeated.

A second pass rejects with `on_reject: destroy` and shows the desktop removed and the agent told.

## Open questions

- **The inline wait's default.** 60 s favours a watching operator. 0 (park at once) is cheaper
  for unattended runs, since a waiting run holds its job slot.
- **`stop` and child runs.** Should a rejection under `on_reject: stop` stop a parent run that
  called this one as an agent skill? Proposed: no; the child reports the stop and the parent
  decides.
