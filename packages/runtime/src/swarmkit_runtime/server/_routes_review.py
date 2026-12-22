"""HTTP review-queue endpoints — the shared surface for resolving harness gates.

The CLI (`swarmkit review …`), the serve web UI, and the fleet UI all resolve the same §6.2
permission and §6.3 input gates through this one API over the same on-disk ``ReviewQueue`` — so a
harness approval behaves identically whichever front-end an operator uses. Read + human-decision
only; the queue is append-only from the agent's perspective (invariant #4).

``POST /review/{id}/resolve`` handles the fourth item kind — a multi-party approval role-task — and
differs from approve/reject in that *who* resolved it is load-bearing: the approval engine checks
the resolver against the workspace role registry. That identity is the authenticated caller, never
a request-body field (design/details/pipeline-gate-approval-ui.md).
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel

from swarmkit_runtime.credentials._service import has_token
from swarmkit_runtime.governance import AuditEvent
from swarmkit_runtime.governance._approval import ApprovalPolicy, GateStatus, evaluate
from swarmkit_runtime.mcp._approvals import is_add_item, is_connect_item, owner_only_refusal
from swarmkit_runtime.review import FileReviewQueue, ReviewItem
from swarmkit_runtime.review._multiparty import collect_resolutions, membership_error
from swarmkit_runtime.server._helpers import _asserted_actor, _get_runtime


class AnswerRequest(BaseModel):
    answer: str
    comment: str = ""


class CommentRequest(BaseModel):
    """A bare approve/reject on a harness gate, optionally with the reviewer's reasoning."""

    comment: str = ""


class ResolveRequest(BaseModel):
    """Resolve a multi-party approval role-task.

    Deliberately carries no ``identity``: the resolver is the authenticated caller
    (``request.state.identity.client_id``). A body-supplied identity would make every check in the
    approval engine self-asserted — one operator could satisfy an N-of-N policy by resolving each
    role-task under a different name (design/details/pipeline-gate-approval-ui.md).
    """

    outcome: Literal["approve", "changes-requested", "reject"]
    #: What the reviewer said. Relayed to the agent and recorded on the audit; may be empty.
    #: `changes-requested` without one is allowed but unhelpful — the surfaces nudge for it.
    comment: str = ""


logger = logging.getLogger("swarmkit.review")

_OUTCOME_TO_STATUS: dict[str, Literal["approved", "rejected", "changes-requested"]] = {
    "approve": "approved",
    "reject": "rejected",
    "changes-requested": "changes-requested",
}

#: The providers whose `strict` calls open a review item (mcp/_approvals.py `ToolCallRequest`).
_TOOL_PROVIDERS = frozenset({"mcp", "command", "agent"})

_KINDS = {
    "harness-approval": "permission",
    "harness-input": "input",
    "multi-party-approval": "role_task",
}


def _check_connect_answer(request: Request, item: ReviewItem, action: ReviewAction) -> None:
    """A connect item is answered by connecting (connect-in-chat.md §1). "Connected" is checked,
    not trusted: a person who closed the popup early gets a 409 and can try again. Declining is
    always allowed; a change request means nothing here."""
    if action == "request_changes":
        raise HTTPException(
            status_code=422, detail="a connect request is answered connected or declined"
        )
    if action != "approve":
        return
    if is_add_item(item):
        # Added, not "approved": the bundle's server is in the running workspace, checked.
        added = str(item.output.get("adds_server") or "")
        manager = getattr(getattr(request.app.state, "runtime", None), "_mcp_manager", None)
        if not added or added not in getattr(manager, "_configs", {}):
            label = item.output.get("label") or item.output.get("bundle")
            raise HTTPException(
                status_code=409,
                detail=f"{label} isn't added yet: add it first (POST /api/connect/add)",
            )
        return
    credential = str(item.output.get("credential") or "")
    owner = str(item.output.get("owner") or "")
    service = getattr(getattr(request.app.state, "runtime", None), "_credential_service", None)
    store = getattr(service, "token_store", None)
    if store is None or not has_token(store, credential, owner):
        label = item.output.get("label") or credential
        raise HTTPException(
            status_code=409,
            detail=f"{label} isn't connected yet: sign in first, then answer connected",
        )


