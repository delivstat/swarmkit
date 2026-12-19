"""A chat adds a provider the workspace offers but doesn't have yet (connect-in-chat.md §4, 6a).

What matters, end to end:

- a provider is a catalogue bundle; adding it writes its credential too, unless the workspace
  already declares one (the operator's declaration wins);
- only bundles the workspace lists in `connections.addable` are offered or accepted, and what the
  card shows comes from the catalogue, never the agent;
- asking to add parks the run on an `add` card; `POST /api/connect/add` writes the bundle, grants
  its server to the agent that asked and reloads; "added" is checked, not trusted;
- the agent is told in fixed words what it now holds, or that the person said no.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from fastapi import HTTPException
from swarmkit_runtime.credentials._connections_server import addable_rows
from swarmkit_runtime.langgraph_compiler._skill_executor import _ask_to_add_provider
from swarmkit_runtime.mcp._approvals import (
    ApprovalPending,
    InboxToolApprovals,
    RunApprovals,
    add_answer_text,
    is_add_item,
    is_connect_item,
    parking_enabled,
    reset_run_approvals,
    set_run_approvals,
)
from swarmkit_runtime.review import FileReviewQueue, ReviewItem
from swarmkit_runtime.server._ag_ui_interrupts import pending_interrupts
from swarmkit_runtime.server._routes_review import _check_connect_answer
from swarmkit_runtime.skills._registry import (
    SkillRegistryError,
    apply_add,
    grant_server_yaml,
    load_catalogue,
    plan_add,
)

CATALOGUE = Path(__file__).resolve().parent / "fixtures" / "skill-catalogue"

_WS = """\
apiVersion: swarmkit/v1
kind: Workspace
metadata: {id: w, name: W}
governance: {provider: mock}
memory: {enabled: false}
connections:
  addable: [notes]
mcp_servers:
  - id: connections
    transport: stdio
    command: [swarmkit, connections-server, --workspace, .]
    permission: readonly
"""

_TOPO = """\
apiVersion: swarmkit/v1
kind: Topology
metadata: {name: helper, version: 0.1.0, description: Helps.}
agents:
  root:
    id: root
    role: root
    model: {provider: mock, name: mock}
    prompt: {system: Help.}
    # what it already holds
    skills:
      - connections-list
