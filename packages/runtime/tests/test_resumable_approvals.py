"""A `strict` call that nobody answers in time parks the run; an answer resumes it at that call.

Design: design/details/resumable-approvals.md. The behaviour that matters, end to end:

- the run parks (``ToolApprovalDeferredError``) instead of failing the call;
- resuming doesn't call the model again for the turn that parked: the scripted model below counts
  its calls, and the count is the whole proof;
- calls in the same turn that ran before the park don't run twice; the ones after it run once;
- approved runs the call, rejected and changes-requested don't, and the agent sees the answer in
  the runtime's fixed words, including a reviewer's comment on an approval;
- a resume while the item is still pending parks again without doing anything.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.langgraph_compiler._parked import ToolApprovalDeferredError
from swarmkit_runtime.mcp._approvals import (
    ApprovalPending,
    InboxToolApprovals,
    RunApprovals,
    ToolCallRequest,
    answer_text,
    parking_enabled,
)
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Message, Usage
from swarmkit_runtime.review import FileReviewQueue, ReviewItem

_WS = """apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: parked, name: Parked}
governance: {provider: mock}
memory: {enabled: false}
approvals: {inline_wait_seconds: 0}
mcp_servers:
  - id: fs
    transport: stdio
    command: ["python3", "-c", "pass"]
    permission: strict
"""
_SKILL = """apiVersion: swarmkit/v1
kind: Skill
metadata: {{id: {id}, name: {id}, description: A tool for the test.}}
category: capability
implementation: {{type: mcp_tool, server: fs, tool: {tool}}}
provenance: {{authored_by: human, version: 1.0.0}}
"""
_TOPO = """apiVersion: swarmkit/v1
kind: Topology
metadata: {name: files, version: 0.1.0}
agents:
  root:
    id: writer
    role: root
    model: {provider: mock, name: m}
    prompt: {system: write}
    skills: [read-file, write-file]
