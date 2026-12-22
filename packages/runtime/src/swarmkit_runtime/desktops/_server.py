"""``swarmkit desktop-server``: the desktop tools as an MCP server (stdio).

Declared in a workspace like any MCP server, so every tool is an ``mcp_tool`` skill and goes
through ``governed_mcp_call``::

    mcp_servers:
      - id: desktops
        transport: stdio
        command: ["swarmkit", "desktop-server", "--workspace", "."]

Each tool says whether it only reads (MCP's ``readOnlyHint``), which the runtime uses unless the
workspace declares the tool's ``effects`` itself. Every input tool returns a fresh screenshot by
default, so the model sees what its action did without spending a turn on it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import signal
import sys
from pathlib import Path
from typing import Any

from mcp.types import ImageContent, TextContent, ToolAnnotations

from swarmkit_runtime.mcp._sdk_compat import MCPServerClass

from ._backend import ContainerBackend
from ._manager import DesktopError, DesktopManager
from ._profiles import load_desktops_config

server = MCPServerClass("swarmkit-desktops")
_manager: DesktopManager | None = None

_READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False)
_WRITE = ToolAnnotations(readOnlyHint=False)
_BUTTONS = {"left": "1", "middle": "2", "right": "3"}
_KEYS = re.compile(r"^[A-Za-z0-9_+ -]{1,100}$")
_MAX_TYPE = 4000
_SETTLE_S = 0.5  # let the app redraw before the screenshot that shows the effect

Content = list[TextContent | ImageContent]


def _mgr() -> DesktopManager:
    if _manager is None:
        raise DesktopError("the desktop server has no workspace loaded")
    return _manager


def _text(value: str | dict[str, Any]) -> TextContent:
    body = value if isinstance(value, str) else json.dumps(value, indent=2)
    return TextContent(type="text", text=body)


async def _shot(desktop_id: str) -> ImageContent:
    png = await _mgr().backend.screenshot(desktop_id)
    return ImageContent(
        type="image", data=base64.standard_b64encode(png).decode(), mimeType="image/png"
    )


async def _after(desktop_id: str, done: str, screenshot: bool) -> Content:
    if not screenshot:
        return [_text(done)]
    await asyncio.sleep(_SETTLE_S)
    return [_text(done), await _shot(desktop_id)]


def _error(exc: Exception) -> Content:
    return [_text(f"ERROR: {exc}")]


#: The ``_meta`` key the runtime sets on every call to a desktop server: the calling run.
RUN_META_KEY = "swarmkit/run_id"
#: The value `desktop_type_secret` types, sent by the runtime in the call's `_meta`, never as an
#: argument: arguments are what the model wrote and what the audit records (connect-in-chat 6c).
SECRET_META_KEY = "swarmkit/secret"


def _meta(key: str) -> str:
    """A string the caller sent in this call's `_meta`, or "" outside a request or when absent."""
    try:
        meta = server.get_context().request_context.meta
    except (LookupError, ValueError, AttributeError):
        return ""
    extra = getattr(meta, "model_extra", None) or {}
    value = extra.get(key, "")
    return value if isinstance(value, str) else ""


def _calling_run() -> str:
    """The run this call came from, or "" outside a request or when the caller sent none."""
    return _meta(RUN_META_KEY)


#: The person the calling run acts for, set by the runtime: whose agent profiles a call sees.
PRINCIPAL_META_KEY = "swarmkit/principal"


def _calling_person() -> str:
    return _meta(PRINCIPAL_META_KEY)


def _in_screen(desktop_id: str, x: int, y: int) -> None:
    p = _mgr().get(desktop_id).profile
    if not (0 <= x < p.width and 0 <= y < p.height):
        raise DesktopError(f"({x},{y}) is off the {p.width}x{p.height} screen")


@server.tool(annotations=_READ)
async def desktop_profiles() -> str:
    """List the desktop profiles this workspace allows: what each has installed, its screen,
    its network, and its time limit, then the ones you designed. Pass a profile id to
    desktop_create. If none fits the task, design one with desktop_profile_propose."""
    try:
        return "\n".join(_mgr().profile_listing(_calling_person())) or "no profiles yet"
    except DesktopError as exc:
        return f"ERROR: {exc}"