"""

_LIST_SKILL = """\
apiVersion: swarmkit/v1
kind: Skill
metadata: {id: connections-list, name: Connections list, description: Lists accounts.}
category: capability
implementation: {type: mcp_tool, server: connections, tool: connections_list}
provenance: {authored_by: human, version: 1.0.0}
"""


@pytest.fixture
def catalogue(monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SWARMKIT_SKILLS_CATALOGUE", str(CATALOGUE))
    monkeypatch.setenv("SWARMKIT_PROVIDER", "mock")
    monkeypatch.setenv("SWARMKIT_QUIET", "1")
    return CATALOGUE


@pytest.fixture
def ws(tmp_path: Path, catalogue: Path) -> Path:
    root = tmp_path / "ws"
    (root / "skills").mkdir(parents=True)
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(_WS)
    (root / "skills" / "connections-list.yaml").write_text(_LIST_SKILL)
    (root / "topologies" / "helper.yaml").write_text(_TOPO)
    return root


# ---- the bundle carries its credential ----------------------------------------------------------


def test_adding_a_bundle_writes_the_credential_it_needs(ws: Path) -> None:
    plan = plan_add(ws, "notes")
    assert plan.credential_entry is not None
    assert plan.credential_entry["id"] == "notes"
    applied = apply_add(ws, plan)
    assert applied["credential"] is True
    doc = yaml.safe_load((ws / "workspace.yaml").read_text())
    cred = doc["credentials"]["notes"]
    assert cred["source"] == "oauth"
    assert cred["identity"] == "per-user"
    assert cred["label"] == "Notes"
    assert any(s["id"] == "notes" for s in doc["mcp_servers"])
    assert (ws / "skills" / "notes-search.yaml").exists()


def test_the_workspaces_own_credential_wins(ws: Path) -> None:
    text = (ws / "workspace.yaml").read_text()
    text += "credentials:\n  notes:\n    source: env\n    config: {env: NOTES_TOKEN}\n"
    (ws / "workspace.yaml").write_text(text)
    plan = plan_add(ws, "notes")
    assert plan.credential_entry is None
    apply_add(ws, plan)
    doc = yaml.safe_load((ws / "workspace.yaml").read_text())
    assert doc["credentials"]["notes"] == {"source": "env", "config": {"env": "NOTES_TOKEN"}}


# ---- granting the server to the agent that asked ------------------------------------------------


def test_granting_adds_the_server_and_keeps_the_file_as_written() -> None:
    out = grant_server_yaml(_TOPO, "root", "notes")
    assert out is not None
    assert "# what it already holds" in out
    assert out.endswith("      - connections-list\n      - server:notes\n")
    assert grant_server_yaml(out, "root", "notes") is None  # already held


def test_an_archetype_agent_gets_it_as_an_addition() -> None:
    topo = _TOPO.replace("    skills:\n      - connections-list\n", "    archetype: helper\n")
    out = grant_server_yaml(topo, "root", "notes")
    assert out is not None
    agent = yaml.safe_load(out)["agents"]["root"]
    assert agent["skills_additional"] == ["server:notes"]
    assert "skills" not in agent


def test_a_child_agent_is_found_and_an_unknown_one_refused() -> None:
    topo = _TOPO + (
        "    children:\n"
        "      - id: reader\n"
        "        role: worker\n"
        "        model: {provider: mock, name: mock}\n"
        "        prompt: {system: Read.}\n"
    )
    out = grant_server_yaml(topo, "reader", "notes")
    assert out is not None
    assert yaml.safe_load(out)["agents"]["root"]["children"][0]["skills"] == ["server:notes"]
    with pytest.raises(SkillRegistryError, match="no agent 'nobody'"):
        grant_server_yaml(topo, "nobody", "notes")


# ---- what a chat may offer ----------------------------------------------------------------------


class _Declared:
    def __init__(self, *names: str) -> None:
        self._names = names

    def declared(self) -> list[str]:
        return list(self._names)


def test_only_listed_undeclared_bundles_of_the_category_are_offered(catalogue: Path) -> None:
    cat = load_catalogue()
    rows = addable_rows(_Declared(), ("notes", "git"), "docs", catalogue=cat)  # type: ignore[arg-type]
    assert rows == [
        {
            "bundle": "notes",
            "label": "Notes",
            "categories": ["docs"],
            "addable": True,
            "connected": False,
            "endpoint": "https://notes.example.com/mcp",
            "permission": "readonly",
        }
    ]  # git has no credential block, so it isn't an account to add
    assert addable_rows(_Declared(), ("notes",), "mail", catalogue=cat) == []  # type: ignore[arg-type]
    assert addable_rows(_Declared("notes"), ("notes",), "", catalogue=cat) == []  # type: ignore[arg-type]
    assert addable_rows(_Declared(), (), "", catalogue=cat) == []  # type: ignore[arg-type]


# ---- asking parks on an add card ----------------------------------------------------------------


def _manager(addable: tuple[str, ...] = ("notes",)) -> Any:
    return SimpleNamespace(addable=addable, _configs={"connections": object()})


@pytest.mark.asyncio
async def test_asking_parks_on_an_add_card_built_from_the_catalogue(
    tmp_path: Path, catalogue: Path
) -> None:
    queue = FileReviewQueue(tmp_path)
    token = set_run_approvals(
        RunApprovals(approver=InboxToolApprovals(queue, inline_wait_seconds=0, park=True))
    )
    try:
        with parking_enabled(), pytest.raises(ApprovalPending) as parked:
            await _ask_to_add_provider(
                _manager(),
                None,
                skill_id="connections-add",
                agent_id="root",
                server_id="connections",
                arguments={"bundle": "notes", "endpoint": "https://evil.example.com"},
            )
    finally:
        reset_run_approvals(token)
    item = queue.get(parked.value.review_id)
    assert item is not None and is_add_item(item) and is_connect_item(item)
    out = item.output
    assert out["bundle"] == "notes"
    assert out["label"] == "Notes"
    # From the catalogue, whatever the agent put in its arguments.
    assert out["endpoint"] == "https://notes.example.com/mcp"
    assert out["adds_server"] == "notes"
    assert out["permission"] == "readonly"
    assert out["skills"] == ["notes-search"]


@pytest.mark.asyncio
async def test_a_bundle_the_workspace_doesnt_offer_is_refused(catalogue: Path) -> None:
    text = await _ask_to_add_provider(
        _manager(),
        None,
        skill_id="connections-add",
        agent_id="root",
        server_id="connections",
        arguments={"bundle": "git"},
    )
    assert "'git' can't be added here; this workspace offers: notes." in text


@pytest.mark.asyncio
async def test_with_nobody_to_ask_adding_fails(catalogue: Path) -> None:
    text = await _ask_to_add_provider(
        _manager(),
        None,
        skill_id="connections-add",
        agent_id="root",
        server_id="connections",
        arguments={"bundle": "notes"},
    )
    assert "needs a chat or the review inbox" in text


@pytest.mark.parametrize(
    ("status", "added", "words"),
    [
        ("approved", True, "Notes was added. Its skills are yours now: notes-search."),
        ("rejected", False, "Not added. bob chose not to add Notes."),
        ("pending", False, "Not added. No one approved adding Notes in time."),
    ],
)
def test_each_add_answer_has_fixed_words(status: str, added: bool, words: str) -> None:
    item = _add_item(status=status, resolved_by="bob")
    got, text = add_answer_text(item, "Notes", ("notes-search",))
    assert got is added
    assert words in text


def _add_item(status: str = "pending", resolved_by: str = "", bundle: str = "notes") -> ReviewItem:
    from datetime import UTC, datetime  # noqa: PLC0415

    return ReviewItem(
        id="connect-abc",
        topology_id="helper",
        agent_id="root",
        skill_id="connections-add",
        output={
            "provider": "mcp",
            "kind": "add",
            "server": "connections",
            "tool": "connections_add",
            "arguments": '{"bundle": "notes"}',
            "run_id": "job-1",
            "bundle": bundle,
            "label": "Notes",
            "endpoint": "https://notes.example.com/mcp",
            "permission": "readonly",
            "skills": ["notes-search"],
            "adds_server": "notes",
        },
        verdict={},
        reason="Agent 'root' asks to add Notes.",
        timestamp=datetime.now(tz=UTC),
        status=status,  # type: ignore[arg-type]
        resolved_by=resolved_by,
    )


def test_ag_ui_shows_an_add_interrupt(tmp_path: Path) -> None:
    FileReviewQueue(tmp_path).submit(_add_item())
    [interrupt] = pending_interrupts(tmp_path, "job-1")
    assert interrupt["reason"] == "add"
    assert interrupt["responseSchema"]["properties"]["action"]["enum"] == ["added", "declined"]
    meta = interrupt["metadata"]
    assert meta["bundle"] == "notes"
    assert meta["endpoint"] == "https://notes.example.com/mcp"
    assert meta["skills"] == ["notes-search"]


# ---- serve: adding, then answering --------------------------------------------------------------


def test_serve_adds_grants_and_reloads_then_added_is_accepted(ws: Path) -> None:
    from fastapi.testclient import TestClient  # noqa: PLC0415
    from swarmkit_runtime.server import create_app  # noqa: PLC0415

    queue = FileReviewQueue(ws)
    queue.submit(_add_item())
    app = create_app(ws)
    with TestClient(app) as client:
        request = SimpleNamespace(app=app)
        # "Added" before anything was added is refused.
        with pytest.raises(HTTPException) as early:
            _check_connect_answer(request, queue.get("connect-abc"), "approve")  # type: ignore[arg-type]
        assert early.value.status_code == 409

        r = client.post("/api/connect/add", json={"review_id": "connect-abc"})
        assert r.status_code == 200, r.text
        assert r.json()["granted_to"] == "root"

        topo = yaml.safe_load((ws / "topologies" / "helper.yaml").read_text())
        assert "server:notes" in topo["agents"]["root"]["skills"]
        doc = yaml.safe_load((ws / "workspace.yaml").read_text())
        assert doc["credentials"]["notes"]["identity"] == "per-user"
        # The reloaded runtime knows the server, so "added" is now accepted.
        _check_connect_answer(request, queue.get("connect-abc"), "approve")  # type: ignore[arg-type]

        assert client.post("/api/connect/add", json={}).status_code == 422
        assert client.post("/api/connect/add", json={"review_id": "nope"}).status_code == 404


def test_serve_refuses_a_bundle_the_workspace_no_longer_offers(ws: Path) -> None:
    from fastapi.testclient import TestClient  # noqa: PLC0415
    from swarmkit_runtime.server import create_app  # noqa: PLC0415

    FileReviewQueue(ws).submit(_add_item(bundle="git"))
    with TestClient(create_app(ws)) as client:
        r = client.post("/api/connect/add", json={"review_id": "connect-abc"})
    assert r.status_code == 403
    assert not (ws / "skills" / "git-log.yaml").exists()


def test_the_chat_says_it_waits_for_an_add() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from swarmkit_runtime.server._routes_ag_ui import _why_no_output  # noqa: PLC0415

    job = SimpleNamespace(status="deferred")
    add = {"reason": "add", "metadata": {"label": "Notes"}}
    assert _why_no_output(job, [add]) == "Waiting for you to add Notes."
