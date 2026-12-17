"""Demo: an AG-UI run that parks for an approval ends its stream, and continues after (#1198).

Before #1198, `POST /api/ag-ui/run` followed a job until it was `completed` or `failed`, so a run
that parked on a strict call (or was stopped, or interrupted) kept its stream open forever: a chat
showed a reply that never finished. This runs the real serve app (in-process, over its real HTTP
routes) on a workspace whose MCP server is `permission: strict` with
`approvals: {inline_wait_seconds: 0}`, so the agent's first call parks the run at once:

1. `POST /api/ag-ui/run`: the stream ends with `RUN_ERROR{code: "deferred"}` naming the job.
2. A person answers with the real `swarmkit review approve` CLI, in a separate process.
3. `POST /jobs/{id}/resume`, as the message says: the call runs and the note is written.

The model's moves are scripted (no model is called); the governance path, review inbox, CLI and
MCP server are real.

    uv run python packages/runtime/demos/ag_ui_parked_run.py
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))
from resumable_approvals import _Scripted, _workspace
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.server import create_app

NOTE = "deploy window moved to Thursday"


def _stream(client: TestClient, topology: str, out: list[dict[str, Any]]) -> None:
    body = {"threadId": "chat-1", "messages": [{"role": "user", "content": "go"}],
            "context": {"topology": topology}}  # fmt: skip
    with client.stream("POST", "/api/ag-ui/run", json=body) as response:
        for line in response.iter_lines():
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ag-ui-parked-") as tmp:
        root = Path(tmp)
        _workspace(root)
        with TestClient(create_app(root)) as client:
            model = _Scripted(NOTE)
            registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
            for key in list(getattr(registry, "_providers", {})):
                registry._providers[key] = model

            print("$ POST /api/ag-ui/run  (topology: notes; the writer's first call is strict)")
            events: list[dict[str, Any]] = []
            reader = threading.Thread(target=_stream, args=(client, "notes", events), daemon=True)
            started = time.monotonic()
            reader.start()
            reader.join(timeout=30)
            if reader.is_alive():
                print("  the stream is still open after 30 s: FAIL (the #1198 hang)")
                return 1
            print(f"  stream ended after {time.monotonic() - started:.1f} s, {len(events)} events:")
            for event in events:
                extra = event.get("code") or event.get("outcome") or ""
                print(f"    {event['type']}{f'  {extra}' if extra else ''}")
            last = events[-1]
            print(f"  message: {last.get('message')}")

            found = re.search(r"POST /jobs/([^/]+)/resume", str(last.get("message")))
            job_id = found.group(1) if found else ""
            item = FileReviewQueue(root).list_pending()[0]
            cmd = ["swarmkit", "review", "approve", item.id, str(root), "-m", "fine"]
            print(f"\n$ {' '.join(cmd[:4])} -m 'fine'")
            said = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
            print(f"  {said}")

            print(f"\n$ POST /jobs/{job_id}/resume")
            client.post(f"/jobs/{job_id}/resume")
            for _ in range(100):
                job = client.get(f"/jobs/{job_id}").json()
                if job["status"] not in ("queued", "pending", "running"):
                    break
                time.sleep(0.2)
            print(f"  job {job['status']}; agent said: {job.get('output')}")
            notes = (root / "notes.txt").read_text(encoding="utf-8").strip()
            print(f"  notes.txt: {notes!r}")

    ok = (
        last.get("type") == "RUN_ERROR"
        and last.get("code") == "deferred"
        and f"POST /jobs/{job_id}/resume" in str(last.get("message"))
        and job["status"] == "completed"
        and notes == NOTE
    )
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
