"""What a rejection does to a desktop, and desktops ending with their run.

Design: design/details/resumable-approvals.md §3 (``on_reject``) and §5 (ending with the run).
The desktop server's own side is in ``test_desktops.py``; this file is the runtime's side:

- a call to a desktop server carries the run in ``_meta``; a call to any other server doesn't;
- a rejected or expired call to a desktop applies its profile's ``on_reject``: ``destroy`` adds
  what happened to what the agent is told, ``stop`` stops the run; a change request doesn't;
- a run that ends (completes, fails, stops) ends its desktops; a run that parks doesn't.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from swarmkit_runtime._run_scope import reset_current_run_id, set_current_run_id
from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.langgraph_compiler._parked import ToolApprovalDeferredError
from swarmkit_runtime.mcp._client import DESKTOP_END_RUN, MCPClientManager
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Message, Usage
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.review._hitl import RunStoppedError

_WS = """apiVersion: swarmkit/v1
kind: Workspace
metadata: {{id: desk-life, name: Desk life}}
governance: {{provider: mock}}
memory: {{enabled: false}}
approvals: {{inline_wait_seconds: 0, park: {park}}}
mcp_servers:
  - id: desktops
    transport: stdio
    command: ["python3", "-c", "pass"]
    permission: strict
"""
_SKILL = """apiVersion: swarmkit/v1
kind: Skill
metadata: {{id: {id}, name: {id}, description: A desktop tool for the test.}}
category: capability
implementation: {{type: mcp_tool, server: desktops, tool: {tool}}}
provenance: {{authored_by: human, version: 1.0.0}}
"""
_TOPO = """apiVersion: swarmkit/v1
kind: Topology
metadata: {name: desk, version: 0.1.0}
agents:
  root:
    id: clicker
    role: root
    model: {provider: mock, name: m}
    prompt: {system: click}
    skills: [desktop-click]
