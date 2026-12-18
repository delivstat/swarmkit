"""Demo: `transport: http` reaches streamable-HTTP and SSE MCP servers (#1212).

Two real MCP servers on loopback, one per transport, and SwarmKit's own MCP client configured
exactly as a workspace would (`transport: http`, `endpoint: …`). Before 1.283.1 the client spoke
only SSE, and the streamable server refused it with 405.

    uv run python packages/runtime/demos/mcp_http_transports.py
"""

from __future__ import annotations

import asyncio
import socket
import sys
import threading
import time
from typing import Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from swarmkit_runtime.mcp._client import MCPClientManager, MCPServerConfig


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start(app: Any, port: int) -> uvicorn.Server:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    return server


def _mcp(name: str) -> FastMCP:
    mcp = FastMCP(name)

    @mcp.tool()
    def ping(text: str) -> str:
        """Echo, with the server's name."""
        return f"{name} says pong: {text}"

    return mcp


async def _call(endpoint: str) -> str:
    cfg = MCPServerConfig(server_id="probe", transport="http", endpoint=endpoint)
    manager = MCPClientManager({"probe": cfg})
    try:
        result = await manager.call_tool("probe", "ping", {"text": "hi"})
        return str(result.data.content[0].text)  # type: ignore[union-attr]
    finally:
        await manager.close_all()


def main() -> int:
    a, b = _port(), _port()
    servers = [
        _start(_mcp("streamable").streamable_http_app(), a),
        _start(_mcp("sse").sse_app(), b),
    ]
    ok = True
    for label, url in (("streamable HTTP", f"http://127.0.0.1:{a}/mcp"),
                       ("SSE", f"http://127.0.0.1:{b}/sse")):  # fmt: skip
        try:
            print(f"  {label:16} {url:32} -> {asyncio.run(_call(url))}")
        except Exception as exc:
            ok = False
            print(f"  {label:16} {url:32} -> FAILED: {exc}")
    for server in servers:
        server.should_exit = True
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
