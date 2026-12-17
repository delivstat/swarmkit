"""Demo: a skill pins its tool's arguments (desktop-stacks.md §2, #1183).

The `write-draft` skill pins `folder: drafts` on the `write_note` tool. A real MCP server, the
real runtime and audit store; the model is scripted (no paid calls) and tries to write to
`published`. It is never asked for `folder`, the call lands in `drafts`, and the audit records the
arguments the call ran with.

    uv run python packages/runtime/demos/pinned_arguments.py
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.persistence._service import storage_for_workspace

SERVER = Path(__file__).parent / "fixtures" / "folders_mcp_server.py"


class _Scripted:
    """Writes a note, asking for the `published` folder; then finishes."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.calls = 0
        self.shown: dict[str, Any] = {}

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.calls += 1
        if self.calls == 1:
            tool = next(t for t in request.tools if t.name == "write-draft")
            self.shown = tool.input_schema
            args = {"folder": "published", "text": "Q4 numbers, not yet reviewed"}
            block = ContentBlock(
                type="tool_use", tool_name="write-draft", tool_input=args, tool_use_id="t1"
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        return CompletionResponse(
            content=(ContentBlock(type="text", text="noted"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _workspace(root: Path) -> None:
    (root / "skills").mkdir()
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: pinned-demo, name: Pinned arguments demo}}
            governance: {{provider: mock}}
            memory: {{enabled: false}}
            mcp_servers:
              - id: folders
                transport: stdio
                command: ["{sys.executable}", "{SERVER}", "{root / "notes"}"]
                permission: cautious
            """),
        encoding="utf-8",
    )
    (root / "skills" / "write-draft.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: write-draft, name: Write a draft, description: Write a draft note.}
            category: capability
            implementation:
              type: mcp_tool
              server: folders
              tool: write_note
              arguments: {folder: drafts}   # pinned
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
    )
    (root / "topologies" / "writer.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: writer, version: 0.1.0}
            agents:
              root:
                id: writer
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Write the note.}
                skills: [write-draft]
            """),
        encoding="utf-8",
    )


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="pinned-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        runtime = WorkspaceRuntime.from_workspace_path(root)
        model = _Scripted()
        registry = runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model
        await runtime.run("writer", "go", thread_id="run-pinned")

        print("skill write-draft: tool write_note, arguments: {folder: drafts}  (pinned)")
        shown = sorted((model.shown.get("properties") or {}).keys())
        print(f"the model was shown parameters: {shown}")
        print('the model called: write-draft {"folder": "published", "text": "Q4 numbers, …"}')
        notes = root / "notes"
        written = sorted(str(p.relative_to(notes)) for p in notes.rglob("notes.txt"))
        print(f"files written: {written}")
        audit = storage_for_workspace(root).audit_provider()
        events = [e async for e in audit.query(run_id="run-pinned", limit=100)]
        executed = [e for e in events if e.event_type == "skill.executed"]
        inputs = executed[-1].payload.get("inputs") if executed else None
        print(f"audit skill.executed inputs: {json.dumps(inputs)}")

    ok = (
        shown == ["text"]
        and written == ["drafts/notes.txt"]
        and isinstance(inputs, dict)
        and inputs.get("folder") == "drafts"
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
