"""MCP servers scoped to the run's context (dots-files.md §5, #1209).

A server's endpoint reads `{run.context.<key>}`, declared with the pattern its value must match;
the value comes from the run's labels (`context.<key>`), which an AG-UI run's context entries
become. Two runs with different values get different sessions, so one chat's agent never reaches
another chat's base. Real streamable-HTTP servers on loopback for the session tests.
"""

from __future__ import annotations

import contextlib
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.routing import Mount
from swarmkit_runtime._run_scope import reset_current_labels, set_current_labels
from swarmkit_runtime.mcp._client import MCPClientManager, MCPServerConfig, parse_mcp_servers
from swarmkit_runtime.mcp._run_context import (
    RunContextError,
    resolve_endpoint,
    validate_run_context,
)
from swarmkit_runtime.server._routes_ag_ui import run_context_labels
from swarmkit_schema.models.workspace import McpServer

PATTERN = "^dots-[0-9a-f]{4}$"


def _labels(**values: str) -> Any:
    return set_current_labels({f"context.{k}": v for k, v in values.items()})


# --------------------------------------------------------------------------- resolving


def test_the_value_comes_from_the_runs_labels() -> None:
    token = _labels(kb="dots-3f9a")
    try:
        url = resolve_endpoint("kb", "http://skb/mcp/{run.context.kb}", {"kb": PATTERN})
    finally:
        reset_current_labels(token)
    assert url == "http://skb/mcp/dots-3f9a"


@pytest.mark.parametrize("value", ["dots-3f9a/../admin", "other", "dots-3f9a?kb=x", "DOTS-3F9A"])
def test_a_value_that_doesnt_match_the_pattern_in_full_is_refused(value: str) -> None:
    token = _labels(kb=value)
    try:
        with pytest.raises(RunContextError, match="doesn't match"):
            resolve_endpoint("kb", "http://skb/mcp/{run.context.kb}", {"kb": PATTERN})
    finally:
        reset_current_labels(token)


def test_a_run_without_the_value_is_told_what_to_send() -> None:
    token = set_current_labels({})
    try:
        with pytest.raises(RunContextError, match="context `kb`"):
            resolve_endpoint("kb", "http://skb/mcp/{run.context.kb}", {"kb": PATTERN})
    finally:
        reset_current_labels(token)


# --------------------------------------------------------------------------- loading


def _server(**fields: Any) -> Any:
    return McpServer.model_validate({"id": "kb", "transport": "http", **fields})


def test_a_scoped_server_loads() -> None:
    cfg = parse_mcp_servers(
        [_server(endpoint="http://skb/mcp/{run.context.kb}", run_context={"kb": PATTERN})]
    )["kb"]
    assert cfg.run_context == {"kb": PATTERN}


@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"endpoint": "http://skb/mcp/{run.context.kb}"}, "doesn't declare 'kb'"),
        (
            {"endpoint": "http://skb/mcp", "run_context": {"kb": PATTERN}},
            "doesn't read {run.context.kb}",
        ),
        (
            {"endpoint": "http://skb/mcp/{run.context.kb}", "run_context": {"kb": "("}},
            "doesn't compile",
        ),
        ({"endpoint": "http://skb/mcp/{run.labels.kb}"}, "isn't a run-context placeholder"),
        (
            {
                "endpoint": "http://skb/mcp/{run.context.kb}",
                "run_context": {"kb": PATTERN},
                "headers": {"X-Base": "{run.context.kb}"},
            },
            "only `endpoint`",
        ),
    ],
)
def test_a_config_the_runtime_would_resolve_unsafely_is_refused(
    fields: dict[str, Any], says: str
) -> None:
    with pytest.raises(ValueError, match=says.replace("{", r"\{").replace("}", r"\}")):
        parse_mcp_servers([_server(**fields)])


def test_only_http_may_be_scoped() -> None:
    with pytest.raises(ValueError, match="transport: http"):
        validate_run_context("kb", "stdio", "{run.context.kb}", {"kb": PATTERN}, {})


# --------------------------------------------------------------------------- AG-UI context


def test_ag_ui_context_entries_become_labels() -> None:
    labels = run_context_labels(
        [
            {"description": "kb", "value": "dots-3f9a"},
            {"description": "swarmkit.tenant", "value": "acme"},
            {"description": "topology", "value": "chat"},  # the route's own
            {"description": "Bad Key", "value": "x"},
            {"description": "big", "value": "x" * 1000},
            {"description": "num", "value": 3},
        ]
    )
    assert labels == {"context.kb": "dots-3f9a", "context.tenant": "acme"}


# --------------------------------------------------------------------------- sessions


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _base(name: str) -> Any:
    mcp = FastMCP(name)

    @mcp.tool()
    def which() -> str:
        """Which base answered."""
        return name

    return mcp


@pytest.fixture
def two_bases() -> Iterator[str]:
    """`/mcp/dots-aaaa` and `/mcp/dots-bbbb`, each its own MCP server that says its name."""
    bases = {n: _base(n) for n in ("dots-aaaa", "dots-bbbb")}
    for mcp in bases.values():
        mcp.settings.streamable_http_path = "/"

    async def lifespan(app: Any) -> Any:
        async with contextlib.AsyncExitStack() as stack:
            for mcp in bases.values():
                await stack.enter_async_context(mcp.session_manager.run())
            yield

    apps = {n: m.streamable_http_app() for n, m in bases.items()}
    app = Starlette(
        routes=[Mount(f"/mcp/{n}", app=a) for n, a in apps.items()],
        lifespan=lifespan,
    )
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


async def _which(manager: MCPClientManager, kb: str) -> str:
    token = _labels(kb=kb)
    try:
        result = await manager.call_tool("kb", "which", {})
    finally:
        reset_current_labels(token)
    return str(result.data.content[0].text)  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_two_runs_reach_their_own_base(two_bases: str) -> None:
    manager = MCPClientManager(
        {
            "kb": MCPServerConfig(
                server_id="kb",
                transport="http",
                endpoint=two_bases + "/mcp/{run.context.kb}/",
                run_context={"kb": "^dots-[a-f]{4}$"},
            )
        }
    )
    try:
        assert await _which(manager, "dots-aaaa") == "dots-aaaa"
        assert await _which(manager, "dots-bbbb") == "dots-bbbb"
        assert await _which(manager, "dots-aaaa") == "dots-aaaa"
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_start_scoped_skips_quietly_without_the_value_and_keeps_the_server(
    two_bases: str,
) -> None:
    manager = MCPClientManager(
        {
            "kb": MCPServerConfig(
                server_id="kb",
                transport="http",
                endpoint=two_bases + "/mcp/{run.context.kb}/",
                run_context={"kb": "^dots-[a-f]{4}$"},
            )
        }
    )
    try:
        token = set_current_labels({})
        try:
            await manager.start_all()  # boot under serve: no run, no value
        finally:
            reset_current_labels(token)
        token = _labels(kb="dots-bbbb")
        try:
            await manager.start_scoped({"kb"})
            names = [t["name"] for t in await manager.list_tools("kb")]
        finally:
            reset_current_labels(token)
        assert names == ["which"]
    finally:
        await manager.close_all()
