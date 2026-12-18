"""`transport: http` reaches both HTTP transports (#1212).

Streamable HTTP is the MCP transport since 2025-03-26; the older HTTP+SSE one is what SwarmKit's
own gateway still serves. The client tries streamable first and falls back to SSE, the spec's
backwards-compatibility rule. Real servers on loopback, real client.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP
from swarmkit_runtime.mcp._client import MCPClientManager, MCPServerConfig


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _serve(app: Any, port: int) -> Iterator[None]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _mcp() -> FastMCP:
    mcp = FastMCP("probe")

    @mcp.tool()
    def ping(text: str) -> str:
        """Echo."""
        return f"pong: {text}"

    return mcp


@pytest.fixture
def streamable() -> Iterator[str]:
    port = _free_port()
    yield from (f"http://127.0.0.1:{port}/mcp" for _ in _serve(_mcp().streamable_http_app(), port))


@pytest.fixture
def sse() -> Iterator[str]:
    port = _free_port()
    yield from (f"http://127.0.0.1:{port}/sse" for _ in _serve(_mcp().sse_app(), port))


async def _call(endpoint: str) -> str:
    manager = MCPClientManager(
        {"probe": MCPServerConfig(server_id="probe", transport="http", endpoint=endpoint)}
    )
    try:
        response = await manager.call_tool("probe", "ping", {"text": "hi"})
        return str(response.data.content[0].text)  # type: ignore[union-attr]
    finally:
        await manager.close_all()


@pytest.mark.asyncio
async def test_a_streamable_http_server_is_reached(streamable: str) -> None:
    assert await _call(streamable) == "pong: hi"


@pytest.mark.asyncio
async def test_an_sse_server_is_still_reached(sse: str) -> None:
    assert await _call(sse) == "pong: hi"


@pytest.mark.asyncio
async def test_a_server_that_isnt_mcp_says_both_transports_failed() -> None:
    port = _free_port()

    async def app(scope: dict[str, Any], receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b"no"})

    for _ in _serve(app, port):
        with pytest.raises(Exception) as caught:
            await _call(f"http://127.0.0.1:{port}/nothing")
    text = str(caught.value)
    for exc in getattr(caught.value, "exceptions", []):
        text += str(exc)
    assert "streamable HTTP" in text and "SSE" in text
