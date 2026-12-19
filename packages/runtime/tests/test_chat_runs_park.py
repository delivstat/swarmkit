"""A run started from a chat parks at once (#1238).

Its person can only answer once it parks: that is when the chat is sent its card. So the workspace's
inline wait would only leave them looking at nothing for a minute. Elsewhere (the CLI, a trigger,
a run someone answers on the Gates page) the wait is unchanged.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from swarmkit_runtime._run_scope import reset_current_labels, set_current_labels
from swarmkit_runtime.mcp._approvals import (
    CHAT_LABEL,
    InboxToolApprovals,
    RunApprovals,
    reset_run_approvals,
    set_run_approvals,
)
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.server import create_app
from test_ag_ui_interrupts import _events, _Scripted, _workspace


def _wait_and_park(
    tmp_path: Path,
    *,
    labels: dict[str, str],
    run: RunApprovals,
    approver_wait: float | None = None,
) -> tuple[float, bool]:
    approver = InboxToolApprovals(FileReviewQueue(tmp_path), inline_wait_seconds=approver_wait)
    run_token = set_run_approvals(run)
    label_token = set_current_labels(labels)
    try:
        return approver._wait_and_park()
    finally:
        reset_current_labels(label_token)
        reset_run_approvals(run_token)


CHAT = {CHAT_LABEL: "dots:default"}


def test_a_chat_run_parks_at_once(tmp_path: Path) -> None:
    assert _wait_and_park(tmp_path, labels=CHAT, run=RunApprovals(inline_wait_seconds=60)) == (
        0.0,
        True,
    )


def test_any_other_run_keeps_the_workspace_wait(tmp_path: Path) -> None:
    run = RunApprovals(inline_wait_seconds=60)
    assert _wait_and_park(tmp_path, labels={"team": "ops"}, run=run) == (60, True)


def test_a_chat_run_that_cannot_park_still_waits_in_place(tmp_path: Path) -> None:
    # Parking off (or no checkpointer): the wait is the only chance anyone has to answer.
    run = RunApprovals(inline_wait_seconds=60, park=False)
    assert _wait_and_park(tmp_path, labels=CHAT, run=run) == (60, False)


def test_an_approver_given_its_own_wait_keeps_it(tmp_path: Path) -> None:
    run = RunApprovals(inline_wait_seconds=60)
    assert _wait_and_park(tmp_path, labels=CHAT, run=run, approver_wait=5) == (5, True)


@pytest.fixture
def served_with_default_wait(tmp_path: Path) -> Any:
    _workspace(tmp_path)
    manifest = tmp_path / "workspace.yaml"
    text = manifest.read_text(encoding="utf-8")
    assert "approvals: {inline_wait_seconds: 0}\n" in text
    manifest.write_text(text.replace("approvals: {inline_wait_seconds: 0}\n", ""), "utf-8")
    with TestClient(create_app(tmp_path)) as client:
        model = _Scripted()
        registry = client.app.state.runtime._provider_registry  # type: ignore[attr-defined]
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model
        yield client


def test_the_chat_gets_its_card_without_waiting_out_the_default(
    served_with_default_wait: TestClient,
) -> None:
    # No `approvals:` block, so the workspace's wait is the 60 s default.
    body = {"threadId": "chat", "messages": [{"role": "user", "content": "go"}],
            "context": {"topology": "notes"}}  # fmt: skip
    started = time.monotonic()
    events = _events(served_with_default_wait.post("/api/ag-ui/run", json=body).text)
    took = time.monotonic() - started
    assert events[-1]["outcome"]["type"] == "interrupt"
    assert took < 30, f"the card took {took:.0f} s"
