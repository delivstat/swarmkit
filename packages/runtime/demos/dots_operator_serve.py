"""Serve the order-desk desktop example for the dots Operator Dot, with scripted moves.

`design/details/dots-operator.md` slices 5 and 6. Runs the real `swarmkit serve` app (uvicorn), the
real desktop server and Docker, on a copy of `examples/desktop-order-desk/workspace`, changed in
three ways:

- the topology is named `operator`, which is what the Operator Dot runs;
- `approvals: {inline_wait_seconds: 0}`, so a call that needs approval parks the run at once and the
  chat shows the approval card instead of waiting a minute;
- the model is scripted, so the UI can be developed, tested and recorded without paid calls.

The moves: propose a stack that's refused, fix it, create the desktop from it (which waits for a
person), then open order 7193 in Firefox, type its tracking number and mark it shipped.

    uv run python packages/runtime/demos/dots_operator_serve.py --port 8199   # needs docker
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

sys.path.insert(0, str(Path(__file__).parent))
from desktop_stack_video import APP_FILES, BAD, EXAMPLE, GOOD, SWARMKIT, TRACKING
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.server import create_app


def _results(request: Any) -> str:
    last = request.messages[-1].content
    if isinstance(last, str):
        return last
    return " ".join(str(b.tool_result) for b in last if getattr(b, "type", "") == "tool_result")


class OrderDeskMoves:
    """One tool call a turn, `pace` seconds apart so a person can follow them. Starts over when a
    new conversation begins (a turn whose last message is the person's, not a tool result)."""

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

    def _click(self, x: int, y: int) -> CompletionResponse:
        return self._call("desktop-click", {"desktop_id": self.desk, "x": x, "y": y})

    async def complete(self, request: Any) -> CompletionResponse:  # noqa: PLR0911
        last = request.messages[-1]
        if getattr(last, "role", "") == "user" and isinstance(last.content, str):
            self.step, self.desk = 0, ""  # a new task
        self.step += 1
        await asyncio.sleep(self.pace if self.step > 1 else 0)
        said = _results(request)
        propose = {"profile": "order-desk", "name": "order-desk", "files": APP_FILES}
        if self.step == 1:
            return self._call("desktop-stack-propose", {**propose, "compose": BAD})
        if self.step == 2:
            return self._call("desktop-stack-propose", {**propose, "compose": GOOD})
        if self.step == 3:
            found = re.search(r"agent:order-desk@[0-9a-f]{16}", said)
            stack = found.group(0) if found else ""
            return self._call("desktop-create", {"profile": "order-desk", "stack": stack})
        if self.step == 4:
            found = re.search(r"desk-[0-9a-f]{8}", said)
            self.desk = found.group(0) if found else ""
            await asyncio.sleep(3)  # Firefox draws the order list
            return self._call("desktop-screenshot", {"desktop_id": self.desk})
        moves = {
            5: lambda: self._click(1042, 438),  # open order 7193
            6: lambda: self._click(292, 466),  # the tracking number field
            7: lambda: self._call("desktop-type", {"desktop_id": self.desk, "text": TRACKING}),
            8: lambda: self._click(614, 466),  # Mark shipped
            9: lambda: self._click(136, 330),  # back to the orders
        }
        if self.step in moves:
            return moves[self.step]()
        if self.step == 10:
            return self._call("desktop-destroy", {"desktop_id": self.desk})
        return CompletionResponse(
            content=(ContentBlock(type="text", text="Order 7193 is marked shipped."),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def prepare(root: Path) -> None:
    """The example workspace, set up for the Operator Dot (see the module docstring)."""
    shutil.copytree(EXAMPLE / "workspace", root, dirs_exist_ok=True)
    ws = root / "workspace.yaml"
    text = ws.read_text(encoding="utf-8").replace(
        "command: [swarmkit, desktop-server, --workspace, .]",
        f'command: ["{SWARMKIT}", desktop-server, --workspace, "{root}"]',
    )
    ws.write_text(text + "approvals: {inline_wait_seconds: 0}\n", encoding="utf-8")
    old = root / "topologies" / "order-clerk.yaml"
    topology = old.read_text(encoding="utf-8")
    topology = re.sub(r"name: order-clerk\b", "name: operator", topology)
    topology = topology.replace(
        "model: {provider: openrouter, name: moonshotai/kimi-k3}",
        "model: {provider: mock, name: m}",
    )
    old.unlink()
    (root / "topologies" / "operator.yaml").write_text(topology, encoding="utf-8")
    skills = root / "skills"
    if not (skills / "desktop-screenshot.yaml").exists():
        raise SystemExit("the example is missing the desktop-screenshot skill")


async def _serve(app: Any, moves: OrderDeskMoves, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    async def script_the_model() -> None:
        # The runtime exists once the app's lifespan has resolved the workspace.
        while getattr(app.state, "runtime", None) is None:
            await asyncio.sleep(0.1)
        registry = app.state.runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = moves
        print(f"serving the order desk for the Operator Dot on http://127.0.0.1:{port}", flush=True)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8199)
    parser.add_argument("--pace", type=float, default=1.5, help="seconds between moves")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dots-operator-") as tmp:
        root = Path(tmp)
        prepare(root)
        app = create_app(root)
        asyncio.run(_serve(app, OrderDeskMoves(args.pace), args.port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
