"""The one governed MCP-call path (executor-mcp-gateway.md, task #22).

Every MCP call — model-agent skill or harness-via-gateway — passes the same gate: tier resolution +
governance.evaluate_action + audit. These cover that gate in isolation with structural doubles.
"""

# The doubles duck-type MCPClientManager / GovernanceProvider without inheriting them.
# mypy: disable-error-code="arg-type, comparison-overlap"

from __future__ import annotations

import dataclasses
from typing import Any

import pytest
from swarmkit_runtime.governance import AuditEvent, PolicyDecision
from swarmkit_runtime.governance._mock import MockGovernanceProvider
from swarmkit_runtime.mcp import MCPCallDenied, check_mcp_permission, governed_mcp_call
from swarmkit_runtime.mcp._approvals import InboxToolApprovals
from swarmkit_runtime.review import ReviewItem


class _Resp:
    """The real `call_tool` returns a `ToolResponse`; the double returned a bare string, which is
    how a governed-call change that reads the response could pass here and fail in a run."""

    def __init__(self, *, is_error: bool = False) -> None:
        self.data = type("D", (), {"text": "OK", "isError": is_error})()
        self.metadata = type("M", (), {"source": "fs", "duration_ms": 1})()


class _Gov:
    def __init__(self, allowed: bool) -> None:
        self._allowed = allowed
        self.actions: list[str] = []

    async def evaluate_action(self, *, action: str, **_: object) -> PolicyDecision:
        self.actions.append(action)
        return PolicyDecision(allowed=self._allowed, reason="" if self._allowed else "nope", tier=1)

    async def record_event(self, event: AuditEvent) -> None: ...


