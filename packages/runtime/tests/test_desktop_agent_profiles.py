"""Agent-designed desktop profiles (design/details/agent-designed-desktops.md, slice 2, #1271).

The ceiling refuses every out-of-bounds field at once and lowers limits; a stored design is owned,
content-addressed and checked on load; the first create by a person waits for that person and only
them, on every answer path; later creates don't; packages are audited from the image that ran.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from conftest import copy_workspace
from fastapi.testclient import TestClient
from swarmkit_runtime.desktops import _agent_profiles as AP
from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._manager import DesktopError, DesktopManager
from swarmkit_runtime.desktops._profiles import AuthoringCeiling, DesktopsConfigError
from swarmkit_runtime.mcp._approvals import owner_only_refusal
from swarmkit_runtime.review import FileReviewQueue, ReviewItem
from test_desktops import FakeBackend

AUTHORING = """
desktops:
  authoring:
    network: [deny, allowlist, internet]
    limits: {cpus: 2, memory_mb: 4096, ttl_seconds: 3600}
    approve_at_least: [type]
"""


def _ws(tmp_path: Path, desktops: str = AUTHORING) -> Path:
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\n"
        "metadata: {id: designed, name: Designed}\n" + textwrap.dedent(desktops)
    )
    return tmp_path


def _manager(tmp_path: Path, backend: Any = None) -> DesktopManager:
    return DesktopManager(load_desktops_config(_ws(tmp_path)), backend or FakeBackend())


BROWSER: dict[str, Any] = {
    "name": "web-research",
    "description": "Firefox and a spreadsheet, for reading public sites.",
    "packages": ["firefox-esr", "libreoffice-calc"],
    "start": [["firefox-esr"]],
    "network": "internet",
    "allow": [],
    "limits": {"memory_mb": 3072},
    "approve": [],
}


class InventoryBackend(FakeBackend):
    async def inventory(self, image: str, packages: tuple[str, ...]) -> dict[str, object]:
        return {
            "image": image,
            "image_id": "sha256:feed",
            "packages": [
                {"name": p, "version": "1.0", "summary": f"the {p} package"} for p in packages
            ],
            "sources": ["URIs: http://deb.debian.org/debian"],
        }


# --- the ceiling ---------------------------------------------------------------------------------


def test_every_out_of_bounds_field_is_refused_at_once() -> None:
    with pytest.raises(AP.AgentProfileError) as err:
        AP.check_proposal(
            AuthoringCeiling(network=frozenset({"deny", "internet"})),
            name="Bad Name",
            description="",
            packages=["firefox-esr", "rm -rf"],
            start=[[]],
            network="host",
            allow=["example.com"],
            limits={"gpus": 1},
            approve=["create"],
            base="ubuntu:24.04",
            secrets=["bank"],
        )
    text = str(err.value)
    for expected in (
        "name 'Bad Name'",
        "description:",
        "not apt package names: rm -rf",
        "start:",
        "network 'host' isn't allowed here",
        "allow: only for network allowlist",
        "approve: unknown actions create",
        "base 'ubuntu:24.04'",
        "secrets: not allowed here: bank",
        "limits: unknown gpus",
    ):
        assert expected in text, expected


def test_limits_are_lowered_and_forced_approvals_added_with_notes() -> None:
    proposal, notes = AP.check_proposal(
        AuthoringCeiling(memory_mb=4096, approve_at_least=frozenset({"type"})),
        **{**BROWSER, "limits": {"memory_mb": 16384, "cpus": 1}},
    )
    assert proposal["limits"] == {"memory_mb": 4096, "cpus": 1.0}
    assert proposal["approve"] == ["type"]
    assert proposal["image"]["packages"] == ["firefox-esr", "libreoffice-calc"]
    assert any("memory_mb lowered from 16384 to this workspace's 4096" in n for n in notes)
    assert any("always asks before: type" in n for n in notes)


def test_packages_are_not_limited() -> None:
    many = [f"pkg{i}" for i in range(60)]
    proposal, _ = AP.check_proposal(AuthoringCeiling(), **{**BROWSER, "packages": many})
    assert len(proposal["image"]["packages"]) == 60


def test_host_is_refused_unless_the_ceiling_lists_it() -> None:
    with pytest.raises(AP.AgentProfileError, match="network 'host' isn't allowed"):
        AP.check_proposal(AuthoringCeiling(), **{**BROWSER, "network": "host"})
    proposal, _ = AP.check_proposal(
        AuthoringCeiling(network=frozenset({"host"})), **{**BROWSER, "network": "host"}
    )
    assert proposal["network"] == "host"


def test_a_workspace_with_only_authoring_loads_and_one_with_neither_does_not(
    tmp_path: Path,
) -> None:
    cfg = load_desktops_config(_ws(tmp_path))
    assert cfg.profiles == {} and cfg.authoring is not None
    assert cfg.authoring.approve_at_least == frozenset({"type"})
    with pytest.raises(DesktopsConfigError, match="no profiles and no `authoring`"):
        load_desktops_config(_ws(tmp_path, "desktops: {profiles: []}\n"))


# --- proposing and storing -----------------------------------------------------------------------


def test_without_authoring_agents_cannot_propose(tmp_path: Path) -> None:
    ws = _ws(tmp_path, "desktops:\n  profiles: [{id: d, description: D.}]\n")
    manager = DesktopManager(load_desktops_config(ws), FakeBackend())
    with pytest.raises(DesktopError, match="doesn't let agents design"):
        manager.propose_profile(**BROWSER, person="alice")


def test_a_proposal_is_owned_content_addressed_and_checked_on_load(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    first = manager.propose_profile(**BROWSER, person="alice")
    again = manager.propose_profile(**BROWSER, person="alice")
    other = manager.propose_profile(**{**BROWSER, "packages": ["firefox-esr"]}, person="alice")
    bobs = manager.propose_profile(**BROWSER, person="bob")
    assert first.id == again.id and first.id.startswith("agent:web-research@")
    assert first.id not in (other.id, bobs.id)  # a new design or owner is a new profile
    assert first.owner == "alice"

    meta_file = first.folder / "profile.json"
    meta = json.loads(meta_file.read_text())
    meta["profile"]["network"] = "host"  # edited on disk after it was proposed
    meta_file.write_text(json.dumps(meta))
    with pytest.raises(AP.AgentProfileError, match="changed after it was proposed"):
        AP.load(tmp_path, first.id)


def test_only_the_owner_sees_or_uses_it(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    stored = manager.propose_profile(**BROWSER, person="alice")
    assert any(stored.id in line for line in manager.profile_listing("alice"))
    assert not any(stored.id in line for line in manager.profile_listing("bob"))
    assert "apps and packages (2): firefox-esr, libreoffice-calc" in manager.show_profile(
        stored.id, "alice"
    )
    with pytest.raises(DesktopError, match="no desktop profile"):
        manager.show_profile(stored.id, "bob")


# --- approval and reuse --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_first_use_waits_then_reuse_does_not_and_packages_are_audited(
    tmp_path: Path,
) -> None:
    manager = _manager(tmp_path, InventoryBackend())
    # No network here: the fake backend can't stand up the egress proxy.
    stored = manager.propose_profile(**{**BROWSER, "network": "deny"}, person="alice")
    assert manager.requires_approval("desktop_create", profile_id=stored.id, person="alice")

    desk = await manager.create(stored.id, run_id="run-1", person="alice")
    info = desk.agent_profile or {}
    assert info["first_use"] is True and info["owner"] == "alice"
    built = info["built"]
    assert isinstance(built, dict) and built["image_id"] == "sha256:feed"
    assert [p["name"] for p in built["packages"]] == ["firefox-esr", "libreoffice-calc"]
    assert desk.profile.network == "deny" and desk.profile.approve == frozenset({"type"})

    # Approved by Alice: her next create doesn't ask, and isn't her first use.
    assert not manager.requires_approval("desktop_create", profile_id=stored.id, person="alice")
    again = await manager.create(stored.id, run_id="run-2", person="alice")
    assert (again.agent_profile or {})["first_use"] is False
    # The forced approval still applies to typing on its desktops.
    assert manager.requires_approval("desktop_type", desktop_id=again.id)
    assert "installed (last build):" in manager.show_profile(stored.id, "alice")

    # Bob can't use Alice's profile at all.
    with pytest.raises(DesktopError, match="no desktop profile"):
        await manager.create(stored.id, run_id="run-3", person="bob")


@pytest.mark.asyncio
async def test_an_agent_profile_takes_no_stack(tmp_path: Path) -> None:
    manager = _manager(tmp_path)
    stored = manager.propose_profile(**BROWSER, person="alice")
    with pytest.raises(DesktopError, match="no stacks"):
        await manager.create(stored.id, person="alice", stack="stacks/x/compose.yaml")


# --- only the owner answers ---------------------------------------------------------------------


def _item(owner: str, item_id: str = "mcp-design1") -> ReviewItem:
    return ReviewItem(
        id=item_id,
        topology_id="t",
        agent_id="operator",
        skill_id="mcp:desktops/desktop_create",
        output={
            "provider": "mcp",
            "server": "desktops",
            "tool": "desktop_create",
            "arguments": '{"profile": "agent:web-research@0123456789abcdef"}',
            "run_id": "run-1",
            "owner": owner,
            "owner_only": True,
        },
        verdict={},
        reason="agent 'operator' wants to call desktops/desktop_create (permission: strict)",
        timestamp=datetime.now(tz=UTC),
    )


def test_owner_only_refusal() -> None:
    assert "only alice" in owner_only_refusal(_item("alice"), "bob")
    assert owner_only_refusal(_item("alice"), "alice") == ""
    plain = _item("alice")
    plain.output.pop("owner_only")  # the output dict is mutable even though the item isn't
    assert owner_only_refusal(plain, "bob") == ""


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    from swarmkit_runtime.server import create_app  # noqa: PLC0415

    repo = Path(__file__).resolve().parents[3]
    ws = tmp_path / "ws"
    copy_workspace(repo / "examples" / "hello-swarm" / "workspace", ws)
    queue = FileReviewQueue(ws)
    queue.submit(_item("alice"))
    queue.submit(_item("anonymous", "mcp-design2"))
    with TestClient(create_app(ws)) as c:
        yield c


def test_over_http_only_the_owner_can_answer(client: TestClient) -> None:
    """An unauthenticated caller is `anonymous`: refused on Alice's item, on every action."""
    for verb, body in (("approve", {}), ("reject", {}), ("request-changes", {"comment": "x"})):
        resp = client.post(f"/review/mcp-design1/{verb}", json=body)
        assert resp.status_code == 403, verb
        assert "only alice" in resp.json()["detail"]
    assert client.get("/review/mcp-design1").json()["status"] == "pending"
    assert client.post("/review/mcp-design2/approve").json()["status"] == "approved"


