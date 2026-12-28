"""Serve the dots Operator Dot, scripted: it designs a desktop and you approve it in the chat.

`design/details/agent-designed-desktops.md` slice 4. Runs the real `swarmkit serve` app (uvicorn),
the real desktop server and Docker, on the dots workspace's own Operator topology and desktop
skills, with `desktops.authoring` and no written profiles. The model is scripted, so the UI can be
tested and recorded without paid calls. Its moves:

1. list the profiles (there are none yet the first time);
2. design "Firefox for reading public pages" with `network: internet` and 8 GB, which the
   workspace lowers to 4 GB;
3. create a desktop from it: the first time, the run waits for your approval in the chat, and the
   card shows the design;
4. look at the page in a screenshot, then remove the desktop.

    uv run python packages/runtime/demos/dots_designed_desktop_serve.py --port 8199   # needs docker
    # then, in reference/apps/dots:  SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
"""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import uvicorn
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.server import create_app

REPO = Path(__file__).resolve().parents[3]
DOTS_WS = REPO / "reference" / "apps" / "dots" / "demo-workspace"
SWARMKIT = str(Path(sys.executable).with_name("swarmkit"))

DESIGN: dict[str, Any] = {
    "name": "web-reader",
    "description": "Firefox for reading public web pages.",
    "packages": ["firefox-esr"],
    "start": [["firefox-esr", "https://example.com"]],
    "network": "internet",
    "limits": {"memory_mb": 8192},
}


def _results(request: Any) -> str:
    last = request.messages[-1].content
    if isinstance(last, str):
        return last
    return " ".join(str(b.tool_result) for b in last if getattr(b, "type", "") == "tool_result")


class DesignAndUse:
    """One tool call a turn, `pace` seconds apart. Starts over when a new conversation begins."""

    provider_id = "mock"

    def __init__(self, pace: float) -> None:
        self.pace = pace
        self.step = 0
        self.desk = ""

    def supports(self, model: str) -> bool:
        return True

    def _call(self, tool: str, args: dict[str, Any]) -> CompletionResponse:
        block = ContentBlock(
            type="tool_use", tool_name=tool, tool_input=args, tool_use_id=f"t{self.step}"
        )
        return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())

    def _say(self, text: str) -> CompletionResponse:
        return CompletionResponse(
            content=(ContentBlock(type="text", text=text),), stop_reason="end_turn", usage=Usage()
        )

    async def complete(self, request: Any) -> CompletionResponse:
        last = request.messages[-1]
        if getattr(last, "role", "") == "user" and isinstance(last.content, str):
            self.step, self.desk = 0, ""  # a new task
        self.step += 1
        await asyncio.sleep(self.pace if self.step > 1 else 0)
        said = _results(request)
        if self.step == 1:
            return self._call("desktop-profiles", {})
        if self.step == 2:
            return self._call("desktop-profile-propose", DESIGN)
        if self.step == 3:
            found = re.search(r"agent:web-reader@[0-9a-f]{16}", said)
            return self._call("desktop-create", {"profile": found.group(0) if found else ""})
        if self.step == 4:
            found = re.search(r"desk-[0-9a-f]{8}", said)
            self.desk = found.group(0) if found else ""
            await asyncio.sleep(20)  # Firefox's first start, then the page through the proxy
            return self._call("desktop-screenshot", {"desktop_id": self.desk})
        if self.step == 5:
            return self._call("desktop-destroy", {"desktop_id": self.desk})
        return self._say(
            "I designed a desktop with Firefox and public-only internet (lowered to 4 GB), you "
            "approved it, and example.com loaded. The desktop is removed; the design is on your "
            "Desktops page for next time."
        )


def prepare(root: Path) -> None:
    """A workspace with the dots Operator topology and desktop skills, and authoring limits."""
    (root / "skills").mkdir(parents=True)
    (root / "topologies").mkdir()
    for skill in DOTS_WS.glob("skills/desktop-*.yaml"):
        shutil.copy(skill, root / "skills" / skill.name)
    topology = (DOTS_WS / "topologies" / "operator.yaml").read_text(encoding="utf-8")
    topology = re.sub(
        r"provider: openrouter\n(\s+)name: [^\n]+", r"provider: mock\n\1name: m", topology
    )
    (root / "topologies" / "operator.yaml").write_text(topology, encoding="utf-8")
    (root / "workspace.yaml").write_text(
        f"""apiVersion: swarmkit/v1
kind: Workspace
metadata: {{id: dots-designed-desktop, name: Designed desktop demo}}
mcp_servers:
  - id: desktops
    transport: stdio
    command: ["{SWARMKIT}", desktop-server, --workspace, "{root}"]
    permission: cautious
desktops:
  max_concurrent: 2
  authoring:
    bases: [debian:bookworm-slim]
    network: [deny, allowlist, internet]
    limits: {{cpus: 2, memory_mb: 4096, ttl_seconds: 3600}}
    approve_at_least: [type]
""",
        encoding="utf-8",
    )


async def _serve(app: Any, moves: DesignAndUse, host: str, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning"))

    async def script_the_model() -> None:
        while getattr(app.state, "runtime", None) is None:
            await asyncio.sleep(0.1)
        registry = app.state.runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = moves
        print(f"serving the Operator Dot (designed desktops) on http://{host}:{port}", flush=True)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="127.0.0.1", help="0.0.0.0 inside a container")
    parser.add_argument("--port", type=int, default=8199)
    parser.add_argument("--pace", type=float, default=1.5, help="seconds between moves")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dots-designed-") as tmp:
        root = Path(tmp)
        prepare(root)
        asyncio.run(_serve(create_app(root), DesignAndUse(args.pace), args.host, args.port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
