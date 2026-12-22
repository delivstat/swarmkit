"""A person's approval for one call: what the ``strict`` tier means.

Design: ``design/details/strict-tier-approval.md`` (the approval) and
``design/details/resumable-approvals.md`` (parking, resuming, and what each answer does).

``check_mcp_permission``, ``check_command_permission`` and ``check_agent_permission`` call
:func:`ask_a_person` once policy has allowed a ``strict`` call. :class:`InboxToolApprovals` puts the
call in the workspace's review inbox (where ``swarmkit review`` and the portal resolve it) and waits
inline for a short time. If nobody answers:

- a run that can park (:func:`parking_enabled` is on) raises :class:`ApprovalPending`; the agent
  node saves its place and the run parks, to resume at the same call once the item is resolved;
- anything else gets a denial, so nothing hangs on an absent operator.

Every answer becomes fixed text the runtime writes (:func:`answer_text`), so a model can't mistake
an approval for something it invented.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from swarmkit_runtime._run_scope import current_labels, current_run_id, current_topology
from swarmkit_runtime.governance import AuditEvent
from swarmkit_runtime.review import ReviewItem
from swarmkit_runtime.telemetry import record_governance_decision

if TYPE_CHECKING:
    from swarmkit_runtime.governance import GovernanceProvider
    from swarmkit_runtime.review import ReviewQueue

DEFAULT_INLINE_WAIT_SECONDS = 60.0
#: How much of the arguments the inbox shows. A long text is cut, never dropped silently.
_MAX_ARGUMENT_CHARS = 2000
_MAX_DETAILS_CHARS = 200_000
#: Starts the reason of an approved call, so an executor can tell a reviewer's note (which the agent
#: must see) from a policy's reason (which it needn't).
APPROVAL_MARK = "[approval] "


@dataclass(frozen=True)
class ToolCallRequest:
    """One call waiting for a person: an MCP tool, a pack's command, or another agent.

    ``server_id``/``tool_name`` are the container and member the policy context already uses: an
    MCP server and tool, a command pack and command, or ``topology``/``card`` and the agent.
    """

    agent_id: str
    server_id: str
    tool_name: str
    #: "mcp", "command" or "agent": names the audit events (``<provider>.approval_requested``).
    provider: str = "mcp"
    skill_id: str = ""
    run_id: str | None = None
    arguments: Mapping[str, Any] | None = None
    #: What the person should read beyond the arguments (an agent-written stack, in full).
    details: str = ""
    #: When set, only this person may answer (agent-designed-desktops.md §2: the person a desktop
    #: is being created for approves it, nobody on their behalf). "" means anyone who may approve.
    owner: str = ""


@dataclass(frozen=True)
class ApprovalOutcome:
    granted: bool
    #: "operator", "timeout", or "resumed" (an answer given while the run was parked).
    responder: str
    reason: str = ""
    #: The answer: "approved", "rejected", "changes-requested", or "expired" (nobody answered).
    status: str = ""


def answer_status(item: ReviewItem | None) -> str:
    """The answer :func:`answer_text` put into words: an unanswered item is ``expired``."""
    return "expired" if item is None or item.status == "pending" else item.status


#: Answers after which a desktop profile's ``on_reject`` applies. A change request keeps the
#: desktop for the retry (resumable-approvals.md §3).
REJECTING = frozenset({"rejected", "expired"})


class ApprovalPending(Exception):
    """No answer inline, and the run can park: the agent node saves its place and parks."""

    def __init__(self, review_id: str, call: ToolCallRequest) -> None:
        self.review_id = review_id
        self.call = call
        super().__init__(f"{call.server_id}/{call.tool_name} awaits approval ({review_id})")


class ToolApprovals(Protocol):
    async def request(
        self, call: ToolCallRequest, governance: GovernanceProvider | None
    ) -> ApprovalOutcome: ...


# ---- parking and resuming ----

#: On only inside an agent node that can save its place and park (a run with an id, a workspace
#: and a checkpointer). Everywhere else (the MCP front doors, the harness gateway, a bare call) a
#: call that nobody answers inline is denied, as before.
_parking: ContextVar[bool] = ContextVar("swarmkit_approval_parking", default=False)
#: The answer to carry into the parked call when a run resumes, consumed by that one call.
_resumed_answer: ContextVar[ReviewItem | None] = ContextVar(
    "swarmkit_approval_resumed", default=None
)


@dataclass(frozen=True)
class RunApprovals:
    """What the workspace runtime installs for a run: who asks, and the `approvals:` block."""

    approver: ToolApprovals | None = None
    inline_wait_seconds: float = DEFAULT_INLINE_WAIT_SECONDS
    park: bool = True


#: The label every run started from an AG-UI chat carries (`server/_routes_ag_ui.py`).
CHAT_LABEL = "ag_ui.thread_id"

_run_approvals: ContextVar[RunApprovals | None] = ContextVar("swarmkit_run_approvals", default=None)


def set_run_approvals(run: RunApprovals | None) -> Token[RunApprovals | None]:
    """Enter a run's approval scope. Pass the token to :func:`reset_run_approvals`."""
    return _run_approvals.set(run)


