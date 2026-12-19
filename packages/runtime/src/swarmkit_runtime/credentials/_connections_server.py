"""`swarmkit connections-server`: which accounts this workspace offers, and which you've connected.

`design/details/connect-in-chat.md` §3. "Check my mail" names no provider, so an agent needs to know
which mail accounts the workspace offers and which the person has connected, to ask "Gmail or
Outlook?" only when there's a real choice. A stdio MCP server, so the answer reaches the agent as an
ordinary `mcp_tool` skill (`reference/skills/connections-list.yaml`).

It only reads. There is no "connect" tool: an account is connected only when a real call needs it
and parks on it, so an agent can't open sign-in cards for anything it isn't about to use.

Whose connections: the runtime sends the calling run's principal in the call's `_meta`
(`swarmkit/principal`), and only to a server started as `swarmkit connections-server`, so the
answer follows the same owner rule as the call that would use the credential.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from mcp.types import ToolAnnotations

from swarmkit_runtime._principal import reset_current_principal, set_current_principal
from swarmkit_runtime.mcp._sdk_compat import MCPServerClass

from ._service import CredentialService, credentials_of

server = MCPServerClass("swarmkit-connections")

#: The `_meta` key the runtime sets on calls to this server: the calling run's principal.
PRINCIPAL_META_KEY = "swarmkit/principal"
#: The tool the runtime recognises this server by, with its command (`mcp/_client.py`).
LIST_TOOL = "connections_list"

_service: CredentialService | None = None


def _calling_principal() -> str:
    """The principal of the run this call came from, or "" when it sent none."""
    try:
        meta = server.get_context().request_context.meta
    except (LookupError, ValueError, AttributeError):
        return ""
    extra = getattr(meta, "model_extra", None) or {}
    value = extra.get(PRINCIPAL_META_KEY, "")
    return value if isinstance(value, str) else ""


def list_connections(service: CredentialService, principal: str, category: str = "") -> str:
    """The listing as the tool returns it: JSON, for the given caller."""
    token = set_current_principal(principal or None)
    try:
        rows = service.connections(category.strip())
    finally:
        reset_current_principal(token)
    return json.dumps(rows)


@server.tool(name=LIST_TOOL, annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def connections_list(category: str = "") -> str:
    """The accounts this workspace lets you connect, and whether you have.

    `category` narrows it, e.g. `mail` or `calendar`; empty lists every kind. Each entry has
    `credential`, `label` (what to call it when asking the person), `categories`, `kind` and
    `connected` (true, false, or null when it can't be told). Ask the person to choose only when
    more than one fits and none is connected; then just call the account's tool. If it isn't
    connected, the call itself asks them to sign in.
    """
    if _service is None:
        return json.dumps({"error": "the connections server has no workspace loaded"})
    return list_connections(_service, _calling_principal(), category)


def run_server(workspace: Path) -> None:
    """Load the workspace's credentials and serve over stdio."""
    global _service  # noqa: PLW0603 - one service per server process, set once at start
    from swarmkit_runtime.resolver import resolve_workspace  # noqa: PLC0415

    resolved = resolve_workspace(workspace)
    _service = CredentialService(workspace, credentials_of(resolved))
    listed = len(_service.connections())
    print(f"listing {listed} connectable account(s) from {workspace}", file=sys.stderr)
    server.run()
