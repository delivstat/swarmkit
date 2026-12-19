"""A call whose account nobody has connected asks a person to connect it, then goes on.

Design: design/details/connect-in-chat.md §1. What matters, end to end:

- a missing token parks the run on a `connect` item instead of failing the call;
- connected (a token now exists) resumes at that call and makes it; declined doesn't, and the agent
  is told in fixed words not to ask again;
- a sign-in finished while the call waits inline is the answer, with nobody answering the item;
- a connect answer is never taken as approval of a `strict` call;
- AG-UI shows it as a `connect` interrupt carrying no secret, and "connected" is checked against
  the token store rather than trusted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from swarmkit_runtime.credentials import CredentialError, NotConnected
from swarmkit_runtime.credentials._service import has_token
from swarmkit_runtime.langgraph_compiler._parked import ToolApprovalDeferredError
from swarmkit_runtime.mcp._approvals import (
    ApprovalPending,
    ConnectRequest,
    ToolCallRequest,
    ask_a_person,
    ask_to_connect,
    connect_answer_text,
    parking_enabled,
    resumed_answer,
)
from swarmkit_runtime.review import FileReviewQueue, ReviewItem
from swarmkit_runtime.server._ag_ui_interrupts import (
    ResumeEntry,
    ResumeRefused,
    pending_interrupts,
    plan_answers,
)
from swarmkit_runtime.server._routes_review import _check_connect_answer
from test_resumable_approvals import (
    _approver,
    _calls,
    _Manager,
    _results_seen,
    _runtime,
    _Scripted,
)


class _Store:
    def __init__(self) -> None:
        self.tokens: set[tuple[str, str]] = set()

    def metadata(self, name: str, owner: str) -> dict[str, Any] | None:
        return {"expires_at": None} if (name, owner) in self.tokens else None

    def list_metadata(self) -> list[Any]:
        return [SimpleNamespace(credential_id=n, owner=o) for n, o in sorted(self.tokens)]


class _Credentials:
    def __init__(self, store: _Store) -> None:
        self.token_store = store

    def entry(self, name: str) -> dict[str, Any]:
        return {"source": "oauth", "label": "Gmail"}


class _Unconnected(_Manager):
    """`write_file` needs the `gmail` account; until it has a token the call can't be made."""

    def __init__(self) -> None:
        super().__init__()
        self.store = _Store()
        self._credential_service = _Credentials(self.store)
        self.schemas_cached = 0

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return "open"

    async def _cache_tool_schemas(self, server_id: str) -> None:
        self.schemas_cached += 1

    async def call_tool(self, server_id: str, tool_name: str, arguments: dict[str, Any]) -> Any:
        if tool_name == "write_file" and ("gmail", "local") not in self.store.tokens:
            raise NotConnected(
                "credential 'gmail' has no stored token",
                credential="gmail",
                owner="local",
                endpoint="https://mail.example/mcp",
            )
        return await super().call_tool(server_id, tool_name, arguments)


def _connect_runtime(
    tmp_path: Path, model: _Scripted, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, _Unconnected, Path]:
    rt, _plain, ws = _runtime(tmp_path, model, monkeypatch)
    manager = _Unconnected()
    rt._mcp_manager = manager
    return rt, manager, ws


async def _park(rt: Any, ws: Path) -> ReviewItem:
    with pytest.raises(ToolApprovalDeferredError) as parked:
        await rt.run("files", "Write it", thread_id="run-1")
    item = FileReviewQueue(ws).get(parked.value.review_id)
    assert item is not None and item.status == "pending"
    return item


def test_not_connected_is_a_credential_error() -> None:
    # Every caller that handles a CredentialError today keeps working unchanged.
    assert issubclass(NotConnected, CredentialError)


@pytest.mark.asyncio
async def test_a_missing_token_parks_on_a_connect_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _connect_runtime(tmp_path, model, monkeypatch)

    item = await _park(rt, ws)

    assert item.id.startswith("connect-")
    out = item.output
    assert out["kind"] == "connect"
    assert (out["credential"], out["owner"], out["label"]) == ("gmail", "local", "Gmail")
    assert out["endpoint"] == "https://mail.example/mcp"
    assert out["run_id"] == "run-1" and out["tool"] == "write_file"
    assert "Gmail isn't connected" in item.reason
    assert manager.calls == []


