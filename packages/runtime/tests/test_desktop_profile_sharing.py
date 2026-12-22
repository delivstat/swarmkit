"""Owning and sharing agent-designed desktop profiles (agent-designed-desktops.md §2, slice 3).

A profile is its owner's and private until shared. People it's shared with can create from it,
approving their own first use, but can't change, share on or delete it; they can remove it from
their own list. When the owner leaves, a shared profile stays with the people it was shared with
and an unshared one is deleted. The HTTP routes are scoped to the caller; the CLI is the
administrator's.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import copy_workspace
from fastapi.testclient import TestClient
from swarmkit_runtime.desktops import _agent_profiles as AP
from swarmkit_runtime.desktops._manager import DesktopError
from swarmkit_runtime.server._helpers import _required_action
from test_desktop_agent_profiles import BROWSER, _manager


def _propose(root: Path, owner: str, name: str = "web-research") -> str:
    return _manager(root).propose_profile(**{**BROWSER, "name": name}, person=owner).id


# --- the store -----------------------------------------------------------------------------------


def test_private_until_shared_then_usable_but_not_the_sharers_to_change(tmp_path: Path) -> None:
    pid = _propose(tmp_path, "alice")
    assert AP.listed(tmp_path, "bob") == []
    with pytest.raises(AP.ProfileAccessError) as hidden:
        AP.visible(tmp_path, pid, "bob")
    assert hidden.value.status == 404  # existence isn't disclosed

    assert AP.share(tmp_path, pid, "alice", people=["bob", "alice"]) == {
        "added": ["bob"],
        "everyone": False,
    }
    stored = AP.visible(tmp_path, pid, "bob")
    assert AP.role(stored, "bob") == "shared" and AP.role(stored, "alice") == "owner"
    assert [s.id for s in AP.listed(tmp_path, "bob", "shared")] == [pid]
    assert AP.listed(tmp_path, "bob", "mine") == []
    assert "shared with you by alice" in AP.show(stored, person="bob")

    for action in (
        lambda: AP.share(tmp_path, pid, "bob", people=["carol"]),
        lambda: AP.unshare(tmp_path, pid, "bob", "bob"),
    ):
        with pytest.raises(AP.ProfileAccessError) as refused:
            action()
        assert refused.value.status == 403

    # Bob's first create from it waits for Bob; Alice's approval isn't his.
    manager = _manager(tmp_path)
    assert manager.requires_approval("desktop_create", profile_id=pid, person="bob")
    assert any("shared by alice" in line for line in manager.profile_listing("bob"))


def test_share_with_everyone_unshare_and_leaving(tmp_path: Path) -> None:
    pid = _propose(tmp_path, "alice")
    AP.share(tmp_path, pid, "alice", everyone=True)
    assert AP.visible_to(AP.load(tmp_path, pid), "carol")
    assert AP.unshare(tmp_path, pid, "alice", "*") is True
    assert not AP.visible_to(AP.load(tmp_path, pid), "carol")

    AP.share(tmp_path, pid, "alice", people=["bob"])
    assert AP.remove(tmp_path, pid, "bob") == "left"  # off Bob's list, still Alice's
    assert not AP.visible_to(AP.load(tmp_path, pid), "bob")
    AP.share(tmp_path, pid, "alice", people=["bob"])  # sharing again brings it back
    assert AP.visible_to(AP.load(tmp_path, pid), "bob")
    assert AP.unshare(tmp_path, pid, "alice", "bob") is True
    assert not AP.visible_to(AP.load(tmp_path, pid), "bob")

    assert AP.remove(tmp_path, pid, "alice") == "deleted"
    with pytest.raises(AP.AgentProfileError):
        AP.load(tmp_path, pid)


def test_sharing_needs_someone(tmp_path: Path) -> None:
    pid = _propose(tmp_path, "alice")
    with pytest.raises(AP.AgentProfileError, match="name the people"):
        AP.share(tmp_path, pid, "alice")


def test_a_removed_owners_shared_profiles_stay_and_unshared_ones_go(tmp_path: Path) -> None:
    shared = _propose(tmp_path, "alice", "shared-one")
    private = _propose(tmp_path, "alice", "private-one")
    everyone = _propose(tmp_path, "alice", "for-everyone")
    bobs = _propose(tmp_path, "bob", "bobs-own")
    AP.share(tmp_path, shared, "alice", people=["bob", "carol"])
    AP.share(tmp_path, everyone, "alice", everyone=True)
    AP.share(tmp_path, bobs, "bob", people=["alice"])

    result = AP.remove_person(tmp_path, "alice")
    assert result["kept"] == {shared: ["bob", "carol"], everyone: ["everyone"]}
    assert result["deleted"] == [private]
    assert result["unshared_from"] == [bobs]
    with pytest.raises(AP.AgentProfileError):
        AP.load(tmp_path, private)

    kept = AP.load(tmp_path, shared)
    assert kept.owner_removed
    assert not AP.visible_to(kept, "alice")  # gone with her
    assert AP.visible_to(kept, "bob") and AP.visible_to(kept, "carol")
    assert "its owner, alice, was removed" in AP.show(kept, person="bob")
    with pytest.raises(AP.ProfileAccessError) as refused:
        AP.share(tmp_path, shared, "bob", people=["dave"])
    assert refused.value.status == 403  # nobody can share it further
    assert not AP.visible_to(AP.load(tmp_path, bobs), "alice")

    # Bob can still use it, approving his own first use.
    manager = _manager(tmp_path)
    assert manager.requires_approval("desktop_create", profile_id=shared, person="bob")

    # The last person it was shared with removing it deletes it.
    assert AP.remove(tmp_path, shared, "bob") == "left"
    assert AP.remove(tmp_path, shared, "carol") == "deleted"
    with pytest.raises(AP.AgentProfileError):
        AP.load(tmp_path, shared)
    # One shared with everyone is never "the last person's": it stays until an admin deletes it.
    assert AP.remove(tmp_path, everyone, "bob") == "left"
    assert AP.remove(tmp_path, everyone, "admin-person", admin=True) == "deleted"


@pytest.mark.asyncio
async def test_uses_are_remembered_for_the_profiles_page(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    pid = manager.propose_profile(**{**BROWSER, "network": "deny"}, person="alice").id
    desk = await manager.create(pid, run_id="run-7", person="alice")
    (use,) = AP.load(tmp_path, pid).uses
    assert use["person"] == "alice" and use["run_id"] == "run-7"
    assert use["desktop_id"] == desk.id


@pytest.mark.asyncio
async def test_someone_it_isnt_shared_with_cant_create_from_it(tmp_path: Path) -> None:
    pid = _propose(tmp_path, "alice")
    with pytest.raises(DesktopError, match="no desktop profile"):
        await _manager(tmp_path).create(pid, person="mallory")


# --- HTTP ----------------------------------------------------------------------------------------


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    repo = Path(__file__).resolve().parents[3]
    root = tmp_path / "ws"
    copy_workspace(repo / "examples" / "hello-swarm" / "workspace", root)
    return root


@pytest.fixture
def client(ws: Path) -> Iterator[TestClient]:
    from swarmkit_runtime.server import create_app  # noqa: PLC0415

    with TestClient(create_app(ws)) as c:
        yield c


def test_http_is_scoped_to_the_caller(ws: Path, client: TestClient) -> None:
    """Unauthenticated serve's caller is `anonymous`."""
    mine = _propose(ws, "anonymous", "mine")
    alices = _propose(ws, "alice", "alices")
    shared = _propose(ws, "alice", "shared")
    AP.share(ws, shared, "alice", people=["anonymous"])

    listing = client.get("/api/desktop-profiles").json()
    assert listing["person"] == "anonymous"
    assert {p["id"]: p["role"] for p in listing["profiles"]} == {
        mine: "owner",
        shared: "shared",
    }
    assert [p["id"] for p in client.get("/api/desktop-profiles?scope=mine").json()["profiles"]] == [
        mine
    ]
    assert client.get("/api/desktop-profiles?scope=bogus").status_code == 400

    shown = client.get(f"/api/desktop-profiles/{mine}").json()
    assert shown["packages"] == ["firefox-esr", "libreoffice-calc"]
    assert "apps and packages (2)" in shown["card"]
    assert client.get(f"/api/desktop-profiles/{alices}").status_code == 404

    resp = client.post(f"/api/desktop-profiles/{mine}/share", json={"people": ["bob"]})
    assert resp.status_code == 200 and resp.json()["shared_with"] == ["bob"]
    assert client.delete(f"/api/desktop-profiles/{mine}/share/bob").json()["shared_with"] == []
    refused = client.post(f"/api/desktop-profiles/{shared}/share", json={"everyone": True})
    assert refused.status_code == 403
    assert (
        client.post(f"/api/desktop-profiles/{alices}/share", json={"people": ["x"]}).status_code
        == 404
    )

    # Someone it's shared with removes it from their list; the owner deletes theirs.
    assert client.delete(f"/api/desktop-profiles/{shared}").json()["outcome"] == "left"
    assert AP.load(ws, shared)  # still Alice's
    assert client.delete(f"/api/desktop-profiles/{mine}").json()["outcome"] == "deleted"


