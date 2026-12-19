"""AG-UI interrupts for runs parked on a person's approval, and the answers that resume them.

`design/details/dots-operator.md` §2. A run that parks on `strict` calls ends its stream with
AG-UI's own interrupt outcome, one interrupt per pending review item of the job. A client answers
with a new run whose `resume` entries name those interrupts (AG-UI: "resuming means starting a new
run whose resume entries answer these interrupts"). The answer goes through `answer_review_item`,
the function the review routes use, so a chat can't answer differently from the CLI or the Gates
page.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from swarmkit_runtime.mcp._approvals import is_add_item, is_connect_item
from swarmkit_runtime.review import FileReviewQueue, ReviewItem

from ._routes_review import _TOOL_PROVIDERS, ReviewAction

#: The answers an interrupt accepts. A client can build its buttons from this, so a later kind of
#: interrupt with other answers needs no new client code.
RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["action"],
    "properties": {
        "action": {"enum": ["approve", "reject", "request_changes"]},
        "comment": {
            "type": "string",
            "description": "Required to request changes: what to change.",
        },
    },
}

#: A connect interrupt's answers (connect-in-chat.md §2): the account is now connected, or the
#: person chose not to connect it.
CONNECT_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["action"],
    "properties": {"action": {"enum": ["connected", "declined"]}},
}

#: An "add a provider" card (connect-in-chat.md §4): `added` once the bundle is in the workspace.
ADD_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["action"],
    "properties": {"action": {"enum": ["added", "declined"]}},
}

#: What a cancelled interrupt tells the agent: it's a rejection, with the reason it happened.
CANCELLED_COMMENT = "cancelled from the chat"


class ResumeEntry(BaseModel):
    """AG-UI's `ResumeEntry`: the answer to one interrupt."""

    interruptId: str
    status: Literal["resolved", "cancelled"]
    payload: Any = None


def _is_tool_call(item: ReviewItem) -> bool:
    return item.output.get("provider") in _TOOL_PROVIDERS


def pending_interrupts(workspace_root: Path, job_id: str) -> list[dict[str, Any]]:
    """One AG-UI interrupt per pending tool-call review item of this job, oldest first."""
    queue = FileReviewQueue(workspace_root)
    items = [
        item
        for item in queue.list_pending()
        if _is_tool_call(item) and str(item.output.get("run_id") or "") == job_id
    ]
    return [_interrupt(item, job_id) for item in sorted(items, key=lambda i: i.timestamp)]


def _interrupt(item: ReviewItem, job_id: str) -> dict[str, Any]:
    if is_connect_item(item):
        return _connect_interrupt(item, job_id)
    out = item.output
    arguments = _as_object(out.get("arguments"))
    metadata: dict[str, Any] = {
        "jobId": job_id,
        "agentId": item.agent_id,
        "provider": out.get("provider"),
        "server": out.get("server"),
        "tool": out.get("tool"),
        "arguments": arguments if arguments is not None else {},
    }
    if out.get("details"):
        # What the Gates page shows under "What it will run": an agent-written stack in full.
        metadata["details"] = out["details"]
    if isinstance(arguments, dict) and arguments.get("desktop_id"):
        metadata["desktopId"] = str(arguments["desktop_id"])
    return {
        "id": item.id,
        "reason": "tool_approval",
        "message": item.reason,
        "responseSchema": RESPONSE_SCHEMA,
        # No nulls: AG-UI clients refuse an optional field sent as null.
        "metadata": {k: v for k, v in metadata.items() if v is not None},
    }


def _connect_interrupt(item: ReviewItem, job_id: str) -> dict[str, Any]:
    """A call waits for an account to be connected. Everything here comes from the workspace's
    declaration and the call, never from the model's words, so a card built from it can't be
    phrased by a prompt; no token or secret is in it."""
    out = item.output
    if is_add_item(item):
        return _add_interrupt(item, job_id)
    metadata: dict[str, Any] = {
        "jobId": job_id,
        "agentId": item.agent_id,
        "server": out.get("server"),
        "tool": out.get("tool"),
        "credential": out.get("credential"),
        "label": out.get("label") or out.get("credential"),
        # What `POST /api/oauth/login` takes with the credential to start the sign-in.
        "endpoint": out.get("endpoint") or None,
        # `oauth`: a sign-in button. `stored`: a password field that posts to
        # `PUT /api/connect/{credential}/secret`, never to the run.
        "kind": out.get("via") or "oauth",
        "hint": out.get("hint") or None,
    }
    return {
        "id": item.id,
        "reason": "connect",
        "message": item.reason,
        "responseSchema": CONNECT_RESPONSE_SCHEMA,
        "metadata": {k: v for k, v in metadata.items() if v is not None},
    }


