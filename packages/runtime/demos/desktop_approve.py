"""Demo: a desktop profile's `approve:` list makes chosen actions wait for a person (#1165).

Design: design/details/resumable-approvals.md §6. Real Docker, the real `swarmkit desktop-server`
over MCP stdio, the real governed-call path, no model. The server is `permission: cautious`; the
`guarded` profile says `approve: [type]`:

  1. typing on a `free` desktop goes straight through;
  2. typing on a `guarded` desktop goes to the review inbox, and runs once a person approves;
  3. a rejected one doesn't run, and the agent is told why.

    uv run python packages/runtime/demos/desktop_approve.py   # needs docker
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Literal

from swarmkit_runtime.mcp._approvals import InboxToolApprovals
from swarmkit_runtime.mcp._client import MCPClientManager, parse_mcp_servers
from swarmkit_runtime.mcp._governed import check_mcp_permission
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_schema.models.workspace import McpServer

_WS = """apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: approve-demo, name: Approve demo}
desktops:
  profiles:
    - {id: free, description: Anything goes., image: {packages: [mousepad]}}
    - {id: guarded, description: Typing waits for a person., image: {packages: [mousepad]},
       approve: [type]}
"""


async def _create(manager: MCPClientManager, profile: str) -> str:
    response = await manager.call_tool("desktops", "desktop_create", {"profile": profile})
    return str(json.loads(str(getattr(response.data.content[0], "text", "")))["id"])


async def _answer_when_asked(
    queue: FileReviewQueue, status: Literal["approved", "rejected"], comment: str
) -> str:
    """The person: answers the first pending desktop_type item."""
    while True:
        pending = [i for i in queue.list_pending() if i.output.get("tool") == "desktop_type"]
        if pending:
            queue.resolve(pending[0].id, status, comment)
            return pending[0].id
        await asyncio.sleep(0.2)


async def _type(manager: MCPClientManager, desktop_id: str) -> tuple[bool, str]:
    return await check_mcp_permission(
        manager,
        None,
        agent_id="typist",
        server_id="desktops",
        tool_name="desktop_type",
        arguments={"desktop_id": desktop_id, "text": "Order 7193 approved"},
    )


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="approve-demo-") as tmp:
        root = Path(tmp)
        (root / "workspace.yaml").write_text(_WS, encoding="utf-8")
        server = McpServer.model_validate(
            {
                "id": "desktops",
                "transport": "stdio",
                "command": [str(Path(sys.executable).with_name("swarmkit")), "desktop-server",
                            "--workspace", str(root)],
                "permission": "cautious",
            }
        )  # fmt: skip
        queue = FileReviewQueue(root)
        approvals = InboxToolApprovals(queue, inline_wait_seconds=30, park=False, poll_interval=0.2)
        manager = MCPClientManager(parse_mcp_servers([server]), approvals=approvals)
        await manager.start_all()
        try:
            free, guarded = await _create(manager, "free"), await _create(manager, "guarded")
            print(f"server tier: {manager.get_permission('desktops', 'desktop_type')}")

            ok_free, _ = await _type(manager, free)
            print(f"type on free {free}: allowed={ok_free}, inbox={len(queue.list_pending())}")

            answer = asyncio.create_task(_answer_when_asked(queue, "approved", ""))
            ok_yes, why_yes = await _type(manager, guarded)
            print(f"type on guarded {guarded}: waited in the inbox ({await answer}),")
            print(f"  approved -> allowed={ok_yes} ({why_yes.removeprefix('[approval] ')})")

            answer = asyncio.create_task(_answer_when_asked(queue, "rejected", "not that text"))
            ok_no, why_no = await _type(manager, guarded)
            await answer
            print(f"  rejected -> allowed={ok_no}: {why_no}")
        finally:
            await manager.close_all()

    ok = ok_free and ok_yes and not ok_no and "not that text" in why_no
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
