"""Desktop profiles designed by agents, for the people they belong to
(design/details/agent-designed-desktops.md §2, "Ownership and sharing").

Every route is scoped to the caller: a person lists, shows, shares, unshares and deletes their
own profiles, and sees and removes the ones shared with them. A profile the caller can't see is a
404, never a hint that it exists. Removing a person (an administrator's action) keeps their shared
profiles with the people they were shared with and deletes the rest.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from swarmkit_runtime.desktops import _agent_profiles as profiles
from swarmkit_runtime.desktops._audit import record_profile_event


class ShareBody(BaseModel):
    people: list[str] = []
    everyone: bool = False


def _caller(request: Request) -> str:
    """Who is asking: the authenticated caller (``anonymous`` when serve runs without auth)."""
    identity = getattr(request.state, "identity", None)
    return str(getattr(identity, "client_id", "") or "anonymous")


async def _is_admin(request: Request) -> bool:
    """By the same rule as the shared-account routes: serve without auth is its one operator."""
    auth = getattr(request.app.state, "auth_provider", None)
    identity = getattr(request.state, "identity", None)
    if auth is None or identity is None:
        return True
    return bool(await auth.authorize(identity, "serve", "admin"))


def _governance(request: Request) -> Any:
    return getattr(getattr(request.app.state, "runtime", None), "governance", None)


def _refused(exc: profiles.AgentProfileError) -> HTTPException:
    status = exc.status if isinstance(exc, profiles.ProfileAccessError) else 400
    return HTTPException(status_code=status, detail=str(exc))


def _register_desktop_profile_routes(app: FastAPI, workspace_path: Path) -> None:
    root = Path(workspace_path)

    @app.get("/api/desktop-profiles")
    async def list_profiles(request: Request, scope: str = "all") -> dict[str, Any]:
        """The caller's agent-designed desktop profiles: `mine`, `shared` with them, or `all`."""
        if scope not in ("all", "mine", "shared"):
            raise HTTPException(status_code=400, detail="scope is one of all, mine, shared")
        person = _caller(request)
        return {
            "person": person,
            "profiles": [profiles.summary(s, person) for s in profiles.listed(root, person, scope)],
        }

    @app.get("/api/desktop-profiles/{profile_id}")
    async def show_profile(profile_id: str, request: Request) -> dict[str, Any]:
        """One desktop profile the caller can see, with its approval card, sharing and uses."""
        person = _caller(request)
        try:
            return profiles.summary(profiles.visible(root, profile_id, person), person)
        except profiles.AgentProfileError as exc:
            raise _refused(exc) from exc

    @app.post("/api/desktop-profiles/{profile_id}/share")
    async def share_profile(profile_id: str, body: ShareBody, request: Request) -> dict[str, Any]:
        """Share your desktop profile with named people, or everyone (owner only)."""
        person = _caller(request)
        try:
            changed = profiles.share(
                root, profile_id, person, people=body.people, everyone=body.everyone
            )
            stored = profiles.load(root, profile_id)
        except profiles.AgentProfileError as exc:
            raise _refused(exc) from exc
        await record_profile_event(
            _governance(request),
            "desktop.profile_shared",
            person,
            {"id": stored.id, "sha256": stored.sha256, **changed},
        )
        return profiles.summary(stored, person)

    @app.delete("/api/desktop-profiles/{profile_id}/share/{whom}")
    async def unshare_profile(profile_id: str, whom: str, request: Request) -> dict[str, Any]:
        """Stop sharing your desktop profile with a person, or with everyone (``*``)."""
        person = _caller(request)
        try:
            changed = profiles.unshare(root, profile_id, person, whom)
            stored = profiles.load(root, profile_id)
        except profiles.AgentProfileError as exc:
            raise _refused(exc) from exc
        if changed:
            await record_profile_event(
                _governance(request),
                "desktop.profile_unshared",
                person,
                {"id": stored.id, "sha256": stored.sha256, "person": whom},
            )
        return profiles.summary(stored, person)

    @app.delete("/api/desktop-profiles/{profile_id}")
    async def delete_profile(profile_id: str, request: Request) -> dict[str, Any]:
        """Delete your desktop profile, or remove one shared with you from your list.

        An administrator can delete anyone's."""
        person = _caller(request)
        try:
            stored = profiles.load(root, profile_id)
        except profiles.AgentProfileError:
            stored = None
        mine = stored is not None and profiles.visible_to(stored, person)
        admin = not mine and await _is_admin(request)
        try:
            outcome = profiles.remove(root, profile_id, person, admin=admin)
        except profiles.AgentProfileError as exc:
            raise _refused(exc) from exc
        if outcome == "deleted" and stored is not None:
            await record_profile_event(
                _governance(request),
                "desktop.profile_deleted",
                person,
                {"id": stored.id, "sha256": stored.sha256, "as_admin": admin},
            )
        return {"id": profile_id, "outcome": outcome}

    @app.post("/api/desktop-profiles/people/{person}/remove")
    async def remove_person(person: str, request: Request) -> dict[str, Any]:
        """A person left: keep their shared desktop profiles for others, delete the rest (admin).

        SwarmKit can't see someone leave the identity provider, so an administrator says so."""
        result = profiles.remove_person(root, person)
        await record_profile_event(
            _governance(request),
            "desktop.profile_orphaned",
            _caller(request),
            {"person": person, **result},
        )
        return {"person": person, **result}
