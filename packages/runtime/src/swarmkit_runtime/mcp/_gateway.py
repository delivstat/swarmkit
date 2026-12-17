"""Ephemeral governed MCP gateway for harness executors (executor-mcp-gateway.md, task #23).

For the lifetime of a harness node, SwarmKit stands up a tiny in-process MCP server (SSE transport)
that advertises **only** the tools the agent is granted, and routes every ``call_tool`` through the
one governed path (:func:`~swarmkit_runtime.mcp._governed.governed_mcp_call`) before touching a real
server. The harness points its own MCP config at this gateway, so a harness's tool call is governed
+ audited exactly like a model agent's — never a direct, ungoverned call.

An ``agent`` skill (a2a-interop.md) is offered the same way: as one flat tool ``agent__<skill>``
whose call runs the skill's executor — a child run of this workspace's topology, or a remote A2A
task — under the run scope captured at registration, so the child is attributed, correlated and
depth-bounded exactly as it would be from a model node.

Protected by a per-run bearer token; bound to an ephemeral port; torn down on exit.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import secrets
import time
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from swarmkit_runtime._run_scope import current_labels, current_run_id
from swarmkit_runtime.mcp._sdk_compat import build_low_level_server, tool_input_schema
from swarmkit_runtime.prerequisites import Requires
from swarmkit_runtime.skills._pinned import schema_without_pinned, with_pinned

from ._governed import MCPCallDenied, governed_mcp_call

if TYPE_CHECKING:
    from swarmkit_runtime.governance import GovernanceProvider

    from ._client import MCPClientManager

# The single MCP server name the harness sees; each workspace tool is a flat tool under it.
#: The MCP server name SwarmKit registers with the harness. Part of the same contract — Claude
#: Code exposes a gateway tool as ``mcp__<this>__<flat name>``.
GATEWAY_SERVER_NAME = "swarmkit"
_GATEWAY_SERVER_NAME = GATEWAY_SERVER_NAME
#: Flat gateway tool name = ``<server><SEP><tool>``. Public because the name is a CONTRACT, not an
#: internal detail: a harness adapter has to reconstruct it to write a tool grant the harness will
#: match, and a grant written in any other namespace silently matches nothing.
GATEWAY_NAME_SEP = "__"
logger = logging.getLogger("swarmkit.mcp.gateway")

_NAME_SEP = GATEWAY_NAME_SEP


def _result_preview(content: Sequence[Any]) -> str:
    """A short textual rendering of a tool result, for the audit record.

    Text is kept as text; anything else (an image, say) is named by type rather than dumped — the
    audit log records WHAT was returned, not the bytes.
    """
    parts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        parts.append(text if isinstance(text, str) else f"<{type(item).__name__}>")
    return " ".join(parts)


@dataclass(frozen=True)
class GatewayTool:
    """One workspace MCP tool the gateway re-exposes: the flat name the harness calls, mapped back
    to its real ``(server_id, tool_name)`` for the governed call."""

    name: str
    server_id: str
    tool_name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    #: The skill this tool was granted as. `requires:` names skills and this seam sees tools, so
    #: the mapping has to exist somewhere; it is carried here because the grant is where both facts
    #: are known at once — deriving it at dispatch would mean rebuilding it per call from data the
    #: registration no longer has.
    skill_id: str = ""
    #: The skill's pinned arguments (desktop-stacks.md §2): applied over every call, and absent
    #: from `input_schema`. A tool with pins is exposed under its skill's name, since two skills
    #: pinning the same tool differently are two different grants.
    pinned: dict[str, Any] = field(default_factory=dict)
    #: For a tool backed by an `agent` skill rather than an MCP tool: the resolved skill. The call
    #: then goes to `execute_agent_skill`, not to an MCP server; `server_id` is the literal
    #: ``"agent"`` and `tool_name` the skill id, so the flat name reads `agent__<skill>`.
    agent_skill: Any = None


#: The pseudo-server name under which `agent` skills are flattened on the gateway.
AGENT_SERVER_ID = "agent"


def build_agent_gateway_tools(skills: Iterable[Any]) -> list[GatewayTool]:
    """One gateway tool per granted `agent` skill, with the same `{input, context}` schema the
    model path offers (`agent_skill/_tool.py`)."""
    from swarmkit_runtime.agent_skill._tool import agent_tool_schema  # noqa: PLC0415

    out: list[GatewayTool] = []
    for skill in skills:
        impl = getattr(skill.raw, "implementation", None)
        desc = str(getattr(getattr(skill.raw, "metadata", None), "description", "") or "")
        out.append(
            GatewayTool(
                name=f"{AGENT_SERVER_ID}{_NAME_SEP}{skill.id}",
                server_id=AGENT_SERVER_ID,
                tool_name=skill.id,
                description=desc or f"Call the {skill.id} agent.",
                input_schema=agent_tool_schema(impl),
                skill_id=skill.id,
                agent_skill=skill,
            )
        )
    return sorted(out, key=lambda t: t.name)


@dataclass
class GatewayHandle:
    """A running gateway: the URL + bearer token to put in the harness's MCP config, and the tools
    it exposes."""

    url: str
    token: str
    tools: tuple[GatewayTool, ...]
    #: Live serving counters, owned by the running gateway. Read after the run.
    counters: dict[str, int] = field(default_factory=lambda: {"listed": 0, "called": 0})
    #: This execution's registration on the shared server. Released on exit, after which the URL
    #: 404s — a path must not outlive the governance decision that granted its tools.
    gid: str = ""

    @property
    def listed(self) -> int:
        """How many times a session asked for the tool list. An MCP client lists at session init,
        so this is non-zero for ANY session that connected — independent of whether the agent then
        chose to call anything."""
        return self.counters["listed"]

    @property
    def called(self) -> int:
        """Tool calls served. Zero can be legitimate — an agent may simply not need one."""
        return self.counters["called"]

    @property
    def reached(self) -> bool:
        """Whether any session actually saw the tool surface.

        False with tools advertised means no session ever reached the gateway: the harness ran with
        none of its granted tools, and reported success.
        """
        return self.listed > 0

    def harness_config(self) -> dict[str, Any]:
        """The harness-native MCP config (Claude Code shape) pointing at this gateway."""
        return harness_mcp_config(self.url, self.token)


def build_gateway_tools(
    granted: Iterable[tuple[str, ...] | tuple[str, str, str, str, dict[str, Any]]],
    mcp_manager: MCPClientManager,
) -> list[GatewayTool]:
    """Build the gateway's tool surface from the agent's granted ``(server_id, tool_name,
    description, skill_id)`` grants — the input schema comes from the manager's pre-fetched cache.
    Deduped by flat name, sorted for a stable surface."""
    seen: dict[str, GatewayTool] = {}
    for grant in granted:
        server_id, tool_name, description, skill_id = (str(g) for g in grant[:4])
        pinned = dict(grant[4]) if len(grant) > 4 and isinstance(grant[4], dict) else {}
        if not server_id or not tool_name:
            continue
        flat = f"{server_id}{_NAME_SEP}{skill_id if pinned else tool_name}"
        if flat in seen:
            continue
        seen[flat] = GatewayTool(
            name=flat,
            server_id=server_id,
            tool_name=tool_name,
            description=description or f"{tool_name} on {server_id}",
            input_schema=schema_without_pinned(
                mcp_manager.get_tool_input_schema(server_id, tool_name) or {"type": "object"},
                pinned,
            ),
            skill_id=skill_id,
            pinned=pinned,
        )
    return [seen[k] for k in sorted(seen)]


async def gateway_serves(url: str, token: str, timeout: float = 5.0) -> bool:
    """Whether this gateway actually serves its SSE endpoint.

    Bound and a recorded tool list are not evidence that it works. A gateway can come up, report a
    port, be audited with all its tools — and then serve nothing, which is how a harness came to run
    with none of its 33 granted tools while reporting success. The only proof is the endpoint event
    an MCP client receives on connect, so that is what this asks for.

    Cheap (one connection, closed immediately) and worth it: the alternative to knowing here is
    finding out after a full harness session has been paid for.
    """
    import httpx  # noqa: PLC0415

    try:
        async with (
            httpx.AsyncClient(timeout=timeout) as client,
            client.stream("GET", url, headers={"Authorization": f"Bearer {token}"}) as response,
        ):
            if response.status_code != 200:
                return False
            async for line in response.aiter_lines():
                if line.startswith("event:"):
                    return True
    except Exception:  # a gateway that cannot be probed is a gateway that cannot be used
        return False
    return False


def harness_mcp_config(url: str, token: str) -> dict[str, Any]:
    """The Claude-Code-shaped MCP config that points a harness at the gateway (one SSE server,
    bearer-authenticated). Other harnesses declare their own consumption in their adapter."""
    return {
        "mcpServers": {
            _GATEWAY_SERVER_NAME: {
                "type": "sse",
                "url": url,
                "headers": {"Authorization": f"Bearer {token}"},
            }
        }
    }


class _Registration:
    """One execution's slice of the shared gateway: its own transport, MCP server, tools, token,
    agent id and counters. Everything except the HTTP server is per-execution, which is where the
    isolation lives now that the server itself is shared."""

    def __init__(
        self,
        gid: str,
        token: str,
        tools: tuple[GatewayTool, ...],
        agent_id: str,
        mcp_manager: Any,
        governance: Any,
        requires: Requires | None = None,
    ) -> None:
        from mcp.server.sse import SseServerTransport  # noqa: PLC0415

        self.gid = gid
        self.token = token
        self.tools = tools
        self.agent_id = agent_id
        self.counters: dict[str, int] = {"listed": 0, "called": 0}
        self._by_name = {t.name: t for t in tools}
        self.transport = SseServerTransport(f"/gw/{gid}/messages/")
        self.server: Any = build_low_level_server(
            _GATEWAY_SERVER_NAME, list_tools=self._list, call_tool=self._call
        )
        self._mcp_manager = mcp_manager
        self._governance = governance
        #: The agent's `requires:` map, enforced at the same seam the model path uses.
        self._requires = requires or {}
        # Captured HERE, not at call time. Registration happens inside the run's task, so the run
        # scope is correct; the tool calls are served on uvicorn's tasks, which do not inherit it.
        # Without this every harness tool call would be audited with no run, and the run-scoped
        # drain (`_extract_events`) would discard it — the record would exist and reach nothing.
        self._run_id = current_run_id()
        self._labels = current_labels()
        # The whole run scope, for an `agent` tool: its executor re-enters the runtime (a child
        # run) and reads the run id, labels, trace and agent-skill context from context variables
        # that uvicorn's tasks do not carry. Running the call inside this copy restores them.
        self._context = contextvars.copy_context()

    async def _list(self) -> list[Any]:
        from mcp.types import Tool  # noqa: PLC0415

        self.counters["listed"] += 1
        return [
            Tool(
                name=t.name,
                description=t.description,
                inputSchema=tool_input_schema(t) or {"type": "object"},
            )
            for t in self.tools
        ]

    async def _call(self, name: str, arguments: dict[str, Any]) -> list[Any]:
        from mcp.types import ImageContent, TextContent  # noqa: PLC0415

        self.counters["called"] += 1
        started = time.monotonic()
        tool = self._by_name.get(name)
        if tool is None:
            # Audited, not just returned. An agent calling a tool it was not granted is a
            # governance signal, and it reached the model as ordinary text.
            await self._audit(name, arguments, "unknown tool", decision="deny", started=started)
            return [TextContent(type="text", text=f"unknown tool: {name}")]
        # Pinned arguments win, and from here on everything (policy, the call, the audit) sees
        # the set the call actually runs with (desktop-stacks.md §2).
        arguments = with_pinned(arguments, tool.pinned)
        if tool.agent_skill is not None:
            text = await self._call_agent(tool, arguments)
            from swarmkit_runtime.langgraph_compiler._skill_executor import (  # noqa: PLC0415
                is_refusal,
            )

            await self._audit(
                name,
                arguments,
                text,
                decision="deny" if is_refusal(text) else "allow",
                started=started,
            )
            return [TextContent(type="text", text=text)]
        try:
            resp = await governed_mcp_call(
                self._mcp_manager,
                self._governance,
                # The REGISTRATION's agent, never a server-wide one. A shared server that attributed
                # every call to one agent would leave a governance record that is quietly false —
                # the failure this design flagged as the one worth guarding hardest.
                agent_id=self.agent_id,
                server_id=tool.server_id,
                tool_name=tool.tool_name,
                arguments=arguments,
                skill_id=tool.skill_id,
                requires=self._requires,
                # The run captured at REGISTRATION. These calls are served on uvicorn's tasks,
                # which do not inherit the run scope — reading it here would find nothing, and a
                # prerequisite ledger keyed on "" would leak across concurrent runs.
                run_id=self._run_id,
            )
        except MCPCallDenied as exc:
            await self._audit(name, arguments, str(exc), decision="deny", started=started)
            return [TextContent(type="text", text=f"DENIED by governance: {exc}")]
        content = _to_content(resp, TextContent, ImageContent)
        await self._audit(name, arguments, _result_preview(content), started=started)
        return content

    async def _call_agent(self, tool: GatewayTool, arguments: dict[str, Any]) -> str:
        """Run an `agent` skill for the harness — the same executor, permission seam and
        `requires:` the model path uses, inside the registration's run scope."""
        import json  # noqa: PLC0415

        from swarmkit_runtime.agent_skill._executor import execute_agent_skill  # noqa: PLC0415

        task = asyncio.create_task(
            execute_agent_skill(
                tool.agent_skill,
                input_text=json.dumps(arguments),
                governance=self._governance,
                agent_id=self.agent_id,
                requires=self._requires,
            ),
            context=self._context,
        )
        try:
            return await task
        except Exception as exc:
            logger.warning("agent tool %r failed", tool.name, exc_info=True)
            return f"[skill:{tool.skill_id}] {exc}"

    async def _audit(
        self,
        name: str,
        arguments: dict[str, Any],
        result: str,
        *,
        decision: Literal["allow", "deny"] = "allow",
        started: float,
    ) -> None:
        """Record one harness tool call, in the shape the model tool loop already emits.

        Same `skill.executed` event and fields, so every existing reader works unchanged — the
        point is coverage, not a new format (`_tool_loop._record_tool_call`).

        Until now a harness run recorded `executor.mcp_usage: advertised 43, calls 55` and nothing
        about WHICH tools. For a research task the tool list IS the deliverable, and "called it and
        ignored the answer" was indistinguishable from "never called it" — a distinction that cost
        a wrong diagnosis.
        """
        from datetime import UTC, datetime  # noqa: PLC0415

        from swarmkit_runtime.governance import AuditEvent  # noqa: PLC0415

        try:
            await self._governance.record_event(
                AuditEvent(
                    event_type="skill.executed",
                    agent_id=self.agent_id,
                    timestamp=datetime.now(tz=UTC),
                    skill_id=name,
                    policy_decision=decision,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    payload={"inputs": arguments, "outputs": {"result": result[:1000]}},
                    run_id=self._run_id,
                    labels=dict(self._labels),
                )
            )
        except Exception:
            # A tool call must not fail because its audit did. The counters still move, and the
            # gateway's job is to serve the call.
            logger.warning("failed to audit harness tool call %r", name, exc_info=True)


