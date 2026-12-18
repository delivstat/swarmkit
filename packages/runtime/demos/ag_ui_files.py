"""Demo: files in an AG-UI chat reach the model (design/details/dots-files.md §4, #1209).

The real serve app and HTTP routes (in-process), the hello-swarm workspace, and a model that
records what it was sent (no paid calls). One AG-UI turn carries text, a screenshot inline, a
spreadsheet held in a knowledge base, and a video given only by URL:

- the screenshot reaches the model as an image block, and the audit log keeps its hash;
- every file is named in the run's input, the spreadsheet with where to read it;
- the video's URL is never fetched (any outbound connection would fail the demo).

    uv run python packages/runtime/demos/ag_ui_files.py
"""

from __future__ import annotations

import shutil
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.server import create_app

ROOT = Path(__file__).resolve().parents[3]


# A 1x1 PNG: real bytes, so serve sniffs the type rather than trusting the part's mimeType.
PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
SHEET_URL = "/api/files/dots-3f9a/chat/budget.xlsx"
METADATA_URL = (
    "http://169.254.169.254/latest/meta-data"  # a cloud's metadata service: never fetched
)


class _Recording:
    """Answers once, and keeps what it was sent."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.seen: list[Any] = []

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.seen.append(request)
        return CompletionResponse(
            content=(ContentBlock(type="text", text="I can see the screenshot."),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def main() -> int:
    tried: list[object] = []

    def refuse(self: socket.socket, address: object) -> None:
        tried.append(address)
        raise OSError("this demo allows no outbound connections")

    socket.socket.connect = refuse  # type: ignore[method-assign,assignment]
    with tempfile.TemporaryDirectory(prefix="ag-ui-files-") as tmp:
        ws = Path(tmp) / "workspace"
        shutil.copytree(ROOT / "examples" / "hello-swarm" / "workspace", ws)
        with TestClient(create_app(ws)) as client:
            model = _Recording()
            registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
            for key in list(getattr(registry, "_providers", {})):
                registry._providers[key] = model
            topology = client.get("/topologies").json()
            names = topology["topologies"] if isinstance(topology, dict) else topology
            name = sorted(n["name"] if isinstance(n, dict) else n for n in names)[0]

            turn = {
                "threadId": "chat-1",
                "messages": [
                    {
                        "id": "u1",
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "What does the screenshot show?"},
                            {
                                "type": "image",
                                "source": {"type": "data", "value": PNG, "mimeType": "image/png"},
                                "metadata": {"filename": "screen.png"},
                            },
                            {
                                "type": "document",
                                "source": {"type": "url", "value": SHEET_URL, "mimeType": XLSX},
                                "metadata": {"filename": "budget.xlsx", "size": 2_202_009,
                                             "kb": "dots-3f9a", "path": "sources/chat/budget.md"},
                            },
                            {
                                "type": "video",
                                "source": {"type": "url", "value": METADATA_URL},
                                "metadata": {"filename": "all-hands.mp4"},
                            },
                        ],
                    }
                ],
                "context": [{"description": "swarmkit.topology", "value": name}],
            }  # fmt: skip
            print(f"$ POST /api/ag-ui/run  (topology: {name}; text + 3 files)")
            r = client.post("/api/ag-ui/run", json=turn)
            print(f"  {r.status_code}")
            job = client.get("/jobs").json()[-1]
            print("\n  the run's input:")
            for line in client.get(f"/jobs/{job['job_id']}").json()["input"].splitlines():
                print(f"    {line}")

            blocks = [b for req in model.seen for m in req.messages for b in m.content]
            images = [b for b in blocks if getattr(b, "type", "") == "image"]
            print(f"\n  model calls: {len(model.seen)}; image blocks the model got: {len(images)}")
            audit = client.get("/audit?limit=200").json()
            attached = [e for e in audit if e["event_type"] == "run.attachments"]
            for rec in attached[0]["payload"]["attachments"] if attached else []:
                sha = rec["sha256"][:12]
                print(f"  audit run.attachments: {rec['name']} {rec['media_type']} sha256={sha}…")
            print(f"  outbound connections attempted: {len(tried)}")
            ok = r.status_code == 200 and len(images) == 1 and attached and not tried
            print("\nPASS" if ok else "\nFAIL")
            return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
