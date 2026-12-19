"""`POST /api/ag-ui/run` — AG-UI protocol surface for frontends.

See `design/details/ag-ui-protocol.md` + `docs/notes/ag-ui-integration.md`. A run streams AG-UI's
lifecycle events, its tool calls (from the audit log, with screenshots as image links), the
run's output as the assistant's message, and an interrupt when it parks for a person
(`design/details/dots-operator.md`, `connect-in-chat.md`). Progress lines ("[root] thinking...")
are `CUSTOM` events named `swarmkit.progress`, not message text (#1244).

Governance invariant: an AG-UI run and a `/run/{topology}` run produce byte-identical audit
output. We call the same `JobService.start()`; the only difference is the shape of the
response stream. Nothing bespoke runs here.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import re
import time
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from swarmkit_runtime.mcp._approvals import CHAT_LABEL
from swarmkit_runtime.review import FileReviewQueue

from ._ag_ui_interrupts import ResumeEntry, ResumeRefused, pending_interrupts, plan_answers
from ._ag_ui_tools import ToolCallTranslator
from ._helpers import _get_runtime, _topology_reachable
from ._jobs import JobStore
from ._routes_jobs import _app_state_run_deps
from ._routes_review import _resume_after_tool_answer, answer_review_item
from ._services import JobService, ServiceError

#: Error codes used in `RunError.code`. See `docs/notes/ag-ui-integration.md` §5.
ERR_INTERNAL = "internal"
#: A run that parked waiting for something outside it (a strict call's approval, a gate). Until
#: interrupts are emitted (design/details/dots-operator.md §2) the stream ends with this code and
#: the job id, so a client can continue it with `POST /jobs/{id}/resume`.
ERR_DEFERRED = "deferred"
#: A run that serve lost mid-flight (a restart); it can be resumed from its checkpoint.
ERR_INTERRUPTED = "interrupted"
#: The `CUSTOM` event carrying one progress line ("[root] thinking..."): a log for clients that
#: want one, kept out of the answer (#1244).
PROGRESS_EVENT = "swarmkit.progress"

#: Job states in which the run is still going, so the stream keeps following it. Every other
#: state ends the stream: before #1198 only `completed` and `failed` did, and a run that stopped,
#: parked for an approval or was interrupted held its client open forever.
_LIVE = frozenset({"queued", "pending", "running"})


class _Message(BaseModel):
    """One AG-UI message in `RunAgentInput.messages`. Open shape — the client picks the role
    vocabulary. v1 reads only the trailing user turn; see handoff guide §9 Gotcha 2.

    `content` is whatever the spec allows: a string, a list of content parts (a user's text and
    images; a tool result's text and screenshots), or absent (an assistant turn that only called
    tools). A client sends its whole history back, so all three arrive after the first tool call
    (#1200). Its text is the turn; its media parts are read by `files_of` (#1209)."""

    model_config = ConfigDict(extra="allow")

    role: str
    content: str | list[Any] | None = None

    def text(self) -> str:
        if isinstance(self.content, str):
            return self.content
        if isinstance(self.content, list):
            parts = [p.get("text") for p in self.content if isinstance(p, dict)]
            return "\n".join(t for t in parts if isinstance(t, str) and t)
        return ""

    def files(self) -> list[dict[str, Any]]:
        """The message's media parts: `image`, `audio`, `video`, `document` (and the pre-1.0
        `binary`). Read by :func:`files_of`."""
        if not isinstance(self.content, list):
            return []
        return [p for p in self.content if isinstance(p, dict) and p.get("type") in _FILE_PARTS]


_FILE_PARTS = frozenset({"image", "audio", "video", "document", "binary"})

_KINDS = {
    "application/pdf": "PDF",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "Word document",
    "application/msword": "Word document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "Excel spreadsheet",
    "application/vnd.ms-excel": "Excel spreadsheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "PowerPoint",
    "application/vnd.ms-powerpoint": "PowerPoint",
    "text/csv": "CSV",
    "text/plain": "text",
    "text/markdown": "Markdown",
    "text/html": "HTML",
}


def _size_text(size: int) -> str:
    for unit, step in (("GB", 1 << 30), ("MB", 1 << 20), ("KB", 1 << 10)):
        if size >= step:
            return f"{size / step:.1f} {unit}"
    return f"{size} bytes"


def files_of(parts: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], str]:
    """A user turn's file parts (design/details/dots-files.md §4), as what the run gets:

    - an `image` carried inline becomes a run attachment, resolved by the same function as
      `POST /run` (type sniffed from the bytes, size-capped), so the model sees it;
    - every file, including those images, gets a line in the run's input: its name, kind and size,
      and where it can be read when the client said so (`metadata.kb` and `metadata.path`, a
      knowledge base and page).

    A URL is never fetched: serve makes no request to an address a client chose. A file nothing
    here can read is still named, so the agent says it can't open it instead of answering as if
    nothing was attached."""
    attachments: list[dict[str, Any]] = []
    lines: list[str] = []
    for part in parts:
        given = part.get("source")
        source: dict[str, Any] = given if isinstance(given, dict) else {}
        if part.get("type") == "binary":  # AG-UI before 1.0: the source's fields on the part
            data, url = part.get("data"), part.get("url")
            source = (
                {"type": "data", "value": data, "mimeType": part.get("mimeType")}
                if data
                else {"type": "url", "value": url, "mimeType": part.get("mimeType")}
            )
        given_meta = part.get("metadata")
        meta: dict[str, Any] = given_meta if isinstance(given_meta, dict) else {}
        name = str(meta.get("filename") or part.get("filename") or f"{part.get('type')} file")
        mime = str(source.get("mimeType") or meta.get("mimeType") or "")
        size = meta.get("size")
        inline = source.get("type") == "data" and isinstance(source.get("value"), str)
        if inline:
            value = source["value"]
            size = len(value) * 3 // 4 - value.count("=", len(value) - 2)
        image = part.get("type") == "image" or mime.startswith("image/")
        if inline and image:
            attachments.append({"data": source["value"], "name": name})
        family = mime.split("/", maxsplit=1)[0] if "/" in mime else str(part.get("type"))
        kind = _KINDS.get(mime) or family
        facts = ", ".join(x for x in (kind, _size_text(size) if isinstance(size, int) else "") if x)
        line = f"- {name} ({facts})" if facts else f"- {name}"
        if meta.get("kb") and meta.get("path"):
            line += f" — in knowledge base `{meta['kb']}` as `{meta['path']}`"
        elif inline and image:
            line += " — shown to you with this message"
        else:
            line += " — its content isn't in this message"
        lines.append(line)
    if not lines:
        return attachments, ""
    count = "1 file" if len(lines) == 1 else f"{len(lines)} files"
    return attachments, f"Attached by the person ({count}):\n" + "\n".join(lines)