@pytest.mark.asyncio
async def test_connected_resumes_and_makes_the_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _connect_runtime(tmp_path, model, monkeypatch)
    item = await _park(rt, ws)

    manager.store.tokens.add(("gmail", "local"))  # the sign-in landed
    FileReviewQueue(ws).resolve(item.id, "approved")
    await rt.resume("files", "run-1")

    assert [c[0] for c in manager.calls] == ["write_file"]
    (seen,) = _results_seen(model.requests[-1])
    assert "write_file ok" in seen
    assert len(model.requests) == 2  # the turn that parked wasn't asked for again


@pytest.mark.asyncio
async def test_declined_does_not_run_and_says_not_to_ask_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, manager, ws = _connect_runtime(tmp_path, model, monkeypatch)
    item = await _park(rt, ws)

    FileReviewQueue(ws).resolve(item.id, "rejected", "declined from the chat")
    await rt.resume("files", "run-1")

    assert manager.calls == []
    (seen,) = _results_seen(model.requests[-1])
    assert "chose not to connect Gmail" in seen
    assert "don't ask for it again in this run" in seen
    assert "rejected this call" not in seen  # not an approval's words


def _request() -> ConnectRequest:
    return ConnectRequest(
        call=ToolCallRequest(agent_id="a", server_id="mail", tool_name="search", run_id="r"),
        credential="gmail",
        owner="local",
        endpoint="https://mail.example/mcp",
        label="Gmail",
    )


@pytest.mark.asyncio
async def test_a_sign_in_while_waiting_inline_is_the_answer(tmp_path: Path) -> None:
    approvals, queue = _approver(tmp_path, inline_wait_seconds=30)
    polls = {"n": 0}

    def connected_now() -> bool:
        polls["n"] += 1
        return polls["n"] >= 3  # signed in in the popup a few seconds later

    with parking_enabled():
        connected, reason = await approvals.request_connect(
            _request(), None, connected_now=connected_now, unavailable="no token"
        )

    assert connected and reason == "Gmail is now connected."
    (item,) = queue.list_all()
    assert item.status == "approved" and item.comment == "signed in"


@pytest.mark.asyncio
async def test_unanswered_parks_or_fails_as_before(tmp_path: Path) -> None:
    approvals, _queue = _approver(tmp_path, inline_wait_seconds=5)
    with parking_enabled(), pytest.raises(ApprovalPending):
        await approvals.request_connect(
            _request(), None, connected_now=lambda: False, unavailable="no token"
        )
    # Where parking isn't allowed (an MCP front door), it fails with the old message included.
    connected, reason = await approvals.request_connect(
        _request(), None, connected_now=lambda: False, unavailable="no token"
    )
    assert not connected and reason.endswith("(no token)")


@pytest.mark.asyncio
async def test_with_nobody_to_ask_the_call_fails_as_before() -> None:
    connected, reason = await ask_to_connect(
        None, None, _request(), connected_now=lambda: False, unavailable="no stored token"
    )
    assert (connected, reason) == (False, "no stored token")


def _connect_item(status: str = "approved") -> ReviewItem:
    return ReviewItem(
        id="connect-1",
        topology_id="t",
        agent_id="a",
        skill_id="s",
        output={"provider": "mcp", "kind": "connect", "tool": "write_file", "label": "Gmail"},
        verdict={},
        reason="Gmail isn't connected.",
        timestamp=datetime.now(tz=UTC),
        status=status,  # type: ignore[arg-type]
    )


@pytest.mark.asyncio
async def test_a_connect_answer_is_never_an_approval(tmp_path: Path) -> None:
    # A connected account says nothing about whether a strict call may run: it's asked as usual.
    approvals, queue = _approver(tmp_path, inline_wait_seconds=0, park=False)
    call = ToolCallRequest(agent_id="a", server_id="fs", tool_name="write_file", run_id="r")
    with resumed_answer(_connect_item()):
        granted, _reason = await ask_a_person(approvals, None, call, scope="mcp")
    assert not granted
    assert len(queue.list_all()) == 1  # a fresh approval item was put in the inbox


