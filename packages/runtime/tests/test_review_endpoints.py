"""HTTP review-queue endpoints — the shared harness-gate surface (relay/input CLI-cockpit, #2)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import copy_workspace
from fastapi.testclient import TestClient
from swarmkit_runtime.review import FileReviewQueue, ReviewItem

REPO = Path(__file__).resolve().parents[3]
EXAMPLE_WS = REPO / "examples" / "hello-swarm" / "workspace"


def _seed(ws: Path) -> None:
    q = FileReviewQueue(ws)
    q.submit(
        ReviewItem(
            id="approval-1",
            topology_id="t",
            agent_id="coder",
            skill_id="harness-approval",
            output={"capability": "Bash(npm test)", "rationale": "run tests"},
            verdict={},
            reason="harness requests permission for 'Bash(npm test)'",
            timestamp=datetime.now(tz=UTC),
        )
    )
    q.submit(
        ReviewItem(
            id="input-1",
            topology_id="t",
            agent_id="coder",
            skill_id="harness-input",
            output={"question": "Which cache?", "options": ["redis", "memcached"]},
            verdict={},
            reason="harness needs input: Which cache?",
            timestamp=datetime.now(tz=UTC),
        )
    )


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    from swarmkit_runtime.server import create_app  # noqa: PLC0415

    ws = tmp_path / "ws"
    copy_workspace(EXAMPLE_WS, ws)
    _seed(ws)
    app = create_app(ws)
    with TestClient(app) as c:
        yield c


def test_list_pending_surfaces_harness_gates(client: TestClient) -> None:
    items = client.get("/review").json()
    kinds = {i["id"]: i["kind"] for i in items}
    assert kinds["approval-1"] == "permission"
    assert kinds["input-1"] == "input"
    approval = next(i for i in items if i["id"] == "approval-1")
    assert approval["capability"] == "Bash(npm test)"
    inp = next(i for i in items if i["id"] == "input-1")
    assert inp["question"] == "Which cache?" and inp["options"] == ["redis", "memcached"]


def test_approve_permission_gate(client: TestClient) -> None:
    resp = client.post("/review/approval-1/approve").json()
    assert resp["status"] == "approved"
    assert not any(
        i["id"] == "approval-1" for i in client.get("/review").json()
    )  # no longer pending


def test_reject_permission_gate(client: TestClient) -> None:
    assert client.post("/review/approval-1/reject").json()["status"] == "rejected"


def test_answer_input_gate_by_option_index(client: TestClient) -> None:
    resp = client.post("/review/input-1/answer", json={"answer": "0"}).json()
    assert resp["status"] == "approved"
    assert resp["answer"] == "redis"  # index 0 → first option


def test_answer_input_gate_free_text(client: TestClient) -> None:
    resp = client.post("/review/input-1/answer", json={"answer": "use dynamodb"}).json()
    assert resp["answer"] == "use dynamodb"


def test_unknown_item_404(client: TestClient) -> None:
    assert client.get("/review/nope").status_code == 404


def test_request_changes_needs_a_comment_and_records_it(client: TestClient) -> None:
    """Not this, but something like it (resumable-approvals.md §3): a change request names the
    change, so an empty one is refused, and a real one leaves the item `changes-requested`."""
    assert (
        client.post("/review/approval-1/request-changes", json={"comment": " "}).status_code == 422
    )
    resp = client.post(
        "/review/approval-1/request-changes", json={"comment": "run only unit tests"}
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "changes-requested"
    again = client.post("/review/approval-1/request-changes", json={"comment": "x"})
    assert again.status_code == 409


def test_a_strict_tool_call_is_its_own_kind_with_what_would_run(
    client: TestClient, tmp_path: Path
) -> None:
    """#1168: it used to serialize as `other`, which the portal renders with nothing to act on."""
    FileReviewQueue(tmp_path / "ws").submit(
        ReviewItem(
            id="mcp-abc",
            topology_id="t",
            agent_id="writer",
            skill_id="mcp:notes/append_note",
            output={
                "provider": "mcp",
                "server": "notes",
                "tool": "append_note",
                "arguments": '{"text": "hi"}',
                "run_id": "run-1",
            },
            verdict={},
            reason="agent 'writer' wants to call notes/append_note (permission: strict)",
            timestamp=datetime.now(tz=UTC),
        )
    )
    item = client.get("/review/mcp-abc").json()
    assert item["kind"] == "tool_call"
    assert (item["provider"], item["server"], item["tool"]) == ("mcp", "notes", "append_note")
    assert item["arguments"] == '{"text": "hi"}'
    assert item["run_id"] == "run-1"
    assert item["details"] == ""  # only an agent-written desktop stack carries any
    # The harness kinds are unchanged.
    assert client.get("/review/approval-1").json()["kind"] == "permission"


def test_an_answer_over_http_records_the_session_identity(client: TestClient) -> None:
    """#1171: by the same rule as multi-party /resolve. Unauthenticated, that's `anonymous`."""
    assert client.post("/review/approval-1/approve").json()["resolved_by"] == "anonymous"
    assert client.post("/review/input-1/reject").json()["resolved_by"] == "anonymous"


def test_an_identity_in_the_body_is_not_taken(client: TestClient) -> None:
    resp = client.post("/review/approval-1/approve", json={"comment": "ok", "resolved_by": "boss"})
    assert resp.json()["resolved_by"] == "anonymous"


def test_the_resolver_prefers_the_session_identity() -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from swarmkit_runtime.server._routes_review import _resolver  # noqa: PLC0415

    def request(identity: object) -> object:
        return SimpleNamespace(headers={}, state=SimpleNamespace(identity=identity))

    assert _resolver(request(SimpleNamespace(client_id="alice@example.com")), "i") == (
        "alice@example.com"
    )
    assert _resolver(request(None), "i") == ""


def test_a_tool_call_carries_what_it_will_run(client: TestClient, tmp_path: Path) -> None:
    """desktop-stacks.md §3: an agent-written stack's create shows the whole stack."""
    FileReviewQueue(tmp_path / "ws").submit(
        ReviewItem(
            id="mcp-stack",
            topology_id="t",
            agent_id="tester",
            skill_id="mcp:desktops/desktop_create",
            output={
                "provider": "mcp",
                "server": "desktops",
                "tool": "desktop_create",
                "arguments": '{"profile": "lab", "stack": "agent:lab-web@0123456789abcdef"}',
                "details": "agent:lab-web@0123456789abcdef …\n--- compose.yaml\nservices: {}",
            },
            verdict={},
            reason="agent 'tester' wants to call desktops/desktop_create (permission: strict)",
            timestamp=datetime.now(tz=UTC),
        )
    )
    assert "--- compose.yaml" in client.get("/review/mcp-stack").json()["details"]