"""


class _Desktops:
    """A desktop server as the runtime sees it: strict clicks, a fixed on_reject, a record."""

    def __init__(self, on_reject: str = "keep") -> None:
        self.on_reject = on_reject
        self.calls: list[str] = []
        self.rejected: list[tuple[str, str]] = []
        self.ended: list[str] = []
        self._cache_hits = 0
        self._cache_misses = 0

    def get_cached_result(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def cache_result(self, *args: Any, **kwargs: Any) -> None:
        return None

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return "strict"

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return "write"

    def get_tool_input_schema(self, server_id: str, tool_name: str) -> dict[str, Any]:
        return {"type": "object"}

    def get_server_cwd(self, server_id: str) -> str | None:
        return None

    async def start_required(self, required: set[str]) -> None:
        return None

    async def close_all(self) -> None:
        return None

    async def call_tool(self, server_id: str, tool_name: str, arguments: dict[str, Any]) -> Any:
        self.calls.append(tool_name)
        text = SimpleNamespace(type="text", text=f"{tool_name} ok")
        meta = SimpleNamespace(source=f"{server_id}/{tool_name}", duration_ms=1)
        return SimpleNamespace(data=SimpleNamespace(content=[text], isError=False), metadata=meta)

    async def desktop_rejected(self, server_id: str, desktop_id: str) -> tuple[str, str]:
        self.rejected.append((server_id, desktop_id))
        if self.on_reject == "destroy":
            return "destroy", f"Desktop {desktop_id} was destroyed. Don't use it again."
        if self.on_reject == "stop":
            return "stop", "The run stops because the call was not approved."
        return "keep", ""

    async def end_run_desktops(self, run_id: str) -> None:
        self.ended.append(run_id)


class _Scripted:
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
        return CompletionResponse(
            content=(ContentBlock(type="text", text="done"),),
            stop_reason="end_turn",
            usage=Usage(input_tokens=1, output_tokens=1),
        )


def _click() -> CompletionResponse:
    block = ContentBlock(
        type="tool_use",
        tool_name="desktop-click",
        tool_input={"desktop_id": "desk-0a1b2c3d", "x": 10, "y": 20},
        tool_use_id="t0",
    )
    return CompletionResponse(
        content=(block,), stop_reason="tool_use", usage=Usage(input_tokens=1, output_tokens=1)
    )


def _runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    on_reject: str = "keep",
    park: bool = True,
) -> tuple[Any, _Desktops, _Scripted, Path]:
    monkeypatch.setenv("SWARMKIT_PROVIDER", "mock")
    monkeypatch.setenv("SWARMKIT_QUIET", "1")
    ws = tmp_path / "ws"
    (ws / "skills").mkdir(parents=True)
    (ws / "topologies").mkdir()
    (ws / "workspace.yaml").write_text(_WS.format(park=str(park).lower()))
    (ws / "skills" / "desktop-click.yaml").write_text(
        _SKILL.format(id="desktop-click", tool="desktop_click")
    )
    (ws / "topologies" / "desk.yaml").write_text(_TOPO)
    rt = WorkspaceRuntime.from_workspace_path(ws)
    desktops = _Desktops(on_reject)
    rt._mcp_manager = desktops  # type: ignore[assignment]
    model = _Scripted(_click())
    registry = rt._provider_registry
    for key in list(getattr(registry, "_providers", {})):
        registry._providers[key] = model
    return rt, desktops, model, ws


def _seen(model: _Scripted) -> str:
    last: Message = model.requests[-1].messages[-1]
    assert not isinstance(last.content, str)
    return " ".join(str(b.tool_result) for b in last.content if b.type == "tool_result")


async def _park(rt: Any, ws: Path) -> str:
    with pytest.raises(ToolApprovalDeferredError) as parked:
        await rt.run("desk", "Click it", thread_id="run-1")
    return parked.value.review_id


# ---- on_reject (§3) ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_rejected_call_destroys_the_desktop_when_the_profile_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, desktops, model, ws = _runtime(tmp_path, monkeypatch, on_reject="destroy")
    review_id = await _park(rt, ws)
    assert desktops.ended == []  # parked: its desktops wait with it

    FileReviewQueue(ws).resolve(review_id, "rejected", "not that button")
    await rt.resume("desk", "run-1")

    assert desktops.calls == []  # the click never ran
    assert desktops.rejected == [("desktops", "desk-0a1b2c3d")]
    seen = _seen(model)
    assert 'rejected this call: "not that button"' in seen
    assert "Desktop desk-0a1b2c3d was destroyed. Don't use it again." in seen
    assert desktops.ended == ["run-1"]  # the resumed run completed: its desktops end


@pytest.mark.asyncio
async def test_a_rejected_call_stops_the_run_when_the_profile_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, desktops, _model, ws = _runtime(tmp_path, monkeypatch, on_reject="stop")
    review_id = await _park(rt, ws)

    FileReviewQueue(ws).resolve(review_id, "rejected", "this whole task is off")
    with pytest.raises(RunStoppedError) as stopped:
        await rt.resume("desk", "run-1")

    assert "The run stops" in stopped.value.reason
    assert desktops.calls == []
    assert desktops.ended == ["run-1"]  # a stop is an ending: its desktops are destroyed


@pytest.mark.asyncio
async def test_a_change_request_keeps_the_desktop_for_the_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rt, desktops, model, ws = _runtime(tmp_path, monkeypatch, on_reject="destroy")
    review_id = await _park(rt, ws)

    FileReviewQueue(ws).request_changes(review_id, "click Save, not Cancel")
    await rt.resume("desk", "run-1")

    assert desktops.rejected == []  # on_reject isn't asked: the agent retries on the same desktop
    assert 'asked for changes: "click Save, not Cancel"' in _seen(model)


@pytest.mark.asyncio
async def test_an_expired_call_applies_on_reject_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Parking off: nobody answers within the inline wait, so the call expires in place.
    rt, desktops, model, _ws = _runtime(tmp_path, monkeypatch, on_reject="destroy", park=False)
    await rt.run("desk", "Click it", thread_id="run-2")

    assert desktops.rejected == [("desktops", "desk-0a1b2c3d")]
    seen = _seen(model)
    assert "the request expired" in seen
    assert "was destroyed" in seen
    assert desktops.ended == ["run-2"]


@pytest.mark.asyncio
async def test_keep_says_nothing_more(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rt, desktops, model, ws = _runtime(tmp_path, monkeypatch, on_reject="keep")
    review_id = await _park(rt, ws)
    FileReviewQueue(ws).resolve(review_id, "rejected", "no")
    await rt.resume("desk", "run-1")
    assert desktops.rejected == [("desktops", "desk-0a1b2c3d")]
    assert "destroyed" not in _seen(model) and "stops" not in _seen(model)


# ---- the run id on the wire (§5) -----------------------------------------------------------


class _Session:
    def __init__(self) -> None:
        self.metas: list[Any] = []

    async def call_tool(
        self, name: str, arguments: Any = None, *, meta: dict[str, Any] | None = None
    ) -> Any:
        self.metas.append(meta)
        text = SimpleNamespace(
            type="text", text=json.dumps({"on_reject": "destroy", "message": "gone"})
        )
        return SimpleNamespace(content=[text], isError=False)


def _client(*, desktop: bool) -> tuple[MCPClientManager, _Session]:
    manager = MCPClientManager()
    session = _Session()
    tools: dict[str, dict[str, Any]] = {"desktop_click": {}}
    if desktop:
        tools[DESKTOP_END_RUN] = {}
    manager._tool_schemas["srv"] = tools
    manager._sessions["srv"] = session  # type: ignore[assignment]

    async def _get(server_id: str) -> Any:
        return session

    manager.get_session = _get  # type: ignore[method-assign]
    return manager, session


@pytest.mark.asyncio
async def test_only_a_desktop_server_is_told_the_run() -> None:
    token = set_current_run_id("run-9")
    try:
        desk, desk_session = _client(desktop=True)
        await desk.call_tool("srv", "desktop_click", {})
        other, other_session = _client(desktop=False)
        await other.call_tool("srv", "desktop_click", {})
    finally:
        reset_current_run_id(token)
    assert desk_session.metas == [{"swarmkit/run_id": "run-9"}]
    assert other_session.metas == [None]  # nothing changes for any other server


@pytest.mark.asyncio
async def test_ending_a_run_calls_each_running_desktop_server_with_that_run() -> None:
    manager, session = _client(desktop=True)
    await manager.end_run_desktops("run-3")
    assert session.metas == [{"swarmkit/run_id": "run-3"}]
    await manager.end_run_desktops("")  # no run: nothing to end
    assert len(session.metas) == 1


@pytest.mark.asyncio
async def test_on_reject_is_read_from_the_server() -> None:
    manager, _session = _client(desktop=True)
    assert await manager.desktop_rejected("srv", "desk-1") == ("destroy", "gone")
    plain, _ = _client(desktop=False)
    assert await plain.desktop_rejected("srv", "desk-1") == ("keep", "")


# ---- approve: (§6) -------------------------------------------------------------------------


class _AskingSession(_Session):
    """A desktop server whose profile approves `desktop_type` only."""

    def __init__(self, broken: bool = False) -> None:
        super().__init__()
        self.broken = broken
        self.asked: list[dict[str, Any]] = []

    async def call_tool(
        self, name: str, arguments: Any = None, *, meta: dict[str, Any] | None = None
    ) -> Any:
        if self.broken:
            raise RuntimeError("server gone")
        self.asked.append({"name": name, **(arguments or {})})
        verdict = "strict" if (arguments or {}).get("tool") == "desktop_type" else ""
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=verdict)], isError=False)


def _asking(*, broken: bool = False) -> tuple[MCPClientManager, _AskingSession]:
    manager, _ = _client(desktop=True)
    session = _AskingSession(broken)
    manager._sessions["srv"] = session  # type: ignore[assignment]

    async def _get(server_id: str) -> Any:
        return session

    manager.get_session = _get  # type: ignore[method-assign]
    return manager, session


@pytest.mark.asyncio
async def test_the_profile_makes_a_call_strict() -> None:
    manager, session = _asking()
    args = {"desktop_id": "desk-1", "text": "hello"}
    assert await manager.desktop_requires_approval("srv", "desktop_type", args)
    assert not await manager.desktop_requires_approval("srv", "desktop_click", args)
    assert session.asked[0] == {
        "name": "desktop_approval",
        "tool": "desktop_type",
        "desktop_id": "desk-1",
        "profile": "",
        "stack": "",
    }
    # The runtime's own lifecycle calls are never asked about.
    assert not await manager.desktop_requires_approval("srv", "desktop_end_run", {})
    assert len(session.asked) == 2


@pytest.mark.asyncio
async def test_a_create_from_an_agent_stack_always_waits_without_asking() -> None:
    """desktop-stacks.md §3: structural, decided by the runtime, not the server's answer."""
    manager, session = _asking()
    args = {"profile": "lab", "stack": "agent:lab-db@0123456789abcdef"}
    assert await manager.desktop_requires_approval("srv", "desktop_create", args)
    assert session.asked == []


