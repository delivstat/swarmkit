"""Serve dots' demo workspace with a real simple-kb, for the Files Dot, with scripted moves.

`design/details/dots-files.md` slice 4. Starts:

- a real simple-kb (`skb serve`, via uvx) in a temporary home, and makes the token dots uses:
  `skb token create dots --create-prefix dots-`, which may only create and manage `dots-*` bases;
- the real `swarmkit serve` app (uvicorn) on a copy of `reference/apps/dots/demo-workspace`, whose
  `chat-files` MCP server reaches `<skb>/mcp/{run.context.kb}`: each run only its own chat's base.

The Files agent's model is scripted, so the flow can be tested and recorded without paid calls:
check the build until the attached files are read, search for what was asked, answer with the
passage and its citation.

    uv run python packages/runtime/demos/dots_files_serve.py --env-out /tmp/dots-files.env
    # then, in reference/apps/dots:
    #   set -a; . /tmp/dots-files.env; set +a; SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev

`--env-out` writes SKB_URL and SKB_TOKEN for dots' server. The token is this run's throwaway one.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import uvicorn
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.server import create_app

REPO = Path(__file__).resolve().parents[3]
WORKSPACE = REPO / "reference" / "apps" / "dots" / "demo-workspace"
SKB = ["uvx", "--quiet", "--from", "simple-kb[serve]>=0.6.0", "skb"]
#: How many times the agent checks the build before giving up.
BUILD_CHECKS = 30


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_skb(home: Path) -> tuple[subprocess.Popen[bytes], str, str]:
    """A simple-kb on a free port, and a token that may create only `dots-*` bases."""
    env = {**os.environ, "SKB_HOME": str(home)}
    made = subprocess.run(
        [*SKB, "token", "create", "dots", "--create-prefix", "dots-"],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    found = re.search(r"skb_\S+", made.stdout)
    if not found:
        raise SystemExit("skb token create printed no token")
    port = _free_port()
    proc = subprocess.Popen(
        [*SKB, "serve", "--host", "127.0.0.1", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 1):
            return proc, url, found.group(0)
        time.sleep(0.5)
    proc.terminate()
    raise SystemExit("simple-kb didn't start")


def _last_text(request: Any) -> str:
    last = request.messages[-1].content
    if isinstance(last, str):
        return last
    parts = [str(b.tool_result) for b in last if getattr(b, "type", "") == "tool_result"]
    return " ".join(parts)


def _question(request: Any) -> str:
    """The person's words, without the attachment lines serve adds."""
    for message in reversed(request.messages):
        if getattr(message, "role", "") == "user" and isinstance(message.content, str):
            return message.content.split("Attached by the person", 1)[0].strip()
    return ""


def _answer(said: str) -> str:
    """The top search result as an answer with its citation: file and heading."""
    found = re.search(r"\{.*\}", said, re.S)
    try:
        results = json.loads(found.group(0))["results"] if found else []
    except (ValueError, KeyError):
        results = []
    if not results:
        return "Your files don't say."
    top = results[0]
    text = re.sub(r"\[([^\]]*)\]", r"\1", str(top.get("text", ""))).strip()
    name = str(top.get("url", "")).rsplit("/", 1)[-1]
    where = top.get("heading_path") or top.get("title") or ""
    return f"{text}\n\nSource: {name}, {where}"


class FilesMoves:
    """Check the build until it's done, search for what was asked, answer from the top passage."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.checks = 0
        self.searched = False

    def supports(self, model: str) -> bool:
        return True

    def _call(self, tool: str, args: dict[str, Any]) -> CompletionResponse:
        block = ContentBlock(
            type="tool_use",
            tool_name=tool,
            tool_input=args,
            tool_use_id=f"t{self.checks}-{self.searched}",
        )
        return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())

    def _say(self, text: str) -> CompletionResponse:
        return CompletionResponse(
            content=(ContentBlock(type="text", text=text),), stop_reason="end_turn", usage=Usage()
        )

    async def complete(self, request: Any) -> CompletionResponse:
        last = request.messages[-1]
        if getattr(last, "role", "") == "user" and isinstance(last.content, str):
            self.checks, self.searched = 0, False  # a new question: check the build first
            return self._call("chat-files-build-status", {})
        said = _last_text(request)
        if self.searched:
            return self._say(_answer(said))
        state = re.search(r"\bstatus\W+(queued|running|succeeded|failed)", said)
        status = state.group(1) if state else ""
        if status in {"queued", "running"} and self.checks < BUILD_CHECKS:
            self.checks += 1
            await asyncio.sleep(2)
            return self._call("chat-files-build-status", {})
        if status == "failed":
            return self._say("I couldn't read the attached files: the build failed.")
        self.searched = True
        return self._call("chat-files-search", {"query": _question(request)})


def prepare(root: Path) -> None:
    """dots' demo workspace, with the Files topology's model scripted."""
    shutil.copytree(WORKSPACE, root, dirs_exist_ok=True)
    topology = root / "topologies" / "files.yaml"
    text = topology.read_text(encoding="utf-8")
    text = re.sub(
        r"model:\n(\s+)provider: openrouter\n\s+name: \S+\n\s+temperature: \S+",
        r"model:\n\1provider: mock\n\1name: m",
        text,
    )
    if "provider: mock" not in text:
        raise SystemExit("the Files topology's model block changed; update prepare()")
    topology.write_text(text, encoding="utf-8")


async def _serve(app: Any, moves: FilesMoves, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    async def script_the_model() -> None:
        while getattr(app.state, "runtime", None) is None:
            await asyncio.sleep(0.1)
        registry = app.state.runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = moves
        print(f"serving dots' workspace for the Files Dot on http://127.0.0.1:{port}", flush=True)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--port", type=int, default=8199)
    parser.add_argument("--env-out", type=Path, help="write SKB_URL and SKB_TOKEN here for dots")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dots-files-") as tmp:
        root, home = Path(tmp) / "workspace", Path(tmp) / "skb"
        home.mkdir()
        prepare(root)
        skb, url, token = start_skb(home)
        try:
            os.environ["SKB_URL"], os.environ["SKB_TOKEN"] = url, token
            if args.env_out:
                args.env_out.write_text(f"SKB_URL={url}\nSKB_TOKEN={token}\n", encoding="utf-8")
                args.env_out.chmod(0o600)
            print(f"simple-kb on {url}", flush=True)
            asyncio.run(_serve(create_app(root), FilesMoves(), args.port))
        finally:
            skb.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
