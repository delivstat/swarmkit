"""Demo: a run pauses on an account nobody has connected, and carries on once it is (#1230).

Design: design/details/connect-in-chat.md §1. In-process `swarmkit serve` (the real app and routes),
a real HTTP MCP mail server that answers only the right bearer token, a real `oauth` credential in
the workspace and the real encrypted token store. The model is scripted (no paid calls).

1. `POST /api/ag-ui/run` ("check my mail"): the call needs `gmail`, which has no token. The stream
   ends with an AG-UI interrupt of `reason: "connect"`, naming the credential and the endpoint to
   sign in to, and no secret.
2. Answering "connected" before signing in is refused (409): it's checked, not trusted.
3. The sign-in lands. Here the token is written to the store directly, as the OAuth callback does;
   the chat's sign-in card and popup are slice 2.
4. `POST /api/ag-ui/run` with `resume: [{..., payload: {action: connected}}]`: the same job goes
   on, the call presents the new token, and the agent reports the unread mail.

    uv run python packages/runtime/demos/connect_in_chat.py
"""

from __future__ import annotations

import json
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
from swarmkit_runtime.oauth._store import TokenStore
from swarmkit_runtime.server import create_app

SERVER = Path(__file__).parent / "fixtures" / "mail_mcp_server.py"
TOKEN = "demo-access-token"  # what the provider would issue at sign-in


class _Scripted:
    """First: search the mail. After that: report what the tool said."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.calls = 0

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.calls += 1
        if self.calls == 1:
            block = ContentBlock(
                type="tool_use",
                tool_name="search-mail",
                tool_input={"query": "is:unread"},
                tool_use_id="t1",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        last = request.messages[-1].content
        said = " | ".join(str(b.tool_result) for b in last if b.type == "tool_result")
        return CompletionResponse(
            content=(ContentBlock(type="text", text=f"Your mail: {said}"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _workspace(root: Path, endpoint: str) -> None:
    (root / "skills").mkdir()
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: connect-demo, name: Connect demo}}
            memory: {{enabled: false}}
            approvals: {{inline_wait_seconds: 0}}
            credentials:
              gmail:
                source: oauth
                config: {{endpoint: "{endpoint}", owner: local}}
            mcp_servers:
              - id: gmail
                transport: http
                endpoint: "{endpoint}"
                credentials_ref: gmail
                permission: readonly
            """),
        encoding="utf-8",
    )
    (root / "skills" / "search-mail.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: search-mail, name: Search mail, description: Search the inbox.}
            category: capability
            implementation: {type: mcp_tool, server: gmail, tool: search_mail}
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
    )
    (root / "topologies" / "mail.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: mail, version: 0.1.0}
            agents:
              root:
                id: mail
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Check the person's mail.}
                skills: [search-mail]
            """),
        encoding="utf-8",
    )


def _events(text: str) -> list[dict[str, Any]]:
    return [
        json.loads(frame.strip()[5:].strip())
        for frame in text.split("\n\n")
        if frame.strip().startswith("data:")
    ]


def _show(events: list[dict[str, Any]]) -> None:
    for event in events:
        kind = event["type"]
        if kind == "TEXT_MESSAGE_CONTENT":
            print(f"    {kind}  {event['delta'].splitlines()[0][:90]!r}")
        elif kind == "RUN_FINISHED":
            print(f"    {kind}  outcome={event['outcome']['type']}")
        elif kind in ("RUN_STARTED", "TOOL_CALL_START", "TOOL_CALL_RESULT"):
            print(f"    {kind}")


def _wait_until_up(endpoint: str) -> None:
    for _ in range(100):
        try:
            httpx.get(endpoint, timeout=1)
            return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise SystemExit("the mail server didn't start")


def main() -> int:
    port = _free_port()
    endpoint = f"http://127.0.0.1:{port}/mcp"
    mail = subprocess.Popen(
        [sys.executable, str(SERVER), str(port), TOKEN],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_until_up(endpoint)
        with tempfile.TemporaryDirectory(prefix="connect-in-chat-") as tmp:
            root = Path(tmp)
            _workspace(root, endpoint)
            with TestClient(create_app(root)) as client:
                model = _Scripted()
                registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
                for key in list(getattr(registry, "_providers", {})):
                    registry._providers[key] = model

                print("$ POST /api/ag-ui/run  'check my mail'  (gmail has no token yet)")
                run = {"threadId": "chat-1", "runId": "run-1",
                       "messages": [{"id": "u1", "role": "user", "content": "check my mail"}],
                       "context": {"topology": "mail"}}  # fmt: skip
                first = _events(client.post("/api/ag-ui/run", json=run).text)
                _show(first)
                interrupt = first[-1]["outcome"]["interrupts"][0]
                meta = interrupt["metadata"]
                enum = interrupt["responseSchema"]["properties"]["action"]["enum"]
                print("  the interrupt:")
                print(f"    reason     {interrupt['reason']}")
                print(f"    message    {interrupt['message']}")
                print(f"    credential {meta['credential']}  endpoint {meta['endpoint']}")
                print(f"    answers    {enum}")
                print(f"    keys       {sorted(meta)}")

                def resume(run_id: str) -> httpx.Response:
                    entry = {"interruptId": interrupt["id"], "status": "resolved",
                             "payload": {"action": "connected"}}  # fmt: skip
                    body = {"threadId": "chat-1", "runId": run_id, "messages": [],
                            "resume": [entry]}  # fmt: skip
                    return client.post("/api/ag-ui/run", json=body)

                print("\n$ POST /api/ag-ui/run  (resume: connected, before signing in)")
                early = resume("run-2")
                print(f"    {early.status_code}  {early.json().get('detail', '')}")

                print("\n  ... the person signs in; the callback stores the token ...")
                TokenStore(root).save(
                    credential_id="gmail",
                    owner="local",
                    provider="demo",
                    endpoint=endpoint,
                    token_response={
                        "access_token": TOKEN,
                        "token_type": "Bearer",
                        "expires_in": 3600,
                    },
                )

                print("\n$ POST /api/ag-ui/run  (resume: connected)")
                second = _events(resume("run-3").text)
                _show(second)
                jobs = client.get("/jobs").json()
                print(f"\n  jobs: {len(jobs)}; model calls: {model.calls}")
    finally:
        mail.terminate()
        mail.wait(timeout=10)

    answer = "".join(e.get("delta", "") for e in second if e["type"] == "TEXT_MESSAGE_CONTENT")
    ok = (
        first[-1]["outcome"]["type"] == "interrupt"
        and interrupt["reason"] == "connect"
        and "token" not in json.dumps(meta).lower()
        and early.status_code == 409
        and second[-1]["outcome"] == {"type": "success"}
        and second[0]["metadata"]["jobId"] == first[0]["metadata"]["jobId"]
        and "2 unread" in answer
        and len(jobs) == 1
        and model.calls == 2
    )
    print("\nPASS" if ok else "\nFAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
