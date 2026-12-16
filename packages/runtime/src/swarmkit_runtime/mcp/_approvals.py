"""A person's approval for one MCP call: what the ``strict`` tier means.

Design: ``design/details/strict-tier-approval.md``. ``check_mcp_permission`` asks a
:class:`ToolApprovals` once policy has allowed a ``strict`` call. The workspace runtime gives the
MCP manager :class:`InboxToolApprovals`, which puts the call in the workspace's review inbox (where
``swarmkit review`` and the portal resolve it) and waits a bounded time. A timeout is a denial, so
a run never hangs on an absent operator. The mechanism is the harness relay's
(``langgraph_compiler/_relay.py``) without its trust accrual: each call is approved on its own.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from swarmkit_runtime._run_scope import current_run_id, current_topology
from swarmkit_runtime.governance import AuditEvent
from swarmkit_runtime.review import ReviewItem

if TYPE_CHECKING:
    from swarmkit_runtime.governance import GovernanceProvider
    from swarmkit_runtime.review import ReviewQueue

DEFAULT_MAX_WAIT_SECONDS = 300.0
#: How much of the arguments the inbox shows. A long text is cut, never dropped silently.
_MAX_ARGUMENT_CHARS = 2000


@dataclass(frozen=True)
class ToolCallRequest:
    """One MCP call waiting for a person."""

    agent_id: str
    server_id: str
    tool_name: str
    skill_id: str = ""
    run_id: str | None = None
    arguments: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ApprovalOutcome:
    granted: bool
    #: "operator" or "timeout".
    responder: str
    reason: str = ""


class ToolApprovals(Protocol):
    async def request(
        self, call: ToolCallRequest, governance: GovernanceProvider | None
    ) -> ApprovalOutcome: ...


def _shown(arguments: Mapping[str, Any] | None) -> str:
    if not arguments:
        return "{}"
    text = json.dumps(dict(arguments), ensure_ascii=False, default=str, sort_keys=True)
    if len(text) <= _MAX_ARGUMENT_CHARS:
        return text
    return text[:_MAX_ARGUMENT_CHARS] + f"… ({len(text) - _MAX_ARGUMENT_CHARS} more characters)"


class InboxToolApprovals:
    """Ask through the workspace's review inbox and wait, bounded."""

    def __init__(
        self,
        queue: ReviewQueue,
        *,
        max_wait_seconds: float = DEFAULT_MAX_WAIT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        poll_interval: float = 0.5,
    ) -> None:
        self._queue = queue
        self._max_wait = max_wait_seconds
        self._clock = clock
        self._sleep = sleep
        self._poll = poll_interval

    async def request(
        self, call: ToolCallRequest, governance: GovernanceProvider | None
    ) -> ApprovalOutcome:
        run_id = call.run_id or current_run_id() or ""
        target = f"{call.server_id}/{call.tool_name}"
        shown = _shown(call.arguments)
        item = ReviewItem(
            id=f"mcp-{uuid.uuid4().hex[:12]}",
            topology_id=current_topology() or "",
            agent_id=call.agent_id,
            skill_id=call.skill_id or f"mcp:{target}",
            output={
                "server": call.server_id,
                "tool": call.tool_name,
                "arguments": shown,
                "run_id": run_id,
            },
            verdict={},
            reason=f"agent '{call.agent_id}' wants to call {target} (permission: strict)",
            timestamp=datetime.now(tz=UTC),
        )
        await _audit(
            governance,
            "mcp.approval_requested",
            call.agent_id,
            {
                "server": call.server_id,
                "tool": call.tool_name,
                "review_id": item.id,
                "run_id": run_id,
            },
        )
        self._queue.submit(item)

        start = self._clock()
        while self._clock() - start < self._max_wait:
            current = self._queue.get(item.id)
            if current is not None and current.status in ("approved", "rejected"):
                granted = current.status == "approved"
                who = current.resolved_by or "an operator"
                said = f": {current.comment}" if current.comment else ""
                reason = (
                    f"approved by {who}{said}"
                    if granted
                    else f"rejected by {who}{said or ' (no reason given)'}"
                )
                return await self._finish(governance, call, item.id, granted, "operator", reason)
            await self._sleep(self._poll)
        reason = (
            f"no one approved the call to {target} within {int(self._max_wait)} s "
            f"(review item {item.id}); it was not run"
        )
        return await self._finish(governance, call, item.id, False, "timeout", reason)

    async def _finish(
        self,
        governance: GovernanceProvider | None,
        call: ToolCallRequest,
        review_id: str,
        granted: bool,
        responder: str,
        reason: str,
    ) -> ApprovalOutcome:
        await _audit(
            governance,
            "mcp.approval_response",
            call.agent_id,
            {
                "server": call.server_id,
                "tool": call.tool_name,
                "review_id": review_id,
                "granted": granted,
                "responder": responder,
                "scope": "this-call-only",
            },
        )
        return ApprovalOutcome(granted, responder, reason)


async def _audit(
    governance: GovernanceProvider | None,
    event_type: str,
    agent_id: str,
    payload: dict[str, object],
) -> None:
    if governance is None:
        return
    await governance.record_event(
        AuditEvent(
            event_type=event_type,
            agent_id=agent_id,
            timestamp=datetime.now(tz=UTC),
            payload=payload,
        )
    )
