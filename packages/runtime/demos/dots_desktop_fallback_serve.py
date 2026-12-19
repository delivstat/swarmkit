"""Serve dots' demo workspace with a desktop fallback for the Mail Dot (connect-in-chat 6b, 6c).

`design/details/connect-in-chat.md` §4. Runs the real `swarmkit serve` app (uvicorn), the real
desktop server and Docker, on a copy of `reference/apps/dots/demo-workspace` with:

- **Ledger Post**, a stand-in webmail site with a sign-in page and no API at all
  (`fixtures/ledger-post`, a busybox stack), served beside a desktop whose Firefox opens it;
- a desktop profile `webmail` for it, named as the workspace's fallback (`connections.desktop`), and
  allowed to type one credential (`secrets: [ledger-post]`);
- the credential `ledger-post`: a `stored` password nobody has entered yet;
- the desktop skills granted to the Mail Dot, whose model is scripted (no paid calls).

The moves, for "Check my Ledger Post mail": list the mail accounts; none is Ledger Post, and the
listing ends with the desktop fallback, so create a `webmail` desktop; click the username field and
type it; click the password field and call `desktop_type_secret(ledger-post)`. The chat asks for the
password (it isn't stored yet), then for approval to type it; then press Return and summarise.

    uv run python packages/runtime/demos/dots_desktop_fallback_serve.py --port 8199  # needs docker
    # then, in reference/apps/dots:  SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev -p 3500
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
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
WORKSPACE = REPO / "reference" / "apps" / "dots" / "demo-workspace"
STACK = Path(__file__).parent / "fixtures" / "ledger-post"
USER_JS = (
    REPO / "examples" / "desktop-order-desk" / "workspace" / "desktop-files" / "ff" / "user.js"
)
SWARMKIT = str(Path(sys.executable).with_name("swarmkit"))
#: The demo password Ledger Post's stack accepts, typed on the chat's card in the flow.
PASSWORD = "lp-Demo-4417"  # pragma: allowlist secret
USERNAME = "priya"
ANSWER = "Ledger Post: 2 unread. Accounts team: Invoice 4471 is overdue. Ravi: Lunch on Friday?"

CREDENTIAL = """  ledger-post:
    source: stored
    label: Ledger Post
    config:
      hint: The password you sign in to Ledger Post with.
"""
SERVER = """  - id: desktops
    transport: stdio
    command: ["{swarmkit}", desktop-server, --workspace, "{root}"]
    permission: cautious
"""
DESKTOPS = """
# The desktop the chat falls back to (connections.desktop), and the one password it may type.
desktops:
  profiles:
    - id: webmail
      description: Firefox on Ledger Post, a webmail site with no API. No internet.
      image: {packages: [firefox-esr]}
      start: [[firefox-esr, --kiosk, --profile, /home/user/ff, "http://ledger-post:8080/cgi-bin/login"]]
      files: [{from: desktop-files/ff/user.js, to: /home/user/ff/user.js}]
      limits: {memory_mb: 3072}
      approve: []
      stack: {compose: stacks/ledger-post/compose.yaml}
      secrets: [ledger-post]
approvals: {inline_wait_seconds: 0}
"""
SKILL = """apiVersion: swarmkit/v1
kind: Skill
metadata:
  id: {id}
  name: {id}
  description: {description}
category: capability
implementation: {{type: mcp_tool, server: desktops, tool: {tool}}}
provenance: {{authored_by: human, version: 1.0.0}}
"""
DESKTOP_SKILLS = {
    "desktop-create": ("desktop_create", "Create a disposable desktop of a profile."),
    "desktop-screenshot": ("desktop_screenshot", "See a desktop's screen."),
    "desktop-click": ("desktop_click", "Click on a desktop; returns a screenshot."),
    "desktop-type": ("desktop_type", "Type text on a desktop; returns a screenshot."),
    "desktop-type-secret": (
        "desktop_type_secret",
        "Type a saved credential (a password) on a desktop; you never see its value.",
    ),
    "desktop-key": ("desktop_key", "Press keys on a desktop; returns a screenshot."),
    "desktop-destroy": ("desktop_destroy", "Destroy a desktop."),
}


def _results(request: Any) -> list[str]:
    """The tool results since the person last wrote: one per move made."""
    out: list[str] = []
    for message in request.messages:
        if getattr(message, "role", "") == "user" and isinstance(message.content, str):
            out = []
            continue
        content = message.content if not isinstance(message.content, str) else ()
        out += [str(b.tool_result) for b in content if getattr(b, "type", "") == "tool_result"]
    return out


class WebmailMoves:
    """The Mail Dot's moves for a site with no connection: one tool call a turn."""

    provider_id = "mock"

    def supports(self, model: str) -> bool:
        return True

    @staticmethod
    def _call(tool: str, arguments: dict[str, Any], say: str = "") -> CompletionResponse:
        blocks = [ContentBlock(type="text", text=say)] if say else []
        blocks.append(
            ContentBlock(type="tool_use", tool_name=tool, tool_input=arguments, tool_use_id=tool)
        )
        return CompletionResponse(content=tuple(blocks), stop_reason="tool_use", usage=Usage())

    @staticmethod
    def _say(text: str) -> CompletionResponse:
        return CompletionResponse(
            content=(ContentBlock(type="text", text=text),), stop_reason="end_turn", usage=Usage()
        )

    async def complete(self, request: Any) -> CompletionResponse:
        results = _results(request)
        if any("DENIED" in r for r in results):
            why = next(r for r in results if "DENIED" in r).split("DENIED:", 1)[-1].strip()
            return self._say(f"I couldn't sign in to Ledger Post. {why}")
        desk = next((m.group(0) for r in results if (m := re.search(r"desk-[0-9a-f]+", r))), "")
        moves = [
            lambda: self._call("connections-list", {"category": "mail"}),
            lambda: self._call(
                "desktop-create",
                {"profile": "webmail"},
                "Ledger Post has no connection here, so I'll sign in on a desktop.",
            ),
            lambda: self._call("desktop-click", {"desktop_id": desk, "x": 640, "y": 290}),
            lambda: self._call("desktop-type", {"desktop_id": desk, "text": USERNAME}),
            lambda: self._call("desktop-click", {"desktop_id": desk, "x": 640, "y": 400}),
            lambda: self._call(
                "desktop-type-secret", {"desktop_id": desk, "credential": "ledger-post"}
            ),
            lambda: self._call("desktop-key", {"desktop_id": desk, "keys": "Return"}),
        ]
        if len(results) == 2:
            # Firefox draws the page a few seconds after the desktop is up. A model would look
            # first; the script waits instead, so its first click lands on the page.
            await asyncio.sleep(8)
        if len(results) < len(moves):
            return moves[len(results)]()
        return self._say(ANSWER)


