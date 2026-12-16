---
title: The strict tier opens a real approval
status: shipped
issue: "#1157"
---

# The strict tier opens a real approval

## Goal

Make the MCP permission tiers mean what the docs say, under every governance provider:

- **`strict`:** every call waits for a person's approval. Today the mock provider denies the call and
  no approval ever opens; under AGT nothing reads the tier, so `strict` behaves like `cautious`.
- **`readonly`:** only tools that are shown to be reads may run. Today the MCP path leaves this to the
  provider, and only the mock provider enforces it. Command packs and agent skills already enforce it
  themselves.

## Non-goals

- **Multi-party approval or roles for tool calls.** One approval from anyone who may resolve the
  workspace's review inbox. A gate needing quorum is a funnel's job.
- **Remembering approvals.** Each call is approved on its own. Trust accrual (harness relay) is not
  reused here.

## Design

The tier is enforced in `check_mcp_permission`, the one function every MCP call passes through (the
model path, the harness gateway, both MCP front doors and the invoke route), not in a provider:

1. Prerequisites, unchanged.
2. **`readonly`:** a tool whose effect isn't `read` is denied here, before any provider is asked,
   with the reason the mock gives today.
3. `open`: allowed, unchanged.
4. **Policy:** `evaluate_action` as today. For `strict`, the context carries `approval: "pending"`.
   A policy denial ends it: nobody is asked to approve a call that policy refuses.
5. **`strict`:** the call goes to the workspace's review inbox as a `ReviewItem` showing the server,
   tool, agent, run and arguments, and waits for `approved` or `rejected`. The wait is bounded
   (300 s); a timeout is a denial, so a run never hangs. *(Superseded in 1.276.0 by
   `resumable-approvals.md`: a short inline wait, then the run parks.)* Request and response are audited
   (`mcp.approval_requested`, `mcp.approval_response`, with the responder).
   No inbox (a manager built without one) is a denial: `strict` fails closed.

The mock provider's own `strict` rule becomes "deny unless `approval` is `pending`", so a path
that will ask a person isn't denied first, and any caller that opens no approval still is.

**Command packs and agent skills** (second PR on #1157) get the same flow through the same
`ask_a_person`: `check_command_permission` asks through the workspace's inbox (the command
executor already knows the workspace root), and `check_agent_permission` through the run context's
review queue. Audit events are named by provider: `command.approval_requested`,
`agent.approval_response`, and so on.

`ToolApprovals` is a small protocol held by `MCPClientManager`; the workspace runtime gives it the
inbox approver, `InboxToolApprovals(FileReviewQueue(root))`. Tests give it a fake.

## API shape

No schema change. `permission: strict` on a server, or in `permission_overrides`, now means:

```text
agent → desktop_type(...)      policy: allowed (approval pending)
                                inbox: "agent writer wants desktops/desktop_type {…}"  ← swarmkit review approve <id>
                                approved by an operator → the call runs
```

## Test plan

- **`readonly` without a provider's help:** a write is denied when the provider allows everything.
- **`strict`:** approved runs the call; rejected denies with the comment; a timeout denies; no inbox
  denies; a policy denial never opens an item; the item shows the arguments.
- **Audit:** request and response are recorded with the responder.
- **The mock:** `strict` without `approval: pending` still denies.
- **Command packs and agent skills:** approved, rejected, no approver, no provider, a policy denial
  never asks; and a wiring test each, through the workspace inbox and the run's review queue.

## Demo plan

A script with a `strict` MCP server: the call waits, `swarmkit review approve` releases it, a second
call is rejected and the agent sees the reason.
