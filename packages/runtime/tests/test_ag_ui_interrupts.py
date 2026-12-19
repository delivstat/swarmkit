"""AG-UI interrupts and resume for a run parked on a `strict` call (dots-operator.md §2).

A real serve app, a real stdio MCP server set to `strict` with `inline_wait_seconds: 0` (so the
first call parks at once), and a scripted model. A parked run ends its stream with AG-UI's
`RUN_FINISHED{outcome: interrupt}`; a `/run` carrying `resume` answers it through the same function
the review routes use, continues the same job, and streams only what happens next.
"""

from __future__ import annotations

import json
import sys
import textwrap
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.server import create_app

_SERVER = '''
import sys
from pathlib import Path
from mcp.server.fastmcp import FastMCP

NOTES = Path(sys.argv[1])
server = FastMCP("notes")


@server.tool()
def append_note(text: str) -> str:
    """Append one line to the notes file."""
    with NOTES.open("a", encoding="utf-8") as f:
        f.write(text + "\\n")
    return f"appended {len(text)} characters"


if __name__ == "__main__":
    server.run()
'''


class _Scripted:
    """First call: append a note. After that: repeat what the tool said."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.calls = 0
        self.seen: list[str] = []

    def supports(self, model: str) -> bool:
        return True

    async def complete(self, request: Any) -> CompletionResponse:
        self.calls += 1
        if self.calls == 1:
            block = ContentBlock(
                type="tool_use",
                tool_name="append-note",
                tool_input={"text": "deploy on Thursday"},
                tool_use_id="t1",
            )
            return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())
        last = request.messages[-1].content
        said = " | ".join(str(b.tool_result) for b in last if b.type == "tool_result")
        self.seen.append(said)
        return CompletionResponse(
            content=(ContentBlock(type="text", text=f"tool said: {said}"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _workspace(root: Path) -> None:
    (root / "skills").mkdir()
    (root / "topologies").mkdir()
    server = root / "notes_server.py"
    server.write_text(_SERVER, encoding="utf-8")
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: parked, name: Parked}}
            memory: {{enabled: false}}
            approvals: {{inline_wait_seconds: 0}}
            mcp_servers:
              - id: notes
                transport: stdio
                command: ["{sys.executable}", "{server}", "{root / "notes.txt"}"]
                permission: strict
            """),
        encoding="utf-8",
    )
    (root / "skills" / "append-note.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Skill
            metadata: {id: append-note, name: Append note, description: Appends a line.}
            category: capability
            implementation: {type: mcp_tool, server: notes, tool: append_note}
            provenance: {authored_by: human, version: 1.0.0}
            """),
        encoding="utf-8",
    )
    (root / "topologies" / "notes.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: notes, version: 0.1.0}
            agents:
              root:
                id: writer
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Write the note.}
                skills: [append-note]
            """),
        encoding="utf-8",
    )


@pytest.fixture
def served(tmp_path: Path) -> Iterator[tuple[TestClient, _Scripted, Path]]:
    _workspace(tmp_path)
    with TestClient(create_app(tmp_path)) as client:
        model = _Scripted()
        registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model
        yield client, model, tmp_path


def _events(text: str) -> list[dict[str, Any]]:
    out = []
    for frame in text.split("\n\n"):
        line = frame.strip()
        if line.startswith("data:"):
            out.append(json.loads(line[5:].strip()))
    return out


def _park(client: TestClient) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    body = {"threadId": "chat", "messages": [{"role": "user", "content": "go"}],
            "context": {"topology": "notes"}}  # fmt: skip
    events = _events(client.post("/api/ag-ui/run", json=body).text)
    return events, events[-1]["outcome"]["interrupts"][0]


def _resume(client: TestClient, entries: list[dict[str, Any]]) -> Any:
    return client.post(
        "/api/ag-ui/run",
        json={"threadId": "chat", "runId": "resume-1", "messages": [], "resume": entries},
    )


def _notes(root: Path) -> str:
    path = root / "notes.txt"
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_parked_run_ends_with_an_ag_ui_interrupt(served: Any) -> None:
    client, _, root = served
    events, interrupt = _park(client)
    last = events[-1]
    assert last["type"] == "RUN_FINISHED"
    assert last["outcome"]["type"] == "interrupt"
    item = FileReviewQueue(root).list_pending()[0]
    assert interrupt["id"] == item.id
    assert interrupt["reason"] == "tool_approval"
    assert interrupt["message"] == item.reason
    assert interrupt["responseSchema"]["properties"]["action"]["enum"] == [
        "approve", "reject", "request_changes",
    ]  # fmt: skip
    meta = interrupt["metadata"]
    assert meta["jobId"] == events[0]["metadata"]["jobId"]
    assert (meta["server"], meta["tool"], meta["agentId"]) == ("notes", "append_note", "writer")
    assert meta["arguments"] == {"text": "deploy on Thursday"}
    assert _notes(root) == ""