class _SharedGatewayServer:
    """One uvicorn server per (process, bind host), shared by every execution.

    A server per EXECUTION is what breaks: a process serves roughly three and every later one comes
    up bound, audited with its full tool list, and serving nothing — measured, with churn, teardown,
    task leaks, port reuse and a teardown race each ruled out, and a delay making it worse rather
    than better (`design/details/shared-mcp-gateway.md`). The first instance in a process works, so
    there is exactly one.

    Reference-counted: starts on the first registration, stops on the last, so a process that runs
    no harness node never opens a socket.
    """

    def __init__(self, host: str) -> None:
        self._host = host
        self._regs: dict[str, _Registration] = {}
        self._server: Any = None
        self._task: Any = None
        self._port = 0
        self._loop: Any = None
        self._lock = asyncio.Lock()

    def _lookup(self, path: str) -> _Registration | None:
        parts = [p for p in path.split("/") if p]
        return self._regs.get(parts[1]) if len(parts) > 1 and parts[0] == "gw" else None

    @staticmethod
    def _bearer(headers: Any) -> str:
        found = {k.decode().lower(): v.decode() for k, v in headers}.get("authorization", "")
        return str(found)

    def _authed(self, reg: _Registration | None, scope: Any) -> bool:
        """A token authorises ONE registration, not the gateway. Checked against the registration
        the path names, so a token minted for A is rejected on B's path."""
        return reg is not None and self._bearer(scope.get("headers", [])) == f"Bearer {reg.token}"

    def _build_app(self) -> Any:
        from starlette.applications import Starlette  # noqa: PLC0415
        from starlette.responses import JSONResponse, Response  # noqa: PLC0415
        from starlette.routing import Mount, Route  # noqa: PLC0415

        class _AlreadyStreamed(Response):
            """A Response that writes nothing new, because the SSE handler already streamed.

            Starlette's request-response route requires a Response back, and returning a real one
            sends a SECOND `http.response.start` on a connection `connect_sse` already began — the
            ASGI protocol error seen in the wild. Sending NOTHING is not the fix either: the
            response never completes and teardown blocks on it. A terminal empty body ends the
            exchange cleanly.
            """

            async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
                with contextlib.suppress(RuntimeError):
                    await send({"type": "http.response.body", "body": b"", "more_body": False})

        async def sse_endpoint(request: Any) -> Any:
            reg = self._lookup(request.scope["path"])
            if reg is None:
                # A released registration 404s: a URL must not outlive the grant that created it.
                return JSONResponse({"error": "unknown gateway"}, status_code=404)
            if not self._authed(reg, request.scope):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            async with reg.transport.connect_sse(request.scope, request.receive, request._send) as (
                read,
                write,
            ):
                await reg.server.run(read, write, reg.server.create_initialization_options())
            return _AlreadyStreamed()

        async def post_endpoint(scope: Any, receive: Any, send: Any) -> None:
            reg = self._lookup(scope["path"])
            if reg is None:
                await JSONResponse({"error": "unknown gateway"}, status_code=404)(
                    scope, receive, send
                )
                return
            if not self._authed(reg, scope):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
                return
            await reg.transport.handle_post_message(scope, receive, send)

        return Starlette(
            routes=[Route("/gw/{gid}/sse", endpoint=sse_endpoint), Mount("/gw", app=post_endpoint)]
        )

    async def _ensure_started(self) -> None:
        # A running server belongs to the event loop that started it. The registry is process-wide,
        # so a SECOND loop in the same process — a later `asyncio.run`, another test — would find a
        # server marked started whose serve task is on a loop that has closed, hand out its URL, and
        # serve nothing: the original bug, reintroduced through the back door. Bound to its loop,
        # and replaced when the loop changes.
        loop = asyncio.get_running_loop()
        if self._server is not None and self._loop is loop and not loop.is_closed():
            return
        if self._server is not None:
            self._server, self._task, self._port = None, None, 0
            self._regs.clear()
        import uvicorn  # noqa: PLC0415

        config = uvicorn.Config(
            self._build_app(), host=self._host, port=0, log_level="warning", lifespan="off"
        )
        server = uvicorn.Server(config)
        task = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.02)
        self._server, self._task, self._loop = server, task, loop
        self._port = server.servers[0].sockets[0].getsockname()[1]

    async def register(
        self,
        tools: Sequence[GatewayTool],
        mcp_manager: Any,
        governance: Any,
        *,
        agent_id: str,
        advertise_host: str | None,
        requires: Requires | None = None,
    ) -> GatewayHandle:
        async with self._lock:
            await self._ensure_started()
            # Unguessable, so a path cannot be walked from a neighbouring execution.
            gid = secrets.token_urlsafe(16)
            reg = _Registration(
                gid,
                secrets.token_urlsafe(24),
                tuple(tools),
                agent_id,
                mcp_manager,
                governance,
                requires,
            )
            self._regs[gid] = reg
            url = f"http://{advertise_host or self._host}:{self._port}/gw/{gid}/sse"
            return GatewayHandle(
                url=url, token=reg.token, tools=reg.tools, counters=reg.counters, gid=gid
            )

    async def release(self, gid: str) -> None:
        """Drop the registration. The SERVER stays up for the life of the process.

        Stopping it when idle was the first version of this, and it reproduced the very bug the
        design exists to fix: executions are usually SEQUENTIAL, so the count returns to zero
        between them, the server stops, and the next execution starts a fresh one — a server per
        execution again, measured at 2/7 healthy. Lazy start already gives the property that
        mattered (a process with no harness node never opens a socket); eagerly stopping gives
        nothing and costs everything.
        """
        async with self._lock:
            self._regs.pop(gid, None)


