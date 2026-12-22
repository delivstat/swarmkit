"""``swarmkit desktop profiles``: the operator's view of agent-designed desktop profiles
(design/details/agent-designed-desktops.md §2).

A local CLI has no person's identity, only the OS user, and anyone at this prompt can read the
workspace's files anyway; so these are an administrator's commands: list everyone's profiles,
show one, delete one, and remove a person who left. Sharing and unsharing are the owner's own
acts, done as that person through serve (``/api/desktop-profiles``, the dots Desktops page).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Annotated, Any

import typer

from ._app import desktop_profiles_app
from ._cmd_observability import _local_identity

_Workspace = Annotated[
    Path, typer.Argument(help="The workspace.", exists=True, file_okay=False, resolve_path=True)
]


def _record(workspace: Path, event_type: str, payload: dict[str, Any]) -> None:
    """Best-effort audit, as `swarmkit stop` does: a store that won't open doesn't stop the act."""
    from swarmkit_runtime.audit import audit_provider_for_path  # noqa: PLC0415
    from swarmkit_runtime.desktops._audit import record_profile_event  # noqa: PLC0415

    try:
        provider = audit_provider_for_path(workspace)
    except Exception:
        typer.echo(f"note: couldn't open the audit store; {event_type} not recorded", err=True)
        return
    asyncio.run(record_profile_event(provider, event_type, _local_identity(), payload))


@desktop_profiles_app.command("ls")
def ls(
    workspace: _Workspace = Path("."),
    owner: Annotated[str, typer.Option(help="Only this person's profiles.")] = "",
    as_json: Annotated[bool, typer.Option("--json", help="Print JSON.")] = False,
) -> None:
    """Every agent-designed profile in the workspace, newest first."""
    from swarmkit_runtime.desktops import _agent_profiles as profiles  # noqa: PLC0415

    found = [s for s in profiles.all_profiles(workspace) if not owner or s.owner == owner]
    if as_json:
        typer.echo(json.dumps([profiles.summary(s) for s in found], indent=2))
        return
    if not found:
        typer.echo("no agent-designed desktop profiles")
        return
    for s in found:
        owner_text = f"{s.owner} (removed)" if s.owner_removed else s.owner
        packages = ", ".join((s.proposal.get("image") or {}).get("packages") or ()) or "none"
        typer.echo(f"{s.id}  owner {owner_text}  network {s.proposal.get('network', 'deny')}")
        typer.echo(f"  {s.proposal.get('description', '')}")
        typer.echo(f"  packages: {packages}")
        typer.echo(f"  sharing: {profiles.summary(s)['sharing']}; used {len(s.uses)} times")


@desktop_profiles_app.command("show")
def show(
    profile_id: Annotated[str, typer.Argument(help="agent:<name>@<16 hex>")],
    workspace: _Workspace = Path("."),
) -> None:
    """One profile in full: what it installs, starts and reaches, sharing, and its uses."""
    from swarmkit_runtime.desktops import _agent_profiles as profiles  # noqa: PLC0415

    try:
        stored = profiles.load(workspace, profile_id)
    except profiles.AgentProfileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(profiles.show(stored))
    for use in stored.uses[-10:]:
        typer.echo(f"used by {use.get('person')} at {use.get('at')} (run {use.get('run_id')})")


@desktop_profiles_app.command("rm")
def rm(
    profile_id: Annotated[str, typer.Argument(help="agent:<name>@<16 hex>")],
    workspace: _Workspace = Path("."),
) -> None:
    """Delete a profile, whoever owns it. Desktops already running from it aren't touched."""
    from swarmkit_runtime.desktops import _agent_profiles as profiles  # noqa: PLC0415

    try:
        stored = profiles.load(workspace, profile_id)
        profiles.remove(workspace, profile_id, _local_identity(), admin=True)
    except profiles.AgentProfileError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    _record(
        workspace,
        "desktop.profile_deleted",
        {"id": stored.id, "sha256": stored.sha256, "as_admin": True},
    )
    typer.echo(f"deleted {profile_id} (it was {stored.owner}'s)")


@desktop_profiles_app.command("remove-person")
def remove_person(
    person: Annotated[str, typer.Argument(help="The identity that left, as serve knows it.")],
    workspace: _Workspace = Path("."),
) -> None:
    """A person left: keep their shared profiles for others, delete the rest.

    Their shared profiles stay with the people they were shared with (marked "owner removed"),
    their unshared ones are deleted, and they're taken off others' sharing lists. SwarmKit can't
    see someone leave the identity provider, so you say so."""
    from swarmkit_runtime.desktops import _agent_profiles as profiles  # noqa: PLC0415

    result = profiles.remove_person(workspace, person)
    _record(workspace, "desktop.profile_orphaned", {"person": person, **result})
    for pid, people in result["kept"].items():
        typer.echo(f"kept {pid} for {', '.join(people)}")
    for pid in result["deleted"]:
        typer.echo(f"deleted {pid} (never shared)")
    for pid in result["unshared_from"]:
        typer.echo(f"no longer shared with {person}: {pid}")
    if not any(result.values()):
        typer.echo(f"{person} had no desktop profiles and none were shared with them")
