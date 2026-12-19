"""Serve dots' demo workspace with Gmail, Outlook and Work mail unconnected, for the Mail Dot.

`design/details/connect-in-chat.md` slices 2 to 4. Starts:

- two fake mail providers (`fixtures/fake_oauth_mail.py`), one standing in for Gmail
  (`search_threads`) and one for Outlook (`list-mail-messages`): real OAuth (metadata, dynamic
  registration, a consent page, PKCE-checked token exchange) and an MCP inbox that answers only
  the token it issued;
- the real `swarmkit serve` app (uvicorn) on a copy of `reference/apps/dots/demo-workspace`, whose
  `gmail` and `outlook` connections and servers are pointed at those providers. Nothing else is
  changed: the Mail Dot, its skills, `swarmkit connections-server` and the labels are the
  workspace's own. Its `server.trusted_proxies` includes loopback, so dots running on this machine
  is the proxy whose forwarded address builds the sign-in's redirect URI.
- a third account, **Work mail**, added to that copy only: a self-hosted mail server that takes an
  app password (`source: stored`), not a sign-in. Its fake inbox accepts `APP_PASSWORD`, which a
  person types on the chat's card. dots' own workspace doesn't declare it.

- a fourth, **Fernmail** (a made-up provider), that the workspace doesn't have but offers to add
  (`connections.addable`, connect-in-chat.md §4, slice 6a). It comes from a demo skill catalogue
  written next to the copy (`SWARMKIT_SKILLS_CATALOGUE`): a bundle with its server, its one skill
  and the credential it needs. Asking for Fernmail shows an "add a provider" card; adding it grants
  it to the Mail Dot, and the same run goes on to the sign-in card.

The Mail Dot's model is scripted (no paid calls), following its prompt: list the mail accounts;
ask "Gmail or Outlook?" when neither is connected; use the one named, or the one connected; ask to
add one the person names that the workspace only offers.

    uv run python packages/runtime/demos/dots_connect_serve.py --port 8199
    # then, in reference/apps/dots:  SWARMKIT_URL=http://127.0.0.1:8199 pnpm dev
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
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
MAIL_SKILL = {
    "gmail": "gmail-search-threads",
    "outlook": "outlook-list-mail",
    "work-mail": "work-mail-list",
    "fernmail": "fernmail-list",
}
#: The app password Work mail's fake inbox accepts. A demo value, typed on the card in the flow.
APP_PASSWORD = "wm-App7Qx2Lm9Rt4Vw8Ky3Zp6"  # pragma: allowlist secret

#: Work mail, added to the copy: a credential, a server and a skill (connect-in-chat.md §5).
WORK_MAIL_CREDENTIAL = """  work-mail:
    source: stored
    label: Work mail
    category: mail
    config:
      hint: An app password from your mail server's settings, under Security, App passwords.
"""
WORK_MAIL_SERVER = """  - id: work-mail
    transport: http
    endpoint: {endpoint}
    credentials_ref: work-mail
    permission: readonly
"""
WORK_MAIL_SKILL = """apiVersion: swarmkit/v1
kind: Skill
metadata:
  id: work-mail-list
  name: Work mail
  description: "List unread mail in the person's work mailbox."
category: capability
implementation:
  type: mcp_tool
  server: work-mail
  tool: list_mail
iam:
  required_scopes:
    - workspace:read
provenance:
  authored_by: human
  version: 1.0.0
"""


#: Fernmail, a provider the copy offers but doesn't have: a demo catalogue bundle (§4).
FERNMAIL_BUNDLE = """apiVersion: swarmkit/v1
kind: SkillBundle
metadata:
  id: fernmail
  name: Fernmail
  description: A made-up mail provider, for the add-a-provider demo.
server:
  id: fernmail
  transport: http
  endpoint: {endpoint}
  credentials_ref: fernmail
  permission: readonly
skills:
  - fernmail-list
credential:
  source: oauth
  label: Fernmail
  category: mail
  config:
    endpoint: {endpoint}
"""
FERNMAIL_SKILL = """apiVersion: swarmkit/v1
kind: Skill
metadata:
  id: fernmail-list
  name: Fernmail
  description: "List unread mail in the person's Fernmail inbox."
category: capability
implementation:
  type: mcp_tool
  server: fernmail
  tool: list_messages
iam:
  required_scopes:
    - workspace:read
provenance:
  authored_by: human
  version: 1.0.0
