"""Leases: who owns a desktop, when it must die, and how many may run.

A desktop ends in one of four ways, and only the first depends on the agent:

1. the agent calls ``desktop_destroy``;
2. its time limit (``ttl_seconds``) passes, and the reaper removes it (the guest also ends itself);
3. the server that created it exits: ``shutdown_now`` removes everything it owns;
4. the server was killed instead: the next server to start for the workspace finds a desktop
   whose owner process is gone and removes it (``sweep``).

Every container carries its lease as labels, so (2) and (4) work across processes, and a desktop
never depends on this process's memory to be cleaned up.

**Holds** (design/details/resumable-approvals.md §4). While a call to a desktop waits for a person
(a pending review item names it), its ttl clock is paused: each reaper pass adds the time waited.
It never passes the deadline label, ``created + max(ttl_seconds, hold_seconds)``, which no desktop
outlives. A server that exits while one of its desktops is awaited keeps it: the guest's clock is
moved to the deadline and marked with the working time it had left, and the next server for the
workspace adopts it at startup and gives that time back. The run that parked comes back to the
desktop it left.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import secrets
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

from . import _agent_profiles as agent_profiles
from . import _agent_stacks as agent_stacks
from ._backend import LABEL, DesktopBackend, RunningDesktop
from ._profiles import (
    PROXIED,
    DesktopProfile,
    DesktopsConfig,
    DesktopsConfigError,
    StackRef,
    profile_from_proposal,
)
from ._stack import AgentStackRules, StackError, StackPlan, plan_stack

if TYPE_CHECKING:
    from swarmkit_runtime.executors._egress import EgressWiring

_logger = logging.getLogger(__name__)

L_WORKSPACE = f"{LABEL}.workspace"
L_OWNER = f"{LABEL}.owner"
#: Before holds: the end of the ttl. Read only for desktops started by an older server.
L_EXPIRES = f"{LABEL}.expires"
#: The hard end, ``created + max_lifetime``: no desktop outlives it, held or not, so another
#: process may remove a desktop past it without asking anyone.
L_DEADLINE = f"{LABEL}.deadline"
L_CREATED = f"{LABEL}.created"
L_PROFILE = f"{LABEL}.profile"
#: The run that created it, from the MCP call's ``_meta`` (resumable-approvals.md §5).
L_RUN = f"{LABEL}.run"
REAP_EVERY_S = 15.0
#: A held desktop always has at least this long left, so it can't end between two reaper passes.
HOLD_MARGIN_S = 4 * REAP_EVERY_S


class DesktopError(RuntimeError):
    """A desktop request that can't be done, with a reason an agent can act on."""


@dataclass
class Desktop:
    id: str
    profile: DesktopProfile
    created: float
    expires: float
    deadline: float = 0.0
    #: Taken over from a server that exited: its egress proxy isn't in this process's exit stack.
    adopted: bool = False
    #: When the last reaper pass found a person deciding about it; None when nobody was.
    held_since: float | None = None
    #: The run that created it; "" when the call carried none (it then ends only by its limits).
    run_id: str = ""
    #: The stack it came up with, if any: what ran, its hash and what it asks for.
    stack: StackPlan | None = None
    #: For an agent-designed profile: its id, hash, whether this was the person's first use (so
    #: their approval), and the package audit of the image that ran (agent-designed-desktops §2).
    agent_profile: dict[str, object] | None = None
    _egress: AsyncExitStack = field(default_factory=AsyncExitStack, repr=False)

    def __post_init__(self) -> None:
        if not self.deadline:
            self.deadline = self.created + self.profile.max_lifetime


_DESKTOP_ID = re.compile(r'"desktop_id":\s*"(desk-[0-9a-f]+)"')


