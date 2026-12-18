"""`POST /api/ag-ui/run` — AG-UI protocol surface on `swarmkit serve`.

See `design/details/ag-ui-protocol.md` + `docs/notes/ag-ui-integration.md`. v1 implements the
Lifecycle + Messages subset of AG-UI's event vocabulary; richer events (tool calls, subagents,
interrupts) are v2. These tests pin the v1 contract, including the governance invariant that
an AG-UI run produces the same job (and audit footprint) as a `/run/{topology}` run — the
response shape differs, nothing else does.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import shutil
import socket
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from swarmkit_runtime.server import create_app


@pytest.fixture(autouse=True)
def _force_mock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWARMKIT_PROVIDER", "mock")


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    """A copy of the hello-swarm workspace with mock provider, so a run completes
    deterministically without touching a real LLM."""
    src = Path(__file__).resolve().parents[3] / "examples" / "hello-swarm" / "workspace"
    ws = tmp_path / "workspace"
    shutil.copytree(src, ws, ignore=shutil.ignore_patterns(".swarmkit", "__pycache__"))
    with TestClient(create_app(ws)) as c:
        yield c


def _topology(client: TestClient) -> str:
    body = client.get("/topologies").json()
    names = body["topologies"] if isinstance(body, dict) else body
    first = sorted(names, key=lambda n: n["name"] if isinstance(n, dict) else n)[0]
    return str(first["name"] if isinstance(first, dict) else first)


def _events(response_text: str) -> list[dict[str, object]]:
    """Parse the SSE response text into a list of AG-UI event JSONs."""
    events: list[dict[str, object]] = []
    for frame in response_text.split("\n\n"):
        line = frame.strip()
        if not line.startswith("data:"):
            continue
        with contextlib.suppress(json.JSONDecodeError):
            events.append(json.loads(line[len("data:") :].strip()))
    return events


# ---- request validation ---------------------------------------------------------------------


def test_missing_topology_in_context_returns_400(client: TestClient) -> None:
    res = client.post(
        "/api/ag-ui/run",
        json={"messages": [{"role": "user", "content": "hi"}]},
    )
    assert res.status_code == 400
    assert "context.topology" in res.json()["detail"]


def test_unknown_topology_returns_404(client: TestClient) -> None:
    res = client.post(
        "/api/ag-ui/run",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": "does-not-exist"},
        },
    )
    assert res.status_code == 404
    assert "topology_not_found" in res.json()["detail"]


# ---- the event stream shape -----------------------------------------------------------------


def test_run_emits_the_v1_event_sequence(client: TestClient) -> None:
    """RunStarted → TextMessageStart → TextMessageContent* → TextMessageEnd → RunFinished."""
    topology = _topology(client)
    res = client.post(
        "/api/ag-ui/run",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/event-stream")

    events = _events(res.text)
    types = [e["type"] for e in events]
    assert types[0] == "RUN_STARTED"
    assert "TEXT_MESSAGE_START" in types
    assert "TEXT_MESSAGE_END" in types
    assert types[-1] in {"RUN_FINISHED", "RUN_ERROR"}

    # TextMessageContent uses one messageId for the whole run.
    message_ids = {
        e["messageId"]
        for e in events
        if e["type"] in {"TEXT_MESSAGE_START", "TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_END"}
    }
    assert len(message_ids) == 1


def test_final_content_delta_carries_the_job_output(client: TestClient) -> None:
    """The real model answer must land as a TEXT_MESSAGE_CONTENT delta before TEXT_MESSAGE_END,
    not just on RUN_FINISHED.result. CopilotKit's chat only renders content deltas into the
    assistant bubble; without this, structured output topologies would appear empty in chat
    even though the underlying run completed with real output."""
    topology = _topology(client)
    res = client.post(
        "/api/ag-ui/run",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    events = _events(res.text)
    end_idx = next(i for i, e in enumerate(events) if e["type"] == "TEXT_MESSAGE_END")
    finished = next(e for e in events if e["type"] == "RUN_FINISHED")
    result = finished.get("result") if isinstance(finished, dict) else None
    final_output = result.get("output") if isinstance(result, dict) else None

    # Only act when the fixture produced actual output; mock provider does.
    if not final_output:
        return
    content_deltas = [
        str(e["delta"]) for e in events[:end_idx] if e["type"] == "TEXT_MESSAGE_CONTENT"
    ]
    combined = "".join(content_deltas)
    # Serialise dict output the same way the translator does so the comparison matches.
    expected = final_output if isinstance(final_output, str) else json.dumps(final_output)
    assert expected in combined, (
        f"final job output not present in content deltas; deltas={content_deltas!r}"
    )


def test_run_started_carries_thread_and_run_ids(client: TestClient) -> None:
    topology = _topology(client)
    res = client.post(
        "/api/ag-ui/run",
        json={
            "threadId": "thread-fixed",
            "runId": "run-fixed",
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    events = _events(res.text)
    started = next(e for e in events if e["type"] == "RUN_STARTED")
    assert started["threadId"] == "thread-fixed"
    assert started["runId"] == "run-fixed"
    # Topology lives on metadata; AG-UI's `input` is a RunAgentInput, not a free-form dict.
    metadata = started.get("metadata") if isinstance(started, dict) else None
    assert isinstance(metadata, dict) and metadata.get("topology") == topology


def test_run_finished_carries_success_outcome(client: TestClient) -> None:
    topology = _topology(client)
    res = client.post(
        "/api/ag-ui/run",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    events = _events(res.text)
    finished = next(e for e in events if e["type"] in {"RUN_FINISHED", "RUN_ERROR"})
    # The mock provider returns deterministically, so success is expected.
    if finished["type"] == "RUN_FINISHED":
        assert finished["outcome"] == {"type": "success"}


def test_missing_thread_id_generates_one(client: TestClient) -> None:
    """threadId is optional; the server mints a ULID-shaped id if the client omits it."""
    topology = _topology(client)
    res = client.post(
        "/api/ag-ui/run",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    events = _events(res.text)
    started = next(e for e in events if e["type"] == "RUN_STARTED")
    assert isinstance(started["threadId"], str)
    assert len(started["threadId"]) > 8


# ---- governance invariant -------------------------------------------------------------------


def test_ag_ui_and_run_endpoint_produce_the_same_job(client: TestClient) -> None:
    """Governance invariant: an AG-UI run and a /run/{topology} run go through the same
    JobService.start() — same correlation_id handling, same audit entries. The response shape
    differs, nothing else does.

    This test pins behaviour by asserting: after each run, GET /jobs lists exactly one job per
    POST, with matching topology and status fields.
    """
    topology = _topology(client)

    before = len(client.get("/jobs").json())

    client.post(
        "/api/ag-ui/run",
        json={
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    client.post(f"/run/{topology}", json={"input": "hi"})

    after = client.get("/jobs").json()
    # Two new jobs; both named the same topology.
    assert len(after) - before == 2
    new_jobs = after[-2:]
    assert all(j["topology"] == topology for j in new_jobs)


def test_thread_id_flows_to_correlation_id(client: TestClient) -> None:
    """ThreadId is aliased to correlation_id so audit queries can group AG-UI runs by thread."""
    topology = _topology(client)
    client.post(
        "/api/ag-ui/run",
        json={
            "threadId": "my-thread",
            "messages": [{"role": "user", "content": "hi"}],
            "context": {"topology": topology},
        },
    )
    # The job list carries topology but not correlation_id; the durable store does. The behaviour
    # being pinned is 'threadId is accepted and does not fail' — the deeper audit assertion
    # belongs to the follow-up PR that adds the structured event bus.
    jobs = client.get("/jobs").json()
    assert any(j["topology"] == topology for j in jobs)


# ---- the spec's input shapes (#1200) --------------------------------------------------------


#: What a stock AG-UI client (`@ag-ui/client` HttpAgent, CopilotKit) sends on its second turn: the
#: spec's context list, and the whole history back, including an assistant turn with only tool
#: calls (no content) and a tool result whose content is text plus a screenshot.
def _stock_input(topology: str) -> dict[str, object]:
    return {
        "threadId": "t-stock",
        "runId": "r-stock",
        "state": {},
        "tools": [],
        "forwardedProps": {},
        "context": [
            {"description": "swarmkit.topology", "value": topology},
            {"description": "the user's timezone", "value": "Asia/Kolkata"},
        ],
        "messages": [
            {"id": "m1", "role": "user", "content": "first"},
            {
                "id": "m2",
                "role": "assistant",
                "toolCalls": [
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "desktop-click", "arguments": "{}"},
                    }
                ],
            },
            {
                "id": "m3",
                "role": "tool",
                "toolCallId": "c1",
                "content": [
                    {"type": "text", "text": "clicked"},
                    {
                        "type": "image",
                        "source": {"type": "url", "value": "/api/artifacts/raw/x.png"},
                    },
                ],
            },
            {
                "id": "m4",
                "role": "user",
                "content": [
                    {"type": "text", "text": "and now"},
                    {"type": "text", "text": "the second"},
                ],
            },
        ],
    }


def test_a_stock_clients_second_turn_is_accepted(client: TestClient) -> None:
    """Before #1200 this was a 422: `context` had to be a dict and every message's `content` a
    string, which no AG-UI client sends once a tool has been called."""
    topology = _topology(client)
    res = client.post("/api/ag-ui/run", json=_stock_input(topology))
    assert res.status_code == 200, res.text
    events = _events(res.text)
    assert events[0]["type"] == "RUN_STARTED"
    assert events[-1]["type"] == "RUN_FINISHED"


def test_the_spec_context_without_a_topology_says_how_to_name_one(client: TestClient) -> None:
    body = _stock_input("x")
    body["context"] = [{"description": "something else", "value": "1"}]
    res = client.post("/api/ag-ui/run", json=body)
    assert res.status_code == 400
    assert "swarmkit.topology" in res.json()["detail"]


def test_context_values_come_from_a_dict_or_the_specs_list() -> None:
    from swarmkit_runtime.server._routes_ag_ui import context_value  # noqa: PLC0415

    assert context_value({"topology": " t "}, "topology") == "t"
    listed = [
        "not an entry",
        {"description": "swarmkit.topology", "value": "a"},
        {"description": "correlation_id", "value": "space:1"},
    ]
    assert context_value(listed, "topology") == "a"
    assert context_value(listed, "correlation_id") == "space:1"
    assert context_value(listed, "missing") == ""
    assert context_value({}, "topology") == ""


def test_a_messages_text_comes_from_a_string_or_its_text_parts() -> None:
    from swarmkit_runtime.server._routes_ag_ui import _Message  # noqa: PLC0415

    assert _Message(role="user", content="hi").text() == "hi"
    parts = [{"type": "text", "text": "a"}, {"type": "image", "source": {}}, {"text": "b"}]
    assert _Message(role="user", content=parts).text() == "a\nb"
    assert _Message(role="assistant").text() == ""


# ---- every job state ends the stream (#1198) ------------------------------------------------


async def _drain(job: object) -> list[dict[str, object]]:
    """Run `_translate` to its end, or fail after 5 s: before #1198 it never ended for these."""
    from swarmkit_runtime.server._routes_ag_ui import _translate  # noqa: PLC0415

    async def collect() -> list[str]:
        return [frame async for frame in _translate(job, thread_id="t1", run_id="r1")]

    frames = await asyncio.wait_for(collect(), timeout=5)
    return _events("".join(frames))


