"""Spike for disposable desktops (#1155): a model operates a sandboxed Linux desktop.

Builds the image in ``image/`` (once), starts a desktop with no network, no capabilities and a
non-root user, gives a model six tools, and asks it to write a line in the text editor and save it
through the editor's Save dialog. The tools run ``xdotool`` and a screenshot command inside the
container. The loop has the runtime's shape: the assistant's tool calls, then one user turn of tool
results followed by the latest screenshot. The provider is SwarmKit's own, resolved from the bundled
YAML. The container is removed at the end, whatever happens.

This is a spike, not the feature: the real tools will be a bundled MCP server, governed and audited
(``design/details/disposable-desktops.md``).

Run (needs docker and a key for the provider; about $0.05 on Kimi K3)::

    uv run python examples/desktop-spike/drive.py                         # openrouter, kimi-k3
    uv run python examples/desktop-spike/drive.py openrouter <model>
"""

from __future__ import annotations

import asyncio
import base64
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from swarmkit_runtime.model_providers import CompletionRequest, ContentBlock, Message
from swarmkit_runtime.model_providers._declarative import (
    build_provider,
    load_provider_specs,
    resolve_all,
)
from swarmkit_runtime.model_providers._types import ToolSpec

IMAGE = "swarmkit-desktop-spike"
BOX = "swarmkit-desktop-spike"
TEXT = "Order 7193 approved"
PATH = "/home/user/note.txt"
MAX_TURNS = 30

SYSTEM = (
    "You operate a Linux desktop through tools. Look at screenshots and the elements list to "
    "decide each step. Act one step at a time. When the task is done and verified, reply with a "
    "one-line summary and no tool call."
)
TASK = (
    f"In the text editor that's open, write exactly '{TEXT}', then save it as {PATH} using the "
    "editor's Save dialog. Verify the file afterwards."
)


def _quote(s: str) -> str:
    return "'" + s.replace("'", "'\\''") + "'"


def _sh(cmd: str) -> subprocess.CompletedProcess[bytes]:
    """Run a command inside the desktop, on its session bus."""
    return subprocess.run(
        ["docker", "exec", BOX, "bash", "-c", "source /tmp/session.env; " + cmd],
        capture_output=True,
        timeout=30,
        check=False,
    )


def _screenshot() -> str:
    time.sleep(0.6)  # let the app redraw before looking
    return base64.standard_b64encode(_sh("import -window root png:-").stdout).decode("ascii")


def _run_tool(name: str, a: dict[str, Any]) -> tuple[str, bool]:
    """The tool's text result, and whether a fresh screenshot goes with it."""
    if name == "screenshot":
        return "Screenshot of the 1280x800 screen.", True
    if name == "elements":
        return _sh("python3 /opt/desk/elements.py").stdout.decode() or "(no elements)", False
    if name == "read_file":
        r = _sh(f"cat -- {_quote(str(a['path']))}")
        return (r.stdout.decode() if r.returncode == 0 else f"Error: {r.stderr.decode()}"), False
    if name == "click":
        n = 2 if a.get("double") else 1
        cmd = f"xdotool mousemove {int(a['x'])} {int(a['y'])} click --repeat {n} 1"
        done = f"Clicked ({a['x']},{a['y']})" + (" twice" if n == 2 else "")
    elif name == "type":
        cmd = f"xdotool type --delay 30 -- {_quote(str(a['text']))}"
        done = f"Typed {len(str(a['text']))} characters."
    elif name == "key":
        cmd = f"xdotool key -- {_quote(str(a['keys']))}"
        done = f"Pressed {a['keys']}."
    else:
        return f"Unknown tool {name}", False
    r = _sh(cmd)
    return (done if r.returncode == 0 else f"Error: {r.stderr.decode()}"), True


def _obj(props: dict[str, Any], required: tuple[str, ...] = ()) -> dict[str, Any]:
    return {"type": "object", "properties": props, "required": list(required)}


