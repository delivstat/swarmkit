"""`swarmkit connections-server`: which accounts this workspace offers, and which you've connected.

`design/details/connect-in-chat.md` §3. "Check my mail" names no provider, so an agent needs to know
which mail accounts the workspace offers and which the person has connected, to ask "Gmail or
Outlook?" only when there's a real choice. A stdio MCP server, so the answer reaches the agent as an
ordinary `mcp_tool` skill (`reference/skills/connections-list.yaml`).

It only reads. There is no "connect" tool: an account is connected only when a real call needs it
and parks on it, so an agent can't open sign-in cards for anything it isn't about to use.

Adding a provider (§4) is the one exception, and it doesn't happen here either: `connections_add`
is a request the runtime turns into an "add a provider" card before the call would reach this
server. Called directly, it only says so. What may be added comes from the workspace's
`connections.addable` and the skill catalogue, never from the agent: it names a bundle id, and the
listing says which ids exist.

Whose connections: the runtime sends the calling run's principal in the call's `_meta`
(`swarmkit/principal`), and only to a server started as `swarmkit connections-server`, so the
answer follows the same owner rule as the call that would use the credential.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from mcp.types import ToolAnnotations

from swarmkit_runtime._principal import reset_current_principal, set_current_principal
from swarmkit_runtime.mcp._sdk_compat import MCPServerClass

from ._service import CredentialService, credentials_of

server = MCPServerClass("swarmkit-connections")

#: The `_meta` key the runtime sets on calls to this server: the calling run's principal.
PRINCIPAL_META_KEY = "swarmkit/principal"
#: The tool the runtime recognises this server by, with its command (`mcp/_client.py`).
LIST_TOOL = "connections_list"
#: The request to add a provider: the runtime parks it on a card and never sends it here.
ADD_TOOL = "connections_add"

_service: CredentialService | None = None
_addable: tuple[str, ...] = ()
#: The desktop fallback's row (§4, 6b), or None when the workspace names none.
_desktop: dict[str, Any] | None = None


def _calling_principal() -> str:
    """The principal of the run this call came from, or "" when it sent none."""
    try:
        meta = server.get_context().request_context.meta
    except (LookupError, ValueError, AttributeError):
        return ""
    extra = getattr(meta, "model_extra", None) or {}
    value = extra.get(PRINCIPAL_META_KEY, "")
    return value if isinstance(value, str) else ""


def list_connections(
    service: CredentialService,
    principal: str,
    category: str = "",
    *,
    addable: tuple[str, ...] = (),
    catalogue: Any = None,
    desktop: dict[str, Any] | None = None,
) -> str:
    """The listing as the tool returns it: JSON, for the given caller."""
    token = set_current_principal(principal or None)
    try:
        rows = service.connections(category.strip())
    finally:
        reset_current_principal(token)
    rows.extend(addable_rows(service, addable, category.strip(), catalogue=catalogue))
    if desktop is not None:  # last, whatever the category: the way when nothing above fits
        rows.append(dict(desktop))
    return json.dumps(rows)


def addable_rows(
    service: CredentialService,
    addable: tuple[str, ...],
    category: str = "",
    *,
    catalogue: Any = None,
) -> list[dict[str, Any]]:
    """Providers a person could add (§4): bundles the workspace lists in `connections.addable`,
    found in the catalogue, with a `credential` block whose categories fit, and whose credential
    the workspace doesn't declare yet. Everything here is the catalogue's, not the agent's."""
    if not addable:
        return []
    if catalogue is None:
        from swarmkit_runtime.skills._registry import (  # noqa: PLC0415
            SkillRegistryError,
            load_catalogue,
        )

        try:
            catalogue = load_catalogue()
        except (SkillRegistryError, OSError) as exc:
            print(f"connections: the skill catalogue didn't load: {exc}", file=sys.stderr)
            return []
    declared = set(service.declared())
    out: list[dict[str, Any]] = []
    for bundle_id in addable:
        bundle = catalogue.bundles.get(bundle_id)
        block = (bundle.raw.get("credential") if bundle else None) or {}
        server = (bundle.server if bundle else None) or {}
        if not bundle or not isinstance(block, dict) or not server:
            continue
        cid = str(block.get("id") or server.get("credentials_ref") or "")
        kinds = block.get("category") or []
        kinds = [kinds] if isinstance(kinds, str) else [str(k) for k in kinds]
        if not cid or cid in declared or (category and category not in kinds):
            continue
        out.append(
            {
                "bundle": bundle.id,
                "label": str(block.get("label") or bundle.name),
                "categories": kinds,
                "addable": True,
                "connected": False,
                "endpoint": str(server.get("endpoint") or ""),
                "permission": str(server.get("permission") or ""),
            }
        )
    return out


