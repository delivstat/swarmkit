"""Resume an agent at the tool call it parked on (design/details/resumable-approvals.md §2).

Called by the agent node, before its first model call, when a parked turn exists for this run and
agent. Nothing before the park is repeated: the model isn't called for the restored turn, and the
calls in it that already ran aren't run again.

The parked call gets the person's answer:

- **approved:** it runs under :func:`resumed_answer`, so policy is checked again (it can have
  changed while the run was parked) and the person isn't asked a second time;
- **rejected, changes requested, or no item:** it doesn't run, and the agent gets the fixed text for
  that answer;
- **still pending:** the run parks again and nothing runs.

Then the turn's remaining calls run (each may itself park), and the tool loop carries on.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from swarmkit_runtime.mcp._approvals import (
    add_answer_text,
    answer_status,
    answer_text,
    connect_answer_text,
    is_add_item,
    is_connect_item,
    resumed_answer,
)
from swarmkit_runtime.mcp._governed import desktop_on_reject
from swarmkit_runtime.model_providers import CompletionResponse, Usage
from swarmkit_runtime.review import FileReviewQueue

from . import _parked
from ._helpers import ToolCallResult, _make_result, _progress
from ._parked import ParkedTurn, ToolApprovalDeferredError, TurnParked, waiting_for
from ._skill_executor import DENIED_MARK

_log = logging.getLogger(__name__)
_DESKTOP_ID = re.compile(r'"desktop_id":\s*"([^"]+)"')


async def resume_parked_turn(
    turn: ParkedTurn,
    *,
    agent: Any,
    agent_id: str,
    tools: list[Any],
    model_name: str,
    system_prompt: str | None,
    model_provider: Any,
    mcp_manager: Any,
    command_packs: Any,
    governance: Any,
    verbose: str,
    workspace_root: Path,
    run_id: str,
    tool_model_name: str | None = None,
    tool_model_provider: Any = None,
) -> dict[str, Any]:
    from ._tool_loop import _handle_skill_tool_calls, _run_tool_loop  # noqa: PLC0415

    tool = turn.parked.tool_name or ""
    item = FileReviewQueue(workspace_root).get(turn.review_id)
    if item is not None and item.status == "pending":
        _progress(f"[{agent_id}] still waiting for {waiting_for(tool, turn.review_id)}")
        raise ToolApprovalDeferredError(agent_id, tool, turn.review_id)
    if item is None:
        _log.warning(
            "review item %s for a parked %s call is gone; treating it as unanswered",
            turn.review_id,
            tool,
        )

    # At most once: the turn is discarded before anything runs, so a crash after the approved call
    # ran can't run it a second time on the next resume.
    _parked.discard(workspace_root, run_id, agent_id)
    _progress(f"[{agent_id}] resuming at {tool} ({item.status if item else 'no answer'})")

    def one(*blocks: Any) -> CompletionResponse:
        return CompletionResponse(content=list(blocks), stop_reason="tool_use", usage=Usage())

    if item is not None and item.status == "approved":
        try:
            with resumed_answer(item):
                ran = await _handle_skill_tool_calls(
                    one(turn.parked),
                    agent,
                    model_provider,
                    model_name,
                    mcp_manager=mcp_manager,
                    command_packs=command_packs,
                    governance=governance,
                )
        except TurnParked as parked:
            # The same call parks again for something else: connected, it now needs approval
            # (connect-in-chat §4). Park the turn where it was, with the calls after it still to
            # run, so the next answer resumes it once more.
            parked.done = [*turn.done, *parked.done]
            parked.rest = [*parked.rest, *turn.rest]
            raise parked.at(turn.messages, turn.response) from None
        parked_results = ran or []
    else:
        # Not run, whatever the tier now says: a person said no, or nobody said yes.
        _granted, text = answer_text(item)
        output = item.output if item is not None else {}
        connect = item is not None and is_connect_item(item)
        if connect and item is not None and is_add_item(item):
            _added, text = add_answer_text(
                item, str(output.get("label") or ""), tuple(output.get("skills") or ())
            )
        elif connect:
            # Declined to connect an account: not a rejected action, so no desktop rule applies.
            _connected, text = connect_answer_text(item, str(output.get("label") or ""))
        elif output.get("provider") == "mcp":
            # A desktop's on_reject (§3); may raise to stop the run. The stored arguments can be
            # cut short, but the id comes first (keys are sorted), so a pattern still finds it.
            found = _DESKTOP_ID.search(str(output.get("arguments", "")))
            extra = await desktop_on_reject(
                mcp_manager,
                agent_id=agent_id,
                server_id=str(output.get("server", "")),
                tool_name=str(output.get("tool", "")),
                desktop_id=found.group(1) if found else "",
                status=answer_status(item),
                governance=governance,
            )
            text = f"{text} {extra}" if extra else text
        parked_results = [
            ToolCallResult(
                tool_use_id=turn.parked.tool_use_id or "call_parked",
                tool_name=tool,
                result=f"[skill:{tool}{DENIED_MARK}{text}",
            )
        ]

    rest_results: list[ToolCallResult] = []
    if turn.rest:
        try:
            rest_results = (
                await _handle_skill_tool_calls(
                    one(*turn.rest),
                    agent,
                    model_provider,
                    model_name,
                    mcp_manager=mcp_manager,
                    command_packs=command_packs,
                    governance=governance,
                )
                or []
            )
        except TurnParked as parked:
            # A later call in the same turn parks too: everything before it has now run.
            parked.done = [*turn.done, *parked_results, *parked.done]
            raise parked.at(turn.messages, turn.response) from None

    loop_result = await _run_tool_loop(
        turn.response,
        agent,
        turn.messages,
        tools,
        model_name,
        system_prompt,
        model_provider,
        mcp_manager,
        command_packs,
        governance,
        [*turn.done, *parked_results, *rest_results],
        verbose,
        tool_model_name=tool_model_name,
        tool_model_provider=tool_model_provider,
    )
    if isinstance(loop_result, dict):
        return loop_result
    return _make_result(agent_id, loop_result)
