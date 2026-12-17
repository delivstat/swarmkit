"""Tool calls and screenshots for an AG-UI stream, read from the run's audit log.

`design/details/dots-operator.md` §1. The audit log is the ordered, durable record of what a run
did, written as each event is recorded (`audit-event-journal.md`), so reading it is how AG-UI
stays a view over the same facts as `GET /events` and the Gates page, survives a reconnect (a
cursor, not memory), and needs no change to the tool loop.

Each `skill.executed` becomes one AG-UI tool call::

    TOOL_CALL_START  TOOL_CALL_ARGS  TOOL_CALL_END  TOOL_CALL_RESULT

A desktop tool's call records `desktop.<action>` just before its `skill.executed`, by the same
agent: an agent's tool calls run one at a time, so the pending desktop event of an agent belongs
to that agent's next `skill.executed` of the same skill. Its screenshots become `image` parts of
the result, each a URL to the stored PNG (never inline: a long task's stream would otherwise be
megabytes that every reconnect replays).
"""

from __future__ import annotations

import json
import logging
from typing import Any

_log = logging.getLogger(__name__)

#: Served by `GET /api/artifacts/raw/{ref}`; a client resolves it against serve's base URL.
RAW_ARTIFACT_PREFIX = "/api/artifacts/raw/"

#: Desktop events that describe one tool call (the others describe a desktop's lifecycle).
_NOT_A_CALL = frozenset({"desktop.rejected", "desktop.run_ended"})

_PAGE = 500


class ToolCallTranslator:
    """Turns a run's audit events into AG-UI tool-call events, from a cursor that only moves on."""

    def __init__(self, *, message_id: str) -> None:
        self.message_id = message_id
        self._after: tuple[str, str] | None = None
        #: agent id -> the desktop event waiting for that agent's `skill.executed`.
        self._pending_desktop: dict[str, tuple[str | None, dict[str, Any]]] = {}

    async def poll(self, store: Any, run_id: str, *, now_ms: int) -> list[dict[str, Any]]:
        """Every AG-UI event for the audit events recorded since the last poll. Never raises: a
        store that can't be read costs the stream its tool calls, not the run's text."""
        if store is None or not hasattr(store, "since_cursor"):
            return []
        out: list[dict[str, Any]] = []
        while True:
            try:
                rows = await store.since_cursor(after=self._after, run_id=run_id, limit=_PAGE)
            except Exception:
                _log.warning("could not read run %s's audit events for AG-UI", run_id)
                return out
            for row in rows:
                self._after = (row.timestamp.isoformat(), str(row.event_id))
                out.extend(self._translate(row, now_ms=now_ms))
            if len(rows) < _PAGE:
                return out

    async def skip_to_end(self, store: Any, run_id: str) -> None:
        """Move the cursor past every event recorded so far, emitting nothing: a resumed run
        streams what happens next, not what the chat already showed."""
        if store is None or not hasattr(store, "since_cursor"):
            return
        while True:
            try:
                rows = await store.since_cursor(after=self._after, run_id=run_id, limit=_PAGE)
            except Exception:
                return
            for row in rows:
                self._after = (row.timestamp.isoformat(), str(row.event_id))
            if len(rows) < _PAGE:
                return

    def _translate(self, row: Any, *, now_ms: int) -> list[dict[str, Any]]:
        event_type = str(row.event_type)
        payload = row.payload if isinstance(row.payload, dict) else {}
        agent = str(row.agent_id or "")
        skill = getattr(row, "skill_id", None)
        if event_type.startswith("desktop.") and event_type not in _NOT_A_CALL:
            self._pending_desktop[agent] = (skill, payload)
            return []
        if event_type != "skill.executed":
            return []
        call_id = f"call-{row.event_id}"
        outputs = payload.get("outputs")
        result = outputs.get("result", "") if isinstance(outputs, dict) else ""
        content: list[dict[str, Any]] = [{"type": "text", "text": str(result)}]
        waiting = self._pending_desktop.pop(agent, None)
        if waiting is not None and (waiting[0] is None or waiting[0] == skill):
            content.extend(_image_parts(waiting[1]))
        base = {"timestamp": now_ms, "toolCallId": call_id}
        return [
            {
                "type": "TOOL_CALL_START",
                **base,
                "toolCallName": str(skill or "tool"),
                "parentMessageId": self.message_id,
            },
            {"type": "TOOL_CALL_ARGS", **base, "delta": json.dumps(payload.get("inputs") or {})},
            {"type": "TOOL_CALL_END", **base},
            {
                "type": "TOOL_CALL_RESULT",
                **base,
                "messageId": f"result-{row.event_id}",
                "role": "tool",
                "content": content,
            },
        ]


def _image_parts(desktop: dict[str, Any]) -> list[dict[str, Any]]:
    """An AG-UI `image` part per stored screenshot of one desktop action. A screenshot the store
    couldn't keep (`ref` None) has nothing to point at, so it's left out; the audit has its hash."""
    parts = []
    for shot in desktop.get("screenshots") or []:
        if not isinstance(shot, dict) or not shot.get("ref"):
            continue
        parts.append(
            {
                "type": "image",
                "source": {
                    "type": "url",
                    "value": f"{RAW_ARTIFACT_PREFIX}{shot['ref']}",
                    "mimeType": str(shot.get("media_type") or "image/png"),
                },
                # No nulls: AG-UI clients refuse an optional field sent as null.
                "metadata": {
                    k: v
                    for k, v in (
                        ("sha256", shot.get("sha256")),
                        ("desktopId", desktop.get("desktop_id")),
                        ("action", desktop.get("action")),
                    )
                    if v
                },
            }
        )
    return parts