"""


def write_catalogue(root: Path, fernmail: str) -> Path:
    """A one-bundle skill catalogue for the demo (`SWARMKIT_SKILLS_CATALOGUE` points at it)."""
    bundle = root / "skills" / "fernmail"
    (bundle / "skills").mkdir(parents=True)
    (bundle / "bundle.yaml").write_text(FERNMAIL_BUNDLE.format(endpoint=fernmail))
    (bundle / "skills" / "fernmail-list.yaml").write_text(FERNMAIL_SKILL)
    return root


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

    async def complete(self, request: Any) -> CompletionResponse:  # noqa: PLR0911 - one per move
        last = request.messages[-1]
        asked = " ".join(
            m.content.lower()
            for m in request.messages
            if getattr(m, "role", "") == "user" and isinstance(m.content, str)
        )
        if getattr(last, "role", "") == "user" and isinstance(last.content, str):
            said = last.content.lower().replace(" ", "-")
            named = [c for c in MAIL_SKILL if c in said and c != "fernmail"]
            if named:  # "Outlook": the answer to "which one?"
                return _call(MAIL_SKILL[named[0]], {})
            return _call("connections-list", {"category": "mail"})
        said = re.sub(r"\s*\[source: [^\]]*\]", "", _text_of(last)).strip()
        if "DENIED" in said:
            why = said.split("DENIED:", 1)[-1]
            if "Not added." in why:
                return _say(f"I can't check Fernmail without adding it. {why}")
            return _say(f"I can't check your mail without it connected. {why}")
        if said.startswith("Fernmail was added."):
            return _call(MAIL_SKILL["fernmail"], {})
        rows = _listing(said)
        if rows is not None and "fernmail" in asked:
            # The person named a provider: use it if it's here, else ask to add it.
            if any(r.get("credential") == "fernmail" for r in rows):
                return _call(MAIL_SKILL["fernmail"], {})
            if any(r.get("bundle") == "fernmail" for r in rows):
                return _call("connections-add", {"bundle": "fernmail"})
            return _say("This workspace doesn't offer Fernmail.")
        if rows is not None:
            rows = [r for r in rows if not r.get("addable")]
            connected = [r for r in rows if r.get("connected")]
            if len(connected) == 1:
                return _call(MAIL_SKILL[connected[0]["credential"]], {})
            labels = [r["label"] for r in rows]
            names = ", ".join(labels[:-1]) + f" or {labels[-1]}" if len(labels) > 1 else labels[0]
            return _say(f"Which mail do you use: {names}?")
        return _say(f"Here's your mail. {said}")


#: With --per-person, serve trusts dots' signed tokens (connect-in-chat.md §6), so each person's
#: run uses their own accounts. dots must run with DOTS_SERVE_AUTH=jwt.
PER_PERSON_AUTH = """\
  auth:
    provider: jwt
    config:
      issuer: dots
      audience: swarmkit
      jwks_url: {jwks_url}
"""


def make_per_person(root: Path, jwks_url: str) -> None:
    """Turn the prepared copy into the per-person setup: serve verifies dots' JWTs, and the mail
    accounts are `identity: per-user`, so one person's sign-in is never another's."""
    workspace = root / "workspace.yaml"
    text = workspace.read_text(encoding="utf-8")
    if "\nserver:\n" not in text:
        raise SystemExit("dots' demo workspace has no server block; update make_per_person()")
    text = text.replace("\nserver:\n", "\nserver:\n" + PER_PERSON_AUTH.format(jwks_url=jwks_url), 1)
    for name in ("gmail", "google-calendar", "outlook", "work-mail"):
        anchor = f"\n  {name}:\n"
        if anchor not in text:
            raise SystemExit(f"no credential {name!r}; update make_per_person()")
        text = text.replace(anchor, anchor + "    identity: per-user\n", 1)
    workspace.write_text(text, encoding="utf-8")


def prepare(root: Path, gmail: str, outlook: str, work_mail: str, catalogue: Path) -> None:
    """dots' demo workspace, with its Gmail and Outlook pointed at the fake providers, Work mail
    added, Fernmail offered, and the Mail Dot's model scripted."""
    shutil.copytree(WORKSPACE, root, dirs_exist_ok=True)
    workspace = root / "workspace.yaml"
    text = workspace.read_text(encoding="utf-8")
    for real, fake in ((GMAIL, gmail), (CALENDAR, gmail), (OUTLOOK, outlook)):
        if real not in text:
            raise SystemExit(f"dots' demo workspace no longer declares {real}; update prepare()")
        text = text.replace(real, fake)
    if "trusted_proxies" not in text:
        raise SystemExit("dots' demo workspace no longer trusts loopback; update prepare()")
    for anchor, block in (
        ("\ncredentials:\n", WORK_MAIL_CREDENTIAL),
        ("\nmcp_servers:\n", WORK_MAIL_SERVER.format(endpoint=work_mail)),
    ):
        if anchor not in text:
            msg = f"dots' demo workspace has no {anchor.strip()} block; update prepare()"
            raise SystemExit(msg)
        text = text.replace(anchor, anchor + block, 1)
    # The connections server reads the catalogue to offer Fernmail. An MCP server gets only a few
    # of serve's variables, so it's told where the demo's catalogue is.
    listing = "    command: [swarmkit, connections-server, --workspace, .]\n"
    if listing not in text:
        raise SystemExit(
            "dots' demo workspace no longer runs the connections server; update prepare()"
        )
    text = text.replace(
        listing,
        listing + f"    env: {{SWARMKIT_SKILLS_CATALOGUE: {json.dumps(str(catalogue))}}}\n",
        1,
    )
    if "\nconnections:\n  addable:" in text:
        text = text.replace(
            "\nconnections:\n  addable: [", "\nconnections:\n  addable: [fernmail, ", 1
        )
    else:
        text += "\nconnections:\n  addable: [fernmail]\n"
    workspace.write_text(text, encoding="utf-8")
    (root / "skills" / "work-mail-list.yaml").write_text(WORK_MAIL_SKILL, encoding="utf-8")
    topology = root / "topologies" / "mail.yaml"
    mail = topology.read_text(encoding="utf-8")
    scripted = re.sub(
        r"    model:\n(      .*\n)+?    prompt:",
        "    model: {provider: mock, name: m}\n    prompt:",
        mail,
    )
    if scripted == mail:
        raise SystemExit("the Mail Dot's model block moved; update prepare()")
    if "      - outlook-list-mail\n" not in scripted:
        raise SystemExit("the Mail Dot no longer lists outlook-list-mail; update prepare()")
    scripted = scripted.replace(
        "      - outlook-list-mail\n", "      - outlook-list-mail\n      - work-mail-list\n", 1
    )
    topology.write_text(scripted, encoding="utf-8")


