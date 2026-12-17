"""Demo: an agent writes the stack its desktop needs, and a person approves it (#1183).

Design: design/details/desktop-stacks.md §3. Real Docker, the real `swarmkit desktop-server` over
MCP stdio, the real governed-call path and the real `swarmkit review` CLI; the agent's moves are
scripted, so no model is called. The `lab` profile pins one image and says `approve: []`:

  1. the agent proposes a stack with `privileged: true` and an unpinned image; it's refused with
     every reason;
  2. it fixes both and proposes again, getting a reference to the stored content;
  3. `desktop_create` naming that reference waits for a person even though `approve:` is empty,
     and the review item carries the whole stack; a person approves it with the CLI;
  4. the desktop starts from exactly that content and reads the seeded service.

    uv run python packages/runtime/demos/desktop_agent_stack.py   # needs docker
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from swarmkit_runtime.mcp._approvals import InboxToolApprovals
from swarmkit_runtime.mcp._client import MCPClientManager, parse_mcp_servers
from swarmkit_runtime.mcp._governed import check_mcp_permission
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_schema.models.workspace import McpServer

_WS = """apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: agent-stack-demo, name: Agent stack demo}
desktops:
  profiles:
    - id: lab
      description: A desktop plus the services the agent proposes. No network.
      approve: []
      agent_stacks: {images: ["busybox:1.36"]}
"""

_FIRST = """services:
  desktop: {depends_on: [web]}
  web:
    image: nginx:latest
    privileged: true
    volumes: ["./www:/usr/share/nginx/html:ro"]
"""

_FIXED = """services:
  desktop:
    depends_on: [web]
    environment: {APP_URL: "http://web:8080"}
  web:
    image: busybox:1.36
    command: [httpd, -f, -p, "8080", -h, /www]
    volumes: ["./www:/www:ro"]
"""

_FILES = {"www/index.html": "lab record 7193: seeded by the agent's stack\n"}
_SWARMKIT = str(Path(sys.executable).with_name("swarmkit"))


def _text(response: object) -> str:
    return str(getattr(response.data.content[0], "text", ""))  # type: ignore[attr-defined]


async def _person(root: Path) -> str:
    """A person: waits for the create to reach the inbox, reads it, approves it with the CLI."""
    queue = FileReviewQueue(root)
    while True:
        pending = [i for i in queue.list_pending() if i.output.get("tool") == "desktop_create"]
        if pending:
            break
        await asyncio.sleep(0.2)
    item = pending[0]
    details = str(item.output.get("details", ""))
    print(f"inbox {item.id}: {item.reason}")
    print("  the person reads:")
    for line in details.splitlines()[:7]:
        print(f"    {line}")
    print(f"    … {len(details.splitlines())} lines in all, every file included")
    subprocess.run(
        [_SWARMKIT, "review", "approve", item.id, str(root), "-m", "seeded web only; fine"],
        check=True, capture_output=True, text=True,
    )  # fmt: skip
    print(f"  approved with: swarmkit review approve {item.id}")
    return details


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="agent-stack-demo-") as tmp:
        root = Path(tmp)
        (root / "workspace.yaml").write_text(_WS, encoding="utf-8")
        server = McpServer.model_validate(
            {
                "id": "desktops",
                "transport": "stdio",
                "command": [_SWARMKIT, "desktop-server", "--workspace", str(root)],
                "permission": "cautious",
            }
        )
        queue = FileReviewQueue(root)
        approvals = InboxToolApprovals(queue, inline_wait_seconds=60, park=False, poll_interval=0.2)
        manager = MCPClientManager(parse_mcp_servers([server]), approvals=approvals)
        await manager.start_all()
        desktop = ""
        try:
            propose = {"profile": "lab", "name": "lab-web", "files": _FILES}
            first = _text(
                await manager.call_tool(
                    "desktops", "desktop_stack_propose", {**propose, "compose": _FIRST}
                )
            )
            print("1. agent proposes a privileged stack on an unpinned image:")
            for line in first.splitlines():
                print(f"   {line}")

            stored = json.loads(
                _text(
                    await manager.call_tool(
                        "desktops", "desktop_stack_propose", {**propose, "compose": _FIXED}
                    )
                )
            )
            ref = stored["ref"]
            print(f"2. agent fixes it and proposes again: {ref}")

            args = {"profile": "lab", "stack": ref}
            print("3. agent calls desktop_create(profile=lab, stack=…); approve: [] on the profile")
            person = asyncio.create_task(_person(root))
            allowed, why = await check_mcp_permission(
                manager, None, agent_id="tester", server_id="desktops",
                tool_name="desktop_create", arguments=args,
            )  # fmt: skip
            details = await person
            print(f"   allowed={allowed} ({why.removeprefix('[approval] ')})")
            created = json.loads(
                _text(await manager.call_tool("desktops", "desktop_create", args)).split(
                    "\n[source:", 1
                )[0]
            )
            desktop = created["id"]
            print(f"4. {desktop} started from {created['stack']['sha256'][:16]}…")
            read = subprocess.run(
                ["docker", "exec", desktop, "bash", "-c",
                 "exec 3<>/dev/tcp/web/8080 && printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3 "
                 "&& tail -n 1 <&3"],
                capture_output=True, text=True, check=False, timeout=30,
            ).stdout.strip()  # fmt: skip
            print(f"   desktop GET $APP_URL → {read}")
        finally:
            if desktop:
                await manager.call_tool("desktops", "desktop_destroy", {"desktop_id": desktop})
            await manager.close_all()
        left = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={desktop}"],
            capture_output=True, text=True, check=True,
        ).stdout.split()  # fmt: skip
        print(f"after destroy: {len(left)} containers left")

    ok = (
        "'privileged' isn't allowed" in first
        and "isn't one the profile pins" in first
        and allowed
        and ref in details
        and "seeded by the agent's stack" in details
        and created["stack"]["sha256"] == stored["sha256"]
        and "lab record 7193" in read
        and left == []
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