#: One shared server per bind host. Keyed, because a container sandbox needs `0.0.0.0` while a
#: local one uses loopback, and a server already bound to loopback cannot serve the container.
_SERVERS: dict[str, _SharedGatewayServer] = {}


@asynccontextmanager
async def mcp_gateway(
    tools: Sequence[GatewayTool],
    #: None is allowed when every tool is agent-backed — a harness with `agent` grants and no
    #: MCP grants still gets a gateway.
    mcp_manager: MCPClientManager | None,
    governance: GovernanceProvider | None,
    *,
    agent_id: str,
    host: str = "127.0.0.1",
    advertise_host: str | None = None,
    token: str | None = None,
    requires: Requires | None = None,
) -> AsyncIterator[GatewayHandle]:
    """Register this execution on the process's shared gateway; release it on exit.

    Same contract as before — the caller gets a URL and a bearer token exposing exactly the tools it
    was granted, governed and audited. What changed is underneath: the HTTP server is shared and
    only the registration is per-execution, because a server per execution is what stops working
    after the first few in a process (`design/details/shared-mcp-gateway.md`).
    """
    server = _SERVERS.setdefault(host, _SharedGatewayServer(host))
    handle = await server.register(
        tools,
        mcp_manager,
        governance,
        agent_id=agent_id,
        advertise_host=advertise_host,
        requires=requires,
    )
    try:
        yield handle
    finally:
        await server.release(handle.gid)


