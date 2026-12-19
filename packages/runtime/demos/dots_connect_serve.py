"""Serve dots' demo workspace with Gmail and Outlook offered and unconnected, for the Mail Dot.

`design/details/connect-in-chat.md` slices 2 and 3. Starts:

- two fake mail providers (`fixtures/fake_oauth_mail.py`), one standing in for Gmail
  (`search_threads`) and one for Outlook (`list-mail-messages`): real OAuth (metadata, dynamic
  registration, a consent page, PKCE-checked token exchange) and an MCP inbox that answers only
  the token it issued;
- the real `swarmkit serve` app (uvicorn) on a copy of `reference/apps/dots/demo-workspace`, whose
  `gmail` and `outlook` connections and servers are pointed at those providers. Nothing else is
  changed: the Mail Dot, its skills, `swarmkit connections-server` and the labels are the
  workspace's own. Its `server.trusted_proxies` includes loopback, so dots running on this machine
  is the proxy whose forwarded address builds the sign-in's redirect URI.

The Mail Dot's model is scripted (no paid calls), following its prompt: list the mail accounts;
ask "Gmail or Outlook?" when neither is connected; use the one named, or the one connected.

    uv run python packages/runtime/demos/dots_connect_serve.py --port 8199
    # then, in reference/apps/dots:  SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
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

#: The workspace's endpoints, replaced by the fake providers'.
GMAIL = "https://gmailmcp.googleapis.com/mcp/v1"
CALENDAR = "https://calendarmcp.googleapis.com/mcp/v1"
OUTLOOK = "${OUTLOOK_MCP_URL:-http://ms365:3000/mcp}"
#: Each mail account's skill, by credential.
MAIL_SKILL = {"gmail": "gmail-search-threads", "outlook": "outlook-list-mail"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _call(skill: str, arguments: dict[str, Any]) -> CompletionResponse:
    block = ContentBlock(
        type="tool_use",
        tool_name=skill,
        tool_input=arguments,
        tool_use_id=f"t{time.monotonic_ns()}",
    )
    return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())


def _say(text: str) -> CompletionResponse:
    return CompletionResponse(
        content=(ContentBlock(type="text", text=text.strip()),),
        stop_reason="end_turn",
        usage=Usage(),
    )


def _text_of(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    return " ".join(
        str(getattr(b, "text", "") or getattr(b, "tool_result", "") or "") for b in content
    )


def _listing(said: str) -> list[dict[str, Any]] | None:
    """connections_list's answer, when that's what the tool said."""
    if not said.startswith("[{"):
        return None
    try:
        rows = json.loads(said[: said.rindex("]") + 1])
    except ValueError:
        return None
    return rows if isinstance(rows, list) else None


class MailMoves:
    """The Mail Dot's prompt, as moves: list the accounts, ask or pick, then read."""

    provider_id = "mock"

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        last = request.messages[-1]
        if getattr(last, "role", "") == "user" and isinstance(last.content, str):
            named = [c for c in MAIL_SKILL if c in last.content.lower()]
            if named:  # "Outlook": the answer to "which one?"
                return _call(MAIL_SKILL[named[0]], {})
            return _call("connections-list", {"category": "mail"})
        said = re.sub(r"\s*\[source: [^\]]*\]", "", _text_of(last)).strip()
        if "DENIED" in said:
            why = said.split("DENIED:", 1)[-1]
            return _say(f"I can't check your mail without it connected. {why}")
        rows = _listing(said)
        if rows is not None:
            connected = [r for r in rows if r.get("connected")]
            if len(connected) == 1:
                return _call(MAIL_SKILL[connected[0]["credential"]], {})
            names = " or ".join(r["label"] for r in rows)
            return _say(f"Which mail do you use: {names}?")
        return _say(f"Here's your mail. {said}")


def prepare(root: Path, gmail: str, outlook: str) -> None:
    """dots' demo workspace, with its Gmail and Outlook pointed at the fake providers and the Mail
    Dot's model scripted."""
    shutil.copytree(WORKSPACE, root, dirs_exist_ok=True)
    workspace = root / "workspace.yaml"
    text = workspace.read_text(encoding="utf-8")
    for real, fake in ((GMAIL, gmail), (CALENDAR, gmail), (OUTLOOK, outlook)):
        if real not in text:
            raise SystemExit(f"dots' demo workspace no longer declares {real}; update prepare()")
        text = text.replace(real, fake)
    if "trusted_proxies" not in text:
        raise SystemExit("dots' demo workspace no longer trusts loopback; update prepare()")
    workspace.write_text(text, encoding="utf-8")
    topology = root / "topologies" / "mail.yaml"
    mail = topology.read_text(encoding="utf-8")
    scripted = re.sub(
        r"    model:\n(      .*\n)+?    prompt:",
        "    model: {provider: mock, name: m}\n    prompt:",
        mail,
    )
    if scripted == mail:
        raise SystemExit("the Mail Dot's model block moved; update prepare()")
    topology.write_text(scripted, encoding="utf-8")


async def _serve(app: Any, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    async def script_the_model() -> None:
        while getattr(app.state, "runtime", None) is None:
            await asyncio.sleep(0.1)
        registry = app.state.runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = MailMoves()
        url = f"http://127.0.0.1:{port}"
        print(f"serving dots' workspace with Gmail and Outlook unconnected on {url}", flush=True)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--port", type=int, default=8199)
    args = parser.parse_args()
    ports = {"gmail": _free_port(), "outlook": _free_port()}
    providers = [
        subprocess.Popen([sys.executable, str(PROVIDER), str(ports["gmail"]), "search_threads",
                          "Gmail (demo)"]),
        subprocess.Popen([sys.executable, str(PROVIDER), str(ports["outlook"]),
                          "list-mail-messages", "Outlook (demo)"]),
    ]  # fmt: skip
    try:
        for name, port in ports.items():
            for _ in range(100):
                try:
                    httpx.get(f"http://127.0.0.1:{port}/.well-known/oauth-authorization-server")
                    break
                except httpx.HTTPError:
                    time.sleep(0.1)
            print(f"fake {name} provider on http://127.0.0.1:{port}", flush=True)
        with tempfile.TemporaryDirectory(prefix="dots-connect-") as tmp:
            root = Path(tmp) / "workspace"
            prepare(
                root,
                f"http://127.0.0.1:{ports['gmail']}/mcp",
                f"http://127.0.0.1:{ports['outlook']}/mcp",
            )
            asyncio.run(_serve(create_app(root), args.port))
    finally:
        for provider in providers:
            provider.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