def reset_run_approvals(token: Token[RunApprovals | None]) -> None:
    _run_approvals.reset(token)


def current_approvals() -> ToolApprovals | None:
    """The run's approver. Paths that weren't handed one (a command skill called without a
    workspace root, an agent skill without a review queue) ask through it."""
    run = _run_approvals.get()
    return run.approver if run is not None else None


@contextmanager
def parking_enabled(enabled: bool = True) -> Iterator[None]:
    token = _parking.set(enabled)
    try:
        yield
    finally:
        _parking.reset(token)


@contextmanager
def resumed_answer(item: ReviewItem) -> Iterator[None]:
    """Run the parked call with the answer the person gave while the run was parked."""
    token = _resumed_answer.set(item)
    try:
        yield
    finally:
        _resumed_answer.reset(token)


@contextmanager
def approval_settings(inline_wait_seconds: float | None, park: bool | None) -> Iterator[None]:
    """The workspace's `approvals:` block alone, for code that runs without a runtime."""
    token = _run_approvals.set(
        RunApprovals(
            inline_wait_seconds=(
                DEFAULT_INLINE_WAIT_SECONDS if inline_wait_seconds is None else inline_wait_seconds
            ),
            park=True if park is None else park,
        )
    )
    try:
        yield
    finally:
        _run_approvals.reset(token)


# ---- what each answer says ----


def answer_text(
    item: ReviewItem | None, *, waited_seconds: float | None = None
) -> tuple[bool, str]:
    """``(granted, reason)`` for a resolved item, in the fixed words of resumable-approvals.md §3.

    ``item`` None, or still pending, means nobody answered in time.
    """
    if item is None or item.status == "pending":
        within = f" within {int(waited_seconds)} s" if waited_seconds is not None else " in time"
        return False, f"Not run. No one answered{within}; the request expired."
    who = item.resolved_by or "an operator"
    comment = item.comment.strip()
    if item.status == "approved":
        if comment:
            return True, (
                f'{APPROVAL_MARK}Reviewer {who} approved this call and added: "{comment}". '
                "Follow it in what you do next."
            )
        return True, f"{APPROVAL_MARK}approved by {who}"
    if item.status == "changes-requested":
        return False, (
            f'Not run. {who} asked for changes: "{comment}". Change the call as asked and try '
            "again; a new call is reviewed again."
        )
    said = f'"{comment}"' if comment else "(no reason given)"
    return False, f"Not run. {who} rejected this call: {said}. Don't repeat it as it was."


def approval_note(reason: str) -> str:
    """The note an approved call's result must carry to the agent, or "" for a policy reason."""
    return reason[len(APPROVAL_MARK) :] if reason.startswith(APPROVAL_MARK) else ""