def _resolver(request: Any, item_id: str) -> str:
    """Who is answering, by the same rule as multi-party ``/resolve``: a fleet's signed assertion
    of the person who clicked, else the authenticated caller. "" when the request carries neither
    (the answer then reads "an operator"). Never taken from the request body (#1171)."""
    asserted = _asserted_actor(request, item_id)
    if asserted:
        return asserted[0]
    return str(getattr(getattr(request.state, "identity", None), "client_id", None) or "")


def _kind(item: ReviewItem) -> str:
    """A `strict` tool call's item is keyed by its provider, not its skill id (which names the
    server and tool, so there's no fixed set to map): without this it rendered as `other`, with
    nothing a reviewer could act on (#1168)."""
    if item.output.get("provider") in _TOOL_PROVIDERS:
        return "tool_call"
    return _KINDS.get(item.skill_id, "other")


def _item_to_dict(item: ReviewItem) -> dict[str, Any]:
    """Serialize a review item for a front-end, surfacing the fields each kind needs to render +
    resolve: ``capability`` for a §6.2 permission, ``question``/``options`` for a §6.3 input, and
    ``gate_id``/``role``/``scope``/``rule_index`` for a multi-party role-task.

    A role-task without its gate/role/scope cannot be grouped by gate or told apart from its
    siblings, so a UI could not say *which capacity* the approver is acting in — which is the whole
    content of the decision (design/details/pipeline-gate-approval-ui.md).
    """
    return {
        "id": item.id,
        "kind": _kind(item),
        "agent_id": item.agent_id,
        "topology_id": item.topology_id,
        "skill_id": item.skill_id,
        "reason": item.reason,
        "status": item.status,
        "answer": item.answer,
        "capability": item.output.get("capability", ""),
        "question": item.output.get("question", ""),
        "options": item.output.get("options", []),
        "free_text_allowed": item.output.get("free_text_allowed", True),
        # A `strict` tool call (kind `tool_call`): what would run, so the reviewer sees it before
        # deciding. `arguments` is the JSON the inbox stored, already cut to a readable length.
        "provider": item.output.get("provider", ""),
        "server": item.output.get("server", ""),
        "tool": item.output.get("tool", ""),
        "arguments": item.output.get("arguments", ""),
        # What the person should read beyond the arguments: an agent-written desktop stack, every
        # file included (desktop-stacks.md §3). Empty for any other call.
        "details": item.output.get("details", ""),
        # Multi-party role-task fields. `resolved_by` mirrors `answer` under a name that says what
        # it holds for this kind — the identity that cast the resolution, empty while pending.
        "gate_id": item.output.get("gate_id", ""),
        # The run that produced what is being approved. A client should link on THIS rather than
        # split the gate id: the id has two shapes and a reader would have to know which.
        "run_id": item.output.get("run_id", ""),
        "role": item.output.get("role", ""),
        "scope": item.output.get("scope", ""),
        "rule_index": item.output.get("rule_index"),
        "resolved_by": item.resolved_by,
        "comment": item.comment,
        "artifact_ref": item.artifact_ref,
        "round": item.round,
        "timestamp": item.timestamp.isoformat(),
    }