def test_http_remove_person_and_admin_delete(ws: Path, client: TestClient) -> None:
    shared = _propose(ws, "alice", "shared")
    private = _propose(ws, "alice", "private")
    AP.share(ws, shared, "alice", people=["bob"])
    out = client.post("/api/desktop-profiles/people/alice/remove").json()
    assert out["kept"] == {shared: ["bob"]} and out["deleted"] == [private]
    # The single operator of an unauthenticated serve is its administrator.
    assert client.delete(f"/api/desktop-profiles/{shared}").json()["outcome"] == "deleted"


def test_the_routes_tiers() -> None:
    assert _required_action("GET", "/api/desktop-profiles") == "read"
    assert _required_action("POST", "/api/desktop-profiles/agent:x@0123456789abcdef/share") == "run"
    assert _required_action("DELETE", "/api/desktop-profiles/agent:x@0123456789abcdef") == "run"
    assert _required_action("POST", "/api/desktop-profiles/people/alice/remove") == "admin"


# --- the CLI -------------------------------------------------------------------------------------


def test_cli_lists_removes_a_person_and_deletes(tmp_path: Path) -> None:
    from swarmkit_runtime.cli import app  # noqa: PLC0415
    from typer.testing import CliRunner  # noqa: PLC0415

    shared = _propose(tmp_path, "alice", "shared")
    private = _propose(tmp_path, "alice", "private")
    AP.share(tmp_path, shared, "alice", people=["bob"])
    runner = CliRunner()

    out = runner.invoke(app, ["desktop", "profiles", "ls", str(tmp_path), "--json"])
    assert out.exit_code == 0, out.output
    listed: list[dict[str, Any]] = json.loads(out.output)
    assert {p["id"] for p in listed} == {shared, private}

    out = runner.invoke(app, ["desktop", "profiles", "show", shared, str(tmp_path)])
    assert out.exit_code == 0 and "shared with bob" in out.output

    out = runner.invoke(app, ["desktop", "profiles", "remove-person", "alice", str(tmp_path)])
    assert out.exit_code == 0, out.output
    assert f"kept {shared} for bob" in out.output
    assert f"deleted {private} (never shared)" in out.output

    out = runner.invoke(app, ["desktop", "profiles", "rm", shared, str(tmp_path)])
    assert out.exit_code == 0 and "it was alice's" in out.output
    out = runner.invoke(app, ["desktop", "profiles", "ls", str(tmp_path)])
    assert "no agent-designed desktop profiles" in out.output
