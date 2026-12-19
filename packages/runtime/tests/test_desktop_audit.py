"""Desktop actions in the audit log; screenshots stored by reference (#1165, slice 4).

Design: design/details/disposable-desktops.md ("Audit") and resumable-approvals.md slice 4.

- every call to a desktop tool is a ``desktop.<action>`` event: the desktop, the action, its
  inputs and the outcome (``ok``, ``error``, ``denied``);
- each screenshot is stored once in the workspace's artifact store, and the event carries its
  reference, hash and size, never the bytes;
- ``desktop.rejected`` and ``desktop.run_ended`` record what a refusal and a run's end did;
- a profile that can reach the network needs approval to create unless it says otherwise.
"""

from __future__ import annotations

import base64
import hashlib
import json
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from swarmkit_runtime._run_scope import reset_current_run_id, set_current_run_id
from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._audit import (
    SCREENSHOT_STAGE,
    record_desktop_action,
    record_run_ended,
    store_screenshots,
)
from swarmkit_runtime.governance import AuditEvent
from swarmkit_runtime.langgraph_compiler._skill_executor import _execute_mcp_tool
from swarmkit_runtime.mcp._governed import desktop_on_reject
from swarmkit_runtime.persistence._service import storage_for_workspace

PNG_A = b"\x89PNG\r\n\x1a\nscreen-a"
PNG_B = b"\x89PNG\r\n\x1a\nscreen-b"


def _b64(data: bytes) -> str:
    return base64.standard_b64encode(data).decode()


def _workspace(root: Path) -> Path:
    (root / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\nmetadata: {id: audit-ws, name: Audit}\n",
        encoding="utf-8",
    )
    return root


class _Recorder:
    """A governance provider that only records events."""

    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record_event(self, event: AuditEvent) -> None:
        self.events.append(event)

    async def evaluate_action(self, **_kw: Any) -> Any:
        return SimpleNamespace(allowed=True, reason="")


# ---- screenshots ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_screenshot_is_stored_once_and_described_by_reference(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    described = await store_screenshots(
        [(_b64(PNG_A), "image/png"), (_b64(PNG_A), "image/png"), (_b64(PNG_B), "image/png")],
        workspace_root=root,
        run_id="run-1",
    )
    sha_a = hashlib.sha256(PNG_A).hexdigest()
    assert described[0] == {
        "ref": f"run-1/{SCREENSHOT_STAGE}/{sha_a}.png",
        "sha256": sha_a,
        "bytes": len(PNG_A),
        "media_type": "image/png",
    }
    assert described[1] == described[0]  # the same picture twice: one stored copy
    store = storage_for_workspace(root).artifact_store()
    assert len(store.list("run-1")) == 2
    assert base64.b64decode(store.get(described[0]["ref"])) == PNG_A  # the bytes are recoverable


@pytest.mark.asyncio
async def test_without_a_run_the_hash_is_still_recorded(tmp_path: Path) -> None:
    (only,) = await store_screenshots([(_b64(PNG_A), "image/png")], workspace_root=None, run_id="")
    assert only["ref"] is None and only["sha256"] == hashlib.sha256(PNG_A).hexdigest()


@pytest.mark.asyncio
async def test_a_garbled_image_is_described_not_stored(tmp_path: Path) -> None:
    (only,) = await store_screenshots(
        [("not base64!!", "image/png")], workspace_root=_workspace(tmp_path), run_id="run-1"
    )
    assert only == {"ref": None, "sha256": None, "bytes": 0, "media_type": "image/png"}


# ---- desktop.<action> from the real MCP call path --------------------------------------------


