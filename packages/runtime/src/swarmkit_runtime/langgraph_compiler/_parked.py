"""A tool-loop turn parked on a person's approval (design/details/resumable-approvals.md §2).

LangGraph re-runs a parked node from its start, and an agent's node is its whole model loop, so a
plain park would repeat every model call on resume and the model could then ask for a different
call from the one the person approved. Instead the loop saves its place when a call parks:

- ``messages``: the conversation before the turn being run;
- ``response``: the model's turn whose tool calls are being run;
- ``done``: results of that turn's calls that already ran, so none runs twice;
- ``parked``: the call waiting for the person, and the review item it waits on;
- ``rest``: that turn's calls after it, not yet run.

The node restores it before its first model call. The file sits next to the review inbox, under
``.swarmkit/parked/<run>/<agent>.json``: like the inbox it's workspace state, and one file per agent
per run is all a run can have parked.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Message, Usage
from swarmkit_runtime.review._hitl import HITLDeferredError

from ._helpers import ToolCallResult

_SAFE = re.compile(r"[^A-Za-z0-9_.:-]")


class TurnParked(Exception):
    """A call in this turn awaits approval. Raised by the tool dispatch; the loop adds the messages
    and the response it was running, and the node saves it all and parks the run."""

    def __init__(
        self,
        *,
        review_id: str,
        done: list[ToolCallResult],
        parked: ContentBlock,
        rest: list[ContentBlock],
    ) -> None:
        self.review_id = review_id
        self.done = done
        self.parked = parked
        self.rest = rest
        self.messages: list[Message] | None = None
        self.response: CompletionResponse | None = None
        super().__init__(
            f"waiting for {waiting_for(parked.tool_name or '', review_id)} ({review_id})"
        )

    def at(self, messages: list[Message], response: CompletionResponse) -> TurnParked:
        """Record where in the loop this turn is: only the first (innermost) caller sets it."""
        if self.messages is None:
            self.messages = list(messages)
            self.response = response
        return self


def waiting_for(tool_name: str, review_id: str) -> str:
    """What a parked call waits for, in a person's words: an approval, or an account to connect
    (a connect item's id starts ``connect-``; connect-in-chat.md §1)."""
    if review_id.startswith("connect-"):
        if tool_name == "connections_add":  # an "add a provider" card (§4)
            return "a person to approve adding a provider"
        return f"an account to be connected for {tool_name}"
    return f"approval of {tool_name}"


class ToolApprovalDeferredError(HITLDeferredError):
    """The run parked on a tool call's approval. A subclass of :class:`HITLDeferredError`, so serve
    marks the job ``deferred`` and the CLI prints the resume steps without knowing about it."""

    def __init__(self, agent_id: str, tool_name: str, review_id: str) -> None:
        self.review_id = review_id
        super().__init__(
            agent_id,
            tool_name,
            f"waiting for {waiting_for(tool_name, review_id)} (review item {review_id})",
        )


@dataclass
class ParkedTurn:
    review_id: str
    messages: list[Message]
    response: CompletionResponse
    done: list[ToolCallResult]
    parked: ContentBlock
    rest: list[ContentBlock] = field(default_factory=list)


# ---- storage ----


def _path(root: Path, run_id: str, agent_id: str) -> Path:
    run_dir = root / ".swarmkit" / "parked" / _SAFE.sub("_", run_id)
    return run_dir / f"{_SAFE.sub('_', agent_id)}.json"


def save(root: Path, run_id: str, agent_id: str, turn: TurnParked) -> None:
    assert turn.messages is not None and turn.response is not None
    data = {
        "review_id": turn.review_id,
        "messages": [_message_out(m) for m in turn.messages],
        "response": [asdict(b) for b in turn.response.content],
        "stop_reason": turn.response.stop_reason,
        "done": [_result_out(r) for r in turn.done],
        "parked": asdict(turn.parked),
        "rest": [asdict(b) for b in turn.rest],
    }
    path = _path(root, run_id, agent_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)  # never a half-written turn


def load(root: Path, run_id: str, agent_id: str) -> ParkedTurn | None:
    path = _path(root, run_id, agent_id)
    if not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    return ParkedTurn(
        review_id=data["review_id"],
        messages=[_message_in(m) for m in data["messages"]],
        # Zero usage: the turn was paid for when it was made, and a resumed trace must not count
        # it twice.
        response=CompletionResponse(
            content=[ContentBlock(**b) for b in data["response"]],
            stop_reason=data.get("stop_reason", "tool_use"),
            usage=Usage(),
        ),
        done=[_result_in(r) for r in data["done"]],
        parked=ContentBlock(**data["parked"]),
        rest=[ContentBlock(**b) for b in data["rest"]],
    )


def discard(root: Path, run_id: str, agent_id: str) -> None:
    _path(root, run_id, agent_id).unlink(missing_ok=True)


def _message_out(m: Message) -> dict[str, Any]:
    content: Any = m.content if isinstance(m.content, str) else [asdict(b) for b in m.content]
    return {"role": m.role, "content": content}


def _message_in(d: dict[str, Any]) -> Message:
    content = d["content"]
    if not isinstance(content, str):
        content = [ContentBlock(**b) for b in content]
    return Message(role=d["role"], content=content)


def _result_out(r: ToolCallResult) -> dict[str, Any]:
    return {
        "tool_use_id": r.tool_use_id,
        "tool_name": r.tool_name,
        "result": r.result,
        "image_blocks": [asdict(b) for b in r.image_blocks],
    }


def _result_in(d: dict[str, Any]) -> ToolCallResult:
    return ToolCallResult(
        tool_use_id=d["tool_use_id"],
        tool_name=d["tool_name"],
        result=d["result"],
        image_blocks=[ContentBlock(**b) for b in d.get("image_blocks", [])],
    )
