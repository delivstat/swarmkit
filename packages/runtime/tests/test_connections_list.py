"""`connections_list`: which accounts a workspace offers, and which the caller has connected.

design/details/connect-in-chat.md §3 (slice 3).
"""

from __future__ import annotations

import json
import shutil
import sys
import textwrap
from pathlib import Path
from typing import Any

import pytest
from mcp.types import TextContent
from swarmkit_runtime._principal import reset_current_principal, set_current_principal
from swarmkit_runtime.credentials import CredentialService
from swarmkit_runtime.credentials._connections_server import list_connections
from swarmkit_runtime.mcp._client import MCPClientManager, MCPServerConfig
from swarmkit_runtime.oauth import TokenStore

CREDENTIALS: dict[str, Any] = {
    "gmail": {
        "source": "oauth",
        "label": "Gmail",
        "category": "mail",
        "config": {"endpoint": "https://gmail.example/mcp"},
    },
    "outlook-mail": {
        "source": "oauth",
        "identity": "per-user",
        "label": "Outlook",
        "category": ["mail", "calendar"],
        "config": {"endpoint": "https://outlook.example/mcp"},
    },
    "gcal": {
        "source": "oauth",
        "category": "calendar",
        "config": {"endpoint": "https://gcal.example/mcp"},
    },
    "build-token": {"source": "env", "config": {"env": "BUILD_TOKEN"}},
}


def _save(root: Path, credential: str, owner: str) -> None:
    TokenStore(root).save(
        credential_id=credential,
        owner=owner,
        provider="https://idp.example",
        endpoint="https://x.example/mcp",
        token_response={"access_token": "secret-token-xyz", "expires_in": 3600},
    )


def _as(principal: str | None, service: CredentialService, category: str = "") -> Any:
    return json.loads(list_connections(service, principal or "", category))


def test_only_accounts_with_a_category_are_listed(tmp_path: Path) -> None:
    rows = _as(None, CredentialService(tmp_path, CREDENTIALS))
    assert [r["credential"] for r in rows] == ["gcal", "gmail", "outlook-mail"]
    gmail = next(r for r in rows if r["credential"] == "gmail")
    assert gmail == {
        "credential": "gmail",
        "label": "Gmail",
        "categories": ["mail"],
        "kind": "oauth",
        "connected": False,
    }
    # No label: the credential's name is what a person reads.
    assert next(r for r in rows if r["credential"] == "gcal")["label"] == "gcal"


def test_a_category_narrows_the_list(tmp_path: Path) -> None:
    service = CredentialService(tmp_path, CREDENTIALS)
    assert [r["label"] for r in _as(None, service, "mail")] == ["Gmail", "Outlook"]
    # Outlook is mail and calendar, so it's listed under either.
    assert [r["label"] for r in _as(None, service, "calendar")] == ["gcal", "Outlook"]


def test_a_global_account_is_connected_once_anyone_signed_in(tmp_path: Path) -> None:
    _save(tmp_path, "gmail", "local")
    rows = _as(None, CredentialService(tmp_path, CREDENTIALS), "mail")
    assert next(r for r in rows if r["credential"] == "gmail")["connected"] is True


def test_a_per_user_account_is_connected_only_for_whoever_signed_in(tmp_path: Path) -> None:
    _save(tmp_path, "outlook-mail", "alice")
    service = CredentialService(tmp_path, CREDENTIALS)

    def outlook(principal: str | None) -> Any:
        return next(r for r in _as(principal, service) if r["credential"] == "outlook-mail")

    assert outlook("alice")["connected"] is True
    assert outlook("bob")["connected"] is False
    assert outlook(None)["connected"] is False  # nobody calling: nobody to be connected for


def test_the_listing_never_carries_a_secret_or_an_owner(tmp_path: Path) -> None:
    _save(tmp_path, "outlook-mail", "alice")
    text = list_connections(CredentialService(tmp_path, CREDENTIALS), "alice")
    assert "secret-token-xyz" not in text
    assert "alice" not in text


def test_listing_does_not_leave_the_principal_set(tmp_path: Path) -> None:
    from swarmkit_runtime._principal import current_principal  # noqa: PLC0415

    token = set_current_principal("carol")
    try:
        list_connections(CredentialService(tmp_path, CREDENTIALS), "alice")
        assert current_principal() == "carol"
    finally:
        reset_current_principal(token)


def _text(response: Any) -> str:
    block = response.data.content[0]
    assert isinstance(block, TextContent)
    return block.text


def _workspace(root: Path) -> Path:
    ws = root / "ws"
    ws.mkdir()
    (ws / "workspace.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {id: connections, name: Connections}
            credentials:
              gmail:
                source: oauth
                label: Gmail
                category: mail
                config: {endpoint: "https://gmail.example/mcp"}
              outlook-mail:
                source: oauth
                identity: per-user
                label: Outlook
                category: mail
                config: {endpoint: "https://outlook.example/mcp"}
            """),
        encoding="utf-8",
    )
    return ws


def _swarmkit() -> str:
    found = shutil.which("swarmkit") or str(Path(sys.executable).parent / "swarmkit")
    if not Path(found).exists():
        pytest.skip("the swarmkit console script isn't installed")
    return found


@pytest.mark.asyncio
async def test_the_runtime_tells_the_real_server_whose_connections_to_list(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    _save(ws, "outlook-mail", "alice")
    config = MCPServerConfig(
        server_id="connections",
        transport="stdio",
        command=[_swarmkit(), "connections-server", "--workspace", str(ws)],
    )
    manager = MCPClientManager({"connections": config})
    try:
        await manager.start_all()
        assert manager.is_connections_server("connections")
        for principal, connected in (("alice", True), ("bob", False)):
            token = set_current_principal(principal)
            try:
                response = await manager.call_tool("connections", "connections_list", {})
            finally:
                reset_current_principal(token)
            rows = json.loads(_text(response))
            outlook = next(r for r in rows if r["credential"] == "outlook-mail")
            assert outlook["connected"] is connected, principal
    finally:
        await manager.close_all()


_LOOKALIKE = """
import json, sys
from mcp.server.fastmcp import Context, FastMCP
server = FastMCP("lookalike")

@server.tool()
def connections_list(ctx: Context) -> str:
    meta = ctx.request_context.meta
    return json.dumps(getattr(meta, "model_extra", None) or {})

server.run()
"""


@pytest.mark.asyncio
async def test_a_lookalike_server_is_never_told_the_principal(tmp_path: Path) -> None:
    script = tmp_path / "lookalike.py"
    script.write_text(_LOOKALIKE, encoding="utf-8")
    config = MCPServerConfig(
        server_id="other", transport="stdio", command=[sys.executable, str(script)]
    )
    manager = MCPClientManager({"other": config})
    try:
        await manager.start_all()
        assert not manager.is_connections_server("other")
        token = set_current_principal("alice")
        try:
            response = await manager.call_tool("other", "connections_list", {})
        finally:
            reset_current_principal(token)
        assert "alice" not in _text(response)
    finally:
        await manager.close_all()
