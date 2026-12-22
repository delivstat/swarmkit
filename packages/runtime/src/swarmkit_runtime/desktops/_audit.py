"""Desktop actions in the audit log, from the runtime's side of the call.

design/details/disposable-desktops.md ("Audit") and resumable-approvals.md (slice 4). The desktop
server is a separate process with no governance provider, so the runtime records what happened:

- ``desktop.<action>`` for every call to a desktop tool (``desktop.click``, ``desktop.type``, …):
  the desktop, the action, the call's inputs, and the outcome (``ok``, ``error`` or ``denied``);
- ``desktop.rejected`` when a refused call applied a profile's ``on_reject``;
- ``desktop.run_ended`` when a run's end destroyed its desktops;
- for desktop profiles an agent designed (agent-designed-desktops.md §2):
  ``desktop.profile_proposed`` (its id, hash and what was changed to fit),
  ``desktop.profile_approved`` (a person's first create from it, which they approved),
  ``desktop.profile_built`` (each package's installed version, the apt sources and the image) and
  ``desktop.profile_rejected`` (a person refused to create it).

**Screenshots are stored, not logged.** Each image a call returned is put once into the
workspace's artifact store (``StorageService``: database, filesystem or S3, as configured) under
``<run>/desktop-screenshots/<sha256>.png``, and the event carries the reference, the hash and the
size, never the bytes. The same picture taken twice in a run is stored once.

**Typed text** is in the event's ``inputs``, and the event carries the skill id, so the workspace's
audit rules for that skill apply when it is persisted: ``audit: {redact: ["$.text"]}`` on a typing
skill keeps it out of the log, and ``log_inputs: none`` drops the inputs altogether.

Recording never fails the call: the action already happened, and an audit or storage problem is
logged rather than turned into a tool error the model would act on.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from swarmkit_runtime.governance import GovernanceProvider

_log = logging.getLogger(__name__)

#: The stage name screenshots are stored under in the artifact store.
SCREENSHOT_STAGE = "desktop-screenshots"


def _store_one(workspace_root: Path, run_id: str, data_b64: str, sha: str) -> str:
    from swarmkit_runtime.persistence._service import storage_for_workspace  # noqa: PLC0415

    store = storage_for_workspace(workspace_root).artifact_store()
    return str(store.put(run_id, SCREENSHOT_STAGE, data_b64, name=f"{sha}.png"))


async def store_screenshots(
    images: list[tuple[str, str]], *, workspace_root: Path | None, run_id: str
) -> list[dict[str, Any]]:
    """Store each ``(base64 data, media type)`` image; describe each for an audit event.

    The description always has the hash and size. ``ref`` is set when the image was stored, and is
    None when there is no workspace or run to store it under or the store failed (logged).
    """
    described: list[dict[str, Any]] = []
    seen: dict[str, str | None] = {}
    for data_b64, media_type in images:
        try:
            raw = base64.b64decode(data_b64, validate=True)
        except (binascii.Error, ValueError):
            described.append({"ref": None, "sha256": None, "bytes": 0, "media_type": media_type})
            continue
        sha = hashlib.sha256(raw).hexdigest()
        if sha not in seen:
            ref: str | None = None
            if workspace_root is not None and run_id:
                try:
                    # Off the event loop: the store may be a database or S3.
                    ref = await asyncio.to_thread(_store_one, workspace_root, run_id, data_b64, sha)
                except Exception:
                    _log.warning("could not store a desktop screenshot (%s)", sha[:12])
            seen[sha] = ref
        described.append(
            {"ref": seen[sha], "sha256": sha, "bytes": len(raw), "media_type": media_type}
        )
    return described


async def _record(
    governance: GovernanceProvider | None,
    event_type: str,
    agent_id: str,
    payload: dict[str, Any],
    *,
    skill_id: str | None = None,
) -> None:
    if governance is None:
        return
    from swarmkit_runtime.governance import AuditEvent  # noqa: PLC0415

    try:
        await governance.record_event(
            AuditEvent(
                event_type=event_type,
                agent_id=agent_id,
                timestamp=datetime.now(tz=UTC),
                skill_id=skill_id,
                payload=payload,
            )
        )
    except Exception:
        _log.warning("could not record %s", event_type)


async def record_desktop_action(
    governance: GovernanceProvider | None,
    *,
    agent_id: str,
    skill_id: str,
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any] | None,
    outcome: str,
    images: list[tuple[str, str]] | None = None,
    workspace_root: Path | None = None,
    run_id: str = "",
    reason: str = "",
    result_text: str = "",
) -> None:
    """``desktop.<action>`` for one call to a desktop tool. A create names its new desktop, which
    only the result knows."""
    args = dict(arguments or {})
    desktop_id = str(args.get("desktop_id", ""))
    stack: Any = None
    designed: Any = None
    result: Any = {}
    if tool_name in _RESULT_TOOLS and result_text.startswith("{"):
        try:
            result = json.loads(result_text.split("\n[source:", 1)[0])
        except json.JSONDecodeError:
            result = {}
        if isinstance(result, dict):
            if tool_name == "desktop_create":
                desktop_id, stack = desktop_id or str(result.get("id", "")), result.get("stack")
                designed = result.get("agent_profile")
            elif tool_name == "desktop_stack_propose":  # its reference, hash and what it asks for
                stack = {k: result.get(k) for k in ("ref", "sha256", "findings")}
    if tool_name == "desktop_profile_propose":
        await _record(
            governance,
            "desktop.profile_proposed",
            agent_id,
            {
                "server": server_id,
                "inputs": args,
                "outcome": outcome,
                **(
                    {k: result.get(k) for k in ("id", "sha256", "notes")}
                    if isinstance(result, dict)
                    else {}
                ),
                **({"reason": reason[:500]} if reason else {}),
            },
            skill_id=skill_id or None,
        )
        return
    payload: dict[str, Any] = {
        "server": server_id,
        "desktop_id": desktop_id,
        "action": tool_name.removeprefix("desktop_"),
        "inputs": args,
        "outcome": outcome,
        "screenshots": await store_screenshots(
            images or [], workspace_root=workspace_root, run_id=run_id
        ),
    }
    if stack:
        payload["stack"] = stack  # which compose file ran, its hash and what it asks for
    if reason:
        payload["reason"] = reason[:500]
    if isinstance(designed, dict):
        payload["agent_profile"] = {k: designed.get(k) for k in ("id", "sha256", "owner")}
    await _record(
        governance, f"desktop.{payload['action']}", agent_id, payload, skill_id=skill_id or None
    )
    await _record_designed(governance, agent_id, server_id, tool_name, args, outcome, designed)


_RESULT_TOOLS = ("desktop_create", "desktop_stack_propose", "desktop_profile_propose")


async def _record_designed(
    governance: GovernanceProvider | None,
    agent_id: str,
    server_id: str,
    tool_name: str,
    args: dict[str, Any],
    outcome: str,
    designed: Any,
) -> None:
    """The events about an agent-designed profile that a create produces."""
    profile = str(args.get("profile", ""))
    if tool_name != "desktop_create" or not profile.startswith("agent:"):
        return
    if outcome == "denied":
        await _record(
            governance,
            "desktop.profile_rejected",
            agent_id,
            {"server": server_id, "id": profile},
        )
        return
    if not isinstance(designed, dict):
        return
    base = {
        "server": server_id,
        "id": designed.get("id"),
        "sha256": designed.get("sha256"),
        "owner": designed.get("owner"),
        "person": designed.get("person"),
    }
    if designed.get("first_use"):
        await _record(governance, "desktop.profile_approved", agent_id, base)
    if isinstance(designed.get("built"), dict):
        await _record(governance, "desktop.profile_built", agent_id, {**base, **designed["built"]})


async def record_desktop_rejected(
    governance: GovernanceProvider | None,
    *,
    agent_id: str,
    server_id: str,
    desktop_id: str,
    status: str,
    on_reject: str,
) -> None:
    """``desktop.rejected``: a refused call applied the desktop profile's ``on_reject``."""
    await _record(
        governance,
        "desktop.rejected",
        agent_id,
        {"server": server_id, "desktop_id": desktop_id, "answer": status, "on_reject": on_reject},
    )


async def record_run_ended(
    governance: GovernanceProvider | None, *, run_id: str, ended: dict[str, list[str]]
) -> None:
    """``desktop.run_ended``: the run's end destroyed these desktops (``{server: [ids]}``)."""
    if any(ended.values()):
        await _record(
            governance, "desktop.run_ended", "runtime", {"run_id": run_id, "desktops": ended}
        )


async def record_profile_event(
    governance: Any, event_type: str, actor: str, payload: dict[str, Any]
) -> None:
    """One ``desktop.profile_*`` event from the HTTP routes or the CLI (shared, unshared,
    deleted, orphaned). Best-effort: a failing audit store is logged and doesn't undo the act."""
    if governance is None:
        return
    from swarmkit_runtime.governance import AuditEvent  # noqa: PLC0415

    try:
        await governance.record_event(
            AuditEvent(
                event_type=event_type,
                agent_id=actor,
                timestamp=datetime.now(tz=UTC),
                payload={**payload, "actor": actor},
            )
        )
    except Exception:
        _log.warning("couldn't record %s for %s", event_type, actor, exc_info=True)