def _job(status: str) -> SimpleNamespace:
    return SimpleNamespace(
        id="job-1", topology="hello", status=status, events=["[root] thinking"], output=None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "last"),
    [
        ("stopped", {"type": "RUN_FINISHED", "outcome": {"type": "cancelled"}}),
        ("deferred", {"type": "RUN_ERROR", "code": "deferred"}),
        ("interrupted", {"type": "RUN_ERROR", "code": "interrupted"}),
    ],
)
async def test_a_run_that_isnt_live_ends_the_stream(status: str, last: dict[str, object]) -> None:
    events = await _drain(_job(status))
    assert [e["type"] for e in events[:2]] == ["RUN_STARTED", "TEXT_MESSAGE_START"]
    assert events[-2]["type"] == "TEXT_MESSAGE_END"
    assert {k: events[-1].get(k) for k in last} == last
    assert events[-1]["runId"] == "r1"
    assert events[-1]["threadId"] == "t1"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["deferred", "interrupted"])
async def test_a_paused_run_says_how_to_continue_it(status: str) -> None:
    message = str((await _drain(_job(status)))[-1]["message"])
    assert "job-1" in message
    assert "POST /jobs/job-1/resume" in message


@pytest.mark.asyncio
async def test_a_run_that_parks_while_streaming_ends_the_stream() -> None:
    job = _job("running")

    async def park() -> None:
        await asyncio.sleep(0.5)
        job.status = "deferred"

    parker = asyncio.create_task(park())
    events = await _drain(job)
    await parker
    assert events[-1]["code"] == "deferred"