@server.tool(annotations=_WRITE)
async def desktop_profile_propose(
    name: str,
    description: str,
    packages: list[str] | None = None,
    start: list[list[str]] | None = None,
    network: str = "deny",
    allow: list[str] | None = None,
    limits: dict[str, float] | None = None,
    approve: list[str] | None = None,
    base: str = "",
    secrets: list[str] | None = None,
) -> str:
    """Design a desktop for the task when no profile in desktop_profiles fits. Starts nothing.

    name: short id (lowercase, digits, -). description: what it's for and what's on it.
    packages: Debian apt packages, e.g. ["firefox-esr", "libreoffice-calc"]. start: programs to
    open at start, each an argv list, e.g. [["firefox-esr", "https://example.org"]]. network:
    "deny" (none), "allowlist" (only the hosts in allow), or "internet" (any public website,
    nothing local); choose the narrowest that does the task. limits: {cpus, memory_mb,
    ttl_seconds}; a browser needs memory_mb 3072 or more. approve: actions that should ask the
    person first (click, type, key, scroll, destroy).

    Returns the profile id for desktop_create(profile=<id>). The first create from it waits for
    the person you're working for to approve it, with every package shown to them. A refusal
    lists every reason; fix them all and propose again."""
    try:
        stored = _mgr().propose_profile(
            name=name,
            description=description,
            packages=packages or [],
            start=start or [],
            network=network,
            allow=allow or [],
            limits=dict(limits or {}),
            approve=approve or [],
            base=base,
            secrets=secrets,
            person=_calling_person(),
            run_id=_calling_run(),
        )
    except DesktopError as exc:
        return f"ERROR: {exc}"
    return json.dumps({"id": stored.id, "sha256": stored.sha256, "notes": list(stored.notes)})


@server.tool(annotations=_READ)
async def desktop_profile_show(id: str) -> str:
    """Show a profile an agent designed: what it installs, starts and reaches, its limits, what
    asks first, and whether you've approved it."""
    try:
        return _mgr().show_profile(id, _calling_person())
    except DesktopError as exc:
        return f"ERROR: {exc}"


@server.tool(annotations=_WRITE)
async def desktop_create(profile: str, stack: str = "") -> Content:
    """Start a new desktop from a profile (see desktop_profiles). Returns its id and a
    screenshot. It is destroyed when you call desktop_destroy, or at its time limit.
    stack: a compose file the profile lists, to bring up with the desktop; empty for the
    profile's default."""
    try:
        d = await _mgr().create(
            profile, run_id=_calling_run(), stack=stack, person=_calling_person()
        )
        info: dict[str, Any] = {
            "id": d.id,
            "profile": d.profile.id,
            "screen": f"{d.profile.width}x{d.profile.height}",
            "expires_in_seconds": int(d.expires - d.created),
        }
        if d.agent_profile is not None:
            info["agent_profile"] = d.agent_profile  # what ran, for the audit (runtime side)
        if d.stack is not None:
            info["stack"] = {
                "file": d.stack.source.name,
                "sha256": d.stack.sha256,
                "summary": list(d.stack.findings),
            }
        return [_text(info), await _shot(d.id)]
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_READ)
async def desktop_list() -> str:
    """List the desktops this server is running, with their profiles and time left."""
    m = _mgr()
    now = m._clock()
    rows = [f"{d.id}: {d.profile.id}, {max(0, int(d.expires - now))}s left" for d in m.owned()]
    return "\n".join(rows) or "No desktops running."


