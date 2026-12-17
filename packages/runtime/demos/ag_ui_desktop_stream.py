"""Demo: a desktop run's tool calls and screenshots on the AG-UI stream (dots-operator.md §1).

Real Docker, the real `swarmkit desktop-server`, the real serve app and its HTTP routes
(in-process). The model's moves are scripted (no paid calls), reused from `desktop_audit.py`:
create a desktop, type a line, finish.

1. `POST /api/ag-ui/run`: the stream carries `RUN_STARTED` with the job id, and each tool call as
   `TOOL_CALL_START / ARGS / END / RESULT`. A desktop action's result has an `image` part whose
   URL points at the stored screenshot.
2. `GET` that URL: the PNG, whose sha256 matches the part's metadata.
3. `POST /api/ag-ui/run/attach` with the job id: the same tool calls, replayed from the audit log.

    uv run python packages/runtime/demos/ag_ui_desktop_stream.py   # needs docker

With `AG_UI_EVENTS_OUT=<file>` it also writes every event as JSON, for checking them against
`@ag-ui/core`'s schemas.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))
from desktop_audit import _Scripted, _workspace
from swarmkit_runtime.server import create_app


def _events(text: str) -> list[dict[str, Any]]:
    out = []
    for frame in text.split("\n\n"):
        line = frame.strip()
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


def _desktops_left() -> int:
    ps = subprocess.run(
        ["docker", "ps", "-q", "--filter", "label=swarmkit.desktop"],
        capture_output=True,
        text=True,
        check=False,
    )
    return len(ps.stdout.split())


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="ag-ui-desktop-") as tmp:
        root = Path(tmp)
        _workspace(root)
        with TestClient(create_app(root)) as client:
            registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
            for key in list(getattr(registry, "_providers", {})):
                registry._providers[key] = _Scripted()

            print("$ POST /api/ag-ui/run  (topology: typist: create a desktop, type a line)")
            body = {"threadId": "chat-1", "messages": [{"role": "user", "content": "go"}],
                    "context": {"topology": "typist"}}  # fmt: skip
            events = _events(client.post("/api/ag-ui/run", json=body).text)
            job_id = events[0]["metadata"]["jobId"]
            print(f"  RUN_STARTED  metadata.jobId={job_id}")
            images: list[dict[str, Any]] = []
            for event in events:
                if event["type"] == "TOOL_CALL_START":
                    print(f"  TOOL_CALL_START   {event['toolCallName']}  ({event['toolCallId']})")
                elif event["type"] == "TOOL_CALL_ARGS":
                    print(f"  TOOL_CALL_ARGS    {event['delta'][:70]}")
                elif event["type"] == "TOOL_CALL_RESULT":
                    parts = event["content"]
                    found = [p for p in parts if p["type"] == "image"]
                    images.extend(found)
                    text = parts[0]["text"].split("\n")[0][:60]
                    print(f"  TOOL_CALL_RESULT  {text!r} + {len(found)} image part(s)")
                    for part in found:
                        print(f"      image → {part['source']['value']}")
            print(f"  {events[-1]['type']}  {events[-1].get('outcome', '')}")

            print("\n$ GET <the last image's URL>")
            last = images[-1]
            response = client.get(last["source"]["value"])
            digest = hashlib.sha256(response.content).hexdigest()
            is_png = response.content[:4] == b"\x89PNG"
            print(
                f"  {response.status_code} {response.headers['content-type']}, "
                f"{len(response.content)} bytes, PNG={is_png}, "
                f"sha256 matches metadata: {digest == last['metadata']['sha256']}"
            )

            print(f"\n$ POST /api/ag-ui/run/attach  {{jobId: {job_id}}}")
            again = _events(
                client.post(
                    "/api/ag-ui/run/attach", json={"jobId": job_id, "threadId": "chat-1"}
                ).text
            )
            replayed = [e["toolCallName"] for e in again if e["type"] == "TOOL_CALL_START"]
            print(f"  replayed tool calls: {replayed}; ends {again[-1]['type']}")
            original = [e["toolCallName"] for e in events if e["type"] == "TOOL_CALL_START"]

        if out := os.environ.get("AG_UI_EVENTS_OUT"):
            Path(out).write_text(json.dumps(events + again), encoding="utf-8")
        left = _desktops_left()
        print(f"\ndesktops still running: {left}")

    ok = (
        events[-1]["type"] == "RUN_FINISHED"
        and original == ["desktop-create", "desktop-type"]
        and len(images) >= 2
        and response.status_code == 200
        and digest == last["metadata"]["sha256"]
        and replayed == original
        and left == 0
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