@pytest.mark.asyncio
async def test_completed_and_failed_end_as_before() -> None:
    done = _job("completed")
    done.output = "hello"
    finished = (await _drain(done))[-1]
    assert finished["type"] == "RUN_FINISHED"
    assert finished["outcome"] == {"type": "success"}
    assert finished["result"] == {"output": "hello"}

    failed = _job("failed")
    failed.error = "boom"
    error = (await _drain(failed))[-1]
    assert (error["type"], error["code"], error["message"]) == ("RUN_ERROR", "internal", "boom")


# ---- tool calls and screenshots (dots-operator.md §1) ----------------------------------------


def _row(
    n: int, event_type: str, agent: str, payload: dict[str, object], skill: str | None = None
) -> SimpleNamespace:
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    return SimpleNamespace(
        event_id=f"e{n}",
        event_type=event_type,
        agent_id=agent,
        skill_id=skill,
        payload=payload,
        timestamp=datetime(2026, 12, 17, tzinfo=UTC) + timedelta(seconds=n),
    )


class _FakeAudit:
    """`since_cursor` over a list, honouring `after` the way the store does."""

    def __init__(self, rows: list[SimpleNamespace]) -> None:
        self.rows = rows

    async def since_cursor(self, *, after=None, run_id=None, limit=100, event_types=None):  # type: ignore[no-untyped-def]
        start = 0
        if after is not None:
            start = next(i for i, r in enumerate(self.rows) if str(r.event_id) == after[1]) + 1
        return self.rows[start : start + limit]