def _add_interrupt(item: ReviewItem, job_id: str) -> dict[str, Any]:
    """An agent asks to add a provider. The bundle, its server's address and permission and its
    skills come from the catalogue, never the model's words; the card shows the address in full."""
    out = item.output
    metadata: dict[str, Any] = {
        "jobId": job_id,
        "agentId": item.agent_id,
        "bundle": out.get("bundle"),
        "label": out.get("label") or out.get("bundle"),
        "endpoint": out.get("endpoint") or None,
        "permission": out.get("permission") or None,
        "skills": out.get("skills") or [],
    }
    return {
        "id": item.id,
        "reason": "add",
        "message": item.reason,
        "responseSchema": ADD_RESPONSE_SCHEMA,
        "metadata": {k: v for k, v in metadata.items() if v is not None},
    }


def _as_object(arguments: Any) -> Any:
    """The item stores arguments as shown to a reviewer: JSON text, possibly truncated. A client
    wants the object (and `desktop_id` from it), so parse it; keep the text if it isn't whole."""
    if isinstance(arguments, str):
        try:
            return json.loads(arguments)
        except json.JSONDecodeError:
            return arguments
    return arguments


class ResumeRefused(Exception):
    """A `resume` request that can't be applied; `status` is the HTTP status to answer with."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def plan_answers(
    workspace_root: Path, entries: list[ResumeEntry]
) -> tuple[str, list[tuple[ReviewItem, ReviewAction, str]]]:
    """Check every entry before answering any, so a request is applied whole or not at all.

    Returns the job they belong to and, per item, the action and comment to answer it with.
    """
    queue = FileReviewQueue(workspace_root)
    planned: list[tuple[ReviewItem, ReviewAction, str]] = []
    jobs: set[str] = set()
    for entry in entries:
        item = queue.get(entry.interruptId)
        if item is None:
            raise ResumeRefused(404, f"no interrupt {entry.interruptId!r}")
        if not _is_tool_call(item):
            raise ResumeRefused(
                409, f"{item.id} isn't a tool approval; answer it on the Gates page or the CLI"
            )
        if item.status != "pending":
            by = f" by {item.resolved_by}" if item.resolved_by else ""
            raise ResumeRefused(
                409,
                f"{item.id} was already answered ({item.status}{by}); its run continues on its "
                "own. Follow it with POST /api/ag-ui/run/attach.",
            )
        jobs.add(str(item.output.get("run_id") or ""))
        planned.append(
            (item, *(_connect_action(entry) if is_connect_item(item) else _action(entry)))
        )
    if len(jobs) != 1 or "" in jobs:
        raise ResumeRefused(409, "the interrupts must all belong to one run")
    return jobs.pop(), planned


def _action(entry: ResumeEntry) -> tuple[ReviewAction, str]:
    payload = entry.payload if isinstance(entry.payload, dict) else {}
    comment = str(payload.get("comment") or "").strip()
    if entry.status == "cancelled":
        return "reject", comment or CANCELLED_COMMENT
    action = payload.get("action")
    if action not in ("approve", "reject", "request_changes"):
        raise ResumeRefused(
            422,
            f"interrupt {entry.interruptId}: payload.action must be approve, reject or "
            f"request_changes, not {action!r}",
        )
    if action == "request_changes" and not comment:
        raise ResumeRefused(
            422, f"interrupt {entry.interruptId}: a change request needs a comment saying what"
        )
    return action, comment


def _connect_action(entry: ResumeEntry) -> tuple[ReviewAction, str]:
    """``connected`` is recorded as an approval and ``declined`` as a rejection: the inbox keeps
    its four statuses, and ``kind: connect`` says what they mean. ``connected`` is checked against
    the token store when it's recorded (``answer_review_item``), not taken on trust."""
    payload = entry.payload if isinstance(entry.payload, dict) else {}
    if entry.status == "cancelled":
        return "reject", CANCELLED_COMMENT
    action = payload.get("action")
    if action in ("connected", "added"):
        return "approve", ""
    if action == "declined":
        return "reject", "declined from the chat"
    raise ResumeRefused(
        422,
        f"interrupt {entry.interruptId}: payload.action must be connected, added or declined, not "
        f"{action!r}",
    )