async def _resolve_role_task(
    *,
    runtime: Any,
    signal: Any,
    resume: Any,
    queue: FileReviewQueue,
    item: ReviewItem,
    outcome: Literal["approve", "changes-requested", "reject"],
    comment: str,
    actor: str,
    reread: Any,
    via_fleet: str | None = None,
) -> dict[str, Any]:
    """Authorize → check membership → audit → record, mirroring ``_ingress_pipeline_event``.

    *via_fleet* is set when *actor* is a person a fleet panel asserted (design 28) rather than the
    transport identity: the audit records both, so "who approved" and "through what" stay distinct.

    ``approvals:resolve`` is a reserved human-identity scope (§8.7), so an agent or webhook token
    can never cast a resolution whatever its serve tier. Every attempt is audited, allowed or
    denied, before the 403 is raised — "who tried to approve what" stays answerable.
    """
    role = str(item.output.get("role", ""))
    scope = str(item.output.get("scope", ""))
    gate_id = str(item.output.get("gate_id", ""))

    decision = await runtime.governance.evaluate_action(
        agent_id=actor,
        action="approvals:resolve",
        scopes_required=frozenset({"approvals:resolve"}),
        context={"gate_id": gate_id, "item_id": item.id, "role": role, "scope": scope},
    )
    denial = decision.reason if not decision.allowed else None
    if denial is None and item.skill_id != "multi-party-approval":
        denial = f"review item {item.id!r} is not a multi-party approval role-task"
    if denial is None:
        # Fail closed at the surface with the specific reason. An ineligible resolution is
        # otherwise merely ignored by ``evaluate``, leaving the resolver watching a gate that never
        # advances. Under NoneAuthProvider this is what rejects "anonymous" — unless the workspace
        # genuinely lists it as a role member, which keeps local dev workable.
        denial = membership_error(
            runtime.workspace.role_registry, role=role, scope=scope, identity=actor
        )

    await runtime.governance.record_event(
        AuditEvent(
            event_type="approval.role_task_resolved",
            agent_id=actor,
            timestamp=datetime.now(tz=UTC),
            payload={
                "gate_id": gate_id,
                "item_id": item.id,
                "role": role,
                "scope": scope,
                "outcome": outcome,
                "comment": comment,
                "identity": actor,
                "via_fleet": via_fleet,
                "artifact_ref": item.artifact_ref,
                "round": item.round,
                "allowed": denial is None,
                "reason": denial or decision.reason,
            },
            policy_decision="allow" if denial is None else "deny",
            policy_reason=denial or decision.reason,
        )
    )

    if denial is not None:
        raise HTTPException(
            status_code=403, detail=f"{actor} may not resolve {item.id!r}: {denial}"
        )

    status: Literal["approved", "rejected", "changes-requested"] = _OUTCOME_TO_STATUS[outcome]
    queue.record_resolution(item.id, status, actor, comment=comment)

    # The gate resolving is what RESUMES the run: re-evaluate, and when quorum is reached deliver
    # the `gate` event the controller already waits on. This is what makes
    # `swarmkit pipeline advance` revert to break-glass rather than the only way out
    # (design/details/pipeline-gate-convergence.md).
    await _resume_if_gate_resolved(runtime, signal, resume, queue, item, actor)

    result: dict[str, Any] = reread(item.id)
    return result


async def _resume_if_gate_resolved(
    runtime: Any,
    signal: Any,
    resume: Any,
    queue: FileReviewQueue,
    item: ReviewItem,
    actor: str,
) -> None:
    """Evaluate the gate this role-task belongs to; on APPROVED/REJECTED, signal the run.

    No-op when the gate is still pending, when its funnel is not resolvable (an externally-driven
    gate), or when no pipeline signal sink is configured — resolution still records either way, so a
    gate never becomes unresolvable because the sink is absent.
    """
    gate_id = str(item.output.get("gate_id", ""))
    funnel_id = str(item.output.get("funnel_id", ""))
    if not gate_id or not funnel_id:
        return

    funnel = runtime.workspace.funnels.get(funnel_id)
    approve = (funnel.spec.get("approve") if funnel is not None else None) or None
    if approve is None:
        return
    try:
        policy = ApprovalPolicy.from_dict(approve)
    except (KeyError, TypeError, ValueError):
        return

    ev = evaluate(
        policy,
        runtime.workspace.role_registry,
        collect_resolutions(queue, gate_id=gate_id, policy=policy),
    )
    if ev.status is GateStatus.CHANGES_REQUESTED:
        # Rework: the stage runs AGAIN with the comments in its input, rather than the run ending.
        # `rework` (not `gate`) so the controller can tell "try again" from "we are done".
        correlation_id, _, stage = gate_id.rpartition(":")
        await runtime.governance.record_event(
            AuditEvent(
                event_type="approval.changes_requested",
                agent_id=actor,
                timestamp=datetime.now(tz=UTC),
                payload={
                    "gate_id": gate_id,
                    "stage": stage,
                    "artifact_ref": item.artifact_ref,
                    "round": item.round,
                    "comment": item.comment,
                },
            )
        )
        if signal is not None:
            await signal(correlation_id, json.dumps({"kind": "rework", "stage": stage}))
        return
    if ev.status is not GateStatus.APPROVED and ev.status is not GateStatus.REJECTED:
        return

    # gate_id is `<correlation_id>:<stage>`; split on the LAST colon so a correlation id that
    # itself contains one still resolves.
    correlation_id, _, stage = gate_id.rpartition(":")
    approved = ev.status is GateStatus.APPROVED
    await runtime.governance.record_event(
        AuditEvent(
            event_type="approval.gate_resolved",
            agent_id=actor,
            timestamp=datetime.now(tz=UTC),
            payload={
                "gate_id": gate_id,
                "status": ev.status.value,
                "approvers": sorted(ev.distinct_approvers),
                "run_id": correlation_id,
            },
        )
    )
    if signal is not None:
        await signal(
            correlation_id,
            json.dumps({"kind": "gate", "approved": approved, "stage": stage}),
        )
    await _resume_parked_job(resume, correlation_id)