@server.tool(annotations=_READ)
async def desktop_screenshot(desktop_id: str) -> Content:
    """Take a screenshot of a desktop. Coordinates for desktop_click are pixels from the
    top-left corner of this image."""
    try:
        d = _mgr().get(desktop_id)
        return [await _shot(d.id), _text(f"{d.profile.width}x{d.profile.height} screen")]
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_WRITE)
async def desktop_click(
    desktop_id: str,
    x: int,
    y: int,
    button: str = "left",
    double: bool = False,
    screenshot: bool = True,
) -> Content:
    """Click at (x, y) on the desktop, in screenshot pixels. button: left, middle or right.
    double: true for a double click. Returns a screenshot unless screenshot is false."""
    try:
        if button not in _BUTTONS:
            raise DesktopError(f"button must be one of {', '.join(_BUTTONS)}")
        _in_screen(desktop_id, x, y)
        repeat = "2" if double else "1"
        await _mgr().backend.xdotool(
            desktop_id, "mousemove", str(x), str(y), "click", "--repeat", repeat, _BUTTONS[button]
        )
        what = f"{'Double-clicked' if double else 'Clicked'} {button} at ({x},{y})."
        return await _after(desktop_id, what, screenshot)
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_WRITE)
async def desktop_type(desktop_id: str, text: str, screenshot: bool = True) -> Content:
    """Type text into whatever has focus on the desktop (click a field first). Returns a
    screenshot unless screenshot is false."""
    try:
        _mgr().get(desktop_id)
        if len(text) > _MAX_TYPE:
            raise DesktopError(f"text is {len(text)} characters; the limit is {_MAX_TYPE}")
        await _mgr().backend.xdotool(desktop_id, "type", "--delay", "20", "--", text)
        return await _after(desktop_id, f"Typed {len(text)} characters.", screenshot)
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_WRITE)
async def desktop_type_secret(desktop_id: str, credential: str, screenshot: bool = True) -> Content:
    """Type a saved credential, such as a password, into the field that has focus (click it
    first). You name the credential; SwarmKit types its value, which you never see. Only the
    credentials this desktop's profile lists in `secrets:`, and each use waits for a person's
    approval. Returns a screenshot unless screenshot is false."""
    try:
        desktop = _mgr().get(desktop_id)
        if credential not in desktop.profile.secrets:
            listed = ", ".join(sorted(desktop.profile.secrets)) or "none"
            raise DesktopError(
                f"profile {desktop.profile.id!r} doesn't allow typing {credential!r} "
                f"(its secrets: {listed})"
            )
        value = _meta(SECRET_META_KEY)
        if not value:
            raise DesktopError("no value to type: only the SwarmKit runtime can fill it in")
        if len(value) > _MAX_TYPE:
            raise DesktopError(f"the value is longer than {_MAX_TYPE} characters")
        await _mgr().backend.xdotool(desktop_id, "type", "--delay", "20", "--", value)
        return await _after(
            desktop_id, f"Typed {credential} ({len(value)} characters).", screenshot
        )
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_READ)
async def desktop_secret_allowed(desktop_id: str, credential: str) -> str:
    """Called by the SwarmKit runtime, not by agents: may this desktop's profile type this
    credential? Returns "" when it may, or why not."""
    try:
        desktop = _mgr().get(desktop_id)
    except DesktopError as exc:
        return str(exc)
    if credential in desktop.profile.secrets:
        return ""
    listed = ", ".join(sorted(desktop.profile.secrets)) or "none"
    profile = desktop.profile.id
    return f"profile {profile!r} doesn't allow typing {credential!r} (its secrets: {listed})"


@server.tool(annotations=_WRITE)
async def desktop_key(desktop_id: str, keys: str, screenshot: bool = True) -> Content:
    """Press a key or combination: Return, Tab, Escape, ctrl+s, ctrl+shift+t, alt+F4.
    Several, separated by spaces, are pressed in turn. Returns a screenshot unless screenshot
    is false."""
    try:
        _mgr().get(desktop_id)
        if not _KEYS.match(keys):
            raise DesktopError(f"not a key name: {keys!r}")
        await _mgr().backend.xdotool(desktop_id, "key", "--", *keys.split())
        return await _after(desktop_id, f"Pressed {keys}.", screenshot)
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_WRITE)
async def desktop_scroll(
    desktop_id: str,
    dy: int,
    dx: int = 0,
    x: int | None = None,
    y: int | None = None,
    screenshot: bool = True,
) -> Content:
    """Scroll by mouse-wheel steps: dy > 0 scrolls down, dy < 0 up; dx > 0 right, dx < 0 left.
    With x and y, the pointer moves there first. Returns a screenshot unless screenshot is
    false."""
    try:
        _mgr().get(desktop_id)
        if abs(dy) > 50 or abs(dx) > 50:
            raise DesktopError("scroll at most 50 steps at a time")
        if x is not None and y is not None:
            _in_screen(desktop_id, x, y)
            await _mgr().backend.xdotool(desktop_id, "mousemove", str(x), str(y))
        for steps, back, forward in ((dy, "4", "5"), (dx, "6", "7")):
            if steps:
                button = forward if steps > 0 else back
                await _mgr().backend.xdotool(
                    desktop_id, "click", "--repeat", str(abs(steps)), button
                )
        return await _after(desktop_id, f"Scrolled dy={dy} dx={dx}.", screenshot)
    except DesktopError as exc:
        return _error(exc)