TOOLS = (
    ToolSpec("screenshot", "Take a screenshot of the desktop.", _obj({})),
    ToolSpec(
        "elements",
        "List the visible on-screen elements (buttons, menus, text fields) with their centre "
        "coordinates, from the accessibility tree. Use the coordinates with click.",
        _obj({}),
    ),
    ToolSpec(
        "click",
        "Click at screen coordinates (pixels, origin top-left, screen 1280x800). "
        "Returns a screenshot.",
        _obj(
            {"x": {"type": "integer"}, "y": {"type": "integer"}, "double": {"type": "boolean"}},
            ("x", "y"),
        ),
    ),
    ToolSpec(
        "type",
        "Type text into the focused element. Returns a screenshot.",
        _obj({"text": {"type": "string"}}, ("text",)),
    ),
    ToolSpec(
        "key",
        "Press a key or combination, xdotool names: Return, Tab, ctrl+s, ctrl+a. "
        "Returns a screenshot.",
        _obj({"keys": {"type": "string"}}, ("keys",)),
    ),
    ToolSpec(
        "read_file",
        "Read a file on the desktop's filesystem.",
        _obj({"path": {"type": "string"}}, ("path",)),
    ),
)


def _start_desktop() -> None:
    here = Path(__file__).parent / "image"
    subprocess.run(
        ["docker", "build", "-q", "-t", IMAGE, str(here)], check=True, capture_output=True
    )
    subprocess.run(["docker", "rm", "-f", BOX], capture_output=True, check=False)
    subprocess.run(
        [
            "docker", "run", "-d", "--name", BOX,
            "--network", "none", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--memory", "2g", "--cpus", "2", "--label", "swarmkit.desktop=spike", IMAGE,
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip
    for _ in range(30):
        if (
            b"ready"
            in subprocess.run(["docker", "logs", BOX], capture_output=True, check=False).stdout
        ):
            time.sleep(2)
            return
        time.sleep(1)
    raise RuntimeError("the desktop did not start")


async def _drive(provider_id: str, model: str) -> bool:
    provider = build_provider(resolve_all(load_provider_specs())[provider_id])
    msgs: list[Message] = [Message(role="user", content=TASK)]
    started, cost, tokens_in, tokens_out, turn = time.time(), 0.0, 0, 0, 0
    for turn in range(1, MAX_TURNS + 1):
        r = await provider.complete(
            CompletionRequest(
                model=model, system=SYSTEM, messages=tuple(msgs), tools=TOOLS, max_tokens=3000
            )
        )
        tokens_in += r.usage.input_tokens
        tokens_out += r.usage.output_tokens
        cost += r.usage.cost_usd
        calls = [b for b in r.content if b.type == "tool_use"]
        if not calls:
            said = " ".join(b.text or "" for b in r.content if b.type == "text").strip()
            print(f"{turn:>2}. DONE: {said}")
            break
        msgs.append(Message(role="assistant", content=tuple(r.content)))
        results: list[ContentBlock] = []
        image: list[ContentBlock] = []
        for c in calls:
            out, shot = _run_tool(c.tool_name or "", c.tool_input or {})
            first = out.strip().splitlines()[0][:90] if out.strip() else ""
            more = f"  [{out.count(chr(10))} lines]" if c.tool_name == "elements" else ""
            print(f"{turn:>2}. {c.tool_name}({json.dumps(c.tool_input or {})}) -> {first}{more}")
            results.append(
                ContentBlock(type="tool_result", tool_use_id=c.tool_use_id, tool_result=out)
            )
            if shot:
                image = [
                    ContentBlock(
                        type="image", image_data=_screenshot(), image_media_type="image/png"
                    )
                ]
        msgs.append(Message(role="user", content=(*results, *image)))
    on_disk = _sh(f"cat {PATH}").stdout.decode()
    ok = on_disk.strip() == TEXT
    print(f"\nfile on the desktop: {on_disk!r}")
    print(
        f"{'PASS' if ok else 'FAIL'}  model={model} turns={turn} time={time.time() - started:.0f}s "
        f"tokens in/out={tokens_in}/{tokens_out} cost=${cost:.4f}"
    )
    return ok


def main() -> int:
    args = sys.argv[1:]
    provider_id = args[0] if args else "openrouter"
    model = args[1] if len(args) > 1 else "moonshotai/kimi-k3"
    _start_desktop()
    try:
        return 0 if asyncio.run(_drive(provider_id, model)) else 1
    finally:
        subprocess.run(["docker", "rm", "-f", BOX], capture_output=True, check=False)
        left = subprocess.run(
            ["docker", "ps", "-aq", "--filter", "label=swarmkit.desktop=spike"],
            capture_output=True,
            check=False,
        ).stdout.split()
        print(f"desktops left running: {len(left)}")


if __name__ == "__main__":
    sys.exit(main())