#: Notes from people who approved the call being run, collected for the tool loop to append to its
#: result. A list in the context rather than a value, so a callee in another task still adds to it.
_notes: ContextVar[list[str] | None] = ContextVar("swarmkit_approval_notes", default=None)


@contextmanager
def collecting_notes() -> Iterator[list[str]]:
    """Collect what approvers said about the call(s) run inside this block."""
    notes: list[str] = []
    token = _notes.set(notes)
    try:
        yield notes
    finally:
        _notes.reset(token)


def _keep_note(granted: bool, reason: str) -> None:
    sink = _notes.get()
    note = approval_note(reason) if granted else ""
    if sink is not None and note:
        sink.append(note)


# ---- asking ----

_WHAT = {"mcp": "server", "command": "command pack", "agent": "agent skill target"}


async def ask_a_person(
    approvals: ToolApprovals | None,
    governance: GovernanceProvider | None,
    call: ToolCallRequest,
    *,
    scope: str,
    on_denied: Callable[[str], Awaitable[str]] | None = None,
) -> tuple[bool, str]:
    """`strict`: a person approves this one call, or it doesn't run. No approver is a denial.

    Shared by the MCP, command and agent paths, each after its own policy check allowed the call
    (so a resumed call is policy-checked again before its stored answer is used). ``on_denied``
    gets the answer's status when a person said no or nobody answered, and returns text added to
    what the agent is told (a desktop's ``on_reject``); it may raise to stop the run.
    """
    resumed = _resumed_answer.get()
    # Only the call the person answered may use the answer; anything else asks as usual. A connect
    # answer isn't an approval: it says an account is connected, not that this call may run.
    if (
        resumed is not None
        and resumed.output.get("tool") == call.tool_name
        and not is_connect_item(resumed)
    ):
        _resumed_answer.set(None)  # one call, once
        granted, reason = answer_text(resumed)
        await _audit(
            governance,
            f"{call.provider}.approval_resumed",
            call.agent_id,
            {
                "server": call.server_id,
                "tool": call.tool_name,
                "review_id": resumed.id,
                "granted": granted,
                "status": resumed.status,
                "resolved_by": resumed.resolved_by or "",
            },
        )
        record_governance_decision(decision="allow" if granted else "deny", scope=scope)
        _keep_note(granted, reason)
        if not granted and on_denied is not None:
            reason = _joined(reason, await on_denied(answer_status(resumed)))
        return granted, reason
    approvals = approvals or current_approvals()
    if approvals is None:
        record_governance_decision(decision="deny", scope=scope)
        what = _WHAT.get(call.provider, call.provider)
        return False, (
            f"{what} '{call.server_id}' is strict: each call needs a person's approval, and this "
            "runtime has no approval inbox to ask through, so the call was not run"
        )
    outcome = await approvals.request(call, governance)
    record_governance_decision(decision="allow" if outcome.granted else "deny", scope=scope)
    _keep_note(outcome.granted, outcome.reason)
    reason = outcome.reason
    if not outcome.granted and on_denied is not None and outcome.status:
        reason = _joined(reason, await on_denied(outcome.status))
    return outcome.granted, reason


def _joined(reason: str, extra: str) -> str:
    return f"{reason} {extra}" if extra else reason


def _shown(arguments: Mapping[str, Any] | None) -> str:
    if not arguments:
        return "{}"
    text = json.dumps(dict(arguments), ensure_ascii=False, default=str, sort_keys=True)
    if len(text) <= _MAX_ARGUMENT_CHARS:
        return text
    return text[:_MAX_ARGUMENT_CHARS] + f"… ({len(text) - _MAX_ARGUMENT_CHARS} more characters)"


def owner_only_refusal(item: ReviewItem, resolver: str) -> str:
    """Why ``resolver`` may not answer ``item``, or "" if they may. An item with an owner (a
    desktop being created from an agent's design: agent-designed-desktops.md §2) is answered only
    by that person, on every path: the chat, the Gates page, ``swarmkit review``."""
    owner = str(item.output.get("owner") or "")
    if not item.output.get("owner_only") or not owner or resolver == owner:
        return ""
    return (
        f"only {owner}, the person this desktop is being created for, can answer {item.id}; "
        "nobody can approve it on their behalf"
    )