@pytest.mark.asyncio
async def test_a_server_that_cannot_be_asked_fails_closed() -> None:
    manager, _ = _asking(broken=True)
    assert await manager.desktop_requires_approval("srv", "desktop_click", {"desktop_id": "d"})


@pytest.mark.asyncio
async def test_another_server_is_never_asked() -> None:
    plain, session = _client(desktop=False)
    assert not await plain.desktop_requires_approval("srv", "desktop_type", {})
    assert session.metas == []


@pytest.mark.asyncio
async def test_an_approved_action_waits_for_a_person_under_a_cautious_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """End to end through the runtime: the server's tier is not strict, the profile is."""
    rt, desktops, _model, ws = _runtime(tmp_path, monkeypatch)
    desktops.get_permission = lambda server_id, tool_name: "cautious"  # type: ignore[method-assign]
    asked: list[str] = []

    async def _requires(server_id: str, tool_name: str, arguments: Any) -> bool:
        asked.append(tool_name)
        return True

    desktops.desktop_requires_approval = _requires  # type: ignore[attr-defined]
    review_id = await _park(rt, ws)
    item = FileReviewQueue(ws).get(review_id)
    assert item is not None and item.output["tool"] == "desktop_click"
    assert asked == ["desktop_click"] and desktops.calls == []
