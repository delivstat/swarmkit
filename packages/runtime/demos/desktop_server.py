"""Demo: disposable desktops through ``swarmkit desktop-server`` (#1155, slice 2).

An MCP client starts the server over stdio, exactly as a workspace's ``mcp_servers`` entry does, and
calls its tools. Two modes:

* **scripted** (default, no model, no key): list the profiles, create a desktop, click into the
  editor, type a line, save with ctrl+s, take a screenshot, destroy it, and show that no desktop is
  left running;
* **agent** (``--agent [provider] [model]``): a real model gets the server's tools, as listed over
  MCP, and does the same task on its own. About $0.05 on Kimi K3.

Needs docker (or podman). The first run builds the desktop image, which takes a few minutes.

Run::

    just demo-desktop
    just demo-desktop-agent                         # openrouter, moonshotai/kimi-k3
    just demo-desktop-agent openrouter <model>
"""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from swarmkit_runtime.model_providers import CompletionRequest, ContentBlock, Message
from swarmkit_runtime.model_providers._declarative import (
    build_provider,
    load_provider_specs,
    resolve_all,
)
from swarmkit_runtime.model_providers._types import ToolSpec

WORKSPACE = """\
apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: desktop-demo, name: Desktop demo}
desktops:
  max_concurrent: 1
  profiles:
    - id: editor-desk
      description: The Mousepad text editor with notes.txt open, on a 1024x700 screen. No network.
      image: {packages: [mousepad]}
      start: [[mousepad, /home/user/notes.txt]]
      screen: {width: 1024, height: 700}
      limits: {ttl_seconds: 600}
      files: [{from: notes.txt, to: /home/user/notes.txt}]
"""
LINE = "Order 7193 approved"


def _texts(result: Any) -> str:
    return "\n".join(getattr(c, "text", "") for c in result.content if c.type == "text")


def _save_image(result: Any, path: Path) -> bool:
    for c in result.content:
        if c.type == "image":
            path.write_bytes(base64.standard_b64decode(c.data))
            return True
    return False


def _left_running() -> int:
    out = subprocess.run(
        ["docker", "ps", "-aq", "--filter", "label=swarmkit.desktop.profile=editor-desk"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return len(out.split())


async def _scripted(session: ClientSession, out_dir: Path) -> bool:
    print("desktop_profiles ->", _texts(await session.call_tool("desktop_profiles", {})))
    started = time.time()
    created = await session.call_tool("desktop_create", {"profile": "editor-desk"})
    info = json.loads(_texts(created))
    print(f"desktop_create   -> {info['id']} {info['screen']} ({time.time() - started:.1f}s)")
    desk = info["id"]
    calls: list[tuple[str, dict[str, Any]]] = [
        ("desktop_click", {"desktop_id": desk, "x": 500, "y": 300, "screenshot": False}),
        ("desktop_key", {"desktop_id": desk, "keys": "ctrl+End", "screenshot": False}),
        ("desktop_type", {"desktop_id": desk, "text": LINE, "screenshot": False}),
        ("desktop_key", {"desktop_id": desk, "keys": "ctrl+s"}),
    ]
    for name, args in calls:
        result = await session.call_tool(name, args)
        print(f"{name:<16} -> {_texts(result)}")
    shot = out_dir / "desktop.png"
    _save_image(await session.call_tool("desktop_screenshot", {"desktop_id": desk}), shot)
    saved = subprocess.run(
        ["docker", "exec", desk, "cat", "/home/user/notes.txt"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    print(f"desktop_screenshot -> {shot}")
    print(f"notes.txt in the desktop: {saved!r}")
    print("desktop_list     ->", _texts(await session.call_tool("desktop_list", {})))
    print(
        "desktop_destroy  ->",
        _texts(await session.call_tool("desktop_destroy", {"desktop_id": desk})),
    )
    return LINE in saved


async def _agent(session: ClientSession, provider_id: str, model: str) -> bool:
    provider = build_provider(resolve_all(load_provider_specs())[provider_id])
    listed = (await session.list_tools()).tools
    tools = tuple(ToolSpec(t.name, t.description or "", t.inputSchema) for t in listed)
    task = (
        f"Use a desktop from the editor-desk profile. Add a new last line '{LINE}' to the open "
        "notes.txt, save it, and check from a screenshot that it saved. Leave the desktop running."
    )
    system = (
        "You operate desktops through tools, one step at a time, from what the screenshots show."
    )
    msgs: list[Message] = [Message(role="user", content=task)]
    started, cost, desk = time.time(), 0.0, ""
    for turn in range(1, 31):
        r = await provider.complete(
            CompletionRequest(
                model=model, system=system, messages=tuple(msgs), tools=tools, max_tokens=3000
            )
        )
        cost += r.usage.cost_usd
        calls = [b for b in r.content if b.type == "tool_use"]
        if not calls:
            said = " ".join(b.text or "" for b in r.content if b.type == "text").strip()
            print(f"{turn:>2}. DONE: {said}")
            break
        msgs.append(Message(role="assistant", content=tuple(r.content)))
        results: list[ContentBlock] = []
        images: list[ContentBlock] = []
        for c in calls:
            result = await session.call_tool(c.tool_name or "", c.tool_input or {})
            text = _texts(result)
            if c.tool_name == "desktop_create" and text.startswith("{"):
                desk = json.loads(text)["id"]
            first = text.splitlines()[0][:80] if text else ""
            print(f"{turn:>2}. {c.tool_name}({json.dumps(c.tool_input or {})}) -> {first}")
            results.append(
                ContentBlock(type="tool_result", tool_use_id=c.tool_use_id, tool_result=text)
            )
            images = [
                ContentBlock(type="image", image_data=i.data, image_media_type=i.mimeType)
                for i in result.content
                if i.type == "image"
            ] or images
        msgs.append(Message(role="user", content=(*results, *images)))
    print(f"model={model} time={time.time() - started:.0f}s cost=${cost:.4f}")
    if not desk:
        return False
    saved = subprocess.run(
        ["docker", "exec", desk, "cat", "/home/user/notes.txt"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    print(f"notes.txt in the desktop: {saved!r}")
    print("(the desktop is left running: closing the server must remove it)")
    return LINE in saved


async def main() -> int:
    if not shutil.which("docker"):
        print("This demo needs docker.")
        return 1
    agent = "--agent" in sys.argv
    rest = [a for a in sys.argv[1:] if a != "--agent"]
    with tempfile.TemporaryDirectory(prefix="swarmkit-desktop-demo-") as tmp:
        ws = Path(tmp)
        (ws / "workspace.yaml").write_text(WORKSPACE)
        (ws / "notes.txt").write_text("Notes\n")
        swarmkit = shutil.which("swarmkit") or str(Path(sys.executable).parent / "swarmkit")
        params = StdioServerParameters(
            command=swarmkit, args=["desktop-server", "--workspace", str(ws)]
        )
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            if agent:
                ok = await _agent(
                    session,
                    rest[0] if rest else "openrouter",
                    rest[1] if len(rest) > 1 else "moonshotai/kimi-k3",
                )
            else:
                ok = await _scripted(session, Path.cwd())
    print(f"desktops left running after the server exited: {_left_running()}")
    print("PASS" if ok and _left_running() == 0 else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