async def _serve(app: Any, port: int) -> None:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))

    async def script_the_model() -> None:
        # Every runtime, including the ones a reload swaps in (adding Fernmail reloads), gets the
        # scripted moves.
        scripted: Any = None
        while True:
            runtime = getattr(app.state, "runtime", None)
            if runtime is not None and runtime is not scripted:
                registry = runtime._provider_registry
                for key in list(getattr(registry, "_providers", {})):
                    registry._providers[key] = MailMoves()
                if scripted is None:
                    url = f"http://127.0.0.1:{port}"
                    print(f"serving dots' workspace, no mail connected, on {url}", flush=True)
                scripted = runtime
            await asyncio.sleep(0.05)

    patch = asyncio.create_task(script_the_model())
    await server.serve()
    patch.cancel()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--port", type=int, default=8199)
    parser.add_argument(
        "--per-person",
        metavar="JWKS_URL",
        help="verify dots' signed tokens from this JWKS URL; mail accounts become per-user",
    )
    args = parser.parse_args()
    ports = {
        "gmail": _free_port(),
        "outlook": _free_port(),
        "work-mail": _free_port(),
        "fernmail": _free_port(),
    }
    work_env = {**os.environ, "FAKE_MAIL_APP_PASSWORD": APP_PASSWORD}
    providers = [
        subprocess.Popen([sys.executable, str(PROVIDER), str(ports["gmail"]), "search_threads",
                          "Gmail (demo)"]),
        subprocess.Popen([sys.executable, str(PROVIDER), str(ports["outlook"]),
                          "list-mail-messages", "Outlook (demo)"]),
        subprocess.Popen([sys.executable, str(PROVIDER), str(ports["work-mail"]), "list_mail",
                          "Work mail (demo)"], env=work_env),
        subprocess.Popen([sys.executable, str(PROVIDER), str(ports["fernmail"]), "list_messages",
                          "Fernmail (demo)"]),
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
            catalogue = write_catalogue(
                Path(tmp) / "catalogue", f"http://127.0.0.1:{ports['fernmail']}/mcp"
            )
            os.environ["SWARMKIT_SKILLS_CATALOGUE"] = str(catalogue)
            prepare(
                root,
                f"http://127.0.0.1:{ports['gmail']}/mcp",
                f"http://127.0.0.1:{ports['outlook']}/mcp",
                f"http://127.0.0.1:{ports['work-mail']}/mcp",
                catalogue,
            )
            auth = None
            if args.per_person:
                make_per_person(root, args.per_person)
                from swarmkit_runtime.cli._cmd_serve import _build_auth_provider  # noqa: PLC0415

                auth = _build_auth_provider(root)
                print(f"per person: serve trusts tokens signed by {args.per_person}", flush=True)
            asyncio.run(_serve(create_app(root, auth_provider=auth), args.port))
    finally:
        for provider in providers:
            provider.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