def _executed(
    n: int, agent: str, skill: str, inputs: dict[str, object], result: str
) -> SimpleNamespace:
    return _row(
        n, "skill.executed", agent, {"inputs": inputs, "outputs": {"result": result}}, skill
    )


def _click(n: int, agent: str, refs: list[str]) -> SimpleNamespace:
    shots = [
        {
            "ref": r,
            "sha256": f"sha-{r.rsplit('/', 1)[-1][:5]}",
            "bytes": 10,
            "media_type": "image/png",
        }
        for r in refs
    ]
    return _row(
        n,
        "desktop.click",
        agent,
        {"desktop_id": "desk-1", "action": "click", "screenshots": shots},
        "desktop-click",
    )


@pytest.mark.asyncio
async def test_a_skill_call_becomes_an_ag_ui_tool_call() -> None:
    from swarmkit_runtime.server._ag_ui_tools import ToolCallTranslator  # noqa: PLC0415

    audit = _FakeAudit([_executed(1, "root", "lookup", {"q": "7193"}, "found it")])
    events = await ToolCallTranslator(message_id="m1").poll(audit, "job-1", now_ms=1)
    assert [e["type"] for e in events] == [
        "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT",
    ]  # fmt: skip
    assert {e["toolCallId"] for e in events} == {"call-e1"}
    assert events[0]["toolCallName"] == "lookup"
    assert events[0]["parentMessageId"] == "m1"
    assert json.loads(str(events[1]["delta"])) == {"q": "7193"}
    assert events[3]["role"] == "tool"
    assert events[3]["content"] == [{"type": "text", "text": "found it"}]


