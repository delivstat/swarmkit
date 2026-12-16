"""Demo: a run parks on a person's approval and resumes at the same call (#1165).

Design: design/details/resumable-approvals.md. A real workspace declares a real stdio MCP server
with `permission: strict` and `approvals: {inline_wait_seconds: 0}`, so an unanswered call parks the
run at once. Three runs, three answers, each given with the real `swarmkit review` CLI in a
separate process while the run is parked:

  1. approve, with a comment: the call runs on resume, and the agent sees the comment;
  2. reject: the call never runs, and the agent is told why;
  3. request changes: the call never runs, and the agent is told what to change.

The model is scripted (no API calls) and counts its calls, which shows that resuming doesn't ask
it again for the turn that parked. Run it:

    uv run python packages/runtime/demos/resumable_approvals.py
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.langgraph_compiler._parked import ToolApprovalDeferredError
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage

SERVER = Path(__file__).parent / "fixtures" / "notes_mcp_server.py"


class _Scripted:
    """First call: write a note. After that: report what the tool said."""

    provider_id = "mock"

    def __init__(self, note: str) -> None:
        self.note = note
        self.calls = 0

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.calls += 1
        if self.calls == 1:
            block = ContentBlock(
                type="tool_use",
                tool_name="append-note",
                tool_input={"text": self.note},
                tool_use_id="t1",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        last = request.messages[-1].content
        said = " | ".join(str(b.tool_result) for b in last if b.type == "tool_result")
        return CompletionResponse(
            content=(ContentBlock(type="text", text=f"tool said: {said}"),),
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
            metadata: {{id: parked-demo, name: Parked demo}}
            memory: {{enabled: false}}
            approvals: {{inline_wait_seconds: 0}}
            mcp_servers:
              - id: notes
                transport: stdio
                command: ["{sys.executable}", "{SERVER}", "{root / "notes.txt"}"]
                permission: strict
            """),
        encoding="utf-8",
    )
    (root / "skills" / "append-note.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: append-note, name: Append note, description: Appends a line to notes.}
            category: capability
            implementation: {type: mcp_tool, server: notes, tool: append_note}
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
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
            """),
        encoding="utf-8",
    )


async def _one(root: Path, run_id: str, note: str, verb: str, comment: str) -> str:
    runtime = WorkspaceRuntime.from_workspace_path(root)
    model = _Scripted(note)
    registry = runtime._provider_registry
    for key in list(getattr(registry, "_providers", {})):
        registry._providers[key] = model

    print(f"\n$ run {run_id}: writer appends {note!r}")
    try:
        await runtime.run("notes", "go", thread_id=run_id)
        return "FAIL: the run did not park"
    except ToolApprovalDeferredError as parked:
        print(f"  ⏸ parked on review item {parked.review_id} (model calls so far: {model.calls})")
        review_id = parked.review_id

    cmd = ["swarmkit", "review", verb, review_id, str(root), "-m", comment]
    print(f"$ {' '.join(cmd[:4])} -m {comment!r}")
    subprocess.run(["uv", "run", "--quiet", *cmd], check=True, capture_output=True)

    print(f"$ resume {run_id}")
    result = await runtime.resume("notes", run_id)
    print(f"  model calls in total: {model.calls} (1 before the park, 1 after: none repeated)")
    shown = re.sub(r"\s*\[source: [^\]]*\]", "", result.output).replace("\n", " ").strip()
    print(f"  agent saw → {shown}")
    return "ok" if model.calls == 2 else "FAIL: the model was asked again"


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="parked-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        outcomes = [
            await _one(root, "run-1", "Order 7193 approved", "approve", "fine, but log the ticket"),
            await _one(root, "run-2", "Delete all orders", "reject", "not without a ticket"),
            await _one(
                root, "run-3", "Refund order 88 in full", "request-changes", "refund half, not all"
            ),
        ]
        notes = (root / "notes.txt").read_text(encoding="utf-8")
        print(f"\nnotes.txt: {notes!r}")
        ok = notes == "Order 7193 approved\n" and all(o == "ok" for o in outcomes)
        print("PASS" if ok else f"FAIL {outcomes}")
        return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