@server.tool(annotations=_WRITE)
async def desktop_destroy(desktop_id: str) -> str:
    """Destroy a desktop and everything on it. Do this when the task is finished."""
    try:
        await _mgr().destroy(desktop_id)
        return f"Destroyed {desktop_id}."
    except DesktopError as exc:
        return f"ERROR: {exc}"


# ---- lifecycle calls from the runtime (resumable-approvals.md §3, §5) ------------------------
# Not agent actions: the runtime makes them, and no skill needs to offer them. If one is offered
# anyway, an agent can do nothing with it that desktop_destroy doesn't already let it do.


@server.tool(annotations=_WRITE)
async def desktop_rejected(desktop_id: str) -> str:
    """Called by the SwarmKit runtime, not by agents: a call to this desktop was rejected or
    expired. Applies the profile's on_reject and returns {"on_reject", "message"} as JSON."""
    try:
        action, message = await _mgr().rejected(desktop_id)
    except DesktopError as exc:
        action, message = "keep", f"ERROR: {exc}"
    return json.dumps({"on_reject": action, "message": message})


@server.tool(annotations=_WRITE)
async def desktop_stack_propose(
    profile: str, name: str, compose: str, files: dict[str, str] | None = None
) -> str:
    """Propose a stack to run beside a desktop: a compose file with a service named "desktop"
    (it may set only depends_on and environment) plus the services it needs, and any files they
    use (build contexts, scripts, seed data) as {relative path: text}. Starts nothing. Returns a
    reference for desktop_create(profile, stack=<reference>), which waits for a person to approve
    it. A refusal lists every reason; fix them all and propose again."""
    try:
        stored = _mgr().propose_stack(profile, name, compose, files or {}, run_id=_calling_run())
    except DesktopError as exc:
        return f"ERROR: {exc}"
    return json.dumps(
        {"ref": stored.ref, "sha256": stored.sha256, "findings": list(stored.findings)}
    )


@server.tool(annotations=_READ)
async def desktop_stack_show(ref: str) -> str:
    """Show a proposed stack: its hash, what it asks for, and every file in it."""
    try:
        return _mgr().show_stack(ref)
    except DesktopError as exc:
        return f"ERROR: {exc}"


@server.tool(annotations=_READ)
async def desktop_approval(
    tool: str, desktop_id: str = "", profile: str = "", stack: str = ""
) -> str:
    """Called by the SwarmKit runtime, not by agents: does this call need a person's approval
    under its profile's `approve:` list? Returns "strict" or ""."""
    needed = _mgr().requires_approval(
        tool, desktop_id=desktop_id, profile_id=profile, stack=stack, person=_calling_person()
    )
    return "strict" if needed else ""


@server.tool(annotations=_WRITE)
async def desktop_end_run() -> str:
    """Called by the SwarmKit runtime, not by agents: the calling run has ended. Destroys the
    desktops it created; returns {"ended": [ids]} as JSON."""
    ended = await _mgr().end_run(_calling_run())
    return json.dumps({"ended": ended})


def run_server(workspace: Path) -> None:
    """Load the workspace's profiles, clear its orphaned desktops, and serve over stdio."""
    global _manager  # noqa: PLW0603 - one manager per server process, set once at start
    config = load_desktops_config(workspace)
    _manager = DesktopManager(config, ContainerBackend())
    swept = asyncio.run(_manager.sweep())
    if swept:
        print(f"removed {len(swept)} orphaned desktop(s): {', '.join(swept)}", file=sys.stderr)
    if adopted := _manager.adopted():
        print(f"adopted {len(adopted)} desktop(s) kept for a parked run: {', '.join(adopted)}",
              file=sys.stderr)  # fmt: skip

    def _stop(_signum: int, _frame: object) -> None:
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, _stop)
    try:
        server.run()
    finally:
        _manager.shutdown_now()