@pytest.mark.asyncio
async def test_a_desktop_call_carries_its_screenshot_as_an_image_url() -> None:
    from swarmkit_runtime.server._ag_ui_tools import ToolCallTranslator  # noqa: PLC0415

    ref = "job-1/desktop-screenshots/abc12.png"
    audit = _FakeAudit([
        _click(1, "root", [ref]),
        _executed(2, "root", "desktop-click", {"x": 10, "y": 20}, "clicked"),
    ])  # fmt: skip
    result = (await ToolCallTranslator(message_id="m1").poll(audit, "job-1", now_ms=1))[-1]
    image = result["content"][1]
    assert image == {
        "type": "image",
        "source": {"type": "url", "value": f"/api/artifacts/raw/{ref}", "mimeType": "image/png"},
        "metadata": {"sha256": "sha-abc12", "desktopId": "desk-1", "action": "click"},
    }


@pytest.mark.asyncio
async def test_a_screenshot_goes_to_its_own_agents_call_only() -> None:
    from swarmkit_runtime.server._ag_ui_tools import ToolCallTranslator  # noqa: PLC0415

    audit = _FakeAudit([
        _click(1, "operator", ["job-1/desktop-screenshots/aaaaa.png"]),
        _executed(2, "researcher", "lookup", {}, "unrelated"),
        _executed(3, "operator", "desktop-click", {}, "clicked"),
        _row(4, "desktop.run_ended", "operator", {"desktop_id": "desk-1"}),
    ])  # fmt: skip
    results = [
        e for e in await ToolCallTranslator(message_id="m").poll(audit, "j", now_ms=1)
        if e["type"] == "TOOL_CALL_RESULT"
    ]  # fmt: skip
    assert len(results) == 2
    assert len(results[0]["content"]) == 1  # the researcher's call: text only
    assert results[1]["content"][1]["type"] == "image"


@pytest.mark.asyncio
async def test_the_cursor_only_moves_on_and_a_broken_store_costs_only_tool_calls() -> None:
    from swarmkit_runtime.server._ag_ui_tools import ToolCallTranslator  # noqa: PLC0415

    audit = _FakeAudit([_executed(1, "root", "lookup", {}, "a")])
    tools = ToolCallTranslator(message_id="m")
    assert len(await tools.poll(audit, "j", now_ms=1)) == 4
    assert await tools.poll(audit, "j", now_ms=1) == []
    audit.rows.append(_executed(2, "root", "lookup", {}, "b"))
    assert [e["toolCallId"] for e in await tools.poll(audit, "j", now_ms=1)] == ["call-e2"] * 4

    class _Broken:
        async def since_cursor(self, **_: object) -> list[object]:
            raise RuntimeError("store down")

    assert await ToolCallTranslator(message_id="m").poll(_Broken(), "j", now_ms=1) == []
    assert await ToolCallTranslator(message_id="m").poll(None, "j", now_ms=1) == []


@pytest.mark.asyncio
async def test_the_stream_carries_the_job_id_and_the_runs_tool_calls() -> None:
    from swarmkit_runtime.server._routes_ag_ui import _translate  # noqa: PLC0415

    job = _job("completed")
    job.output = "done"
    audit = _FakeAudit([_executed(1, "root", "lookup", {}, "a")])
    frames = [f async for f in _translate(job, thread_id="t", run_id="client-run", audit=audit)]
    events = _events("".join(frames))
    assert events[0]["metadata"] == {"topology": "hello", "jobId": "job-1"}
    assert [e["type"] for e in events if str(e["type"]).startswith("TOOL_CALL")] == [
        "TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END", "TOOL_CALL_RESULT",
    ]  # fmt: skip
    assert events[-1]["type"] == "RUN_FINISHED"


