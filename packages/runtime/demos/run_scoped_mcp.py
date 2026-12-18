"""Demo: each chat's agent reaches only its own knowledge base (dots-files.md §5, #1209).

A real simple-kb (`skb serve`, via uvx) with two chats' bases, the real serve app and AG-UI route
(in-process), and a scripted model (no paid calls) that searches once and repeats what it found.
The workspace has one MCP server, scoped to the run:

    endpoint: http://127.0.0.1:<port>/mcp/{run.context.kb}
    run_context: {kb: "^dots-[0-9a-f]{16}$"}

Three AG-UI turns, each with `kb` in its context: chat A finds A's answer, chat B finds B's, and a
value outside the pattern is refused before any connection is made.

    uv run python packages/runtime/demos/run_scoped_mcp.py
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.server import create_app

SKB = ["uvx", "--quiet", "--from", "simple-kb[serve]>=0.6.0", "skb"]
CHAT_A = "dots-00000000000000aa"
CHAT_B = "dots-00000000000000bb"


class _Scripted:
    """Searches the chat's files once, then answers with what the search returned."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.found: list[str] = []

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        results = [
            b
            for m in request.messages
            for b in (m.content if isinstance(m.content, (list, tuple)) else [])
            if getattr(b, "type", "") == "tool_result"
        ]
        if not results:
            block = ContentBlock(
                type="tool_use",
                tool_name="chat-files-search",
                tool_input={"query": "who carries the pager"},
                tool_use_id="t1",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        text = str(results[-1].tool_result)
        self.found.append(text)
        return CompletionResponse(
            content=(ContentBlock(type="text", text=text[:120]),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _skb(home: Path) -> tuple[subprocess.Popen[bytes], str]:
    env = {**os.environ, "SKB_HOME": str(home)}
    for base, who in ((CHAT_A, "Ana"), (CHAT_B, "Bo")):
        docs = home / "docs" / base
        docs.mkdir(parents=True)
        (docs / "oncall.md").write_text(f"# On-call\n\nThis week {who} carries the pager.\n")
        subprocess.run([*SKB, "create", base, str(docs)], env=env, check=True, capture_output=True)
    port = _port()
    proc = subprocess.Popen(
        [*SKB, "serve", "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if httpx.get(f"{url}/v1/bases", timeout=1).status_code == 200:
                return proc, url
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("skb serve did not start")


def _workspace(root: Path, skb: str) -> None:
    (root / "skills").mkdir(parents=True)
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: scoped-demo, name: Run-scoped MCP demo}}
            governance: {{provider: mock}}
            memory: {{enabled: false}}
            mcp_servers:
              - id: chat-files
                transport: http
                endpoint: {skb}/mcp/{{run.context.kb}}
                permission: cautious
                effects: {{search: read}}
                run_context:
                  kb: "^dots-[0-9a-f]{{16}}$"
            """),
        encoding="utf-8",
    )
    (root / "skills" / "chat-files-search.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata:
              id: chat-files-search
              name: Search this chat's files
              description: Search the files attached to this chat.
            category: capability
            implementation: {type: mcp_tool, server: chat-files, tool: search}
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
    )
    (root / "topologies" / "files.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: files, version: 0.1.0}
            agents:
              root:
                id: files
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Answer from this chat's files.}
                skills: [chat-files-search]
            """),
        encoding="utf-8",
    )


def _turn(client: TestClient, thread: str, kb: str) -> str:
    body = {
        "threadId": thread,
        "messages": [{"id": "u1", "role": "user", "content": "Who carries the pager?"}],
        "context": [
            {"description": "swarmkit.topology", "value": "files"},
            {"description": "kb", "value": kb},
        ],
    }
    r = client.post("/api/ag-ui/run", json=body)
    job = client.get("/jobs").json()[-1]
    detail = client.get(f"/jobs/{job['job_id']}").json()
    return f"{r.status_code} job {detail.get('status')}"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="scoped-mcp-") as tmp:
        root = Path(tmp)
        proc, skb = _skb(root / "skb")
        try:
            _workspace(root / "workspace", skb)
            print(f"skb serve at {skb}, bases {CHAT_A} (Ana) and {CHAT_B} (Bo)")
            print(f"chat-files endpoint: {skb}/mcp/{{run.context.kb}}\n")
            with TestClient(create_app(root / "workspace")) as client:
                model = _Scripted()
                registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
                for key in list(getattr(registry, "_providers", {})):
                    registry._providers[key] = model
                outcomes = []
                for thread, kb in (("chat-a", CHAT_A), ("chat-b", CHAT_B), ("chat-x", "../admin")):
                    before = len(model.found)
                    status = _turn(client, thread, kb)
                    found = model.found[before] if len(model.found) > before else ""
                    who = "Ana" if "Ana" in found else "Bo" if "Bo" in found else "-"
                    said = found.replace("\n", " ")[:110]
                    print(f"  kb={kb:22} {status:18} found: {who:4} {said}")
                    outcomes.append((who, found))
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    ok = (
        outcomes[0][0] == "Ana"
        and outcomes[1][0] == "Bo"
        and "Bo" not in outcomes[0][1]
        and "Ana" not in outcomes[1][1]
        and "doesn't match" in outcomes[2][1]
    )
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
