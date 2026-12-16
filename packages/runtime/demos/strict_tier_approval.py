"""Demo: a `strict` MCP server's calls wait for a person (#1157, strict-tier-approval.md).

A real workspace declares a real stdio MCP server with `permission: strict`. The workspace runtime
builds its MCP manager with the review-inbox approver, so each call to the server:

  1. is checked by policy (the default provider), then
  2. appears in the workspace's review inbox, and waits, until
  3. `swarmkit review approve` or `reject` (the CLI, a separate process) answers it.

The first call is approved and runs; the second is rejected and the agent sees why. The notes file
shows only the approved line. Run it:

    uv run python packages/runtime/demos/strict_tier_approval.py
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.mcp import MCPCallDenied, governed_mcp_call
from swarmkit_runtime.review import FileReviewQueue

SERVER = Path(__file__).parent / "fixtures" / "notes_mcp_server.py"


def _workspace(root: Path) -> None:
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: strict-demo, name: Strict demo}}
            mcp_servers:
              - id: notes
                transport: stdio
                command: ["{sys.executable}", "{SERVER}", "{root / "notes.txt"}"]
                permission: strict
            """),
        encoding="utf-8",
    )


async def _operator(root: Path, verb: str, comment: str) -> None:
    """A person at another terminal: wait for the item, show it, answer it with the CLI."""
    queue = FileReviewQueue(root)
    while not (pending := queue.list_pending()):
        await asyncio.sleep(0.2)
    item = pending[0]
    print(f"   inbox: {item.id}  {item.reason}")
    print(f"          arguments: {item.output['arguments']}")
    cmd = ["swarmkit", "review", verb, item.id, str(root), "--comment", comment]
    print(f"   $ {' '.join(cmd[:4])} --comment {comment!r}")
    subprocess.run(["uv", "run", "--quiet", *cmd], check=True, capture_output=True)


async def _call(runtime: WorkspaceRuntime, root: Path, text: str, verb: str, why: str) -> None:
    mgr = runtime.mcp_manager
    assert mgr is not None
    operator = asyncio.create_task(_operator(root, verb, why))
    try:
        resp = await governed_mcp_call(
            mgr,
            runtime.governance,
            agent_id="writer",
            server_id="notes",
            tool_name="append_note",
            arguments={"text": text},
        )
        print(f"   → ran: {resp.data.content[0].text}")  # type: ignore[union-attr]
    except MCPCallDenied as denied:
        print(f"   → not run: {denied}")
    await operator


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="strict-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        runtime = WorkspaceRuntime.from_workspace_path(root)
        mgr = runtime.mcp_manager
        assert mgr is not None
        print(f"approver on the workspace's MCP manager: {type(mgr.approvals).__name__}")
        await mgr.start_all()
        try:
            print("\n1. writer calls notes/append_note('Order 7193 approved')")
            await _call(runtime, root, "Order 7193 approved", "approve", "looks right")
            print("\n2. writer calls notes/append_note('Delete all orders')")
            await _call(runtime, root, "Delete all orders", "reject", "not without a ticket")
        finally:
            await mgr.close_all()
        notes = (root / "notes.txt").read_text(encoding="utf-8")
        print(f"\nnotes.txt: {notes!r}")
        ok = notes == "Order 7193 approved\n"
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