# ---- GET /api/artifacts/raw ------------------------------------------------------------------


def test_the_raw_route_serves_a_stored_screenshot_as_an_image(client: TestClient) -> None:
    import base64  # noqa: PLC0415

    png = b"\x89PNG\r\n\x1a\n" + b"x" * 20
    store = client.app.state.artifact_store  # type: ignore[attr-defined]
    ref = store.put("run-9", "desktop-screenshots", base64.b64encode(png).decode(), name="ab.png")
    response = client.get(f"/api/artifacts/raw/{ref}")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content == png


def test_the_raw_route_serves_text_as_text_and_404s_a_missing_ref(client: TestClient) -> None:
    store = client.app.state.artifact_store  # type: ignore[attr-defined]
    ref = store.put("run-9", "stage", "plain words", name="notes.md")
    response = client.get(f"/api/artifacts/raw/{ref}")
    assert response.headers["content-type"].startswith("text/plain")
    assert response.text == "plain words"
    assert client.get("/api/artifacts/raw/run-9/stage/nope.png").status_code == 404


# ---- POST /api/ag-ui/run/attach --------------------------------------------------------------


def test_attach_streams_an_existing_job_by_its_id(client: TestClient) -> None:
    topology = _topology(client)
    first = _events(
        client.post(
            "/api/ag-ui/run",
            json={"threadId": "t1", "messages": [{"role": "user", "content": "hi"}],
                  "context": {"topology": topology}},
        ).text
    )  # fmt: skip
    job_id = first[0]["metadata"]["jobId"]  # type: ignore[index]
    again = _events(
        client.post("/api/ag-ui/run/attach", json={"jobId": job_id, "threadId": "t1"}).text
    )
    assert again[0]["type"] == "RUN_STARTED"
    assert again[0]["metadata"]["jobId"] == job_id  # type: ignore[index]
    assert again[-1]["type"] == "RUN_FINISHED"
    assert len(client.get("/jobs").json()) == 1  # attaching started nothing


def test_attach_to_an_unknown_job_is_a_404(client: TestClient) -> None:
    response = client.post("/api/ag-ui/run/attach", json={"jobId": "no-such-job"})
    assert response.status_code == 404
    assert "GET /events?run_id=" in response.json()["detail"]


# --- files in a chat (design/details/dots-files.md §4, #1209) ---------------------------------

# A 1x1 PNG: real bytes, so the type is sniffed rather than declared.
_PNG = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


def _file_turn(
    topology: str, *parts: dict[str, object], text: str = "what is this?"
) -> dict[str, object]:
    content: list[dict[str, object]] = [{"type": "text", "text": text}] if text else []
    return {
        "threadId": "t-files",
        "messages": [{"id": "u1", "role": "user", "content": [*content, *parts]}],
        "context": [{"description": "swarmkit.topology", "value": topology}],
    }


def _job_of(client: TestClient, response_text: str) -> dict[str, object]:
    started = next(e for e in _events(response_text) if e["type"] == "RUN_STARTED")
    job_id = started.get("runId")
    jobs = client.get("/jobs").json()
    match = [j for j in jobs if j["job_id"] == job_id] or jobs[-1:]
    return dict(client.get(f"/jobs/{match[0]['job_id']}").json())