def _resume_from_state(request: Request) -> Any:
    """A callable that continues a parked run, built from app state.

    Returns None when the workspace has no job machinery — a CLI-driven workspace resolves gates
    through the same queue and has no job to resume, and that is not an error.
    """
    store = getattr(request.app.state, "job_store", None)
    if store is None:
        return None
    runtime = getattr(request.app.state, "runtime", None)
    gates = getattr(getattr(runtime, "workspace", None), "raw", None)
    cfg = getattr(gates, "gates", None) if gates is not None else None
    if cfg is not None and getattr(cfg, "auto_resume", True) is False:
        # Opted out: the application batches or delays resumption itself. The explicit endpoint is
        # unchanged, and the gate still resolves — only the continuation waits.
        return None

    async def _resume(run_id: str) -> None:
        # Imported here, not copied: a second constant would drift from the endpoint it must
        # behave identically to.
        from swarmkit_runtime.server._routes_jobs import _DEFAULT_RESUME_STEPS  # noqa: PLC0415
        from swarmkit_runtime.server._services import JobService  # noqa: PLC0415

        durable = getattr(request.app.state, "store", None)
        row = durable.get_job(run_id) if durable is not None else None
        await JobService(store).resume(
            rt=_get_runtime(request),
            store=durable,
            cfg=getattr(request.app.state, "server_config", None),
            semaphore=getattr(request.app.state, "job_semaphore", None),
            canary=getattr(request.app.state, "canary_router", None),
            job_id=run_id,
            durable=row,
            # The same budget the explicit endpoint uses. Auto-resume must behave identically to
            # the manual call it replaces, or an application would get different runs depending on
            # which path continued them.
            max_steps=_DEFAULT_RESUME_STEPS,
        )

    return _resume


async def _resume_parked_job(resume: Any, run_id: str) -> None:
    """Continue the run this gate was holding.

    The path this replaces went through `app.state.pipeline_signal`, which nothing has set since
    the bundled sequencer left in 1.189.0 — so a satisfied gate recorded its approval and the run
    stayed `deferred` forever, a stall with no visible cause because everything *looked* resolved.

    Resuming here rather than making every application call `POST /jobs/{id}/resume` is the
    decision in `extracting-the-channels.md`: the one integrator who forgets leaves a run parked
    after its gate is satisfied, and that is not a failure anybody can see.

    Best-effort by construction. A resume that cannot happen — no job store, an already-running
    job, a workspace driving runs some other way — leaves the approval recorded and the explicit
    endpoint available. The gate resolving must never depend on the resume succeeding.
    """
    if not run_id or resume is None:
        return
    try:
        await resume(run_id)
    except Exception:
        logger.warning("gate for run %r resolved but the run did not resume", run_id, exc_info=True)


async def _resume_after_tool_answer(request: Request, item: ReviewItem) -> None:
    """A run parked on this tool call continues now that a person answered
    (design/details/resumable-approvals.md §2).

    Only a run that is actually ``deferred``: an answer given during the inline wait is picked up by
    the waiting call itself, and resuming that run as well would run the agent twice.
    """
    if item.output.get("provider") not in _TOOL_PROVIDERS:
        return
    run_id = str(item.output.get("run_id") or "")
    store = getattr(request.app.state, "job_store", None)
    if not run_id or store is None:
        return
    job = await store.get(run_id)
    status = getattr(job, "status", None)
    if status is None:
        durable = getattr(request.app.state, "store", None)
        row = durable.get_job(run_id) if durable is not None else None
        status = getattr(row, "status", None)
    if status != "deferred":
        return
    await _resume_parked_job(_resume_from_state(request), run_id)