@pytest.mark.parametrize(
    ("status", "connected", "words"),
    [
        ("approved", True, "Gmail is now connected."),
        ("rejected", False, "chose not to connect Gmail"),
        ("pending", False, "no one connected it in time"),
    ],
)
def test_each_connect_answer_has_fixed_words(status: str, connected: bool, words: str) -> None:
    got, text = connect_answer_text(_connect_item(status), "Gmail")
    assert got is connected and words in text


@pytest.mark.asyncio
async def test_ag_ui_shows_a_connect_interrupt_without_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Scripted(_calls("write-file"))
    rt, _manager, ws = _connect_runtime(tmp_path, model, monkeypatch)
    item = await _park(rt, ws)

    (interrupt,) = pending_interrupts(ws, "run-1")
    assert interrupt["id"] == item.id and interrupt["reason"] == "connect"
    meta = interrupt["metadata"]
    assert meta["credential"] == "gmail" and meta["label"] == "Gmail"
    assert meta["endpoint"] == "https://mail.example/mcp" and meta["kind"] == "oauth"
    assert "arguments" not in meta and "owner" not in meta
    assert interrupt["responseSchema"]["properties"]["action"]["enum"] == ["connected", "declined"]

    _job, planned = plan_answers(
        ws, [ResumeEntry(interruptId=item.id, status="resolved", payload={"action": "declined"})]
    )
    assert [(a, c) for _i, a, c in planned] == [("reject", "declined from the chat")]
    with pytest.raises(ResumeRefused) as bad:
        plan_answers(
            ws,
            [ResumeEntry(interruptId=item.id, status="resolved", payload={"action": "approve"})],
        )
    assert bad.value.status == 422


def _request_for(store: _Store) -> Any:
    runtime = SimpleNamespace(_credential_service=_Credentials(store))
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(runtime=runtime)))


def test_connected_is_checked_against_the_token_store() -> None:
    item = _connect_item("pending")
    item.output.update({"credential": "gmail", "owner": "local"})
    store = _Store()
    with pytest.raises(HTTPException) as early:
        _check_connect_answer(_request_for(store), item, "approve")
    assert early.value.status_code == 409 and "sign in first" in str(early.value.detail)
    _check_connect_answer(_request_for(store), item, "reject")  # declining always works
    store.tokens.add(("gmail", "local"))
    _check_connect_answer(_request_for(store), item, "approve")
    with pytest.raises(HTTPException) as changes:
        _check_connect_answer(_request_for(store), item, "request_changes")
    assert changes.value.status_code == 422


def test_with_no_owner_named_whoever_signs_in_counts() -> None:
    store = _Store()
    assert not has_token(store, "gmail", "")
    store.tokens.add(("gmail", "alice@example.com"))
    assert has_token(store, "gmail", "")
    assert not has_token(store, "gmail", "bob@example.com")


class _ReadonlyUnconnected(_Unconnected):
    """Like the real client: a server nobody connected couldn't list its tools, so their effects
    are unknown until it's connected, and a `readonly` server denies a tool of unknown effects."""

    def __init__(self) -> None:
        super().__init__()
        self.tools_known = False

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return "readonly"

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return "read" if self.tools_known else "unknown"

    async def missing_connection(self, server_id: str) -> Exception | None:
        if ("gmail", "local") not in self.store.tokens:
            return NotConnected("no token", credential="gmail", owner="local")
        await self.learn_tools(server_id)
        return None

    async def learn_tools(self, server_id: str) -> None:
        self.tools_known = True


@pytest.mark.asyncio
async def test_a_readonly_server_asks_to_connect_before_judging_its_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Without connecting first, readonly would deny the call (effects unknown) and nobody would
    # ever be asked to connect: the reference Dot workspace's Gmail is readonly.
    model = _Scripted(_calls("write-file"))
    rt, _plain, ws = _runtime(tmp_path, model, monkeypatch)
    manager = _ReadonlyUnconnected()
    rt._mcp_manager = manager
    item = await _park(rt, ws)
    assert item.output["kind"] == "connect" and manager.calls == []

    manager.store.tokens.add(("gmail", "local"))
    FileReviewQueue(ws).resolve(item.id, "approved")
    await rt.resume("files", "run-1")

    assert manager.tools_known  # learned before the permission check, so it saw "read"
    assert [c[0] for c in manager.calls] == ["write_file"]