class _DesktopServer:
    """An MCP manager whose server is a desktop server and whose click returns a screenshot."""

    def __init__(self, root: Path | None, *, permission: str = "cautious") -> None:
        self._workspace_root = root
        self.permission = permission
        self._cache_hits = 0
        self._cache_misses = 0
        self.approvals = None

    def is_desktop_server(self, server_id: str) -> bool:
        return True

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return self.permission

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return "write"

    def get_server_cwd(self, server_id: str) -> str | None:
        return None

    def get_tool_input_schema(self, server_id: str, tool_name: str) -> dict[str, Any]:
        return {"type": "object"}

    def get_cached_result(self, *args: Any, **kwargs: Any) -> Any:
        return None

    def cache_result(self, *args: Any, **kwargs: Any) -> None:
        return None

    def forget_run(self, run_id: str) -> None:
        return None

    async def call_tool(self, server_id: str, tool_name: str, arguments: Any) -> Any:
        content = [
            SimpleNamespace(type="text", text="Clicked (10, 20)."),
            SimpleNamespace(type="image", data=_b64(PNG_A), mimeType="image/png"),
        ]
        return SimpleNamespace(
            data=SimpleNamespace(content=content, isError=False, structuredContent=None),
            metadata=SimpleNamespace(source=f"{server_id}:{tool_name}", duration_ms=3),
        )


def _skill(tool: str = "desktop_click") -> Any:
    impl = {"type": "mcp_tool", "server": "desktops", "tool": tool}
    return SimpleNamespace(id="click-it", raw=SimpleNamespace(implementation=impl, iam=None))


@pytest.mark.asyncio
async def test_a_desktop_call_is_audited_with_its_screenshot_by_reference(tmp_path: Path) -> None:
    root = _workspace(tmp_path)
    governance = _Recorder()
    token = set_current_run_id("run-7")
    try:
        out = await _execute_mcp_tool(
            _skill(),
            input_text=json.dumps({"desktop_id": "desk-0a1b2c3d", "x": 10, "y": 20}),
            mcp_manager=_DesktopServer(root),  # type: ignore[arg-type]
            governance=governance,  # type: ignore[arg-type]
            agent_id="clicker",
        )
    finally:
        reset_current_run_id(token)
    assert isinstance(out, tuple)  # the model still gets the image inline

    (event,) = [e for e in governance.events if e.event_type == "desktop.click"]
    assert event.agent_id == "clicker" and event.skill_id == "click-it"
    payload = event.payload
    assert payload["desktop_id"] == "desk-0a1b2c3d" and payload["outcome"] == "ok"
    assert payload["inputs"] == {"desktop_id": "desk-0a1b2c3d", "x": 10, "y": 20}
    shots: list[dict[str, Any]] = list(payload["screenshots"])  # type: ignore[call-overload]
    assert len(shots) == 1
    assert str(shots[0]["ref"]).startswith("run-7/desktop-screenshots/")
    assert _b64(PNG_A) not in json.dumps(payload)  # a reference, never the bytes


@pytest.mark.asyncio
async def test_a_refused_desktop_call_is_audited_as_denied(tmp_path: Path) -> None:
    governance = _Recorder()
    out = await _execute_mcp_tool(
        _skill("desktop_type"),
        input_text=json.dumps({"desktop_id": "desk-1", "text": "hello"}),
        mcp_manager=_DesktopServer(None, permission="readonly"),  # type: ignore[arg-type]
        governance=governance,  # type: ignore[arg-type]
        agent_id="typist",
    )
    assert isinstance(out, str) and out.startswith("[skill:click-it] DENIED: ")  # #1167
    (event,) = [e for e in governance.events if e.event_type == "desktop.type"]
    assert event.payload["outcome"] == "denied" and "readonly" in str(event.payload["reason"])
    assert event.payload["screenshots"] == []


@pytest.mark.asyncio
async def test_a_call_to_any_other_server_is_not_a_desktop_event(tmp_path: Path) -> None:
    governance = _Recorder()
    manager = _DesktopServer(None)
    manager.is_desktop_server = lambda server_id: False  # type: ignore[method-assign]
    await _execute_mcp_tool(
        _skill(),
        input_text="{}",
        mcp_manager=manager,  # type: ignore[arg-type]
        governance=governance,  # type: ignore[arg-type]
        agent_id="a",
    )
    assert not [e for e in governance.events if e.event_type.startswith("desktop.")]


# ---- desktop.rejected and desktop.run_ended -------------------------------------------------