# ---- connecting an account (design/details/connect-in-chat.md §1) ----

#: ``output["kind"]`` of a review item that asks a person to connect an account, not to approve.
CONNECT_KIND = "connect"


#: An "add a provider" item (connect-in-chat.md §4): answered by adding a catalogue bundle.
ADD_KIND = "add"


def is_connect_item(item: ReviewItem) -> bool:
    """A card answered by doing something (connecting, adding), not by approving the call."""
    return item.output.get("kind") in (CONNECT_KIND, ADD_KIND)


def is_add_item(item: ReviewItem) -> bool:
    return item.output.get("kind") == ADD_KIND


@dataclass(frozen=True)
class ConnectRequest:
    """A call that needs an account nobody has connected yet."""

    call: ToolCallRequest
    #: The workspace's credential name, and whose account it must be.
    credential: str
    owner: str
    #: The server the login is for: what `POST /api/oauth/login` takes with the credential.
    endpoint: str = ""
    #: What a person reads: the credential's `label`, else its name.
    label: str = ""
    #: How a person connects it: `oauth` (sign in) or `stored` (enter a secret on the card).
    via: str = "oauth"
    #: For `stored`: where to find the secret (`config.hint`), from the workspace, not the model.
    hint: str = ""


@dataclass(frozen=True)
class AddRequest:
    """An agent asks to add a provider the workspace offers but doesn't have yet (§4). Every field
    but the call comes from the catalogue, so a card built from it can't be phrased by a prompt."""

    call: ToolCallRequest
    bundle: str
    label: str = ""
    #: The server the bundle adds: its id, address and permission tier, shown in full.
    server_id: str = ""
    endpoint: str = ""
    permission: str = ""
    skills: tuple[str, ...] = ()


def add_answer_text(
    item: ReviewItem | None, label: str, skills: tuple[str, ...] = ()
) -> tuple[bool, str]:
    """``(added, reason)`` for an add item, in fixed words."""
    if item is None or item.status == "pending":
        return False, (
            f"Not added. No one approved adding {label} in time. Say so, and that the person can "
            "ask again."
        )
    if item.status == "approved":
        named = ", ".join(skills) if skills else "its skills"
        return True, (
            f"{label} was added. Its skills are yours now: {named}. Call the one you need next; "
            "if it needs a sign-in, the chat asks the person."
        )
    who = item.resolved_by or "the person"
    return False, (
        f"Not added. {who} chose not to add {label}. Carry on without it, and don't ask to add it "
        "again in this run."
    )


def connect_answer_text(item: ReviewItem | None, label: str) -> tuple[bool, str]:
    """``(connected, reason)`` for a connect item, in fixed words the agent can't mistake."""
    if item is None or item.status == "pending":
        return False, (
            f"Not run. {label} isn't connected, and no one connected it in time. Say so, and "
            "that the person can connect it from the chat and ask again."
        )
    if item.status == "approved":
        return True, f"{label} is now connected."
    who = item.resolved_by or "the person"
    return False, (
        f"Not run. {who} chose not to connect {label}. Carry on without it, and don't ask for it "
        "again in this run."
    )