def awaited_desktops(workspace_root: Path) -> set[str]:
    """Desktops a pending review item is about: a ``desktop_*`` call waiting for a person.

    The inbox is the record of what's awaited, and the server already knows the workspace, so the
    runtime doesn't have to tell the server anything. The arguments are stored as JSON that may be
    cut short; the id comes first (keys are sorted), so a pattern finds it either way.
    """
    from swarmkit_runtime.review import FileReviewQueue  # noqa: PLC0415

    found: set[str] = set()
    for item in FileReviewQueue(workspace_root).list_pending():
        if not str(item.output.get("tool", "")).startswith("desktop_"):
            continue
        match = _DESKTOP_ID.search(str(item.output.get("arguments", "")))
        if match:
            found.add(match.group(1))
    return found


def _workspace_key(config: DesktopsConfig) -> str:
    return hashlib.sha256(str(config.workspace_root).encode()).hexdigest()[:12]


def _this_owner() -> str:
    return f"{socket.gethostname()}:{os.getpid()}"


def _owner_gone(owner: str) -> bool:
    """True only when the owner is a process on this host that no longer exists."""
    host, _, pid = owner.rpartition(":")
    if host != socket.gethostname() or not pid.isdigit():
        return False  # another host's desktop: only its time limit can end it from here
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _egress_names(desktop_id: str) -> tuple[str, str]:
    """The proxy container and network ``egress_for`` creates for a proxied desktop."""
    return f"swarmkit-proxy-{desktop_id[:12]}", f"swarmkit-sbx-{desktop_id[:12]}"