def test_the_local_cli_cannot_answer_for_the_owner(tmp_path: Path) -> None:
    from swarmkit_runtime.cli import app  # noqa: PLC0415
    from typer.testing import CliRunner  # noqa: PLC0415

    FileReviewQueue(tmp_path).submit(_item("alice"))
    result = CliRunner().invoke(app, ["review", "approve", "mcp-design1", str(tmp_path)])
    assert result.exit_code == 1
    assert "only alice" in result.output
    assert FileReviewQueue(tmp_path).get("mcp-design1").status == "pending"  # type: ignore[union-attr]


# --- the audit log -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_proposing_approving_building_and_refusing_are_audited() -> None:
    from swarmkit_runtime.desktops._audit import record_desktop_action  # noqa: PLC0415
    from test_desktop_audit import _Recorder  # noqa: PLC0415

    gov = _Recorder()
    pid = "agent:web-research@0123456789abcdef"
    await record_desktop_action(
        gov,  # type: ignore[arg-type]
        agent_id="operator",
        skill_id="desktop-profile-propose",
        server_id="desktops",
        tool_name="desktop_profile_propose",
        arguments=BROWSER,
        outcome="ok",
        result_text=json.dumps({"id": pid, "sha256": "ab" * 32, "notes": ["n"]}),
    )
    created = {
        "id": "desk-1",
        "agent_profile": {
            "id": pid,
            "sha256": "ab" * 32,
            "owner": "alice",
            "person": "alice",
            "first_use": True,
            "built": {
                "image_id": "sha256:feed",
                "packages": [{"name": "firefox-esr", "version": "128.5", "summary": "Firefox"}],
                "sources": ["URIs: http://deb.debian.org/debian"],
            },
        },
    }
    await record_desktop_action(
        gov,  # type: ignore[arg-type]
        agent_id="operator",
        skill_id="desktop-create",
        server_id="desktops",
        tool_name="desktop_create",
        arguments={"profile": pid},
        outcome="ok",
        result_text=json.dumps(created),
    )
    await record_desktop_action(
        gov,  # type: ignore[arg-type]
        agent_id="operator",
        skill_id="desktop-create",
        server_id="desktops",
        tool_name="desktop_create",
        arguments={"profile": pid},
        outcome="denied",
        reason="rejected by alice",
    )
    by_type: dict[str, Any] = {e.event_type: e.payload for e in gov.events}
    assert by_type["desktop.profile_proposed"]["id"] == pid
    assert by_type["desktop.profile_proposed"]["inputs"]["packages"] == BROWSER["packages"]
    first_create: Any = next(e.payload for e in gov.events if e.event_type == "desktop.create")
    assert first_create["agent_profile"]["owner"] == "alice"
    assert by_type["desktop.profile_approved"]["person"] == "alice"
    built = by_type["desktop.profile_built"]
    assert built["packages"][0] == {"name": "firefox-esr", "version": "128.5", "summary": "Firefox"}
    assert built["image_id"] == "sha256:feed" and built["sources"]
    assert by_type["desktop.profile_rejected"]["id"] == pid


