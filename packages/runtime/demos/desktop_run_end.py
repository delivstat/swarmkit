"""Demo: desktops end with their run, and a rejection does what the profile says (#1165).

Design: design/details/resumable-approvals.md §3 and §5. Real Docker, the real
`swarmkit desktop-server` over MCP stdio, no model. One server, as under `swarmkit serve`, where
servers outlive runs:

  1. run-A and run-B each create a desktop; each call carries its run in `_meta`;
  2. a call to run-B's `on_reject: destroy` desktop is rejected: the server destroys it;
  3. run-A ends: only run-A's desktop is destroyed; a third, run-C's, is untouched;
  4. nothing is left once the server closes.

    uv run python packages/runtime/demos/desktop_run_end.py   # needs docker
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

from swarmkit_runtime._run_scope import reset_current_run_id, set_current_run_id
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.mcp._client import MCPClientManager, parse_mcp_servers
from swarmkit_schema.models.workspace import McpServer

_WS = """apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: run-end-demo, name: Run end demo}
desktops:
  max_concurrent: 3
  profiles:
    - {id: plain, description: A desk., image: {packages: [mousepad]}}
    - {id: careful, description: Gone if refused., image: {packages: [mousepad]},
       on_reject: destroy}
"""


async def _create(manager: MCPClientManager, run_id: str, profile: str) -> str:
    token = set_current_run_id(run_id)
    try:
        response = await manager.call_tool("desktops", "desktop_create", {"profile": profile})
    finally:
        reset_current_run_id(token)
    first = str(getattr(response.data.content[0], "text", ""))
    if not first.startswith("{"):
        raise RuntimeError(f"desktop_create failed: {first}")
    return str(json.loads(first)["id"])


async def _up(desktop_id: str) -> bool:
    return bool(await ContainerBackend().running({"swarmkit.desktop": desktop_id}))


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="run-end-demo-") as tmp:
        root = Path(tmp)
        (root / "workspace.yaml").write_text(_WS, encoding="utf-8")
        server = McpServer.model_validate(
            {
                "id": "desktops",
                "transport": "stdio",
                "command": [str(Path(sys.executable).with_name("swarmkit")), "desktop-server",
                            "--workspace", str(root)],
            }
        )  # fmt: skip
        manager = MCPClientManager(parse_mcp_servers([server]))
        await manager.start_all()
        try:
            print(f"desktop server: {manager.is_desktop_server('desktops')}")
            a = await _create(manager, "run-A", "plain")
            b = await _create(manager, "run-B", "careful")
            c = await _create(manager, "run-C", "plain")
            print(f"run-A created {a}; run-B created {b} (on_reject: destroy); run-C created {c}")

            action, message = await manager.desktop_rejected("desktops", b)
            print(f"a call to {b} is rejected -> on_reject={action}: {message}")
            b_gone = not await _up(b)

            await manager.end_run_desktops("run-A")
            a_gone, c_up = not await _up(a), await _up(c)
            print(f"run-A ends -> {a} destroyed: {a_gone}; run-C's {c} still up: {c_up}")
        finally:
            await manager.close_all()
        await asyncio.sleep(1)
        leftovers = await ContainerBackend().running({"swarmkit.desktop": ""})
        mine = [d.name for d in leftovers if d.name in (a, b, c)]
        print(f"server closed -> desktops left: {mine}")

    ok = action == "destroy" and b_gone and a_gone and c_up and not mine
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