class _Mgr:
    def __init__(self, permission: str = "cautious", effects: str = "unknown") -> None:
        self._perm = permission
        self._effects = effects
        self.calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return self._perm

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return self._effects

    async def call_tool(
        self, server_id: str, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> _Resp:
        self.calls.append((server_id, tool_name, arguments))
        return _Resp()


# --- check_mcp_permission -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_open_tool_skips_governance() -> None:
    gov = _Gov(allowed=False)  # would deny — but open must not consult it
    allowed, _reason = await check_mcp_permission(
        _Mgr("open"), gov, agent_id="a", server_id="fs", tool_name="read"
    )
    assert allowed is True
    assert gov.actions == []  # open ⇒ no evaluate_action


@pytest.mark.asyncio
async def test_cautious_tool_is_evaluated_with_the_action_string() -> None:
    gov = _Gov(allowed=True)
    allowed, _ = await check_mcp_permission(
        _Mgr("cautious"), gov, agent_id="a", server_id="fs", tool_name="read"
    )
    assert allowed is True
    assert gov.actions == ["mcp:call:fs:read"]  # the design's action convention


@pytest.mark.asyncio
async def test_denied_tier_refuses_with_reason() -> None:
    allowed, reason = await check_mcp_permission(
        _Mgr("strict"), _Gov(allowed=False), agent_id="a", server_id="fs", tool_name="write"
    )
    assert allowed is False
    assert reason == "nope"


@pytest.mark.asyncio
async def test_no_governance_allows() -> None:
    allowed, _ = await check_mcp_permission(
        _Mgr("cautious"), None, agent_id="a", server_id="fs", tool_name="read"
    )
    assert allowed is True  # no provider ⇒ no policy gate (unchanged behaviour)


@pytest.mark.asyncio
async def test_strict_without_a_provider_still_needs_a_person() -> None:
    """#1157: `strict` used to pass unchecked when no provider was configured."""
    allowed, reason = await check_mcp_permission(
        _Mgr("strict"), None, agent_id="a", server_id="fs", tool_name="read"
    )
    assert allowed is False
    assert "no approval inbox" in reason


# --- governed_mcp_call --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_governed_call_invokes_tool_on_allow() -> None:
    mgr = _Mgr("cautious")
    resp = await governed_mcp_call(
        mgr, _Gov(allowed=True), agent_id="a", server_id="fs", tool_name="read", arguments={"x": 1}
    )
    assert getattr(resp.data, "text", None) == "OK"
    assert mgr.calls == [("fs", "read", {"x": 1})]


@pytest.mark.asyncio
async def test_governed_call_raises_on_deny_and_never_calls() -> None:
    mgr = _Mgr("strict")
    with pytest.raises(MCPCallDenied, match="nope"):
        await governed_mcp_call(
            mgr, _Gov(allowed=False), agent_id="a", server_id="fs", tool_name="write"
        )
    assert mgr.calls == []  # refused before the server is ever touched


@pytest.mark.asyncio
async def test_an_unmet_prerequisite_denies_before_the_policy_call() -> None:
    """The second reason to deny (skill-prerequisites.md). Checked before `evaluate_action`,
    because an ordering refusal is not a policy question and evaluating a call that is about to be
    refused would put a misleading allow in the record."""
    from swarmkit_runtime import prerequisites  # noqa: PLC0415

    mgr, gov = _Mgr("cautious"), _Gov(allowed=True)

    with pytest.raises(MCPCallDenied, match="list-conventions"):
        await governed_mcp_call(
            mgr,
            gov,
            agent_id="a",
            server_id="fs",
            tool_name="read",
            skill_id="read-file",
            requires={"read-file": ("list-conventions",)},
            run_id="run-governed",
        )

    assert mgr.calls == []
    assert gov.actions == [], "the policy engine was never asked"
    prerequisites.forget_run("run-governed")


# --- the tiers hold under any provider; strict asks a person (#1157) -----------------------------


class _Queue:
    """An in-memory review inbox. `answer` resolves the next submitted item."""

    def __init__(self, answer: str | None = None, comment: str = "", by: str = "") -> None:
        self.items: dict[str, ReviewItem] = {}
        self._answer, self._comment, self._by = answer, comment, by

    def submit(self, item: ReviewItem) -> None:
        self.items[item.id] = item

    def get(self, item_id: str) -> ReviewItem | None:
        item = self.items.get(item_id)
        if item is not None and self._answer is not None:
            item = dataclasses.replace(
                item, status=self._answer, comment=self._comment, resolved_by=self._by
            )
        return item


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _approver(queue: _Queue, clock: _Clock | None = None) -> InboxToolApprovals:
    clock = clock or _Clock()
    return InboxToolApprovals(queue, inline_wait_seconds=10, clock=clock, sleep=clock.sleep)


def _strict(queue: _Queue, clock: _Clock | None = None) -> _Mgr:
    mgr = _Mgr("strict")
    mgr.approvals = _approver(queue, clock)  # type: ignore[attr-defined]
    return mgr


class _AllowAll(_Gov):
    def __init__(self) -> None:
        super().__init__(allowed=True)
        self.events: list[AuditEvent] = []
        self.contexts: list[dict[str, object]] = []

    async def evaluate_action(self, *, action: str, **kw: object) -> PolicyDecision:
        self.contexts.append(dict(kw.get("context") or {}))  # type: ignore[call-overload]
        return await super().evaluate_action(action=action)

    async def record_event(self, event: AuditEvent) -> None:
        self.events.append(event)


@pytest.mark.asyncio
async def test_readonly_holds_when_the_provider_allows_everything() -> None:
    """Under AGT nothing read `server_permission`; the MCP path now enforces it itself."""
    gov = _AllowAll()
    allowed, reason = await check_mcp_permission(
        _Mgr("readonly", effects="write"), gov, agent_id="a", server_id="fs", tool_name="rm"
    )
    assert allowed is False and "readonly" in reason
    assert gov.actions == []  # refused before any provider was asked
    allowed, _ = await check_mcp_permission(
        _Mgr("readonly", effects="read"), gov, agent_id="a", server_id="fs", tool_name="ls"
    )
    assert allowed is True


@pytest.mark.asyncio
async def test_strict_runs_once_a_person_approves() -> None:
    queue = _Queue("approved", comment="fine", by="ops@example.com")
    gov = _AllowAll()
    mgr = _strict(queue)
    resp = await governed_mcp_call(
        mgr, gov, agent_id="writer", server_id="fs", tool_name="write", arguments={"path": "/x"}
    )
    assert getattr(resp.data, "text", None) == "OK"
    assert mgr.calls == [("fs", "write", {"path": "/x"})]
    (item,) = queue.items.values()
    assert item.output["arguments"] == '{"path": "/x"}'  # the person sees what will run
    assert "writer" in item.reason and "fs/write" in item.reason
    assert gov.contexts[0]["approval"] == "pending"
    kinds = [(e.event_type, e.payload.get("responder")) for e in gov.events]
    assert kinds == [("mcp.approval_requested", None), ("mcp.approval_response", "operator")]


@pytest.mark.asyncio
async def test_strict_rejected_is_denied_with_the_reason() -> None:
    mgr = _strict(_Queue("rejected", comment="not that file", by="ops@example.com"))
    with pytest.raises(
        MCPCallDenied, match=r"ops@example\.com rejected this call: \"not that file\""
    ):
        await governed_mcp_call(mgr, _AllowAll(), agent_id="a", server_id="fs", tool_name="write")
    assert mgr.calls == []


@pytest.mark.asyncio
async def test_strict_with_no_answer_is_denied_and_never_hangs() -> None:
    clock = _Clock()
    gov = _AllowAll()
    mgr = _strict(_Queue(None), clock)
    allowed, reason = await check_mcp_permission(
        mgr, gov, agent_id="a", server_id="fs", tool_name="write"
    )
    assert allowed is False and "within 10 s" in reason
    assert clock.now >= 10
    assert gov.events[-1].payload["responder"] == "timeout"


@pytest.mark.asyncio
async def test_a_policy_denial_never_reaches_a_person() -> None:
    queue = _Queue("approved")
    allowed, _ = await check_mcp_permission(
        _strict(queue), _Gov(allowed=False), agent_id="a", server_id="fs", tool_name="write"
    )
    assert allowed is False
    assert queue.items == {}


@pytest.mark.asyncio
async def test_the_mock_lets_a_strict_call_be_asked_about() -> None:
    """The default provider: the MCP path asks a person; callers that don't (command packs,
    agent skills) still get the old denial."""
    gov = MockGovernanceProvider(allow_all=True)
    allowed, _ = await check_mcp_permission(
        _strict(_Queue("approved")), gov, agent_id="a", server_id="fs", tool_name="write"
    )
    assert allowed is True
    legacy = await gov.evaluate_action(
        agent_id="a", action="cmd:run:x", scopes_required=frozenset(),
        context={"server_permission": "strict"},
    )  # fmt: skip
    assert legacy.allowed is False


def test_long_arguments_are_cut_not_dropped() -> None:
    from swarmkit_runtime.mcp._approvals import _shown  # noqa: PLC0415

    shown = _shown({"text": "x" * 5000})
    assert len(shown) < 2100 and "more characters" in shown