def test_a_create_from_an_agent_profile_is_owned_by_the_runs_person() -> None:
    from swarmkit_runtime._principal import (  # noqa: PLC0415
        reset_current_principal,
        set_current_principal,
    )
    from swarmkit_runtime.mcp._governed import _desktop_owner  # noqa: PLC0415

    class _Mgr:
        def is_desktop_server(self, server_id: str) -> bool:
            return server_id == "desktops"

    token = set_current_principal("alice")
    try:
        mgr: Any = _Mgr()
        pid = "agent:web-research@0123456789abcdef"
        assert _desktop_owner(mgr, "desktops", "desktop_create", {"profile": pid}) == "alice"
        assert _desktop_owner(mgr, "desktops", "desktop_create", {"profile": "web"}) == ""
        assert _desktop_owner(mgr, "desktops", "desktop_click", {"profile": pid}) == ""
        assert _desktop_owner(mgr, "other", "desktop_create", {"profile": pid}) == ""
    finally:
        reset_current_principal(token)


def test_a_restarted_server_finds_an_agent_profile_to_adopt_unless_it_changed(
    tmp_path: Path,
) -> None:
    manager = _manager(tmp_path)
    stored = manager.propose_profile(**BROWSER, person="alice")
    restarted = _manager(tmp_path)
    found = restarted._adoptable_profile(stored.id)
    assert found is not None and found.id == stored.id and found.network == "internet"

    meta_file = stored.folder / "profile.json"
    meta = json.loads(meta_file.read_text())
    meta["profile"]["packages"] = ["nmap"]  # edited on disk: not adopted, so it's removed
    meta_file.write_text(json.dumps(meta))
    assert restarted._adoptable_profile(stored.id) is None
    assert restarted._adoptable_profile("agent:gone@0123456789abcdef") is None