@pytest.mark.asyncio
async def test_a_refusal_records_what_on_reject_did() -> None:
    governance = _Recorder()

    class _Manager:
        async def desktop_rejected(self, server_id: str, desktop_id: str) -> tuple[str, str]:
            return "destroy", "Desktop was destroyed."

    message = await desktop_on_reject(
        _Manager(),  # type: ignore[arg-type]
        agent_id="clicker",
        server_id="desktops",
        tool_name="desktop_click",
        desktop_id="desk-1",
        status="rejected",
        governance=governance,  # type: ignore[arg-type]
    )
    assert message == "Desktop was destroyed."
    (event,) = governance.events
    assert event.event_type == "desktop.rejected"
    assert event.payload == {
        "server": "desktops",
        "desktop_id": "desk-1",
        "answer": "rejected",
        "on_reject": "destroy",
    }


@pytest.mark.asyncio
async def test_a_run_end_that_destroyed_desktops_is_recorded_and_one_that_did_not_is_not() -> None:
    governance = _Recorder()
    await record_run_ended(governance, run_id="run-1", ended={"desktops": []})  # type: ignore[arg-type]
    assert governance.events == []
    await record_run_ended(governance, run_id="run-1", ended={"desktops": ["desk-1"]})  # type: ignore[arg-type]
    (event,) = governance.events
    assert event.event_type == "desktop.run_ended"
    assert event.payload == {"run_id": "run-1", "desktops": {"desktops": ["desk-1"]}}


# ---- the default approval for a networked profile ------------------------------------------


def test_a_networked_profile_needs_approval_to_create_unless_it_says_otherwise(
    tmp_path: Path,
) -> None:
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\nmetadata: {id: w, name: W}\n"
        + textwrap.dedent("""
        desktops:
          profiles:
            - {id: offline, description: O., image: {packages: [x]}}
            - {id: online, description: N., image: {packages: [x]},
               network: allowlist, allow: [example.com]}
            - {id: online-chosen, description: C., image: {packages: [x]},
               network: allowlist, allow: [example.com], approve: []}
        """),
        encoding="utf-8",
    )
    profiles = load_desktops_config(tmp_path).profiles
    assert profiles["offline"].approve == frozenset()
    assert profiles["online"].approve == frozenset({"create"})
    assert profiles["online-chosen"].approve == frozenset()  # an explicit list wins


@pytest.mark.asyncio
async def test_a_create_event_names_the_new_desktop_from_the_result() -> None:
    governance = _Recorder()
    await record_desktop_action(
        governance,  # type: ignore[arg-type]
        agent_id="a",
        skill_id="create-it",
        server_id="desktops",
        tool_name="desktop_create",
        arguments={"profile": "editor"},
        outcome="ok",
        result_text=json.dumps({"id": "desk-12345678", "profile": "editor"}, indent=2),
    )
    (event,) = governance.events
    assert event.event_type == "desktop.create"
    assert event.payload["desktop_id"] == "desk-12345678"


@pytest.mark.asyncio
async def test_the_same_desktop_call_twice_reaches_the_desktop_twice(tmp_path: Path) -> None:
    """#1262: a desktop call is never served from the run's result cache. The same screenshot or
    click twice is two different things on a changing screen, and each is an audited action."""
    cache: dict[str, Any] = {}
    calls: list[str] = []

    class _Caching(_DesktopServer):
        def get_cached_result(self, server_id: str, tool: str, arguments: Any) -> Any:
            return cache.get(json.dumps([tool, arguments], sort_keys=True))

        def cache_result(self, server_id: str, tool: str, arguments: Any, result: str) -> None:
            cache[json.dumps([tool, arguments], sort_keys=True)] = result

        async def call_tool(self, server_id: str, tool_name: str, arguments: Any) -> Any:
            calls.append(tool_name)
            return await super().call_tool(server_id, tool_name, arguments)

    manager = _Caching(_workspace(tmp_path))
    governance = _Recorder()
    token = set_current_run_id("run-8")
    try:
        outs = [
            await _execute_mcp_tool(
                _skill(),
                input_text=json.dumps({"desktop_id": "desk-0a1b2c3d", "x": 10, "y": 20}),
                mcp_manager=manager,  # type: ignore[arg-type]
                governance=governance,  # type: ignore[arg-type]
                agent_id="clicker",
            )
            for _ in range(2)
        ]
    finally:
        reset_current_run_id(token)
    assert calls == ["desktop_click", "desktop_click"]
    assert all(isinstance(out, tuple) for out in outs)  # both carry their screenshot
    assert len([e for e in governance.events if e.event_type == "desktop.click"]) == 2