class RunAgentInput(BaseModel):
    """AG-UI's canonical input to a run. SwarmKit extension: `context.topology` names the
    topology to execute. See `design/details/ag-ui-protocol.md` §Endpoint shape."""

    threadId: str | None = None
    runId: str | None = None
    messages: list[_Message] = Field(default_factory=list)
    tools: list[dict[str, Any]] = Field(default_factory=list)
    #: The spec's list of `{description, value}` entries, or the dict older callers (and dots
    #: before 0.2) send. Read through `context_value`.
    context: dict[str, Any] | list[Any] = Field(default_factory=dict)
    #: AG-UI's answers to a parked run's interrupts. When present, the request continues that run
    #: instead of starting one (dots-operator.md §2).
    resume: list[ResumeEntry] | None = None
    state: dict[str, Any] = Field(default_factory=dict)


#: The context entries SwarmKit reads, by the spec's `description`; a dict uses the bare key.
CONTEXT_PREFIX = "swarmkit."


def context_value(context: dict[str, Any] | list[Any], key: str) -> str:
    """`context.<key>` from a dict, or the entry described `swarmkit.<key>` (or just `<key>`)
    from the spec's list. Empty when absent."""
    if isinstance(context, dict):
        return str(context.get(key, "") or "").strip()
    for entry in context:
        if not isinstance(entry, dict):
            continue
        if entry.get("description") in (f"{CONTEXT_PREFIX}{key}", key):
            return str(entry.get("value", "") or "").strip()
    return ""


#: Context entries the route reads itself; every other one is the run's context (dots-files.md §5).
_ROUTE_CONTEXT = frozenset({"topology", "correlation_id"})
_CONTEXT_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_CONTEXT_VALUE_MAX = 256


