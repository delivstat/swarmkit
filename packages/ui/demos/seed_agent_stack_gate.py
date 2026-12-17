"""A pending approval for a desktop created from an agent-written stack, for the Gates page (#1183).

The stack is proposed through the real DesktopManager (so the reference, hash, findings and files
are what the runtime stores and shows); the review item is the one InboxToolApprovals writes for a
`desktop_create` naming it. Nothing is started and no model is called.

    uv run python packages/ui/demos/seed_agent_stack_gate.py            # prints the workspace path
    swarmkit serve <path> --port 8099 --insecure --cors-origin http://127.0.0.1:3009
    NEXT_PUBLIC_SWARMKIT_API=http://127.0.0.1:8099 pnpm --filter @swarmkit/ui dev -p 3009
    pnpm --filter @swarmkit/ui exec node demos/screenshot_agent_stack.mjs <outdir>
"""

from __future__ import annotations

import json
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._manager import DesktopManager
from swarmkit_runtime.review import FileReviewQueue, ReviewItem

ROOT = Path("/tmp/swarmkit-agent-stack-gate")
WORKSPACE = """apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: agent-stack-gate, name: Agent stack gate}
desktops:
  profiles:
    - id: lab
      description: A desktop plus the services the agent proposes. No network.
      approve: []
      agent_stacks: {images: ["postgres:16-alpine", "busybox:1.36"]}
"""
COMPOSE = """services:
  desktop:
    depends_on: [db, web]
    environment: {APP_URL: "http://web:8080", DB_HOST: db}
  db:
    image: postgres:16-alpine
    environment: {POSTGRES_PASSWORD: lab-only}
    volumes: ["./seed:/docker-entrypoint-initdb.d:ro"]
  web:
    image: busybox:1.36
    command: [httpd, -f, -p, "8080", -h, /www]
    volumes: ["./www:/www:ro"]
"""
FILES = {
    "seed/01-orders.sql": "CREATE TABLE orders (id int, status text);\n"
    "INSERT INTO orders VALUES (7193, 'awaiting shipment');\n",
    "www/index.html": "<h1>Orders</h1><p>Order 7193: awaiting shipment</p>\n",
}


def main() -> None:
    shutil.rmtree(ROOT, ignore_errors=True)
    ROOT.mkdir(parents=True)
    (ROOT / "workspace.yaml").write_text(WORKSPACE, encoding="utf-8")
    manager = DesktopManager(load_desktops_config(ROOT), backend=None)  # type: ignore[arg-type]
    stored = manager.propose_stack("lab", "orders-lab", COMPOSE, FILES, run_id="run-demo")
    arguments = {"profile": "lab", "stack": stored.ref}
    FileReviewQueue(ROOT).submit(
        ReviewItem(
            id=f"mcp-{uuid.uuid4().hex[:12]}",
            topology_id="qa-desk",
            agent_id="tester",
            skill_id="mcp:desktops/desktop_create",
            output={
                "provider": "mcp",
                "server": "desktops",
                "tool": "desktop_create",
                "arguments": json.dumps(arguments, sort_keys=True),
                "run_id": "run-demo",
                "details": manager.show_stack(stored.ref),
            },
            verdict={},
            reason="agent 'tester' wants to call desktops/desktop_create (permission: strict)",
            timestamp=datetime.now(tz=UTC),
        )
    )
    print(ROOT)


if __name__ == "__main__":
    main()