def _not_a_role_task(item: ReviewItem, verb: str) -> None:
    """A multi-party role-task is resolved through ``/resolve`` as the authenticated caller — that
    is what the quorum counts. The generic verbs would mark the queue row without casting a
    resolution: the item leaves the pending list, the gate stays open, and the run never resumes.
    Refuse rather than let a client wedge a gate it cannot see."""
    if _KINDS.get(item.skill_id) == "role_task":
        raise HTTPException(
            status_code=409,
            detail=(
                f"'{item.id}' is a multi-party role-task ({item.output.get('role', '?')}): "
                f'POST /review/{item.id}/resolve with {{"outcome": ...}} as a member of the '
                f"role; /{verb} does not count toward the gate"
            ),
        )


ReviewAction = Literal["approve", "reject", "request_changes"]


async def answer_review_item(
    request: Request,
    queue: FileReviewQueue,
    item: ReviewItem,
    action: ReviewAction,
    comment: str,
    *,
    resume: bool = True,
) -> None:
    """Approve, reject or request changes on one item as the authenticated caller, then continue
    the run parked on it.

    The one way an answer is recorded over HTTP: the review routes (the CLI over HTTP, the Gates
    page) and the AG-UI ``resume`` entries (dots-operator.md §2) all call it, so a chat can't
    answer differently from the portal (invariant 9). ``resume=False`` lets a caller answering
    several items continue the run once, after the last.
    """
    if is_connect_item(item):
        _check_connect_answer(request, item, action)
    if refusal := owner_only_refusal(item, _resolver(request, item.id)):
        raise HTTPException(status_code=403, detail=refusal)
    if action == "request_changes":
        _not_a_role_task(item, "request changes on")
        if not comment.strip():
            raise HTTPException(
                status_code=422, detail="a change request needs a comment saying what to change"
            )
        if item.status != "pending":
            raise HTTPException(status_code=409, detail=f"review item {item.id} is {item.status}")
        queue.request_changes(item.id, comment, resolved_by=_resolver(request, item.id))
    else:
        _not_a_role_task(item, action)
        queue.resolve(
            item.id,
            "approved" if action == "approve" else "rejected",
            comment,
            resolved_by=_resolver(request, item.id),
        )
    if resume:
        await _resume_after_tool_answer(request, item)


