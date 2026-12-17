"""`swarmkit review approve|reject --comment` stores the comment, so the agent learns why.

#1161: reject used to drop it.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from swarmkit_runtime.cli import app
from swarmkit_runtime.review import FileReviewQueue, ReviewItem
from typer.testing import CliRunner


def _pending(root: Path, item_id: str) -> FileReviewQueue:
    queue = FileReviewQueue(root)
    queue.submit(
        ReviewItem(
            id=item_id,
            topology_id="t",
            agent_id="writer",
            skill_id="s",
            output={},
            verdict={},
            reason="wants to write",
            timestamp=datetime.now(tz=UTC),
        )
    )
    return queue


@pytest.mark.parametrize(("verb", "status"), [("approve", "approved"), ("reject", "rejected")])
def test_the_comment_is_stored_with_the_decision(tmp_path: Path, verb: str, status: str) -> None:
    queue = _pending(tmp_path, "item-1")
    result = CliRunner().invoke(
        app, ["review", verb, "item-1", str(tmp_path), "--comment", "not without a ticket"]
    )
    assert result.exit_code == 0, result.output
    assert '"not without a ticket"' in result.output
    item = queue.get("item-1")
    assert item is not None
    assert (item.status, item.comment) == (status, "not without a ticket")


def test_request_changes_stores_what_to_change(tmp_path: Path) -> None:
    """resumable-approvals.md §3: the agent is told what to change and its next call is reviewed."""
    queue = _pending(tmp_path, "item-2")
    result = CliRunner().invoke(
        app, ["review", "request-changes", "item-2", str(tmp_path), "-m", "write to drafts/"]
    )
    assert result.exit_code == 0, result.output
    item = queue.get("item-2")
    assert item is not None
    assert (item.status, item.comment) == ("changes-requested", "write to drafts/")


def test_request_changes_without_a_comment_is_refused(tmp_path: Path) -> None:
    queue = _pending(tmp_path, "item-3")
    result = CliRunner().invoke(app, ["review", "request-changes", "item-3", str(tmp_path)])
    assert result.exit_code == 2
    item = queue.get("item-3")
    assert item is not None and item.status == "pending"


@pytest.mark.parametrize(
    ("args", "status"),
    [
        (["approve"], "approved"),
        (["reject"], "rejected"),
        (["request-changes", "-m", "write to drafts/"], "changes-requested"),
    ],
)
def test_the_cli_records_who_answered(tmp_path: Path, args: list[str], status: str) -> None:
    """#1171: the answer names the person, so the agent and the audit aren't told "an operator"."""
    import getpass  # noqa: PLC0415

    queue = _pending(tmp_path, "item-9")
    verb, *rest = args
    result = CliRunner().invoke(app, ["review", verb, "item-9", str(tmp_path), *rest])
    assert result.exit_code == 0, result.output
    item = queue.get("item-9")
    assert item is not None
    assert (item.status, item.resolved_by) == (status, f"cli:{getpass.getuser()}")