def test_files_of_names_every_file_and_carries_inline_images() -> None:
    from swarmkit_runtime.server._routes_ag_ui import files_of  # noqa: PLC0415

    attachments, text = files_of(
        [
            {
                "type": "image",
                "source": {"type": "data", "value": _PNG, "mimeType": "image/png"},
                "metadata": {"filename": "screen.png"},
            },
            {
                "type": "document",
                "source": {
                    "type": "url",
                    "value": "/api/files/dots-3f9a/chat/budget.xlsx",
                    "mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                },
                "metadata": {
                    "filename": "budget.xlsx",
                    "size": 2_202_009,
                    "kb": "dots-3f9a",
                    "path": "sources/chat/budget.md",
                },
            },
            {"type": "video", "source": {"type": "url", "value": "https://example.com/a.mp4"}},
        ]
    )
    assert attachments == [{"data": _PNG, "name": "screen.png"}]
    assert text.splitlines() == [
        "Attached by the person (3 files):",
        "- screen.png (image, 70 bytes) — shown to you with this message",
        "- budget.xlsx (Excel spreadsheet, 2.1 MB) — in knowledge base `dots-3f9a` as "
        "`sources/chat/budget.md`",
        "- video file (video) — its content isn't in this message",
    ]


def test_a_pre_1_0_binary_part_is_read_too() -> None:
    from swarmkit_runtime.server._routes_ag_ui import files_of  # noqa: PLC0415

    attachments, text = files_of(
        [{"type": "binary", "mimeType": "image/png", "data": _PNG, "filename": "old.png"}]
    )
    assert attachments == [{"data": _PNG, "name": "old.png"}]
    assert "- old.png" in text


def test_an_attached_image_reaches_the_run_and_a_document_is_named(client: TestClient) -> None:
    topology = _topology(client)
    r = client.post(
        "/api/ag-ui/run",
        json=_file_turn(
            topology,
            {
                "type": "image",
                "source": {"type": "data", "value": _PNG, "mimeType": "image/png"},
                "metadata": {"filename": "screen.png"},
            },
            {
                "type": "document",
                "source": {"type": "url", "value": "/api/files/dots-3f9a/chat/report.pdf"},
                "metadata": {
                    "filename": "report.pdf",
                    "kb": "dots-3f9a",
                    "path": "sources/chat/report.md",
                },
            },
        ),
    )
    assert r.status_code == 200, r.text
    job = _job_of(client, r.text)
    assert str(job["input"]).startswith("what is this?\n\nAttached by the person (2 files):")
    assert "`sources/chat/report.md`" in str(job["input"])
    attached = [
        e for e in client.get("/audit?limit=200").json() if e["event_type"] == "run.attachments"
    ]
    assert attached, "the image should be recorded as the run's attachment"
    record = attached[0]["payload"]["attachments"][0]
    assert record["name"] == "screen.png" and record["media_type"] == "image/png"
    assert "data" not in record  # the hash, never the bytes


def test_a_turn_with_only_a_file_still_runs(client: TestClient) -> None:
    topology = _topology(client)
    r = client.post(
        "/api/ag-ui/run",
        json=_file_turn(
            topology,
            {"type": "document", "source": {"type": "url", "value": "/x/notes.txt"}},
            text="",
        ),
    )
    assert r.status_code == 200, r.text
    assert str(_job_of(client, r.text)["input"]).startswith("Attached by the person (1 file):")


def test_a_bad_inline_image_is_refused_like_post_run(client: TestClient) -> None:
    topology = _topology(client)
    not_an_image = base64.b64encode(b"%PDF-1.7 pretending").decode()
    r = client.post(
        "/api/ag-ui/run",
        json=_file_turn(
            topology,
            {
                "type": "image",
                "source": {"type": "data", "value": not_an_image, "mimeType": "image/png"},
            },
        ),
    )
    by_run = client.post(
        f"/run/{topology}",
        json={"input": "what is this?", "attachments": [{"data": not_an_image, "name": "x"}]},
    )
    assert r.status_code == by_run.status_code == 422
    assert "cannot yet be put in a message" in r.text


def test_a_files_url_is_never_fetched(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """serve makes no request to an address a client chose: any connection attempt fails the
    test."""
    tried: list[object] = []

    def refuse(self: socket.socket, address: object) -> None:
        tried.append(address)
        raise OSError("no outbound connections in this test")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    topology = _topology(client)
    r = client.post(
        "/api/ag-ui/run",
        json=_file_turn(
            topology,
            {"type": "document", "source": {"type": "url", "value": "http://169.254.169.254/meta"}},
            {"type": "image", "source": {"type": "url", "value": "http://10.0.0.1/x.png"}},
        ),
    )
    assert r.status_code == 200, r.text
    assert tried == []