def run_context_labels(context: dict[str, Any] | list[Any]) -> dict[str, str]:
    """The run's context as labels, `context.<key>`: what a run-scoped MCP server's endpoint reads
    as `{run.context.<key>}`. Short string values with lowercase keys only; anything else is not
    something an endpoint should be built from, and is left out."""
    if isinstance(context, dict):
        pairs = list(context.items())
    else:
        pairs = []
        for entry in context:
            if isinstance(entry, dict) and isinstance(entry.get("description"), str):
                key = entry["description"].removeprefix(CONTEXT_PREFIX)
                pairs.append((key, entry.get("value")))
    out: dict[str, str] = {}
    for key, value in pairs:
        if key in _ROUTE_CONTEXT or not isinstance(key, str) or not _CONTEXT_KEY.match(key):
            continue
        if isinstance(value, str) and 0 < len(value) <= _CONTEXT_VALUE_MAX:
            out[f"context.{key}"] = value
    return out


def _now_ms() -> int:
    return int(time.time() * 1000)


def _ulid_like() -> str:
    """ULID-shaped id without the dependency — monotonic prefix + random suffix is enough for a
    thread/run identifier."""
    return f"{_now_ms():x}-{uuid.uuid4().hex[:12]}"


def _event(payload: dict[str, Any]) -> str:
    """Serialize one AG-UI event into an SSE `data:` frame."""
    return f"data: {json.dumps(payload)}\n\n"


def _register_ag_ui_routes(app: FastAPI, job_store: JobStore) -> None:
    jobs = JobService(job_store)

    @app.post("/api/ag-ui/run")
    async def ag_ui_run(body: RunAgentInput, request: Request) -> StreamingResponse:
        """Run a topology, streaming AG-UI events over SSE.

        Topology is picked from `context.topology` (AG-UI's `context` is open-key, so this is a
        namespaced extension — no protocol departure). The stream carries the run's lifecycle, its
        tool calls, its output as the assistant's message (or one sentence on why there's none),
        and an interrupt when it parks for a person. Progress lines are `CUSTOM` events named
        `swarmkit.progress`, for clients that want a log.
        """
        if body.resume:
            return await _continue_from_chat(body, request, job_store)
        topology_name = context_value(body.context, "topology")
        if not topology_name:
            raise HTTPException(
                400,
                "context.topology is required: a context entry described 'swarmkit.topology' "
                "(or, in a dict, the key 'topology')",
            )

        rt = _get_runtime(request)
        if not _topology_reachable(rt, topology_name):
            raise HTTPException(404, f"topology_not_found: {topology_name}")

        thread_id = (body.threadId or _ulid_like()).strip() or _ulid_like()
        # v1 reads only the trailing user turn; the rest is logged but not forwarded. See the
        # handoff guide's Gotcha 2 for the rationale.
        # The trailing user turn, even one that is only files.
        turn = next(
            (m for m in reversed(body.messages) if m.role == "user" and (m.text() or m.files())),
            None,
        )
        last_user = turn.text() if turn else ""
        attachments, attached = files_of(turn.files()) if turn else ([], "")
        if attached:
            last_user = f"{last_user}\n\n{attached}" if last_user else attached

        canary, store, cfg, semaphore = _app_state_run_deps(request)

        # Correlation id defaults to the AG-UI thread_id (one group per chat thread).
        # The caller MAY override via context.correlation_id when the chat happens inside
        # a scope broader than one thread — e.g. a Space in the dots app, where every
        # Dot the user chats with inside the Space should group under one id. See
        # design/details/spaces-pattern.md.
        caller_corr = context_value(body.context, "correlation_id")
        correlation_id = caller_corr or thread_id
        labels = {CHAT_LABEL: thread_id, **run_context_labels(body.context)}
        if caller_corr:
            labels["ag_ui.correlation_source"] = "context"
        try:
            job = await jobs.start(
                rt=rt,
                canary=canary,
                store=store,
                cfg=cfg,
                semaphore=semaphore,
                topology_name=topology_name,
                user_input=last_user,
                max_steps=10,
                correlation_id=correlation_id,
                labels=labels,
                parent_job_id=None,
                attachments=attachments,
                enqueue_only=getattr(request.app.state, "enqueue_only", False),
                queue_max_depth=getattr(request.app.state, "queue_max_depth", 0),
            )
        except ServiceError as exc:
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc

        run_id = (body.runId or job.id).strip() or job.id
        return _sse(
            _translate(
                job,
                thread_id=thread_id,
                run_id=run_id,
                audit=_audit_store(rt),
                workspace_root=rt._workspace_root,
            )
        )

    @app.post("/api/ag-ui/run/attach")
    async def ag_ui_attach(body: AttachInput, request: Request) -> StreamingResponse:
        """Stream a job that is already running, or finished, as `/api/ag-ui/run` streams a new
        one: `RUN_STARTED`, its tool calls replayed from the audit log, then the job followed to
        its end. A SwarmKit extension (AG-UI has no reattach) for a chat whose tab closed mid-task
        or while an approval waits (dots-operator.md §4).

        By job id, never by `threadId`: `/run` starts a new job on every message, and a client
        reuses one thread for a whole conversation, so attaching by thread would turn the next
        message into a replay of the last run.
        """
        job = await job_store.get(body.jobId)
        if job is None:
            raise HTTPException(
                404,
                f"no job {body.jobId!r} in this serve process. A job run by a worker, or before "
                "serve restarted, can't be attached; read it with GET /events?run_id=<job id>.",
            )
        rt = _get_runtime(request)
        thread_id = (body.threadId or _ulid_like()).strip() or _ulid_like()
        run_id = (body.runId or job.id).strip() or job.id
        return _sse(
            _translate(
                job,
                thread_id=thread_id,
                run_id=run_id,
                audit=_audit_store(rt),
                workspace_root=rt._workspace_root,
            )
        )

    @app.get("/api/artifacts/raw/{ref:path}")
    async def raw_artifact(ref: str, request: Request) -> Response:
        """An artifact's bytes with its media type, so an `<img src>` can show a screenshot.

        `GET /artifacts/{ref}` returns JSON with the content as text (base64 for an image), which
        a browser can't display. Same store, same lookup, same auth; only the encoding differs.
        """
        store = getattr(request.app.state, "artifact_store", None)
        if store is None:
            raise HTTPException(status_code=503, detail="no artifact store is configured")
        content = store.get(ref)
        if content is None:
            raise HTTPException(status_code=404, detail=f"No artifact at {ref!r}")
        media_type = _IMAGE_TYPES.get(ref.rsplit(".", 1)[-1].lower()) if "." in ref else None
        if media_type is None:
            return Response(content, media_type="text/plain; charset=utf-8")
        try:
            data = base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(500, f"artifact {ref!r} isn't a stored image") from exc
        return Response(
            data, media_type=media_type, headers={"Cache-Control": "private, max-age=3600"}
        )


