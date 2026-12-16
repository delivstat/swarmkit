"""Leases: who owns a desktop, when it must die, and how many may run.

A desktop ends in one of four ways, and only the first depends on the agent:

1. the agent calls ``desktop_destroy``;
2. its time limit (``ttl_seconds``) passes, and the reaper removes it;
3. the server that created it exits: ``shutdown_now`` removes everything it owns;
4. the server was killed instead: the next server to start for the workspace finds a desktop
   whose owner process is gone and removes it (``sweep``).

Every container carries its lease as labels, so (2) and (4) work across processes, and a desktop
never depends on this process's memory to be cleaned up.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import secrets
import socket
import subprocess
import time
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ._backend import LABEL, DesktopBackend, RunningDesktop
from ._profiles import DesktopProfile, DesktopsConfig

if TYPE_CHECKING:
    from swarmkit_runtime.executors._egress import EgressWiring

_logger = logging.getLogger(__name__)

L_WORKSPACE = f"{LABEL}.workspace"
L_OWNER = f"{LABEL}.owner"
L_EXPIRES = f"{LABEL}.expires"
L_PROFILE = f"{LABEL}.profile"
REAP_EVERY_S = 15.0


class DesktopError(RuntimeError):
    """A desktop request that can't be done, with a reason an agent can act on."""


@dataclass
class Desktop:
    id: str
    profile: DesktopProfile
    created: float
    expires: float
    _egress: AsyncExitStack = field(default_factory=AsyncExitStack, repr=False)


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
    """The proxy container and network ``egress_for`` creates for an allowlisted desktop."""
    return f"swarmkit-proxy-{desktop_id[:12]}", f"swarmkit-sbx-{desktop_id[:12]}"


class DesktopManager:
    def __init__(
        self,
        config: DesktopsConfig,
        backend: DesktopBackend,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.config = config
        self.backend = backend
        self._clock = clock
        self._owner = _this_owner()
        self._workspace = _workspace_key(config)
        self._desktops: dict[str, Desktop] = {}
        self._lock = asyncio.Lock()
        self._reaper: asyncio.Task[None] | None = None

    # ---- lifecycle -------------------------------------------------------------------------

    async def create(self, profile_id: str) -> Desktop:
        profile = self.config.profiles.get(profile_id)
        if profile is None:
            known = ", ".join(sorted(self.config.profiles))
            raise DesktopError(f"no desktop profile {profile_id!r}; the profiles are: {known}")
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
            desktop = Desktop(desktop_id, profile, now, now + profile.ttl_seconds)
            labels = {
                LABEL: desktop_id,
                L_WORKSPACE: self._workspace,
                L_OWNER: self._owner,
                L_EXPIRES: str(int(desktop.expires)),
                L_PROFILE: profile.id,
            }
            try:
                image = await self.backend.prepare(profile)
                wiring = await desktop._egress.enter_async_context(
                    self._egress(profile, desktop_id)
                )
                await self.backend.start(
                    desktop_id,
                    profile,
                    image,
                    labels=labels,
                    network_args=wiring.network_args,
                    env=wiring.env,
                )
            except Exception as exc:
                # Whatever failed (the image build, the egress proxy, the start), nothing half-made
                # is left behind, and the agent gets one readable reason.
                await self.backend.remove(desktop_id)
                with contextlib.suppress(Exception):
                    await desktop._egress.aclose()
                raise DesktopError(f"could not start a {profile.id} desktop: {exc}") from exc
            self._desktops[desktop_id] = desktop
        self.ensure_reaper()
        return desktop

    def _egress(
        self, profile: DesktopProfile, desktop_id: str
    ) -> AbstractAsyncContextManager[EgressWiring]:
        # The executor sandbox's egress layer, unchanged: `deny` is --network none, `allowlist` an
        # internal network whose only way out is a proxy that admits the listed hosts.
        from swarmkit_runtime.executors._egress import egress_for  # noqa: PLC0415

        return egress_for(
            self.backend.runtime,
            profile.network,
            profile.allow,
            desktop_id,
            ttl_seconds=profile.ttl_seconds,
        )

    def get(self, desktop_id: str) -> Desktop:
        desktop = self._desktops.get(desktop_id)
        if desktop is None:
            mine = ", ".join(sorted(self._desktops)) or "none"
            raise DesktopError(f"no desktop {desktop_id!r} here; this server's desktops: {mine}")
        if self._clock() >= desktop.expires:
            raise DesktopError(f"desktop {desktop_id} reached its time limit and is being removed")
        return desktop

    def owned(self) -> list[Desktop]:
        return sorted(self._desktops.values(), key=lambda d: d.created)

    async def destroy(self, desktop_id: str) -> None:
        desktop = self._desktops.pop(desktop_id, None)
        if desktop is None:
            raise DesktopError(f"no desktop {desktop_id!r} here")
        await self.backend.remove(desktop_id)
        await desktop._egress.aclose()

    # ---- the three backstops ---------------------------------------------------------------

    async def reap(self) -> list[str]:
        """Remove every desktop of this workspace past its time limit, whoever owns it."""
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
        """At startup: remove this workspace's desktops whose owner process is gone or expired."""
        now = self._clock()
        gone: list[str] = []
        for found in await self.backend.running({L_WORKSPACE: self._workspace}):
            if _expired(found, now) or _owner_gone(found.labels.get(L_OWNER, "")):
                await self._remove_foreign(found)
                gone.append(found.name)
        return gone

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
        """Synchronously remove every desktop this process owns, with its egress proxy."""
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
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.get_running_loop().create_task(self._reap_forever())

    async def _reap_forever(self) -> None:
        while True:
            await asyncio.sleep(REAP_EVERY_S)
            try:
                for desktop_id in await self.reap():
                    _logger.info("desktop %s reached its time limit and was removed", desktop_id)
            except Exception:  # the reaper must outlive one failed pass
                _logger.exception("desktop reaper pass failed")


def _expired(found: RunningDesktop, now: float) -> bool:
    raw = found.labels.get(L_EXPIRES, "")
    return raw.isdigit() and now >= int(raw)