"""


class _Manager:
    """An MCP manager whose `write_file` is strict and `read_file` open; it records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._cache_hits = 0
        self._cache_misses = 0

    def get_cached_result(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def cache_result(self, *args: Any, **kwargs: Any) -> None:
        return None

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return "strict" if tool_name == "write_file" else "open"

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return "unknown"

    def get_tool_input_schema(self, server_id: str, tool_name: str) -> dict[str, Any]:
        return {"type": "object"}

    def get_server_cwd(self, server_id: str) -> str | None:
        return None

    async def start_required(self, required: set[str]) -> None:
        return None

    async def close_all(self) -> None:
        return None

    async def call_tool(self, server_id: str, tool_name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append((tool_name, arguments))
        text = SimpleNamespace(type="text", text=f"{tool_name} ok")
        meta = SimpleNamespace(source=f"fs/{tool_name}", duration_ms=1)
        return SimpleNamespace(data=SimpleNamespace(content=[text], isError=False), metadata=meta)


class _Scripted:
    """A model that answers from a script and keeps every request it was sent."""

    provider_id = "mock"

    def __init__(self, *responses: CompletionResponse) -> None:
        self._script = list(responses)
        self.requests: list[Any] = []

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.requests.append(request)
        if self._script:
            return self._script.pop(0)
        return _text("done")


def _text(text: str) -> CompletionResponse:
    return CompletionResponse(
        content=(ContentBlock(type="text", text=text),),
        stop_reason="end_turn",
        usage=Usage(input_tokens=1, output_tokens=1),
    )


def _calls(*names: str) -> CompletionResponse:
    blocks = tuple(
        ContentBlock(
            type="tool_use",
            tool_name=name,
            tool_input={"path": f"{name}-{i}.txt"},
            tool_use_id=f"t{i}",
        )
        for i, name in enumerate(names)
    )
    return CompletionResponse(
        content=blocks, stop_reason="tool_use", usage=Usage(input_tokens=1, output_tokens=1)
    )


def _runtime(tmp_path: Path, model: _Scripted, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("SWARMKIT_PROVIDER", "mock")
    monkeypatch.setenv("SWARMKIT_QUIET", "1")
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    (ws / "topologies").mkdir()
    (ws / "workspace.yaml").write_text(_WS)
    for sid, tool in (("read-file", "read_file"), ("write-file", "write_file")):
        (ws / "skills" / f"{sid}.yaml").write_text(_SKILL.format(id=sid, tool=tool))
    (ws / "topologies" / "files.yaml").write_text(_TOPO)
    rt = WorkspaceRuntime.from_workspace_path(ws)
    manager = _Manager()
    rt._mcp_manager = manager  # type: ignore[assignment]
    registry = rt._provider_registry
    for key in list(getattr(registry, "_providers", {})):
        registry._providers[key] = model
    return rt, manager, ws


def _results_seen(request: Any) -> list[str]:
    """The tool results the model was shown in its last user message."""
    last: Message = request.messages[-1]
    assert not isinstance(last.content, str)
    return [str(b.tool_result) for b in last.content if b.type == "tool_result"]


async def _park(rt: Any, ws: Path) -> ReviewItem:
    with pytest.raises(ToolApprovalDeferredError) as parked:
        await rt.run("files", "Write it", thread_id="run-1")
    item = FileReviewQueue(ws).get(parked.value.review_id)
    assert item is not None and item.status == "pending"
    assert item.output["run_id"] == "run-1"
    return item


@pytest.mark.asyncio
async def test_approved_resumes_at_the_call_without_asking_the_model_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("read-file", "write-file", "read-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)
    # The call before the strict one ran; the strict one and the one after it didn't.
    assert [c[0] for c in manager.calls] == ["read_file"]
    assert len(model.requests) == 1
    assert (ws / ".swarmkit" / "parked" / "run-1" / "writer.json").is_file()

    FileReviewQueue(ws).resolve(item.id, "approved", "only that file")
    result = await rt.resume("files", "run-1")

    # One more model call in total: the one after the tool results. The turn that parked was
    # restored, not asked for again.
    assert len(model.requests) == 2
    assert [c[0] for c in manager.calls] == ["read_file", "write_file", "read_file"]
    seen = _results_seen(model.requests[-1])
    assert len(seen) == 3
    assert 'Reviewer an operator approved this call and added: "only that file"' in seen[1]
    assert result.output == "done"
    assert not (ws / ".swarmkit" / "parked" / "run-1" / "writer.json").exists()


@pytest.mark.asyncio
async def test_rejected_does_not_run_and_the_agent_is_told_why(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)
    FileReviewQueue(ws).resolve(item.id, "rejected", "not without a ticket")
    await rt.resume("files", "run-1")

    assert manager.calls == []
    (seen,) = _results_seen(model.requests[-1])
    assert 'rejected this call: "not without a ticket"' in seen
    assert "Don't repeat it as it was" in seen


@pytest.mark.asyncio
async def test_changes_requested_does_not_run_and_says_what_to_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)
    FileReviewQueue(ws).request_changes(item.id, "write to drafts/ instead")
    await rt.resume("files", "run-1")

    assert manager.calls == []
    (seen,) = _results_seen(model.requests[-1])
    assert 'asked for changes: "write to drafts/ instead"' in seen
    assert "a new call is reviewed again" in seen


@pytest.mark.asyncio
async def test_a_resume_while_still_pending_parks_again_and_does_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)
    with pytest.raises(ToolApprovalDeferredError) as again:
        await rt.resume("files", "run-1")

    assert again.value.review_id == item.id
    assert manager.calls == []
    assert len(model.requests) == 1
    assert (ws / ".swarmkit" / "parked" / "run-1" / "writer.json").is_file()


@pytest.mark.asyncio
async def test_a_gone_item_is_treated_as_unanswered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)
    (ws / ".swarmkit" / "reviews" / f"{item.id}.json").unlink()
    await rt.resume("files", "run-1")

    assert manager.calls == []
    (seen,) = _results_seen(model.requests[-1])
    assert "the request expired" in seen


# ---- the approver on its own ----


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def _approver(tmp_path: Path, **kw: Any) -> tuple[InboxToolApprovals, FileReviewQueue]:
    queue = FileReviewQueue(tmp_path)
    clock = _Clock()
    return InboxToolApprovals(queue, clock=clock, sleep=clock.sleep, **kw), queue


_CALL = ToolCallRequest(agent_id="a", server_id="fs", tool_name="write_file", run_id="r")


@pytest.mark.asyncio
async def test_unanswered_parks_only_where_parking_is_allowed(tmp_path: Path) -> None:
    approvals, _queue = _approver(tmp_path, inline_wait_seconds=5)
    with parking_enabled(), pytest.raises(ApprovalPending):
        await approvals.request(_CALL, None)
    # Outside an agent node (an MCP front door, the harness gateway) it's a denial, as before.
    outcome = await approvals.request(_CALL, None)
    assert not outcome.granted
    assert "No one answered within 5 s; the request expired" in outcome.reason


@pytest.mark.asyncio
async def test_park_off_denies_after_the_inline_wait(tmp_path: Path) -> None:
    approvals, _queue = _approver(tmp_path, inline_wait_seconds=1, park=False)
    with parking_enabled():
        outcome = await approvals.request(_CALL, None)
    assert not outcome.granted and outcome.responder == "timeout"


def test_a_change_request_needs_a_comment(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="needs a comment"):
        FileReviewQueue(tmp_path).request_changes("x", "  ")


@pytest.mark.parametrize(
    ("status", "comment", "granted", "words"),
    [
        ("approved", "", True, "approved by ops"),
        ("approved", "be brief", True, 'Reviewer ops approved this call and added: "be brief"'),
        ("rejected", "", False, "ops rejected this call: (no reason given)"),
        ("changes-requested", "smaller", False, 'ops asked for changes: "smaller"'),
        ("pending", "", False, "the request expired"),
    ],
)
def test_each_answer_has_fixed_words(status: str, comment: str, granted: bool, words: str) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    item = ReviewItem(
        id="mcp-1",
        topology_id="t",
        agent_id="a",
        skill_id="s",
        output={},
        verdict={},
        reason="",
        timestamp=datetime.now(tz=UTC),
        status=status,  # type: ignore[arg-type]
        resolved_by="ops",
        comment=comment,
    )
    got_granted, text = answer_text(item)
    assert got_granted is granted
    assert words in text


@pytest.mark.asyncio
async def test_policy_is_checked_again_on_resume(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approval is for the call, not a bypass: the server turned readonly while the run was
    parked, so the approved write is refused on resume and never reaches the server."""
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)
    FileReviewQueue(ws).resolve(item.id, "approved", "")
    monkeypatch.setattr(manager, "get_permission", lambda server_id, tool_name: "readonly")
    await rt.resume("files", "run-1")

    assert manager.calls == []
    (seen,) = _results_seen(model.requests[-1])
    assert "DENIED" in seen


def test_the_agent_is_told_who_answered() -> None:
    """#1171: with a resolver recorded, the fixed words name them, not "an operator"."""
    from datetime import UTC, datetime  # noqa: PLC0415

    item = ReviewItem(
        id="r", topology_id="t", agent_id="a", skill_id="s", output={}, verdict={}, reason="",
        timestamp=datetime.now(tz=UTC), status="approved", comment="only that file",
        resolved_by="alice@example.com",
    )  # fmt: skip
    granted, text = answer_text(item)
    assert granted
    assert 'Reviewer alice@example.com approved this call and added: "only that file"' in text


@pytest.mark.asyncio
async def test_a_resumed_chat_run_parks_at_once_on_its_next_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A chat run parks at once on a card (#1238), its resume too (#1259): the resumed run keeps
    its labels, so its second card isn't held back by the workspace's inline wait."""
    import asyncio  # noqa: PLC0415

    from swarmkit_runtime.mcp._approvals import CHAT_LABEL  # noqa: PLC0415

    model = _Scripted(_calls("write-file"), _calls("write-file"))
    rt, _manager, ws = _runtime(tmp_path, model, monkeypatch)
    rt._run_approvals = lambda: RunApprovals(
        approver=InboxToolApprovals(FileReviewQueue(ws)), inline_wait_seconds=30, park=True
    )
    chat = {CHAT_LABEL: "thread-1"}
    with pytest.raises(ToolApprovalDeferredError) as first:
        await asyncio.wait_for(rt.run("files", "Write", thread_id="run-1", labels=chat), 10)
    FileReviewQueue(ws).resolve(first.value.review_id, "approved", "")
    with pytest.raises(ToolApprovalDeferredError) as second:
        await asyncio.wait_for(rt.resume("files", "run-1", labels=chat), 10)
    assert second.value.review_id != first.value.review_id


@pytest.mark.asyncio
async def test_a_resumed_call_that_parks_again_parks_the_run_once_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approved, the call parks again for something else (connected, it now needs approval:
    connect-in-chat §4, #1264). The run parks once more, with the calls after it still to run, and
    the second answer runs it. It used to fail the run with an empty error."""
    from datetime import UTC, datetime  # noqa: PLC0415

    from swarmkit_runtime.langgraph_compiler import _tool_loop  # noqa: PLC0415
    from swarmkit_runtime.langgraph_compiler._parked import TurnParked  # noqa: PLC0415

    model = _Scripted(_calls("write-file", "read-file"))
    rt, manager, ws = _runtime(tmp_path, model, monkeypatch)
    first = await _park(rt, ws)

    second = ReviewItem(
        id="mcp-second",
        topology_id="files",
        agent_id="writer",
        skill_id="write-file",
        output={"run_id": "run-1", "provider": "mcp", "server": "fs", "tool": "write_file"},
        verdict={},
        reason="needs approval too",
        timestamp=datetime.now(UTC),
    )
    FileReviewQueue(ws).submit(second)
    real = _tool_loop._handle_skill_tool_calls
    parks = [True]

    async def parks_once(response: Any, *args: Any, **kwargs: Any) -> Any:
        if parks and response.content[0].tool_name == "write-file":
            parks.pop()
            raise TurnParked(review_id="mcp-second", done=[], parked=response.content[0], rest=[])
        return await real(response, *args, **kwargs)

    monkeypatch.setattr(_tool_loop, "_handle_skill_tool_calls", parks_once)
    FileReviewQueue(ws).resolve(first.id, "approved", "")
    with pytest.raises(ToolApprovalDeferredError) as again:
        await rt.resume("files", "run-1")
    assert again.value.review_id == "mcp-second"
    assert manager.calls == []  # neither the parked call nor the one after it ran
    assert (ws / ".swarmkit" / "parked" / "run-1" / "writer.json").is_file()

    FileReviewQueue(ws).resolve("mcp-second", "approved", "")
    result = await rt.resume("files", "run-1")
    assert [c[0] for c in manager.calls] == ["write_file", "read_file"]
    assert len(model.requests) == 2  # the turn was restored twice, never asked for again
    assert result.output == "done"