class DesktopManager:
    def __init__(
        self,
        config: DesktopsConfig,
        backend: DesktopBackend,
        *,
        clock: Callable[[], float] = time.time,
        awaited: Callable[[], set[str]] | None = None,
    ) -> None:
        self.config = config
        self.backend = backend
        self._clock = clock
        self._awaited = awaited or (lambda: awaited_desktops(config.workspace_root))
        self._owner = _this_owner()
        self._workspace = _workspace_key(config)
        self._desktops: dict[str, Desktop] = {}
        self._lock = asyncio.Lock()
        self._reaper: asyncio.Task[None] | None = None

    # ---- lifecycle -------------------------------------------------------------------------

    def _agent_profile(self, profile_id: str, person: str) -> agent_profiles.StoredProfile:
        """An agent-designed profile the person may use; a readable refusal otherwise."""
        if self.config.authoring is None:
            raise DesktopError("this workspace doesn't let agents design desktop profiles")
        try:
            stored = agent_profiles.load(self.config.workspace_root, profile_id)
        except agent_profiles.AgentProfileError as exc:
            raise DesktopError(str(exc)) from exc
        if not agent_profiles.visible_to(stored, person):
            raise DesktopError(f"no desktop profile {profile_id!r} of yours")
        return stored

    async def _audit_agent_profile(
        self,
        stored: agent_profiles.StoredProfile,
        image: str,
        profile: DesktopProfile,
        person: str,
    ) -> dict[str, object]:
        """What ran, for the audit log and the profile's page: each package's installed version,
        the apt sources and the image. Packages aren't limited, so they're recorded instead."""
        info: dict[str, object] = {
            "id": stored.id,
            "sha256": stored.sha256,
            "owner": stored.owner,
            "person": person,
            "first_use": not stored.approved_for(person),
        }
        inventory = getattr(self.backend, "inventory", None)
        if inventory is not None:
            try:
                info["built"] = await inventory(image, profile.packages)
            except Exception as exc:  # the desktop still runs; the gap is recorded, not hidden
                _logger.warning("could not list the packages in %s: %s", image, exc)
                info["built"] = {"image": image, "error": str(exc)[:300]}
        return info

    def _profile_of(self, stored: agent_profiles.StoredProfile) -> DesktopProfile:
        try:
            return profile_from_proposal(
                self.config.workspace_root, {**stored.proposal, "id": stored.id}
            )
        except DesktopsConfigError as exc:
            raise DesktopError(f"profile {stored.id} can't be used: {exc}") from exc

    def propose_profile(
        self,
        *,
        name: str,
        description: str,
        packages: list[str],
        start: list[list[str]],
        network: str,
        allow: list[str],
        limits: dict[str, object],
        approve: list[str],
        base: str = "",
        secrets: list[str] | None = None,
        person: str = "",
        run_id: str = "",
    ) -> agent_profiles.StoredProfile:
        """Check an agent's desktop design against the ceiling and store it; starts nothing."""
        ceiling = self.config.authoring
        if ceiling is None:
            raise DesktopError(
                "this workspace doesn't let agents design desktop profiles (no "
                "desktops.authoring); use one of desktop_profiles"
            )
        try:
            proposal, notes = agent_profiles.check_proposal(
                ceiling,
                name=name,
                description=description,
                packages=packages,
                start=start,
                network=network,
                allow=allow,
                limits=limits,
                approve=approve,
                base=base,
                secrets=secrets or [],
            )
        except agent_profiles.AgentProfileError as exc:
            raise DesktopError(str(exc)) from exc
        stored = agent_profiles.store(
            self.config.workspace_root,
            name=name,
            proposal=proposal,
            notes=notes,
            owner=person,
            run_id=run_id,
        )
        self._profile_of(stored)  # built by the same rules a create will use, so it fails now
        return stored

    def show_profile(self, profile_id: str, person: str = "") -> str:
        return agent_profiles.show(self._agent_profile(profile_id, person), person=person)

    def profile_listing(self, person: str = "") -> list[str]:
        """What desktop_profiles shows: the written profiles, then the person's own designs."""
        lines = [p.summary() for p in self.config.profiles.values()]
        if self.config.authoring is not None:
            for stored in agent_profiles.listed(self.config.workspace_root, person):
                status = (
                    "approved by you" if stored.approved_for(person) else "waits for your approval"
                )
                if agent_profiles.role(stored, person) == "shared":
                    status = f"shared by {stored.owner}; {status}"
                lines.append(
                    f"{self._profile_of(stored).summary()} [designed by an agent; {status}]"
                )
        return lines

    def _profile_for_create(
        self, profile_id: str, stack: str, person: str
    ) -> tuple[DesktopProfile, agent_profiles.StoredProfile | None]:
        """The profile a create names: a written one, or the person's agent-designed one."""
        if agent_profiles.is_agent_profile(profile_id):
            stored = self._agent_profile(profile_id, person)
            if stack:
                raise DesktopError("an agent-designed profile has no stacks; leave stack empty")
            return self._profile_of(stored), stored
        profile = self.config.profiles.get(profile_id)
        if profile is None:
            known = ", ".join(sorted(self.config.profiles))
            raise DesktopError(f"no desktop profile {profile_id!r}; the profiles are: {known}")
        return profile, None

    async def create(
        self, profile_id: str, *, run_id: str = "", stack: str = "", person: str = ""
    ) -> Desktop:
        profile, stored_profile = self._profile_for_create(profile_id, stack, person)
        stored: agent_stacks.StoredStack | None = None
        rules: AgentStackRules | None = None
        if agent_stacks.is_agent_ref(stack):
            rules = self._agent_rules(profile)
            try:
                stored = agent_stacks.load(self.config.workspace_root, stack)
            except agent_stacks.AgentStackError as exc:
                raise DesktopError(str(exc)) from exc
            if stored.profile != profile.id:
                raise DesktopError(
                    f"stack {stack} was proposed for profile {stored.profile!r}, not {profile.id!r}"
                )
            ref: StackRef | None = StackRef(stored.compose)
        else:
            ref = profile.allowed_stack(self.config.workspace_root, stack)
        if stack and ref is None:
            listed = [
                str(s.compose.relative_to(self.config.workspace_root))
                for s in (profile.stack, *profile.stacks)
                if s is not None
            ]
            raise DesktopError(
                f"profile {profile.id!r} doesn't list the stack {stack!r}; "
                f"its stacks: {', '.join(listed) or 'none'}"
            )
        async with self._lock:
            running = await self.backend.running({L_WORKSPACE: self._workspace})
            if len(running) >= self.config.max_concurrent:
                raise DesktopError(
                    f"{len(running)} desktops are running, the workspace's limit "
                    f"(desktops.max_concurrent: {self.config.max_concurrent}). Destroy one "
                    f"first: {', '.join(r.name for r in running)}"
                )
            desktop_id = f"desk-{secrets.token_hex(4)}"
            now = self._clock()
            desktop = Desktop(desktop_id, profile, now, now + profile.ttl_seconds, run_id=run_id)
            labels = {
                LABEL: desktop_id,
                L_WORKSPACE: self._workspace,
                L_OWNER: self._owner,
                L_CREATED: str(int(now)),
                L_DEADLINE: str(int(desktop.deadline)),
                L_PROFILE: profile.id,
                **({L_RUN: run_id} if run_id else {}),
            }
            try:
                image = await self.backend.prepare(profile)
                if stored_profile is not None:
                    desktop.agent_profile = await self._audit_agent_profile(
                        stored_profile, image, profile, person
                    )
                wiring = await desktop._egress.enter_async_context(
                    self._egress(profile, desktop_id)
                )
                if ref is None:
                    await self.backend.start(
                        desktop_id,
                        profile,
                        image,
                        labels=labels,
                        network_args=wiring.network_args,
                        env=wiring.env,
                        expires=int(desktop.expires),
                    )
                else:
                    net = wiring.network_args
                    desktop.stack = plan_stack(
                        ref.compose,
                        service=ref.desktop,
                        desktop_id=desktop_id,
                        profile=profile,
                        image=image,
                        labels=labels,
                        env=dict(wiring.env),
                        expires=int(desktop.expires),
                        egress_network=net[1] if profile.network in PROXIED else None,
                        agent=rules,
                        sha256=stored.sha256 if stored else "",
                    )
                    await self.backend.start_stack(
                        desktop_id, profile, desktop.stack.compose, desktop.stack.project_dir
                    )
            except Exception as exc:
                # Whatever failed (the image build, the egress proxy, the start), nothing half-made
                # is left behind, and the agent gets one readable reason.
                await self.backend.remove(desktop_id)
                with contextlib.suppress(Exception):
                    await desktop._egress.aclose()
                raise DesktopError(f"could not start a {profile.id} desktop: {exc}") from exc
            self._desktops[desktop_id] = desktop
            if stored_profile is not None and desktop.agent_profile is not None:
                built = desktop.agent_profile.get("built")
                desktop.agent_profile["first_use"] = agent_profiles.record_use(
                    stored_profile,
                    person,
                    built if isinstance(built, dict) else None,
                    run_id=run_id,
                    desktop_id=desktop_id,
                )
        self.ensure_reaper()
        return desktop

    def _egress(
        self, profile: DesktopProfile, desktop_id: str
    ) -> AbstractAsyncContextManager[EgressWiring]:
        # The executor sandbox's egress layer: `deny` is --network none, `allowlist` an internal
        # network whose only way out is a proxy that admits the listed hosts, `internet` the same
        # with a proxy that admits any public host and no private one.
        from swarmkit_runtime.executors._egress import EgressWiring, egress_for  # noqa: PLC0415

        if profile.network == "host":
            # The host's network namespace: its routes, DNS and VPN, every port. No proxy, and
            # nothing to clean up (desktop-stacks.md §1).
            return contextlib.nullcontext(EgressWiring(network_args=("--network", "host")))
        return egress_for(
            self.backend.runtime,
            profile.network,
            profile.allow,
            desktop_id,
            # The proxy's own backstop is the desktop's deadline, not its ttl: a held desktop
            # keeps its network. Destroying the desktop removes the proxy with it.
            ttl_seconds=profile.max_lifetime,
        )

    def get(self, desktop_id: str) -> Desktop:
        desktop = self._desktops.get(desktop_id)
        if desktop is None:
            mine = ", ".join(sorted(self._desktops)) or "none"
            raise DesktopError(f"no desktop {desktop_id!r} here; this server's desktops: {mine}")
        if self._clock() >= desktop.expires:
            raise DesktopError(f"desktop {desktop_id} reached its time limit and is being removed")
        self.ensure_reaper()  # an adopted desktop's first call: the startup sweep had no loop
        return desktop

    def owned(self) -> list[Desktop]:
        return sorted(self._desktops.values(), key=lambda d: d.created)

    async def destroy(self, desktop_id: str) -> None:
        desktop = self._desktops.pop(desktop_id, None)
        if desktop is None:
            raise DesktopError(f"no desktop {desktop_id!r} here")
        if desktop.adopted:
            await self._remove_foreign(RunningDesktop(desktop_id, {}))
            return
        await self.backend.remove(desktop_id)
        await desktop._egress.aclose()

    # ---- the run's lifecycle (resumable-approvals.md §3, §5) --------------------------------

    async def end_run(self, run_id: str) -> list[str]:
        """Destroy the desktops a run created: it completed, failed or was stopped."""
        if not run_id:
            return []
        ended = [d.id for d in self.owned() if d.run_id == run_id]
        for desktop_id in ended:
            await self.destroy(desktop_id)
        return ended

    # ---- agent-written stacks (desktop-stacks.md §3) -----------------------------------------

    def _agent_rules(self, profile: DesktopProfile) -> AgentStackRules:
        if profile.agent_images is None:
            raise DesktopError(
                f"profile {profile.id!r} doesn't take agent-written stacks (no agent_stacks:)"
            )
        return AgentStackRules(profile.agent_images, profile.agent_build)

    def propose_stack(
        self,
        profile_id: str,
        name: str,
        compose: str,
        files: dict[str, str],
        *,
        run_id: str = "",
    ) -> agent_stacks.StoredStack:
        """Check an agent's stack against its profile and store it; starts nothing."""
        profile = self.config.profiles.get(profile_id)
        if profile is None:
            known = ", ".join(sorted(self.config.profiles))
            raise DesktopError(f"no desktop profile {profile_id!r}; the profiles are: {known}")
        rules = self._agent_rules(profile)
        try:
            cleaned = agent_stacks.check_proposal(name, compose, files)
        except agent_stacks.AgentStackError as exc:
            raise DesktopError(str(exc)) from exc
        # Plan it in a scratch copy, exactly as create will, so a refusal happens now with every
        # reason, and the findings stored are the ones the person will read.
        with tempfile.TemporaryDirectory(prefix="swarmkit-stack-check-") as tmp:
            scratch = Path(tmp)
            (scratch / agent_stacks.COMPOSE_NAME).write_text(compose, encoding="utf-8")
            for path, text in cleaned.items():
                (scratch / path).parent.mkdir(parents=True, exist_ok=True)
                (scratch / path).write_text(text, encoding="utf-8")
            try:
                plan = plan_stack(
                    scratch / agent_stacks.COMPOSE_NAME,
                    desktop_id="desk-proposal",
                    profile=profile,
                    image="(the profile's desktop image)",
                    labels={},
                    env={},
                    expires=0,
                    egress_network="egress" if profile.network in PROXIED else None,
                    agent=rules,
                    sha256=agent_stacks.content_hash(compose, cleaned),
                )
            except (StackError, yaml.YAMLError) as exc:
                raise DesktopError(str(exc)) from exc
        findings = tuple(
            f.replace(agent_stacks.COMPOSE_NAME, f"{name}/{agent_stacks.COMPOSE_NAME}", 1)
            for f in plan.findings
        )
        return agent_stacks.store(
            self.config.workspace_root,
            name=name,
            profile=profile.id,
            compose=compose,
            files=cleaned,
            findings=findings,
            run_id=run_id,
        )

    def show_stack(self, ref: str) -> str:
        try:
            return agent_stacks.show(agent_stacks.load(self.config.workspace_root, ref))
        except agent_stacks.AgentStackError as exc:
            raise DesktopError(str(exc)) from exc

    def requires_approval(
        self,
        tool: str,
        *,
        desktop_id: str = "",
        profile_id: str = "",
        stack: str = "",
        person: str = "",
    ) -> bool:
        """Whether the profile lists this action in ``approve:`` (resumable-approvals.md §6).

        ``desktop_create`` is judged by the profile it names; every other call by its desktop's.
        An unknown desktop or profile answers False: the call then fails on its own terms. A
        create from an agent-written stack always waits for a person (desktop-stacks.md §3).
        """
        if tool == "desktop_create" and agent_stacks.is_agent_ref(stack):
            return True
        if tool == "desktop_type_secret":  # typing a credential always waits (connect-in-chat 6c)
            return True
        if tool == "desktop_create" and agent_profiles.is_agent_profile(profile_id):
            # An agent's design waits the first time each person uses it; after that its own
            # approve: list applies, and never lists create (agent-designed-desktops.md §2).
            try:
                stored = self._agent_profile(profile_id, person)
            except DesktopError:
                return False  # the create then fails on its own terms
            return not stored.approved_for(person)
        action = tool.removeprefix("desktop_")
        if tool == "desktop_create":
            profile = self.config.profiles.get(profile_id)
        else:
            desktop = self._desktops.get(desktop_id)
            profile = desktop.profile if desktop else None
        return profile is not None and action in profile.approve

    async def rejected(self, desktop_id: str) -> tuple[str, str]:
        """A call to this desktop was rejected or expired: apply its profile's ``on_reject``.

        Returns ``(on_reject, what the agent is told)``. ``stop`` destroys nothing here: the
        runtime stops the run, and the run's end destroys its desktops.
        """
        desktop = self._desktops.get(desktop_id)
        if desktop is None:
            return "keep", ""
        action = desktop.profile.on_reject
        if action == "destroy":
            await self.destroy(desktop_id)
            return action, (
                f"Desktop {desktop_id} was destroyed because the call was not approved "
                f"(profile {desktop.profile.id}: on_reject: destroy). Don't use it again."
            )
        if action == "stop":
            return action, (
                f"The run stops because the call was not approved "
                f"(profile {desktop.profile.id}: on_reject: stop)."
            )
        return "keep", ""

    # ---- holds -----------------------------------------------------------------------------

    async def hold(self) -> list[str]:
        """Pause the clock of every desktop a person is deciding about (one reaper pass)."""
        now = self._clock()
        awaited = self._awaited()
        held: list[str] = []
        for desktop in list(self._desktops.values()):
            if desktop.id not in awaited or now >= desktop.expires:
                desktop.held_since = None
                continue
            # Only time a person was actually deciding counts: from the pass that first saw it.
            waited = 0.0 if desktop.held_since is None else max(0.0, now - desktop.held_since)
            desktop.held_since = now
            target = min(desktop.deadline, max(desktop.expires + waited, now + HOLD_MARGIN_S))
            if target > desktop.expires:
                await self.backend.set_clock(desktop.id, int(target))
                desktop.expires = target
                held.append(desktop.id)
        return held

    # ---- the three backstops ---------------------------------------------------------------

    async def reap(self) -> list[str]:
        """Remove every desktop of this workspace past its time limit, whoever owns it."""
        await self.hold()
        now = self._clock()
        gone: list[str] = []
        for desktop in list(self._desktops.values()):
            if now >= desktop.expires:
                await self.destroy(desktop.id)
                gone.append(desktop.id)
        for found in await self.backend.running({L_WORKSPACE: self._workspace}):
            if found.name not in self._desktops and _expired(found, now):
                await self._remove_foreign(found)
                gone.append(found.name)
        return gone

    async def sweep(self) -> list[str]:
        """At startup: remove this workspace's desktops whose owner process is gone or expired,
        except one kept for a parked run, which this server adopts (see :meth:`adopted`)."""
        now = self._clock()
        gone: list[str] = []
        for found in await self.backend.running({L_WORKSPACE: self._workspace}):
            if _expired(found, now) or (
                _owner_gone(found.labels.get(L_OWNER, "")) and not await self._adopt(found, now)
            ):
                await self._remove_foreign(found)
                gone.append(found.name)
        return gone

    def adopted(self) -> list[str]:
        return [d.id for d in self.owned() if d.adopted]

    def _adoptable_profile(self, profile_id: str) -> DesktopProfile | None:
        """A kept desktop's profile: a written one, or an agent design still stored unchanged."""
        if not agent_profiles.is_agent_profile(profile_id):
            return self.config.profiles.get(profile_id)
        try:
            return self._profile_of(agent_profiles.load(self.config.workspace_root, profile_id))
        except (agent_profiles.AgentProfileError, DesktopError):
            return None  # edited or removed since: not adopted, so it's removed

    async def _adopt(self, found: RunningDesktop, now: float) -> bool:
        """Take over a desktop an exited server kept for a parked run; False if it wasn't kept."""
        profile = self._adoptable_profile(found.labels.get(L_PROFILE, ""))
        created = found.labels.get(L_CREATED, "")
        deadline = found.labels.get(L_DEADLINE, "")
        if profile is None or not created.isdigit() or not deadline.isdigit():
            return False
        clock = await self.backend.guest_clock(found.name)
        if clock.held_remaining is None or clock.expires is None or now >= clock.expires:
            return False
        expires = min(float(deadline), now + max(clock.held_remaining, HOLD_MARGIN_S))
        await self.backend.set_clock(found.name, int(expires))  # kept no longer: clear the mark
        self._desktops[found.name] = Desktop(
            found.name,
            profile,
            float(created),
            expires,
            float(deadline),
            adopted=True,
            run_id=found.labels.get(L_RUN, ""),
        )
        _logger.info("adopted desktop %s, kept for a parked run", found.name)
        return True

    async def _remove_foreign(self, found: RunningDesktop) -> None:
        await self.backend.remove(found.name)
        proxy, network = _egress_names(found.name)
        await self.backend.remove(proxy)
        with contextlib.suppress(Exception):
            subprocess.run(
                [self.backend.runtime, "network", "rm", network],
                capture_output=True,
                check=False,
                timeout=30,
            )

    def shutdown_now(self) -> None:
        """Synchronously remove every desktop this process owns, with its egress proxy, except
        those a person is deciding about: those are kept for the parked run, until their deadline
        at the latest, for the next server to adopt."""
        try:
            awaited = self._awaited()
        except Exception:  # an unreadable inbox mustn't keep anything alive
            awaited = set()
        now = self._clock()
        for desktop_id in [d for d in self._desktops if d in awaited]:
            desktop = self._desktops.pop(desktop_id)
            remaining = max(0, int(desktop.expires - now))
            self.backend.set_clock_now(desktop_id, int(desktop.deadline), remaining)
            _logger.info("kept desktop %s for a parked run (%d s left)", desktop_id, remaining)
        ids = list(self._desktops)
        if not ids:
            return
        proxies = [_egress_names(i)[0] for i in ids]
        self.backend.remove_now([*ids, *proxies])
        for i in ids:
            with contextlib.suppress(Exception):
                subprocess.run(
                    [self.backend.runtime, "network", "rm", _egress_names(i)[1]],
                    capture_output=True,
                    check=False,
                    timeout=30,
                )
        self._desktops.clear()

    def ensure_reaper(self) -> None:
        if self._reaper is not None and not self._reaper.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # no loop yet (startup); the next call from inside the server starts it
        self._reaper = loop.create_task(self._reap_forever())

    async def _reap_forever(self) -> None:
        while True:
            await asyncio.sleep(REAP_EVERY_S)
            try:
                for desktop_id in await self.reap():
                    _logger.info("desktop %s reached its time limit and was removed", desktop_id)
            except Exception:  # the reaper must outlive one failed pass
                _logger.exception("desktop reaper pass failed")


def _expired(found: RunningDesktop, now: float) -> bool:
    """Past the hard deadline (or, for a desktop from before holds, its ttl)."""
    raw = found.labels.get(L_DEADLINE) or found.labels.get(L_EXPIRES, "")
    return raw.isdigit() and now >= int(raw)
