"""Demo: approve a parked tool call from an AG-UI chat; the run carries on (dots-operator.md §2).

The real serve app and HTTP routes (in-process), a real stdio MCP server set to `strict` with
`approvals: {inline_wait_seconds: 0}`, and scripted model moves (no paid calls), reused from
`resumable_approvals.py`:

1. `POST /api/ag-ui/run`: the writer's call parks the run, and the stream ends with AG-UI's
   `RUN_FINISHED{outcome: interrupt}`, naming the call, its arguments and the answers it accepts.
2. `POST /api/ag-ui/run` again with AG-UI `resume: [{interruptId, status: resolved,
   payload: {action: approve}}]`: the same job continues, the call runs, the note is written, and
   the stream shows only what happened after the park.

    uv run python packages/runtime/demos/ag_ui_interrupt_resume.py

With `AG_UI_EVENTS_OUT=<dir>` it writes both streams and the resume request as JSON, for checking
against `@ag-ui/core`'s schemas and `@ag-ui/client`'s `verifyEvents`.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))
from resumable_approvals import _Scripted, _workspace
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.server import create_app

NOTE = "deploy window moved to Thursday"


def _events(text: str) -> list[dict[str, Any]]:
    out = []
    for frame in text.split("\n\n"):
        line = frame.strip()
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


def _show(events: list[dict[str, Any]]) -> None:
    for event in events:
        kind = event["type"]
        if kind == "TEXT_MESSAGE_CONTENT":
            print(f"    {kind}  {event['delta'].splitlines()[0][:70]!r}")
        elif kind == "TOOL_CALL_START":
            print(f"    {kind}  {event['toolCallName']}")
        elif kind == "RUN_FINISHED":
            print(f"    {kind}  outcome={event['outcome']['type']}")
        elif kind in ("RUN_STARTED", "TOOL_CALL_RESULT"):
            print(f"    {kind}")


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ag-ui-interrupt-") as tmp:
        root = Path(tmp)
        _workspace(root)
        with TestClient(create_app(root)) as client:
            model = _Scripted(NOTE)
            registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
            for key in list(getattr(registry, "_providers", {})):
                registry._providers[key] = model

            print("$ POST /api/ag-ui/run  (topology: notes; the writer's call is strict)")
            run = {"threadId": "chat-1", "runId": "run-1",
                   "messages": [{"id": "u1", "role": "user", "content": "add the note"}],
                   "context": {"topology": "notes"}}  # fmt: skip
            first = _events(client.post("/api/ag-ui/run", json=run).text)
            _show(first)
            interrupt = first[-1]["outcome"]["interrupts"][0]
            print("  the interrupt:")
            print(f"    id       {interrupt['id']}")
            print(f"    message  {interrupt['message']}")
            print(f"    tool     {interrupt['metadata']['server']}:{interrupt['metadata']['tool']}")
            print(f"    args     {json.dumps(interrupt['metadata']['arguments'])}")
            enum = interrupt["responseSchema"]["properties"]["action"]["enum"]
            print(f"    answers  {enum}")

            answer = {"action": "approve", "comment": "ok for Thursday"}
            entry = {"interruptId": interrupt["id"], "status": "resolved", "payload": answer}
            resume = {"threadId": "chat-1", "runId": "run-2", "messages": [], "resume": [entry]}
            print("\n$ POST /api/ag-ui/run  (resume: approve, comment 'ok for Thursday')")
            second = _events(client.post("/api/ag-ui/run", json=resume).text)
            _show(second)

            item = FileReviewQueue(root).get(interrupt["id"])
            jobs = client.get("/jobs").json()
            notes = (root / "notes.txt").read_text(encoding="utf-8").strip()
            status, by = (item.status, item.resolved_by) if item else (None, "")
            print(f"\n  review item: {status}, by {by!r}")
            print(f"  jobs: {len(jobs)}; model calls: {model.calls}; notes.txt: {notes!r}")

        if out := os.environ.get("AG_UI_EVENTS_OUT"):
            target = Path(out)
            target.mkdir(parents=True, exist_ok=True)
            (target / "interrupt-run.json").write_text(json.dumps(first), encoding="utf-8")
            (target / "resume-run.json").write_text(json.dumps(second), encoding="utf-8")
            (target / "resume-input.json").write_text(json.dumps(resume), encoding="utf-8")

    ok = (
        first[-1]["outcome"]["type"] == "interrupt"
        and second[-1]["outcome"] == {"type": "success"}
        and second[0]["metadata"]["jobId"] == first[0]["metadata"]["jobId"]
        and item is not None
        and item.status == "approved"
        and len(jobs) == 1
        and model.calls == 2
        and notes == NOTE
    )
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
