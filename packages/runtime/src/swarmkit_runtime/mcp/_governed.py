"""The one governed MCP-call path (executor-mcp-gateway.md, invariant #4).

Every MCP tool call — whether from a model agent's ``mcp_tool`` skill or a harness talking through
the gateway — must pass the same governance gate: resolve the server/tool permission tier and, for
anything but ``open``, run ``GovernanceProvider.evaluate_action`` (and record the decision). This
module is that single chokepoint, so no caller can route around it.

- :func:`check_mcp_permission` — the gate; returns ``(allowed, reason)``.
- :func:`governed_mcp_call` — gate **then** ``MCPClientManager.call_tool``; raises
  :class:`MCPCallDenied` on refusal. The convenience the gateway uses.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from swarmkit_runtime import prerequisites
from swarmkit_runtime._principal import current_principal
from swarmkit_runtime._run_scope import current_run_id
from swarmkit_runtime.mcp._approvals import REJECTING, ToolCallRequest, ask_a_person
from swarmkit_runtime.prerequisites import Requires
from swarmkit_runtime.telemetry import record_governance_decision

if TYPE_CHECKING:
    from swarmkit_runtime.governance import GovernanceProvider
    from swarmkit_runtime.mcp._client import MCPClientManager, ToolResponse


class MCPCallDenied(RuntimeError):
    """A governed MCP call was refused by policy (carries the governance reason)."""


async def check_mcp_permission(
    mcp_manager: MCPClientManager | None,
    governance: GovernanceProvider | None,
    *,
    agent_id: str,
    server_id: str,
    tool_name: str,
    scopes: frozenset[str] = frozenset(),
    skill_id: str = "",
    requires: Requires | None = None,
    run_id: str | None = None,
    arguments: Mapping[str, Any] | None = None,
) -> tuple[bool, str]:
    """Resolve the permission tier and, for anything but ``open``, run
    ``governance.evaluate_action`` (recording the decision). Returns ``(allowed, reason)``.

    ``open`` tools, or the absence of a governance provider, are allowed without a policy call —
    unchanged from the original skill-executor behaviour.

    **A declared prerequisite is a second reason to deny** (skill-prerequisites.md). It is checked
    here, and nowhere else, because both executors already dispatch through this one function and
    both already surface the reason to the agent as a tool error it can act on — so one enforcement
    point covers the model path and the harness gateway, and neither can drift from the other.

    It is checked *before* the policy call: an ordering refusal is not a policy question, and asking
    the governance provider to evaluate a call that is about to be refused anyway would put a
    misleading allow in the record.

    ``run_id`` is explicit rather than read from the run scope, because the gateway serves harness
    tool calls on uvicorn's tasks, which do not inherit it — the run scope would be empty exactly
    where the harness path needs it.
    """
    unmet = prerequisites.missing(
        requires,
        run_id=run_id if run_id is not None else current_run_id(),
        agent_id=agent_id,
        skill_id=skill_id,
    )
    if unmet:
        record_governance_decision(decision="deny", scope="mcp:call")
        return False, prerequisites.refusal(skill_id, unmet)

    permission = (
        mcp_manager.get_permission(server_id, tool_name) if mcp_manager is not None else "cautious"
    )
    # Optional on the manager rather than required: only the `readonly` tier consults it, and
    # "unknown" is the fail-closed answer anyway, so a manager that cannot report effects degrades
    # to denying under readonly rather than to erroring on every governed call.
    _get_effects = getattr(mcp_manager, "get_effects", None)
    effects = _get_effects(server_id, tool_name) if _get_effects is not None else "unknown"
    # The tiers are enforced here, not left to the provider: under AGT no shipped policy reads
    # `server_permission`, so `readonly` and `strict` meant nothing there (#1157). Command packs
    # and agent skills already enforce `readonly` themselves; this is the MCP path's equivalent.
    if permission == "readonly" and effects != "read":
        record_governance_decision(decision="deny", scope="mcp:call")
        detail = (
            "declares effects: write"
            if effects == "write"
            else "has no declared effect and the server sends no readOnlyHint, so it cannot be "
            "shown to be read-only"
        )
        return False, (
            f"server '{server_id}' is readonly and tool '{tool_name}' {detail}. "
            "Declare it under the server's `effects:` map to allow it."
        )
    if permission != "strict":
        # A desktop profile's `approve:` raises chosen actions to strict, never lowers anything
        # (resumable-approvals.md §6). Only a desktop server is asked; for any other, no call.
        # Only a real coroutine, and only a literal True: a stand-in manager (a mock) mustn't
        # make every call strict, or crash it.
        _approve = getattr(mcp_manager, "desktop_requires_approval", None)
        if (
            inspect.iscoroutinefunction(_approve)
            and await _approve(server_id, tool_name, arguments) is True
        ):
            permission = "strict"
    if permission == "open":
        return True, ""
    reason = ""
    if governance is not None:
        context: dict[str, object] = {
            "server_permission": permission,
            "effects": effects,
            "provider": "mcp",
            "container": server_id,
            "member": tool_name,
        }
        if permission == "strict":
            # A person is asked next; the policy decides only whether the call may be asked about.
            context["approval"] = "pending"
        decision = await governance.evaluate_action(
            agent_id=agent_id,
            action=f"mcp:call:{server_id}:{tool_name}",
            scopes_required=scopes,
            context=context,
        )
        record_governance_decision(
            decision="allow" if decision.allowed else "deny", scope="mcp:call"
        )
        if not decision.allowed:
            return False, decision.reason
        reason = decision.reason
    if permission == "strict":

        async def _on_denied(status: str) -> str:
            desktop_id = (arguments or {}).get("desktop_id")
            return await desktop_on_reject(
                mcp_manager,
                agent_id=agent_id,
                server_id=server_id,
                tool_name=tool_name,
                desktop_id=desktop_id if isinstance(desktop_id, str) else "",
                status=status,
                governance=governance,
            )

        _details = getattr(mcp_manager, "desktop_approval_details", None)
        details = (
            await _details(server_id, tool_name, arguments)
            if inspect.iscoroutinefunction(_details)
            else ""
        )
        return await ask_a_person(
            getattr(mcp_manager, "approvals", None),
            governance,
            ToolCallRequest(
                agent_id=agent_id,
                server_id=server_id,
                tool_name=tool_name,
                skill_id=skill_id,
                run_id=run_id,
                arguments=arguments,
                details=details if isinstance(details, str) else "",
                owner=_desktop_owner(mcp_manager, server_id, tool_name, arguments),
            ),
            scope="mcp:call",
            on_denied=_on_denied,
        )
    return True, reason


def _desktop_owner(
    mcp_manager: MCPClientManager | None,
    server_id: str,
    tool_name: str,
    arguments: Mapping[str, Any] | None,
) -> str:
    """Who alone may approve this call: for a create from an agent-designed desktop profile, the
    person the run acts for (agent-designed-desktops.md §2). "" for every other call."""
    profile = str((arguments or {}).get("profile", ""))
    is_desktop = getattr(mcp_manager, "is_desktop_server", None)
    if (
        tool_name != "desktop_create"
        or not profile.startswith("agent:")
        or not callable(is_desktop)
        or not is_desktop(server_id)
    ):
        return ""
    return current_principal() or ""


async def desktop_on_reject(
    mcp_manager: MCPClientManager | None,
    *,
    agent_id: str,
    server_id: str,
    tool_name: str,
    desktop_id: str,
    status: str,
    governance: GovernanceProvider | None = None,
) -> str:
    """After a rejected or expired call to a desktop, apply its profile's ``on_reject``.

    Returns what the agent is told besides the refusal ("" for ``keep`` and for anything that
    isn't a desktop call). ``stop`` raises :class:`RunStoppedByAnswerError`: the run stops, and
    its end destroys its desktops (resumable-approvals.md §3).
    """
    if status not in REJECTING or not tool_name.startswith("desktop_") or not desktop_id:
        return ""
    rejected = getattr(mcp_manager, "desktop_rejected", None)
    if not inspect.iscoroutinefunction(rejected):
        return ""
    action, message = await rejected(server_id, desktop_id)
    from swarmkit_runtime.desktops._audit import record_desktop_rejected  # noqa: PLC0415

    await record_desktop_rejected(
        governance,
        agent_id=agent_id,
        server_id=server_id,
        desktop_id=desktop_id,
        status=status,
        on_reject=action,
    )
    if action == "stop":
        from swarmkit_runtime.review._hitl import RunStoppedByAnswerError  # noqa: PLC0415

        raise RunStoppedByAnswerError(current_run_id() or "", agent_id, message)
    return str(message)


async def governed_mcp_call(
    mcp_manager: MCPClientManager,
    governance: GovernanceProvider | None,
    *,
    agent_id: str,
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    scopes: frozenset[str] = frozenset(),
    skill_id: str = "",
    requires: Requires | None = None,
    run_id: str | None = None,
) -> ToolResponse:
    """Gate the call through :func:`check_mcp_permission`, then invoke it on the server. Raises
    :class:`MCPCallDenied` when policy refuses — the caller never reaches an ungoverned call.

    A call that returns without raising and without ``isError`` satisfies this skill's own
    prerequisite for anything that requires it. A call that raised, or that the server flagged as an
    error, does not: nothing was learned, so nothing is unlocked.
    """
    allowed, reason = await check_mcp_permission(
        mcp_manager,
        governance,
        agent_id=agent_id,
        server_id=server_id,
        tool_name=tool_name,
        scopes=scopes,
        skill_id=skill_id,
        requires=requires,
        run_id=run_id,
        arguments=arguments,
    )
    if not allowed:
        raise MCPCallDenied(reason)
    response = await mcp_manager.call_tool(server_id, tool_name, arguments)
    if not getattr(response.data, "isError", False):
        prerequisites.note_satisfied(
            run_id=run_id if run_id is not None else current_run_id(),
            agent_id=agent_id,
            skill_id=skill_id,
        )
    return response


__all__ = ["MCPCallDenied", "check_mcp_permission", "desktop_on_reject", "governed_mcp_call"]
