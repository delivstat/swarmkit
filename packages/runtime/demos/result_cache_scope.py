"""Demo: a run never gets another run's cached tool result (#1214).

One runtime, as under `swarmkit serve`, and a real MCP server with a read tool. Run 1 reads an
empty folder; a note is then written to it; run 2 makes the identical read. Before 1.283.2 the
tool-result cache was keyed by server, tool and arguments only and never cleared, so run 2 was
handed run 1's "(none)" without the server being asked. The model is scripted (no paid calls).

    uv run python packages/runtime/demos/result_cache_scope.py
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage

SERVER = Path(__file__).parent / "fixtures" / "folders_mcp_server.py"


class _Scripted:
    """Reads the inbox folder once, then answers with what it read."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.read: list[str] = []

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        results = [
            b
            for m in request.messages
            for b in (m.content if isinstance(m.content, (list, tuple)) else [])
            if getattr(b, "type", "") == "tool_result"
        ]
        if not results:
            block = ContentBlock(
                type="tool_use",
                tool_name="read-inbox",
                tool_input={"folder": "inbox"},
                tool_use_id="t1",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        self.read.append(str(results[-1].tool_result))
        return CompletionResponse(
            content=(ContentBlock(type="text", text="read"),), stop_reason="end_turn", usage=Usage()
        )


def _workspace(root: Path) -> None:
    (root / "skills").mkdir()
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: cache-demo, name: Result cache demo}}
            governance: {{provider: mock}}
            memory: {{enabled: false}}
            mcp_servers:
              - id: folders
                transport: stdio
                command: ["{sys.executable}", "{SERVER}", "{root / "notes"}"]
                permission: cautious
                effects: {{read_notes: read, write_note: write}}
            """),
        encoding="utf-8",
    )
    (root / "skills" / "read-inbox.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: read-inbox, name: Read the inbox, description: Read the inbox notes.}
            category: capability
            implementation: {type: mcp_tool, server: folders, tool: read_notes}
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
    )
    (root / "topologies" / "reader.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: reader, version: 0.1.0}
            agents:
              root:
                id: reader
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Read the inbox.}
                skills: [read-inbox]
            """),
        encoding="utf-8",
    )


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="cache-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        runtime = WorkspaceRuntime.from_workspace_path(root)
        model = _Scripted()
        registry = runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model

        await runtime.run("reader", "go", thread_id="run-1")
        print(f"run 1 read_notes(inbox) -> {model.read[-1]!r}")
        (root / "notes" / "inbox").mkdir(parents=True)
        (root / "notes" / "inbox" / "notes.txt").write_text("ship order 7193\n")
        print("  (a note is written to inbox/notes.txt)")
        await runtime.run("reader", "go", thread_id="run-2")
        print(f"run 2 read_notes(inbox) -> {model.read[-1]!r}")

    ok = [r.splitlines()[0] for r in model.read] == ["(none)", "ship order 7193"]
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