async def _continue_from_chat(
    body: RunAgentInput, request: Request, job_store: JobStore
) -> StreamingResponse:
    """A `/run` carrying `resume`: answer the interrupts, continue the parked run, stream it.

    Every entry is checked before any is answered, so a request applies whole or not at all. Each
    is answered through `answer_review_item`, as the review routes answer, and the run is resumed
    once, after the last. The stream then starts where the chat left off.
    """
    rt = _get_runtime(request)
    root = rt._workspace_root
    try:
        job_id, planned = plan_answers(root, body.resume or [])
    except ResumeRefused as refused:
        raise HTTPException(refused.status, str(refused)) from refused
    job = await job_store.get(job_id)
    if job is None:
        raise HTTPException(
            404, f"the run these interrupts belong to (job {job_id}) isn't in this serve process"
        )
    audit = _audit_store(rt)
    tools = ToolCallTranslator(message_id="")
    await tools.skip_to_end(audit, job.id)
    sent = len(job.events)
    queue = FileReviewQueue(root)
    for item, action, comment in planned:
        await answer_review_item(request, queue, item, action, comment, resume=False)
    await _resume_after_tool_answer(request, planned[-1][0])
    thread_id = (body.threadId or _ulid_like()).strip() or _ulid_like()
    run_id = (body.runId or job.id).strip() or job.id
    return _sse(
        _translate(
            job,
            thread_id=thread_id,
            run_id=run_id,
            audit=audit,
            workspace_root=root,
            tools=tools,
            sent=sent,
        )
    )


#: Artifact extensions `GET /api/artifacts/raw` serves as images. A stored image is base64 text.
_IMAGE_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


class AttachInput(BaseModel):
    """`POST /api/ag-ui/run/attach`: which job to stream, and the AG-UI ids to stream it under."""

    jobId: str
    threadId: str | None = None
    runId: str | None = None