async def ask_to_connect(
    approvals: ToolApprovals | None,
    governance: GovernanceProvider | None,
    request: ConnectRequest,
    *,
    connected_now: Callable[[], bool],
    unavailable: str,
) -> tuple[bool, str]:
    """A call needs an account that isn't connected: ask a person to connect it, then go on.

    Returns ``(connected, reason)``. ``connected_now`` says whether a token exists yet, so a
    sign-in finished in another tab counts without anyone answering the item. With no inbox to ask
    through (a CLI run, a trigger), the call fails with ``unavailable``, the message it failed with
    before. A run that can park raises :class:`ApprovalPending` once the inline wait is over.
    """
    label = request.label or request.credential
    resumed = _resumed_answer.get()
    if (
        resumed is not None
        and resumed.output.get("kind") == CONNECT_KIND
        and resumed.output.get("tool") == request.call.tool_name
    ):
        _resumed_answer.set(None)  # one call, once
        connected, reason = connect_answer_text(resumed, label)
        await _audit(
            governance,
            "credential.connect_resumed",
            request.call.agent_id,
            {
                "credential": request.credential,
                "review_id": resumed.id,
                "connected": connected,
                "resolved_by": resumed.resolved_by or "",
            },
        )
        return connected, reason
    approvals = approvals or current_approvals()
    if not isinstance(approvals, InboxToolApprovals):
        return False, unavailable
    return await approvals.request_connect(
        request, governance, connected_now=connected_now, unavailable=unavailable
    )


async def ask_to_add(
    approvals: ToolApprovals | None,
    governance: GovernanceProvider | None,
    request: AddRequest,
    *,
    added_now: Callable[[], bool],
    unavailable: str,
) -> tuple[bool, str]:
    """An agent asks to add a provider: a person approves it on a card, then the run goes on with
    the bundle's skills. Like :func:`ask_to_connect`, including the resumed answer and the
    ``unavailable`` failure when there's no inbox to ask through."""
    label = request.label or request.bundle
    resumed = _resumed_answer.get()
    if (
        resumed is not None
        and is_add_item(resumed)
        and resumed.output.get("bundle") == request.bundle
    ):
        _resumed_answer.set(None)  # one call, once
        added, reason = add_answer_text(resumed, label, request.skills)
        await _audit(
            governance,
            "connections.add_resumed",
            request.call.agent_id,
            {
                "bundle": request.bundle,
                "review_id": resumed.id,
                "added": added,
                "resolved_by": resumed.resolved_by or "",
            },
        )
        return added, reason
    approvals = approvals or current_approvals()
    if not isinstance(approvals, InboxToolApprovals):
        return False, unavailable
    return await approvals.request_add(
        request, governance, added_now=added_now, unavailable=unavailable
    )


