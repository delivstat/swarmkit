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