def _audit_store(rt: Any) -> Any:
    """The workspace's audit store, the same one `GET /events` reads; None if it can't open (the
    stream then carries text only, as before)."""
    try:
        return rt.audit_provider_for(rt._workspace_root)
    except Exception:
        return None


def _sse(events: AsyncGenerator[str]) -> StreamingResponse:
    return StreamingResponse(
        events,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


async def _translate(
    job: Any,
    *,
    thread_id: str,
    run_id: str,
    audit: Any = None,
    workspace_root: Path | None = None,
    tools: ToolCallTranslator | None = None,
    sent: int = 0,
) -> AsyncGenerator[str]:
    """Translate a job's string progress stream into AG-UI events.

    Shape of what we emit:
        RUN_STARTED
        TEXT_MESSAGE_START
        CUSTOM swarmkit.progress  * one per progress line, and tool-call events as they happen
        TEXT_MESSAGE_CONTENT      the run's output, or one sentence on why there's none
        TEXT_MESSAGE_END
        RUN_FINISHED{success | cancelled | interrupt}   OR   RUN_ERROR

    Progress lines ("[root] thinking...") are a log, not the answer: sent as text they ran into the
    answer in every chat bubble, ids and all (#1244). As `CUSTOM` events a client that wants a log
    can show one, and every other client ignores them, as AG-UI says it should.

    Event-type naming follows the AG-UI spec: SCREAMING_SNAKE_CASE. CopilotKit's
    AbstractAgent and other AG-UI consumers silently drop events whose `type` does not
    match the spec, which looks like a mid-stream hang in the chat UI — so this casing
    is load-bearing.

    Richer events (tool calls, subagents, interrupts) are v2 — see handoff guide §9 Gotcha 1.
    """
    message_id = f"msg-{uuid.uuid4().hex[:12]}"

    # NB: AG-UI's RUN_STARTED.input is a full RunAgentInput (threadId, runId, messages, tools,
    # context, state), not a free-form dict. CopilotKit's AbstractAgent zod-validates the
    # event and aborts the run on mismatch — looked exactly like "nothing came back in the
    # chat" because the agent abandoned stream processing before the first content delta
    # (see #1036). We omit `input` (it's optional) and carry topology in metadata instead.
    yield _event(
        {
            "type": "RUN_STARTED",
            "timestamp": _now_ms(),
            "runId": run_id,
            "threadId": thread_id,
            # `runId` may be the client's, so the serve job travels too: Stop
            # (`POST /jobs/{id}/stop`) and reattach (`/api/ag-ui/run/attach`) need it.
            "metadata": {"topology": job.topology, "jobId": job.id},
        }
    )
    yield _event(
        {
            "type": "TEXT_MESSAGE_START",
            "timestamp": _now_ms(),
            "messageId": message_id,
            "role": "assistant",
        }
    )

    # A resumed run starts where the chat left off: its earlier progress lines and tool calls are
    # already on screen, so `sent` and `tools` arrive positioned past them.
    tools = tools or ToolCallTranslator(message_id=message_id)
    tools.message_id = message_id
    while True:
        current_events = job.events[sent:]
        for event in current_events:
            yield _event(
                {
                    "type": "CUSTOM",
                    "timestamp": _now_ms(),
                    "name": PROGRESS_EVENT,
                    "value": {"line": event, "messageId": message_id},
                }
            )
            sent += 1
        for tool_event in await tools.poll(audit, job.id, now_ms=_now_ms()):
            yield _event(tool_event)
        if job.status not in _LIVE:
            # The run's last calls may be recorded after the poll above read the log.
            for tool_event in await tools.poll(audit, job.id, now_ms=_now_ms()):
                yield _event(tool_event)
            break
        await asyncio.sleep(0.3)

    # The job's actual output lives on `job.output`, separate from the string progress stream
    # we drained above (that stream carries status messages like "[root] thinking", not model
    # tokens). CopilotKit's chat UI only renders TEXT_MESSAGE_CONTENT deltas into the assistant
    # bubble, so without this emit the user sees only the status log and the real result
    # vanishes — surfaced only on RUN_FINISHED.result, which the chat ignores. Emit the output
    # as one final content delta before TEXT_MESSAGE_END so it lands in the bubble too. Keeps
    # the full output on RUN_FINISHED.result as well for clients that read it there.
    # Topologies with an `output_schema` return a dict (or other structured value); otherwise
    # it's a plain string. CopilotKit's delta field is str-only, so serialise anything
    # non-string as JSON. The client can introspect the shape via RUN_FINISHED.result.
    raw_output = getattr(job, "output", None) if job.status == "completed" else None
    if raw_output is None:
        final_output = ""
    elif isinstance(raw_output, str):
        final_output = raw_output
    else:
        try:
            final_output = json.dumps(raw_output, ensure_ascii=False, indent=2)
        except (TypeError, ValueError):
            final_output = str(raw_output)
    interrupts = (
        pending_interrupts(workspace_root, job.id)
        if job.status == "deferred" and workspace_root is not None
        else []
    )
    if not final_output:
        final_output = _why_no_output(job, interrupts)
    if final_output:
        yield _event(
            {
                "type": "TEXT_MESSAGE_CONTENT",
                "timestamp": _now_ms(),
                "messageId": message_id,
                "delta": final_output,
            }
        )

    yield _event(
        {
            "type": "TEXT_MESSAGE_END",
            "timestamp": _now_ms(),
            "messageId": message_id,
        }
    )

    yield _event(
        _closing_event(
            job, thread_id=thread_id, run_id=run_id, raw_output=raw_output, interrupts=interrupts
        )
    )


def _why_no_output(job: Any, interrupts: list[dict[str, Any]]) -> str:
    """One sentence for a run that ended without output, so the chat never shows an empty reply.
    The details (the card, the job id to resume) travel on the closing event."""
    if job.status == "completed":
        return ""
    if job.status == "stopped":
        return "Stopped."
    if job.status == "deferred" and interrupts:
        waits = []
        for item in interrupts:
            meta = item.get("metadata") or {}
            if item.get("reason") == "connect":
                waits.append(f"Waiting for you to connect {meta.get('label') or 'an account'}.")
            elif item.get("reason") == "add":
                waits.append(f"Waiting for you to add {meta.get('label') or 'a provider'}.")
            else:
                waits.append(f"Waiting for your approval to run {meta.get('tool') or 'a tool'}.")
        return " ".join(dict.fromkeys(waits))
    if job.status == "deferred":
        return "Waiting for a person before this can continue."
    if job.status == "interrupted":
        return "This run was interrupted. It can be continued."
    return f"The run failed: {getattr(job, 'error', None) or 'unknown error'}"


def _closing_event(
    job: Any,
    *,
    thread_id: str,
    run_id: str,
    raw_output: Any,
    interrupts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The event that ends the stream, for every state a job can stop following in.

    `completed` is a success and `stopped` a cancellation, both `RUN_FINISHED` with AG-UI's own
    outcomes. A parked or interrupted run isn't over, so it isn't a `RUN_FINISHED`; it's a
    `RUN_ERROR` whose code says which, carrying the job id to resume it with.
    """
    base = {"timestamp": _now_ms(), "runId": run_id, "threadId": thread_id}
    if job.status == "completed":
        return {
            "type": "RUN_FINISHED",
            **base,
            "outcome": {"type": "success"},
            "result": {"output": raw_output if raw_output is not None else ""},
        }
    if job.status == "stopped":
        return {"type": "RUN_FINISHED", **base, "outcome": {"type": "cancelled"}}
    if job.status == "deferred" and interrupts:
        # Parked on strict calls: AG-UI's own interrupt, answered by a `/run` with `resume`.
        return {
            "type": "RUN_FINISHED",
            **base,
            "outcome": {"type": "interrupt", "interrupts": interrupts},
        }
    if job.status == "deferred":
        return {
            "type": "RUN_ERROR",
            **base,
            "message": (
                f"the run is waiting for a person (job {job.id}) on something that isn't a tool "
                "approval; answer it, then continue it "
                f"with POST /jobs/{job.id}/resume"
            ),
            "code": ERR_DEFERRED,
        }
    if job.status == "interrupted":
        return {
            "type": "RUN_ERROR",
            **base,
            "message": (
                f"serve lost this run mid-flight (job {job.id}); continue it with "
                f"POST /jobs/{job.id}/resume"
            ),
            "code": ERR_INTERRUPTED,
        }
    return {
        "type": "RUN_ERROR",
        **base,
        "message": getattr(job, "error", None) or "run failed",
        "code": ERR_INTERNAL,
    }