class InboxToolApprovals:
    """Ask through the workspace's review inbox: wait inline, then park or deny."""

    def __init__(
        self,
        queue: ReviewQueue,
        *,
        inline_wait_seconds: float | None = None,
        park: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        poll_interval: float = 0.5,
    ) -> None:
        self._queue = queue
        self._inline_wait = inline_wait_seconds
        self._park = park
        self._clock = clock
        self._sleep = sleep
        self._poll = poll_interval

    def _wait_and_park(self) -> tuple[float, bool]:
        """Explicit settings win; else the run's `approvals:` block; else the defaults.

        A run started from a chat parks at once when it can (#1238): its person can only answer
        once it parks, since that is when the chat is sent its card. Waiting in place would only
        leave them looking at nothing.
        """
        run = _run_approvals.get() or RunApprovals()
        run_wait, run_park = run.inline_wait_seconds, run.park
        wait = run_wait if self._inline_wait is None else self._inline_wait
        park = run_park if self._park is None else self._park
        if park and self._inline_wait is None and CHAT_LABEL in current_labels():
            wait = 0.0
        return wait, park

    async def request(
        self, call: ToolCallRequest, governance: GovernanceProvider | None
    ) -> ApprovalOutcome:
        run_id = call.run_id or current_run_id() or ""
        target = f"{call.server_id}/{call.tool_name}"
        item = ReviewItem(
            id=f"{call.provider}-{uuid.uuid4().hex[:12]}",
            topology_id=current_topology() or "",
            agent_id=call.agent_id,
            skill_id=call.skill_id or f"{call.provider}:{target}",
            output={
                "provider": call.provider,
                "server": call.server_id,
                "tool": call.tool_name,
                "arguments": _shown(call.arguments),
                "run_id": run_id,
                **({"details": call.details[:_MAX_DETAILS_CHARS]} if call.details else {}),
                **({"owner": call.owner, "owner_only": True} if call.owner else {}),
            },
            verdict={},
            reason=f"agent '{call.agent_id}' wants to call {target} (permission: strict)",
            timestamp=datetime.now(tz=UTC),
        )
        payload: dict[str, object] = {
            "server": call.server_id,
            "tool": call.tool_name,
            "review_id": item.id,
            "run_id": run_id,
        }
        await _audit(governance, f"{call.provider}.approval_requested", call.agent_id, payload)
        self._queue.submit(item)

        wait, park = self._wait_and_park()
        start = self._clock()
        while True:
            current = self._queue.get(item.id)
            if current is not None and current.status != "pending":
                granted, reason = answer_text(current)
                return await self._finish(
                    governance,
                    call,
                    item.id,
                    granted,
                    "operator",
                    reason,
                    current.status,
                    resolved_by=current.resolved_by or "",
                )
            if self._clock() - start >= wait:
                break
            await self._sleep(self._poll)
        if park and _parking.get():
            await _audit(governance, f"{call.provider}.approval_parked", call.agent_id, payload)
            raise ApprovalPending(item.id, call)
        _granted, reason = answer_text(None, waited_seconds=wait)
        return await self._finish(governance, call, item.id, False, "timeout", reason, "expired")

    async def request_connect(
        self,
        request: ConnectRequest,
        governance: GovernanceProvider | None,
        *,
        connected_now: Callable[[], bool],
        unavailable: str,
    ) -> tuple[bool, str]:
        """Put a connect request in the inbox, wait inline, then park, as :meth:`request` does.

        The item is a tool item (``provider`` is the call's), so the inbox, AG-UI's interrupts and
        resuming all carry it; ``kind: connect`` tells them it's answered by connecting.
        """
        call = request.call
        label = request.label or request.credential
        run_id = call.run_id or current_run_id() or ""
        target = f"{call.server_id}/{call.tool_name}"
        item = ReviewItem(
            id=f"connect-{uuid.uuid4().hex[:12]}",
            topology_id=current_topology() or "",
            agent_id=call.agent_id,
            skill_id=call.skill_id or f"{call.provider}:{target}",
            output={
                "provider": call.provider,
                "kind": CONNECT_KIND,
                "server": call.server_id,
                "tool": call.tool_name,
                "arguments": _shown(call.arguments),
                "run_id": run_id,
                "credential": request.credential,
                "owner": request.owner,
                "endpoint": request.endpoint,
                "label": label,
                "via": request.via,
                "hint": request.hint,
            },
            verdict={},
            reason=f"{label} isn't connected. Agent '{call.agent_id}' needs it to call {target}.",
            timestamp=datetime.now(tz=UTC),
        )
        payload: dict[str, object] = {
            "credential": request.credential,
            "server": call.server_id,
            "tool": call.tool_name,
            "review_id": item.id,
            "run_id": run_id,
        }

        def answer(current: ReviewItem | None) -> tuple[bool, str]:
            return connect_answer_text(current, label)

        return await self._card(
            item,
            call,
            governance,
            payload,
            event="credential.connect",
            done_key="connected",
            answer=answer,
            done_now=connected_now,
            done_by=request.owner,
            done_comment="signed in",
            unavailable=unavailable,
        )

    async def request_add(
        self,
        request: AddRequest,
        governance: GovernanceProvider | None,
        *,
        added_now: Callable[[], bool],
        unavailable: str,
    ) -> tuple[bool, str]:
        """Put an "add a provider" request in the inbox (connect-in-chat.md §4), as
        :meth:`request_connect` does. ``kind: add``; a person answers it by adding the bundle."""
        call = request.call
        label = request.label or request.bundle
        run_id = call.run_id or current_run_id() or ""
        item = ReviewItem(
            id=f"connect-{uuid.uuid4().hex[:12]}",
            topology_id=current_topology() or "",
            agent_id=call.agent_id,
            skill_id=call.skill_id or f"{call.provider}:{call.server_id}/{call.tool_name}",
            output={
                "provider": call.provider,
                "kind": ADD_KIND,
                "server": call.server_id,
                "tool": call.tool_name,
                "arguments": _shown(call.arguments),
                "run_id": run_id,
                "bundle": request.bundle,
                "label": label,
                "endpoint": request.endpoint,
                "permission": request.permission,
                "skills": list(request.skills),
                "adds_server": request.server_id,
            },
            verdict={},
            reason=f"Agent '{call.agent_id}' asks to add {label} ({request.endpoint}).",
            timestamp=datetime.now(tz=UTC),
        )
        payload: dict[str, object] = {
            "bundle": request.bundle,
            "endpoint": request.endpoint,
            "review_id": item.id,
            "run_id": run_id,
        }

        def answer(current: ReviewItem | None) -> tuple[bool, str]:
            return add_answer_text(current, label, request.skills)

        return await self._card(
            item,
            call,
            governance,
            payload,
            event="connections.add",
            done_key="added",
            answer=answer,
            done_now=added_now,
            done_by="",
            done_comment="added",
            unavailable=unavailable,
        )

    async def _card(
        self,
        item: ReviewItem,
        call: ToolCallRequest,
        governance: GovernanceProvider | None,
        payload: dict[str, object],
        *,
        event: str,
        done_key: str,
        answer: Callable[[ReviewItem | None], tuple[bool, str]],
        done_now: Callable[[], bool],
        done_by: str,
        done_comment: str,
        unavailable: str,
    ) -> tuple[bool, str]:
        """Submit a card item, wait inline, then park: what connecting and adding share."""
        await _audit(governance, f"{event}_requested", call.agent_id, payload)
        self._queue.submit(item)

        wait, park = self._wait_and_park()
        start = self._clock()
        while True:
            current = self._queue.get(item.id)
            if current is not None and current.status != "pending":
                done, reason = answer(current)
                await _audit(
                    governance,
                    f"{event}_response",
                    call.agent_id,
                    {**payload, done_key: done, "resolved_by": current.resolved_by or ""},
                )
                return done, reason
            if done_now():
                # Done elsewhere (the card's popup, the Connections page): that's the answer.
                self._queue.resolve(item.id, "approved", done_comment)
                done, reason = answer(self._queue.get(item.id))
                await _audit(
                    governance,
                    f"{event}_response",
                    call.agent_id,
                    {**payload, done_key: True, "resolved_by": done_by},
                )
                return True, reason
            if self._clock() - start >= wait:
                break
            await self._sleep(self._poll)
        if park and _parking.get():
            await _audit(governance, f"{event}_parked", call.agent_id, payload)
            raise ApprovalPending(item.id, call)
        _done, reason = answer(None)
        return False, f"{reason} ({unavailable})"

    async def _finish(
        self,
        governance: GovernanceProvider | None,
        call: ToolCallRequest,
        review_id: str,
        granted: bool,
        responder: str,
        reason: str,
        status: str,
        *,
        resolved_by: str = "",
    ) -> ApprovalOutcome:
        await _audit(
            governance,
            f"{call.provider}.approval_response",
            call.agent_id,
            {
                "server": call.server_id,
                "tool": call.tool_name,
                "review_id": review_id,
                "granted": granted,
                "responder": responder,
                "resolved_by": resolved_by,
                "scope": "this-call-only",
            },
        )
        return ApprovalOutcome(granted, responder, reason, status)


async def _audit(
    governance: GovernanceProvider | None,
    event_type: str,
    agent_id: str,
    payload: dict[str, object],
) -> None:
    if governance is None:
        return
    await governance.record_event(
        AuditEvent(
            event_type=event_type,
            agent_id=agent_id,
            timestamp=datetime.now(tz=UTC),
            payload=payload,
        )
    )
