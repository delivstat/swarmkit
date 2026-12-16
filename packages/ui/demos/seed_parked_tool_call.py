"""Park two real runs on a `strict` MCP call, for the portal's tool-call card (#1168).

    uv run python packages/ui/demos/seed_parked_tool_call.py park     # build + park, print the path
    swarmkit serve <path> --port 8099 --insecure --cors-origin http://127.0.0.1:3009
    NEXT_PUBLIC_SWARMKIT_API=http://127.0.0.1:8099 pnpm --filter @swarmkit/ui dev -p 3009
    pnpm --filter @swarmkit/ui exec node demos/screenshot_tool_call.mjs <outdir>
    uv run python packages/ui/demos/seed_parked_tool_call.py resume   # what each agent saw

The runs are real: a stdio MCP server with `permission: strict`, `approvals.inline_wait_seconds: 0`,
and the agents' turns saved by the runtime. The model is scripted, so nothing is spent.
"""

from __future__ import annotations

import asyncio
import re
import shutil
import sys
import textwrap
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.langgraph_compiler._parked import ToolApprovalDeferredError
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage

REPO = Path(__file__).resolve().parents[3]
SERVER = REPO / "packages" / "runtime" / "demos" / "fixtures" / "notes_mcp_server.py"
ROOT = Path("/tmp/swarmkit-parked-tool-call")
RUNS = {
    "run-approve": "Order 7193 approved",
    "run-change": "Refund order 88 in full",
}


class _Scripted:
    provider_id = "mock"

    def __init__(self, note: str) -> None:
        self.note = note
        self.calls = 0

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.calls += 1
        last = request.messages[-1].content
        shown_results = not isinstance(last, str) and any(b.type == "tool_result" for b in last)
        if not shown_results:  # decide from what it's shown, as a real model would
            block = ContentBlock(
                type="tool_use",
                tool_name="append-note",
                tool_input={"text": self.note, "file": "notes.txt"},
                tool_use_id="t1",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        said = " | ".join(str(b.tool_result) for b in last if b.type == "tool_result")
        return CompletionResponse(
            content=(ContentBlock(type="text", text=f"tool said: {said}"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _write(root: Path) -> None:
    (root / "skills").mkdir(parents=True)
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: parked-tool-call, name: Parked tool call}}
            memory: {{enabled: false}}
            approvals: {{inline_wait_seconds: 0}}
            mcp_servers:
              - id: notes
                transport: stdio
                command: ["{sys.executable}", "{SERVER}", "{root / "notes.txt"}"]
                permission: strict
            """)
    )
    (root / "skills" / "append-note.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: append-note, name: Append note, description: Appends a line to notes.}
            category: capability
            implementation: {type: mcp_tool, server: notes, tool: append_note}
            provenance: {authored_by: human, version: 1.0.0}
            """)
    )
    (root / "topologies" / "notes.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: notes, version: 0.1.0}
            agents:
              root:
                id: writer
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Write the note you are given.}
                skills: [append-note]
            """)
    )


def _runtime(note: str) -> tuple[WorkspaceRuntime, _Scripted]:
    runtime = WorkspaceRuntime.from_workspace_path(ROOT)
    model = _Scripted(note)
    registry = runtime._provider_registry
    for key in list(getattr(registry, "_providers", {})):
        registry._providers[key] = model
    return runtime, model


async def park() -> None:
    shutil.rmtree(ROOT, ignore_errors=True)
    _write(ROOT)
    for run_id, note in RUNS.items():
        runtime, _model = _runtime(note)
        try:
            await runtime.run("notes", "go", thread_id=run_id)
        except ToolApprovalDeferredError as parked:
            print(f"{run_id}: parked on {parked.review_id}")
    print(ROOT)


async def resume() -> None:
    for run_id, note in RUNS.items():
        runtime, model = _runtime(note)
        result = await runtime.resume("notes", run_id)
        shown = re.sub(r"\s*\[source: [^\]]*\]", "", result.output).replace("\n", " ").strip()
        print(f"{run_id}: model calls {model.calls} → {shown}")
    notes = ROOT / "notes.txt"
    print(f"notes.txt: {notes.read_text() if notes.exists() else ''!r}")


if __name__ == "__main__":
    asyncio.run(park() if sys.argv[1:] == ["park"] else resume())