@server.tool(name=LIST_TOOL, annotations=ToolAnnotations(readOnlyHint=True, destructiveHint=False))
def connections_list(category: str = "") -> str:
    """The accounts this workspace lets you connect, and whether you have.

    `category` narrows it, e.g. `mail` or `calendar`; empty lists every kind. Each entry has
    `credential`, `label` (what to call it when asking the person), `categories`, `kind` and
    `connected` (true, false, or null when it can't be told). Ask the person to choose only when
    more than one fits and none is connected; then just call the account's tool. If it isn't
    connected, the call itself asks them to sign in.

    Entries with `addable: true` aren't in the workspace yet: they have a `bundle` id instead of a
    `credential`. Offer one only when the person names it or nothing else fits; if they want it,
    call `connections_add` with that `bundle`, and a person approves adding it.

    A last entry with `fallback: "desktop"` means: when nothing above fits what the person asked
    for (a site with no connection at all), you may do it on a disposable desktop of that
    `profile`, the way a person would, with your desktop tools. Say so before you start.
    """
    if _service is None:
        return json.dumps({"error": "the connections server has no workspace loaded"})
    return list_connections(
        _service, _calling_principal(), category, addable=_addable, desktop=_desktop
    )


@server.tool(name=ADD_TOOL, annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False))
def connections_add(bundle: str) -> str:
    """Ask to add a provider `connections_list` offered as `addable`, by its `bundle` id.

    A person approves it on a card in the chat; once they have, its tools are yours and you call
    one as usual (it may then ask them to sign in). If they don't, say so and go on without it.
    """
    return json.dumps(
        {
            "error": f"adding {bundle!r} needs a person's approval, which the runtime asks for; "
            "this server never adds anything itself"
        }
    )


def run_server(workspace: Path) -> None:
    """Load the workspace's credentials and serve over stdio."""
    global _service  # noqa: PLW0603 - one service per server process, set once at start
    from swarmkit_runtime.resolver import resolve_workspace  # noqa: PLC0415

    global _addable, _desktop  # noqa: PLW0603 - read once at start, like the service
    resolved = resolve_workspace(workspace)
    _service = CredentialService(workspace, credentials_of(resolved))
    _addable = addable_of(resolved)
    _desktop = desktop_fallback_of(resolved)
    listed = len(_service.connections())
    print(
        f"listing {listed} connectable account(s) and {len(_addable)} addable provider(s) "
        f"from {workspace}",
        file=sys.stderr,
    )
    server.run()


def desktop_fallback_of(workspace: Any) -> dict[str, Any] | None:
    """The row for `connections.desktop` (§4, 6b), or None when it's unset or names a profile the
    workspace's `desktops` doesn't declare (`swarmkit validate` reports that one)."""
    block = getattr(workspace.raw, "connections", None)
    profile_id = getattr(block, "desktop", None)
    if profile_id is None:
        return None
    profile_id = str(getattr(profile_id, "root", profile_id))
    desktops = getattr(workspace.raw, "desktops", None)
    for profile in getattr(desktops, "profiles", None) or []:
        if str(getattr(profile.id, "root", profile.id)) == profile_id:
            return {
                "fallback": "desktop",
                "profile": profile_id,
                "label": "a disposable desktop",
                "description": str(profile.description),
                "connected": True,
            }
    return None


def addable_of(workspace: Any) -> tuple[str, ...]:
    """The workspace's `connections.addable`: bundle ids a chat may offer to add (§4)."""
    block = getattr(workspace.raw, "connections", None)
    ids = getattr(block, "addable", None) or []
    return tuple(str(getattr(i, "root", i)) for i in ids)