#: Names the folder where Ledger Post records sign-ins (its /data, inside the stack's folder: a
#: stack may mount nothing else); desktop-fallback-flow.mjs reads it after the run.
DATA_POINTER = Path(tempfile.gettempdir()) / "ledger-post-data.path"


def prepare(root: Path, catalogue: Path) -> None:
    """dots' demo workspace with the fallback, the stack, the credential and the scripted Dot."""
    shutil.copytree(WORKSPACE, root, dirs_exist_ok=True)
    shutil.copytree(STACK, root / "stacks" / "ledger-post")
    data = root / "stacks" / "ledger-post" / "data"
    data.mkdir()
    data.chmod(0o777)  # the stand-in writes as the container's root
    DATA_POINTER.write_text(str(data), encoding="utf-8")
    (root / "desktop-files" / "ff").mkdir(parents=True)
    # No "this connection is not secure" popup over the sign-in form: the stand-in is plain http.
    prefs = USER_JS.read_text(encoding="utf-8")
    prefs += 'user_pref("security.insecure_field_warning.contextual.enabled", false);\n'
    prefs += 'user_pref("signon.rememberSignons", false);\n'
    (root / "desktop-files" / "ff" / "user.js").write_text(prefs, encoding="utf-8")
    workspace = root / "workspace.yaml"
    text = workspace.read_text(encoding="utf-8")
    for anchor, block in (
        ("\ncredentials:\n", CREDENTIAL),
        ("\nmcp_servers:\n", SERVER.format(swarmkit=SWARMKIT, root=root)),
    ):
        if anchor not in text:
            raise SystemExit(
                f"dots' demo workspace has no {anchor.strip()} block; update prepare()"
            )
        text = text.replace(anchor, anchor + block, 1)
    listing = "    command: [swarmkit, connections-server, --workspace, .]\n"
    if listing not in text:
        raise SystemExit("dots' demo workspace no longer runs the connections server")
    # An MCP server gets only a few of serve's variables: point it at the empty catalogue.
    text = text.replace(
        listing,
        listing + f"    env: {{SWARMKIT_SKILLS_CATALOGUE: {json.dumps(str(catalogue))}}}\n",
        1,
    )
    if "\nconnections:\n" not in text:
        raise SystemExit("dots' demo workspace has no connections: block; update prepare()")
    # A desktop when no connection fits (connect-in-chat.md §4, 6b).
    text = text.replace("\nconnections:\n", "\nconnections:\n  desktop: webmail\n", 1)
    workspace.write_text(text + DESKTOPS, encoding="utf-8")
    for skill, (tool, description) in DESKTOP_SKILLS.items():
        (root / "skills" / f"{skill}.yaml").write_text(
            SKILL.format(id=skill, tool=tool, description=description), encoding="utf-8"
        )
    topology = root / "topologies" / "mail.yaml"
    mail = topology.read_text(encoding="utf-8")
    scripted = re.sub(
        r"    model:\n(      .*\n)+?    prompt:",
        "    model: {provider: mock, name: m}\n    prompt:",
        mail,
    )
    if scripted == mail or "      - connections-add\n" not in scripted:
        raise SystemExit("the Mail Dot's model or skills moved; update prepare()")
    granted = "".join(f"      - {skill}\n" for skill in DESKTOP_SKILLS)
    scripted = scripted.replace("      - connections-add\n", "      - connections-add\n" + granted)
    topology.write_text(scripted, encoding="utf-8")


async def _serve(app: Any, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    async def script_the_model() -> None:
        scripted: Any = None
        while True:
            runtime = getattr(app.state, "runtime", None)
            if runtime is not None and runtime is not scripted:
                registry = runtime._provider_registry
                for key in list(getattr(registry, "_providers", {})):
                    registry._providers[key] = WebmailMoves()
                if scripted is None:
                    print(f"serving dots' workspace with a desktop fallback on :{port}", flush=True)
                scripted = runtime
            await asyncio.sleep(0.05)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--port", type=int, default=8199)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dots-fallback-") as tmp:
        root = Path(tmp) / "workspace"
        # No addable providers to look up: an empty catalogue, so nothing reaches the network.
        empty = Path(tmp) / "catalogue"
        (empty / "skills").mkdir(parents=True)
        os.environ["SWARMKIT_SKILLS_CATALOGUE"] = str(empty)
        prepare(root, empty)
        print(json.dumps({"workspace": str(root)}), flush=True)
        asyncio.run(_serve(create_app(root), args.port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