def _to_content(resp: Any, text_content: type, image_content: type | None = None) -> list[Any]:
    """Flatten a ToolResponse into MCP content blocks — text AND images.

    This used to read ``.text`` off every block and keep only what had one. ``ImageContent`` carries
    ``.data`` (base64) + ``.mimeType`` and no ``.text``, so every image was skipped; a response that
    was *only* images left ``out`` empty and fell through to ``str(data)``, delivering the repr
    ``Image: screen1.png (.png, 14960 bytes base64)``.

    The tool call succeeded, the bytes were read, and the picture was discarded in the last step
    before the harness saw it — while the trace showed a green tool call. An agent asked to describe
    a screenshot could then only stall or fabricate.

    A **model** node has always rendered these correctly (`_skill_executor` builds a real image
    block). The gateway is the harness's only route to MCP, so the same skill on the same workspace
    worked on a model node and silently degraded on a harness. Matching the model path here is what
    makes an executor an implementation detail rather than a capability difference.
    """
    data = getattr(resp, "data", resp)
    content = getattr(data, "content", None)
    if content:
        out: list[Any] = []
        for block in content:
            text = getattr(block, "text", None)
            if text:
                out.append(text_content(type="text", text=text))
                continue
            # Same discriminator the model path uses, rather than sniffing for attributes: a text
            # block with an empty string should not be mistaken for an image.
            if image_content is not None and getattr(block, "type", None) == "image":
                b64 = getattr(block, "data", None)
                mime = getattr(block, "mimeType", None)
                if b64 and mime:
                    out.append(image_content(type="image", data=b64, mimeType=mime))
        if out:
            return out
    return [text_content(type="text", text=str(data))]


__all__ = [
    "GatewayHandle",
    "GatewayTool",
    "build_gateway_tools",
    "harness_mcp_config",
    "mcp_gateway",
]