def test_resume_approve_continues_the_same_job_and_streams_only_what_follows(served: Any) -> None:
    client, model, root = served
    first, interrupt = _park(client)
    response = _resume(
        client, [{"interruptId": interrupt["id"], "status": "resolved",
                  "payload": {"action": "approve", "comment": "fine"}}],
    )  # fmt: skip
    events = _events(response.text)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[0]["runId"] == "resume-1"
    assert events[0]["metadata"]["jobId"] == first[0]["metadata"]["jobId"]
    assert events[-1]["outcome"] == {"type": "success"}
    assert _notes(root) == "deploy on Thursday\n"
    assert model.calls == 2  # the model wasn't asked the first question again
    assert len(client.get("/jobs").json()) == 1  # resuming started no new job

    # The chat already showed the run up to the park; the resumed stream doesn't repeat it.
    def progress(stream: list[dict[str, Any]]) -> list[str]:
        return [e["value"]["line"] for e in stream if e.get("name") == "swarmkit.progress"]

    assert not any("waiting for approval" in line for line in progress(events))
    assert any("waiting for approval" in line for line in progress(first))
    calls = [e for e in events if e["type"] == "TOOL_CALL_START"]
    assert [c["toolCallName"] for c in calls] == ["append-note"]
    item = FileReviewQueue(root).get(interrupt["id"])
    assert item is not None
    assert item.status == "approved"
    assert item.comment == "fine"


def test_resume_reject_does_not_run_the_call_and_the_agent_hears_why(served: Any) -> None:
    client, model, root = served
    _, interrupt = _park(client)
    events = _events(
        _resume(
            client, [{"interruptId": interrupt["id"], "status": "resolved",
                      "payload": {"action": "reject", "comment": "not without a ticket"}}],
        ).text
    )  # fmt: skip
    assert events[-1]["outcome"] == {"type": "success"}
    assert _notes(root) == ""
    assert "not without a ticket" in model.seen[-1]


def test_a_cancelled_interrupt_is_a_rejection_that_says_so(served: Any) -> None:
    client, model, root = served
    _, interrupt = _park(client)
    _resume(client, [{"interruptId": interrupt["id"], "status": "cancelled"}])
    item = FileReviewQueue(root).get(interrupt["id"])
    assert item is not None
    assert (item.status, item.comment) == ("rejected", "cancelled from the chat")
    assert _notes(root) == ""
    assert "cancelled from the chat" in model.seen[-1]


def test_request_changes_without_a_comment_is_refused_and_answers_nothing(served: Any) -> None:
    client, _, root = served
    _, interrupt = _park(client)
    response = _resume(
        client, [{"interruptId": interrupt["id"], "status": "resolved",
                  "payload": {"action": "request_changes"}}],
    )  # fmt: skip
    assert response.status_code == 422
    item = FileReviewQueue(root).get(interrupt["id"])
    assert item is not None
    assert item.status == "pending"


def test_an_unknown_or_already_answered_interrupt_is_refused(served: Any) -> None:
    client, _, _ = served
    unknown = _resume(client, [{"interruptId": "mcp-nope", "status": "cancelled"}])
    assert unknown.status_code == 404
    _, interrupt = _park(client)
    client.post(f"/review/{interrupt['id']}/approve", json={"comment": "from the Gates page"})
    again = _resume(
        client, [{"interruptId": interrupt["id"], "status": "resolved",
                  "payload": {"action": "reject"}}],
    )  # fmt: skip
    assert again.status_code == 409
    assert "already answered" in again.json()["detail"]
    assert "/api/ag-ui/run/attach" in again.json()["detail"]


def test_the_chat_answers_through_the_review_routes_own_function(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Invariant 9: a chat can't answer differently from the CLI or the Gates page."""
    import swarmkit_runtime.server._routes_ag_ui as ag_ui  # noqa: PLC0415
    import swarmkit_runtime.server._routes_review as review  # noqa: PLC0415

    assert getattr(ag_ui, "answer_review_item") is review.answer_review_item  # noqa: B009
    seen: list[str] = []
    real = review.answer_review_item

    async def spy(
        request: Any, queue: Any, item: Any, action: Any, comment: str, **kw: Any
    ) -> None:
        seen.append(action)
        await real(request, queue, item, action, comment, **kw)

    monkeypatch.setattr(ag_ui, "answer_review_item", spy)
    client, _, _ = served
    _, interrupt = _park(client)
    _resume(client, [{"interruptId": interrupt["id"], "status": "cancelled"}])
    assert seen == ["reject"]


def test_progress_is_a_log_and_the_answer_is_only_the_answer(served: Any) -> None:
    """#1244: progress lines ran into the answer in every chat bubble, ids and all."""
    client, _model, _root = served
    first, interrupt = _park(client)
    text = "".join(e["delta"] for e in first if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert text == "Waiting for your approval to run append_note."
    assert "[root]" not in text and interrupt["id"] not in text
    logged = [e for e in first if e["type"] == "CUSTOM"]
    assert logged and all(e["name"] == "swarmkit.progress" for e in logged)
    assert any("waiting for approval" in e["value"]["line"] for e in logged)

    response = _resume(
        client, [{"interruptId": interrupt["id"], "status": "resolved",
                  "payload": {"action": "approve", "comment": "fine"}}],
    )  # fmt: skip
    events = _events(response.text)
    answer = "".join(e["delta"] for e in events if e["type"] == "TEXT_MESSAGE_CONTENT")
    assert "[root]" not in answer and "Job " not in answer
    assert answer == events[-1]["result"]["output"]