def _register_review_routes(app: FastAPI, workspace_path: Path) -> None:  # noqa: PLR0915
    """GET /review[/all], GET /review/{id}, POST /review/{id}/(approve|reject|answer)."""

    def _queue() -> FileReviewQueue:
        return FileReviewQueue(workspace_path)

    def _find(queue: FileReviewQueue, item_id: str) -> ReviewItem:
        item = queue.get(item_id)
        if item is None:  # convenience: accept an id prefix, like the CLI
            matches = [i for i in queue.list_all() if i.id.startswith(item_id)]
            item = matches[0] if matches else None
        if item is None:
            raise HTTPException(status_code=404, detail=f"review item {item_id!r} not found")
        return item

    def _filtered(items: list[ReviewItem], kind: str, gate_id: str) -> list[dict[str, Any]]:
        out = [_item_to_dict(i) for i in items]
        if kind:
            out = [i for i in out if i["kind"] == kind]
        if gate_id:
            out = [i for i in out if i["gate_id"] == gate_id]
        return out

    @app.get("/review")
    async def list_pending(kind: str = "", gate_id: str = "") -> list[dict[str, Any]]:
        """Pending items, optionally narrowed to one ``kind`` and/or one gate.

        The gate filter is what lets an inbox group a parked run's role-tasks without fetching the
        whole queue and grouping client-side.
        """
        return _filtered(_queue().list_pending(), kind, gate_id)

    @app.get("/review/all")
    async def list_all(kind: str = "", gate_id: str = "") -> list[dict[str, Any]]:
        """Every review item, pending or not, optionally narrowed to one kind and/or one gate."""
        return _filtered(_queue().list_all(), kind, gate_id)

    @app.get("/gates/{gate_id}")
    async def gate_state(gate_id: str, request: Request, author: str = "") -> dict[str, Any]:
        """A gate's state with its approval policy applied.

        The endpoint an external driver polls: `GET /review?gate_id=…` returns role-tasks, and
        deciding whether they add up to an approval means reimplementing quorum, distinct-approver
        counting and exclude_author (design/details/gate-state-and-deferring-approval.md).

        ``author`` is optional and only matters when the policy excludes the author; when it is
        needed and absent the response says so rather than quietly evaluating without it.
        """
        from swarmkit_runtime.gate_state import (  # noqa: PLC0415
            PolicyUnresolvedError,
            UnknownGateError,
            compute_gate_state,
        )

        runtime = _get_runtime(request)
        try:
            state = compute_gate_state(
                _queue(),
                runtime.workspace.role_registry,
                runtime.workspace,
                gate_id,
                author=author or None,
            )
        except UnknownGateError as exc:
            raise HTTPException(status_code=404, detail=f"No gate {gate_id!r}") from exc
        except PolicyUnresolvedError as exc:
            # 409, not 500: the gate is real and the workspace is the thing that cannot answer for
            # it. A 500 would read as "SwarmKit broke" rather than "this funnel is not here".
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return dict(state.to_dict())

    @app.get("/review/{item_id}")
    async def get_item(item_id: str) -> dict[str, Any]:
        """One review item."""
        return _item_to_dict(_find(_queue(), item_id))

    @app.post("/review/{item_id}/approve")
    async def approve(
        item_id: str, request: Request, body: CommentRequest | None = None
    ) -> dict[str, Any]:
        """Approve a pending review item as the authenticated caller."""
        queue = _queue()
        item = _find(queue, item_id)
        await answer_review_item(request, queue, item, "approve", body.comment if body else "")
        return _item_to_dict(_find(queue, item.id))

    @app.post("/review/{item_id}/reject")
    async def reject(
        item_id: str, request: Request, body: CommentRequest | None = None
    ) -> dict[str, Any]:
        """Reject a pending review item as the authenticated caller."""
        queue = _queue()
        item = _find(queue, item_id)
        await answer_review_item(request, queue, item, "reject", body.comment if body else "")
        return _item_to_dict(_find(queue, item.id))

    @app.post("/review/{item_id}/request-changes")
    async def request_changes(
        item_id: str, request: Request, body: CommentRequest
    ) -> dict[str, Any]:
        """Ask for a change to a pending tool call: not this, but something like it.

        The call doesn't run; the agent is told what to change, and its next call is reviewed again
        (resumable-approvals.md §3). The comment is required.
        """
        if not body.comment.strip():
            raise HTTPException(
                status_code=422, detail="a change request needs a comment saying what to change"
            )
        queue = _queue()
        item = _find(queue, item_id)
        await answer_review_item(request, queue, item, "request_changes", body.comment)
        return _item_to_dict(_find(queue, item.id))

    @app.post("/review/{item_id}/answer")
    async def answer(item_id: str, body: AnswerRequest) -> dict[str, Any]:
        """Answer a question a run asked; a bare integer selects one of its options."""
        queue = _queue()
        item = _find(queue, item_id)
        # a bare integer selects an option index; else the text is used verbatim
        resolved = body.answer
        options = item.output.get("options") or []
        if body.answer.isdigit() and 0 <= int(body.answer) < len(options):
            resolved = str(options[int(body.answer)])
        queue.answer_input(item.id, resolved, body.comment)
        return _item_to_dict(_find(queue, item.id))

    @app.post("/review/{item_id}/resolve")
    async def resolve_multiparty_task(
        item_id: str, body: ResolveRequest, request: Request
    ) -> dict[str, Any]:
        """Resolve a multi-party approval role-task as the authenticated caller — or, when a fleet
        with an ``approve-as`` membership asserts who clicked (signed, design 28), as that
        person."""
        queue = _queue()
        item = _find(queue, item_id)
        asserted = _asserted_actor(request, item.id)
        actor = (
            asserted[0]
            if asserted
            else getattr(getattr(request.state, "identity", None), "client_id", None) or "anonymous"
        )
        return await _resolve_role_task(
            runtime=_get_runtime(request),
            signal=getattr(request.app.state, "pipeline_signal", None),
            resume=_resume_from_state(request),
            queue=queue,
            item=item,
            outcome=body.outcome,
            comment=body.comment,
            actor=actor,
            via_fleet=asserted[1] if asserted else None,
            reread=lambda item_id: _item_to_dict(_find(queue, item_id)),
        )
