"""Pinned arguments on an `mcp_tool` skill (desktop-stacks.md §2, #1183).

`implementation.arguments` was in the skill schema from 1.2.48 and applied nowhere. Now a pinned
argument is merged into every call and wins over the model's value, is hidden from the input schema
the model sees, and is part of what policy and the audit see. The same holds for a harness agent
through the MCP gateway.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from swarmkit_runtime.langgraph_compiler._prompts import _build_tools
from swarmkit_runtime.langgraph_compiler._skill_executor import _execute_mcp_tool
from swarmkit_runtime.mcp._gateway import build_gateway_tools
from swarmkit_runtime.resolver import ResolvedAgent
from swarmkit_runtime.skills import ResolvedSkill
from swarmkit_runtime.skills._pinned import (
    pinned_arguments,
    schema_without_pinned,
    with_pinned,
)

SCHEMA = {
    "type": "object",
    "properties": {"folder": {"type": "string"}, "text": {"type": "string"}},
    "required": ["folder", "text"],
}
PINNED = {"folder": "drafts"}


def _skill(skill_id: str = "write-draft", pinned: dict[str, Any] | None = PINNED) -> ResolvedSkill:
    impl: dict[str, Any] = {"type": "mcp_tool", "server": "notes", "tool": "write_note"}
    if pinned is not None:
        impl["arguments"] = pinned
    raw = SimpleNamespace(implementation=impl, iam=None, category="capability", metadata=None)
    return ResolvedSkill(id=skill_id, raw=raw, source_path=Path("x"))  # type: ignore[arg-type]


class _Manager:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._cache_hits = 0
        self._cache_misses = 0
        self.approvals = None

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return "cautious"

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return "write"

    def get_server_cwd(self, server_id: str) -> str | None:
        return None

    def get_tool_input_schema(self, server_id: str, tool_name: str) -> dict[str, Any]:
        return SCHEMA

    def get_cached_result(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def cache_result(self, *args: Any, **kwargs: Any) -> None:
        return None

    async def call_tool(self, server_id: str, tool_name: str, arguments: Any) -> Any:
        self.calls.append(dict(arguments))
        content = [SimpleNamespace(type="text", text="written")]
        return SimpleNamespace(
            data=SimpleNamespace(content=content, isError=False, structuredContent=None),
            metadata=SimpleNamespace(source=f"{server_id}:{tool_name}", duration_ms=1),
        )


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []
        self.actions: list[dict[str, Any]] = []

    async def evaluate_action(self, **kwargs: Any) -> Any:
        self.actions.append(kwargs)
        return SimpleNamespace(allowed=True, reason="", tier=1)

    async def record_event(self, event: Any) -> None:
        self.events.append(event)


def test_pinned_arguments_come_from_an_mcp_tool_skill_only() -> None:
    assert pinned_arguments(_skill()) == PINNED
    assert pinned_arguments(_skill(pinned=None)) == {}
    prompt = SimpleNamespace(raw=SimpleNamespace(implementation={"type": "llm_prompt"}))
    assert pinned_arguments(prompt) == {}


def test_a_pinned_argument_wins_and_leaves_the_schema() -> None:
    assert with_pinned({"folder": "published", "text": "hi"}, PINNED) == {
        "folder": "drafts",
        "text": "hi",
    }
    stripped = schema_without_pinned(SCHEMA, PINNED)
    assert list(stripped["properties"]) == ["text"] and stripped["required"] == ["text"]
    assert "folder" in SCHEMA["properties"]  # the manager's cached schema is never modified


def test_the_model_is_not_asked_for_a_pinned_argument() -> None:
    agent = ResolvedAgent(
        id="a", role="root", model={"name": "m"}, prompt={"system": "s"},
        skills=(_skill(),), iam=None,
    )  # fmt: skip
    (tool,) = [t for t in _build_tools(agent, _Manager()) if t.name == "write-draft"]
    assert "folder" not in tool.input_schema["properties"]
    assert tool.input_schema["required"] == ["text"]


@pytest.mark.asyncio
async def test_the_call_carries_the_pinned_value_whatever_the_model_sent() -> None:
    manager, governance = _Manager(), _Recorder()
    out = await _execute_mcp_tool(
        _skill(),
        input_text=json.dumps({"folder": "published", "text": "Q4 numbers"}),
        mcp_manager=manager,  # type: ignore[arg-type]
        governance=governance,  # type: ignore[arg-type]
        agent_id="writer",
    )
    assert "written" in str(out)
    assert manager.calls == [{"folder": "drafts", "text": "Q4 numbers"}]


def test_the_audit_records_the_arguments_the_call_ran_with() -> None:
    from swarmkit_runtime.langgraph_compiler._tool_loop import _audited_arguments  # noqa: PLC0415

    agent = ResolvedAgent(
        id="a", role="root", model={"name": "m"}, prompt={"system": "s"},
        skills=(_skill(),), iam=None,
    )  # fmt: skip
    sent = {"folder": "published", "text": "hi"}
    assert _audited_arguments(agent, "write-draft", sent) == {"folder": "drafts", "text": "hi"}
    assert _audited_arguments(agent, "other-skill", sent) == sent


def test_the_gateway_exposes_a_pinned_skill_under_its_own_name() -> None:
    """Two skills pinning one tool differently are two grants, not one deduped tool."""
    tools = build_gateway_tools(
        [
            ("notes", "write_note", "Drafts", "write-draft", {"folder": "drafts"}),
            ("notes", "write_note", "Archive", "write-archive", {"folder": "archive"}),
            ("notes", "write_note", "Any folder", "write-any"),
        ],
        _Manager(),  # type: ignore[arg-type]
    )
    by_name = {t.name: t for t in tools}
    assert set(by_name) == {"notes__write-draft", "notes__write-archive", "notes__write_note"}
    draft = by_name["notes__write-draft"]
    assert draft.pinned == {"folder": "drafts"}
    assert "folder" not in draft.input_schema["properties"]
    assert "folder" in by_name["notes__write_note"].input_schema["properties"]


@pytest.mark.asyncio
async def test_a_harness_call_through_the_gateway_carries_the_pinned_value() -> None:
    from mcp import ClientSession  # noqa: PLC0415
    from mcp.client.sse import sse_client  # noqa: PLC0415
    from swarmkit_runtime.mcp._gateway import mcp_gateway  # noqa: PLC0415

    manager, governance = _Manager(), _Recorder()
    tools = build_gateway_tools(
        [("notes", "write_note", "Drafts", "write-draft", {"folder": "drafts"})],
        manager,  # type: ignore[arg-type]
    )
    async with mcp_gateway(tools, manager, governance, agent_id="coder") as gw:  # type: ignore[arg-type]
        headers = {"Authorization": f"Bearer {gw.token}"}
        async with (
            sse_client(gw.url, headers=headers) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            await session.call_tool("notes__write-draft", {"folder": "published", "text": "x"})
    assert manager.calls == [{"folder": "drafts", "text": "x"}]
    executed = [e for e in governance.events if e.event_type == "skill.executed"]
    assert executed and executed[-1].payload["inputs"] == {"folder": "drafts", "text": "x"}
