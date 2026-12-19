"""Serve dots' demo workspace with a mail account nobody has connected yet, for the connect card.

`design/details/connect-in-chat.md` slice 2. Starts:

- a fake mail provider (`fixtures/fake_oauth_mail.py`): real OAuth (metadata, dynamic
  registration, a consent page, PKCE-checked token exchange) and an MCP inbox that answers only
  the token it issued;
- the real `swarmkit serve` app (uvicorn) on a copy of `reference/apps/dots/demo-workspace`, with
  that provider added as the `mail` connection (`source: oauth`, no token stored). The workspace's
  `server.trusted_proxies` includes loopback, so dots running on this machine is the proxy whose
  forwarded address builds the sign-in's redirect URI.

The Morning Brief Dot reads mail here, with a scripted model (no paid calls): search the inbox,
then say what it found.

    uv run python packages/runtime/demos/dots_connect_serve.py --port 8199
    # then, in reference/apps/dots:  SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
"""

from __future__ import annotations

import argparse
import asyncio
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.server import create_app

REPO = Path(__file__).resolve().parents[3]
WORKSPACE = REPO / "reference" / "apps" / "dots" / "demo-workspace"
PROVIDER = Path(__file__).parent / "fixtures" / "fake_oauth_mail.py"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class MailMoves:
    """Search the inbox, then say what came back (or why it didn't)."""

    provider_id = "mock"

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        last = request.messages[-1]
        if getattr(last, "role", "") == "user" and isinstance(last.content, str):
            block = ContentBlock(
                type="tool_use",
                tool_name="mail-search",
                tool_input={"query": "is:unread"},
                tool_use_id=f"t{time.monotonic_ns()}",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        said = " ".join(
            str(b.tool_result)
            for b in (last.content if not isinstance(last.content, str) else [])
            if b.type == "tool_result"
        )
        said = re.sub(r"\s*\[source: [^\]]*\]", "", said).strip()
        if "DENIED" in said:
            text = "I can't check your mail without it connected. " + said.split("DENIED:", 1)[-1]
        else:
            text = f"Here's your mail. {said}"
        return CompletionResponse(
            content=(ContentBlock(type="text", text=text.strip()),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def prepare(root: Path, endpoint: str) -> None:
    """dots' demo workspace, plus the `mail` connection and a Morning Brief that reads it."""
    shutil.copytree(WORKSPACE, root, dirs_exist_ok=True)
    workspace = root / "workspace.yaml"
    text = workspace.read_text(encoding="utf-8")
    text = text.replace(
        "credentials:\n",
        textwrap.dedent(f"""\
            credentials:
              mail:
                source: oauth
                config:
                  endpoint: {endpoint}
            """),
        1,
    )
    text = text.replace(
        "mcp_servers:\n",
        textwrap.dedent(f"""\
            mcp_servers:
              - id: mail
                transport: http
                endpoint: {endpoint}
                credentials_ref: mail
                permission: readonly
            """),
        1,
    )
    if "trusted_proxies" not in text:
        raise SystemExit("dots' demo workspace no longer trusts loopback; update prepare()")
    workspace.write_text(text, encoding="utf-8")
    (root / "skills" / "mail-search.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: mail-search, name: Search mail, description: Search the inbox.}
            category: capability
            implementation: {type: mcp_tool, server: mail, tool: search_mail}
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
    )
    (root / "topologies" / "morning-brief.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: morning-brief, version: 0.2.0}
            agents:
              root:
                id: root
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Brief the person on their mail.}
                skills: [mail-search]
            """),
        encoding="utf-8",
    )


async def _serve(app: Any, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    async def script_the_model() -> None:
        while getattr(app.state, "runtime", None) is None:
            await asyncio.sleep(0.1)
        registry = app.state.runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = MailMoves()
        url = f"http://127.0.0.1:{port}"
        print(f"serving dots' workspace with an unconnected mail on {url}", flush=True)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--port", type=int, default=8199)
    args = parser.parse_args()
    port = _free_port()
    endpoint = f"http://127.0.0.1:{port}/mcp"
    provider = subprocess.Popen([sys.executable, str(PROVIDER), str(port)])
    try:
        for _ in range(100):
            try:
                httpx.get(f"http://127.0.0.1:{port}/.well-known/oauth-authorization-server")
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        print(f"fake mail provider on http://127.0.0.1:{port}", flush=True)
        with tempfile.TemporaryDirectory(prefix="dots-connect-") as tmp:
            root = Path(tmp) / "workspace"
            prepare(root, endpoint)
            asyncio.run(_serve(create_app(root), args.port))
    finally:
        provider.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
