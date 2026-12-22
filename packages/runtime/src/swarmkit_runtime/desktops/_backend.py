"""The container backend: a desktop is a docker (or podman) container with a virtual screen.

The image is the profile's base plus a desktop layer (Xvfb, a window manager, ``xdotool``, a
screenshot tool, the accessibility bus) and the profile's packages. It is built locally once,
tagged by content, and reused, like the executor sandbox's images: SwarmKit publishes no image.

Every command that reaches the guest is an argv for ``exec``. Nothing here builds a shell string
from a model's input, so a typed ``; rm -rf /`` is text in an editor, not a command.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from ._profiles import DesktopProfile
from ._stack import STACK_OF

LABEL = "swarmkit.desktop"
_IMAGE_PREFIX = "swarmkit-desktop"
_GUEST = Path(__file__).parent / "guest"
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
_DESKTOP_LAYER = (
    "xvfb x11-utils openbox xdotool imagemagick dbus-x11 at-spi2-core fonts-dejavu-core "
    "ca-certificates procps"
)
_READY_TIMEOUT_S = 90.0
#: A stack may pull images and wait for health checks.
_STACK_UP_TIMEOUT_S = 600.0
# How long a profile's `start` programs get to show a window, and then to paint it (#1175).
_DRAWN_TIMEOUT_S = 10.0
_PAINT_S = 0.7
_EXEC_TIMEOUT_S = 30.0


class BackendError(RuntimeError):
    """The container runtime refused or failed an operation."""


@dataclass(frozen=True)
class RunningDesktop:
    name: str
    labels: Mapping[str, str]


#: In the guest: when the session ends (epoch seconds), re-read by the session script.
EXPIRES_FILE = "/tmp/desktop.expires"
#: In the guest, only while a server that exited is keeping the desktop for a parked run: the
#: working seconds it had left, so the server that adopts it can give them back.
HELD_FILE = "/tmp/desktop.held"


@dataclass(frozen=True)
class GuestClock:
    """What the guest says about its own time: when it ends, and whether it's being kept."""

    expires: int | None
    held_remaining: int | None


def _clock_script(expires: int, held_remaining: int | None) -> list[str]:
    # Integers only, passed as arguments to a fixed script: nothing from outside is interpolated.
    held = "" if held_remaining is None else str(int(held_remaining))
    return [
        "sh",
        "-c",
        'printf %s "$1" > "$3"; if [ -n "$2" ]; then printf %s "$2" > "$4"; else rm -f "$4"; fi',
        "clock",
        str(int(expires)),
        held,
        EXPIRES_FILE,
        HELD_FILE,
    ]


class DesktopBackend(Protocol):
    """What the manager needs from a backend. The container backend is the only one in v1."""

    runtime: str

    async def prepare(self, profile: DesktopProfile) -> str: ...

    async def start(
        self,
        name: str,
        profile: DesktopProfile,
        image: str,
        *,
        labels: Mapping[str, str],
        network_args: Sequence[str],
        env: Mapping[str, str],
        expires: int,
    ) -> None: ...

    async def start_stack(
        self, name: str, profile: DesktopProfile, compose: Mapping[str, Any], project_dir: Path
    ) -> None: ...

    async def set_clock(self, name: str, expires: int, held_remaining: int | None = None) -> None:
        """Move the guest's end; ``held_remaining`` marks it kept for a parked run, None clears."""
        ...

    def set_clock_now(self, name: str, expires: int, held_remaining: int | None = None) -> None:
        """:meth:`set_clock` synchronously, for process exit."""
        ...

    async def guest_clock(self, name: str) -> GuestClock: ...

    async def screenshot(self, name: str) -> bytes: ...

    async def xdotool(self, name: str, *args: str) -> None: ...

    async def remove(self, name: str) -> None: ...

    def remove_now(self, names: Sequence[str]) -> None: ...

    async def running(self, label_filters: Mapping[str, str]) -> list[RunningDesktop]: ...


def _stack_ps(name: str) -> tuple[str, ...]:
    return ("ps", "-aq", "--filter", f"label={STACK_OF}={name}")


def _stack_down(name: str) -> tuple[str, ...]:
    return ("compose", "-p", name, "down", "-v", "--remove-orphans", "-t", "5")


def container_runtime() -> str:
    """``docker`` or ``podman``: ``SWARMKIT_DESKTOP_RUNTIME`` if set, else whichever is found."""
    chosen = os.environ.get("SWARMKIT_DESKTOP_RUNTIME")
    if chosen:
        return chosen
    for candidate in ("docker", "podman"):
        if shutil.which(candidate):
            return candidate
    raise BackendError("disposable desktops need docker or podman, and neither is installed")


def desktop_dockerfile(profile: DesktopProfile) -> str:
    """The image for a profile: its base, the desktop layer and its packages, as a non-root user."""
    bad = [p for p in profile.packages if not _PACKAGE.match(p)]
    if bad:
        raise BackendError(f"profile {profile.id!r}: not a package name: {', '.join(bad)}")
    packages = " ".join((_DESKTOP_LAYER, *profile.packages))
    return (
        f"FROM {profile.base}\n"
        "RUN apt-get update \\\n"
        "    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \\\n"
        f"       {packages} \\\n"
        "    && rm -rf /var/lib/apt/lists/* \\\n"
        "    && (id -u user >/dev/null 2>&1 || useradd -m -s /bin/bash user) \\\n"
        # The display's socket is a file in the container's own /tmp, never the abstract one:
        # abstract sockets belong to the network namespace, so under `network: host` two desktops
        # (or a desktop and the host) would share a display (desktop-stacks.md §1).
        "    && install -d -m 1777 /tmp/.X11-unix\n"
        "COPY start.sh /opt/swarmkit-desktop/start.sh\n"
        "USER user\n"
        "WORKDIR /home/user\n"
        "ENV DISPLAY=:1\n"
        'CMD ["/bin/bash", "/opt/swarmkit-desktop/start.sh"]\n'
    )


def image_tag(dockerfile: str) -> str:
    start = (_GUEST / "start.sh").read_bytes()
    digest = hashlib.sha256(dockerfile.encode() + b"\x00" + start).hexdigest()[:12]
    return f"{_IMAGE_PREFIX}:{digest}"


async def _run(
    runtime: str, *args: str, stdin: bytes | None = None, timeout: float = _EXEC_TIMEOUT_S
) -> tuple[int, bytes, str]:
    proc = await asyncio.create_subprocess_exec(
        runtime,
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError as exc:
        proc.kill()
        raise BackendError(f"{runtime} {args[0]} timed out after {timeout:.0f}s") from exc
    return proc.returncode or 0, out, err.decode(errors="replace").strip()


class ContainerBackend:
    """Desktops as containers, hardened: no capabilities, no privilege gain, limited pids."""

    def __init__(self, runtime: str | None = None) -> None:
        self.runtime = runtime or container_runtime()

    async def _ok(
        self, *args: str, stdin: bytes | None = None, timeout: float = _EXEC_TIMEOUT_S
    ) -> bytes:
        code, out, err = await _run(self.runtime, *args, stdin=stdin, timeout=timeout)
        if code != 0:
            raise BackendError(f"{self.runtime} {args[0]} failed: {err or f'exit {code}'}")
        return out

    async def prepare(self, profile: DesktopProfile) -> str:
        dockerfile = desktop_dockerfile(profile)
        tag = image_tag(dockerfile)
        code, _out, _err = await _run(self.runtime, "image", "inspect", tag)
        if code == 0:
            return tag
        with tempfile.TemporaryDirectory(prefix="swarmkit-desktop-") as tmp:
            (Path(tmp) / "Dockerfile").write_text(dockerfile, encoding="utf-8")
            shutil.copy(_GUEST / "start.sh", Path(tmp) / "start.sh")
            await self._ok("build", "-q", "-t", tag, tmp, timeout=1800)
        return tag

    async def inventory(self, image: str, packages: tuple[str, ...]) -> dict[str, object]:
        """What an image has installed, for the audit (agent-designed-desktops.md §2): each listed
        package's version and summary, the apt sources it came from, and the image's id."""
        fmt = "${Package}\t${Version}\t${binary:Summary}\n"
        listed: list[dict[str, str]] = []
        if packages:
            out = await self._ok(
                "run", "--rm", "--network", "none", "--entrypoint", "dpkg-query", image,
                "-W", f"-f={fmt}", *packages,
            )  # fmt: skip
            for line in out.decode(errors="replace").splitlines():
                name, _, rest = line.partition("\t")
                version, _, summary = rest.partition("\t")
                listed.append({"name": name, "version": version, "summary": summary})
        sources = await self._ok(
            "run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c",
            "cat /etc/apt/sources.list /etc/apt/sources.list.d/* 2>/dev/null "
            "| grep -E '^(deb |URIs:|Suites:)' || true",
        )  # fmt: skip
        image_id = (await self._ok("image", "inspect", "--format", "{{.Id}}", image)).decode()
        return {
            "image": image,
            "image_id": image_id.strip(),
            "packages": listed,
            "sources": [s.strip() for s in sources.decode(errors="replace").splitlines() if s],
        }

    async def start(
        self,
        name: str,
        profile: DesktopProfile,
        image: str,
        *,
        labels: Mapping[str, str],
        network_args: Sequence[str],
        env: Mapping[str, str],
        expires: int,
    ) -> None:
        # --rm, and DESKTOP_EXPIRES ends the guest's session script: the desktop stops and is
        # removed at its time limit with no SwarmKit process alive (#1159). The guest re-reads it
        # from a file, so a hold can move it (resumable-approvals.md §4). The reaper and the
        # startup sweep remain as backstops.
        args = ["create", "--rm", "--name", name, "--hostname", "desktop"]
        for key, value in labels.items():
            args += ["--label", f"{key}={value}"]
        args += [
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "512",
            "--memory", f"{profile.memory_mb}m",
            "--cpus", str(profile.cpus),
            "-e", f"DESKTOP_SCREEN={profile.width}x{profile.height}",
            "-e", f"DESKTOP_EXPIRES={int(expires)}",
        ]  # fmt: skip
        for key, value in env.items():
            args += ["-e", f"{key}={value}"]
        args += [*network_args, image]
        await self._ok(*args)
        await self._ok("start", name)
        await self._settle(name, profile)

    async def start_stack(
        self, name: str, profile: DesktopProfile, compose: Mapping[str, Any], project_dir: Path
    ) -> None:
        """Bring up a stack (desktop-stacks.md §2): compose project ``name``, the desktop service
        named ``name`` too, so every other call addresses it exactly like a single desktop."""
        document = json.dumps(compose).encode()  # JSON is YAML; nothing is written to disk
        await self._ok(
            "compose", "-p", name, "--project-directory", str(project_dir), "-f", "-",
            "up", "-d", "--wait", "--quiet-pull",
            stdin=document, timeout=_STACK_UP_TIMEOUT_S,
        )  # fmt: skip
        await self._settle(name, profile)

    async def _settle(self, name: str, profile: DesktopProfile) -> None:
        """Wait for the session, copy the profile's files in and start its programs."""
        await self._wait_ready(name)
        for item in profile.files:
            parent = item.target.rsplit("/", 1)[0] or "/"
            await self._ok("exec", name, "mkdir", "-p", "--", parent)
            await self._ok(
                "exec", "-i", name, "tee", "--", item.target, stdin=item.source.read_bytes()
            )
        session = await self._session_env(name)
        for argv in profile.start:
            await self._ok("exec", "-d", *session, name, *argv)
        if profile.start:
            await self._wait_drawn(name)

    async def _wait_drawn(self, name: str) -> None:
        """Wait until a started program shows a window, then give it a moment to paint, so the
        screenshot `desktop_create` returns shows the app rather than an empty screen (#1175).
        Bounded, and never an error: a program with no window still gets its desktop."""
        with contextlib.suppress(BackendError):
            await _run(
                self.runtime, "exec", name,
                "timeout", str(int(_DRAWN_TIMEOUT_S)),
                "xdotool", "search", "--sync", "--onlyvisible", "--name", ".",
                timeout=_DRAWN_TIMEOUT_S + 5,
            )  # fmt: skip
        await asyncio.sleep(_PAINT_S)

    async def _wait_ready(self, name: str) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _READY_TIMEOUT_S
        while loop.time() < deadline:
            code, out, _err = await _run(self.runtime, "logs", name)
            if code == 0 and b"ready" in out:
                return
            await asyncio.sleep(0.5)
        raise BackendError(f"desktop {name} did not start within {_READY_TIMEOUT_S:.0f}s")

    async def _session_env(self, name: str) -> list[str]:
        """``-e DBUS_SESSION_BUS_ADDRESS=…`` so started programs join the desktop's session bus."""
        out = await self._ok("exec", name, "cat", "/tmp/session.env")
        args: list[str] = []
        for line in out.decode().splitlines():
            if "=" in line:
                args += ["-e", line.strip()]
        return args

    async def screenshot(self, name: str) -> bytes:
        return await self._ok("exec", name, "import", "-window", "root", "png:-")

    async def set_clock(self, name: str, expires: int, held_remaining: int | None = None) -> None:
        await self._ok("exec", name, *_clock_script(expires, held_remaining))

    def set_clock_now(self, name: str, expires: int, held_remaining: int | None = None) -> None:
        subprocess.run(
            [self.runtime, "exec", name, *_clock_script(expires, held_remaining)],
            capture_output=True,
            check=False,
            timeout=30,
        )

    async def guest_clock(self, name: str) -> GuestClock:
        code, out, _err = await _run(
            self.runtime, "exec", name, "sh", "-c",
            f"cat {EXPIRES_FILE} 2>/dev/null; echo; cat {HELD_FILE} 2>/dev/null; echo",
        )  # fmt: skip
        if code != 0:
            return GuestClock(None, None)
        lines = [*out.decode().splitlines(), "", ""]
        expires, held = lines[0].strip(), lines[1].strip()
        return GuestClock(
            int(expires) if expires.isdigit() else None, int(held) if held.isdigit() else None
        )

    async def xdotool(self, name: str, *args: str) -> None:
        await self._ok("exec", name, "xdotool", *args)

    async def remove(self, name: str) -> None:
        # A stack's services carry swarmkit.stack-of=<desktop>; if there are any, the whole compose
        # project goes, volumes and network included. Otherwise it's one container.
        code, out, _err = await _run(self.runtime, *_stack_ps(name))
        if code == 0 and out.strip():
            await _run(self.runtime, *_stack_down(name), timeout=_STACK_UP_TIMEOUT_S)
        await _run(self.runtime, "rm", "-f", name)

    def remove_now(self, names: Sequence[str]) -> None:
        """Synchronous removal, for process exit, when there is no event loop to run on."""
        if not names:
            return
        for name in names:
            found = subprocess.run(
                [self.runtime, *_stack_ps(name)], capture_output=True, check=False, timeout=30
            )
            if found.returncode == 0 and found.stdout.strip():
                subprocess.run(
                    [self.runtime, *_stack_down(name)], capture_output=True, check=False,
                    timeout=_STACK_UP_TIMEOUT_S,
                )  # fmt: skip
        subprocess.run(
            [self.runtime, "rm", "-f", *names], capture_output=True, check=False, timeout=60
        )

    async def running(self, label_filters: Mapping[str, str]) -> list[RunningDesktop]:
        args = ["ps", "-a", "--format", "{{.Names}}\t{{.Labels}}"]
        for key, value in label_filters.items():
            args += ["--filter", f"label={key}={value}" if value else f"label={key}"]
        out = await self._ok(*args)
        found: list[RunningDesktop] = []
        for line in out.decode().splitlines():
            name, _, raw = line.partition("\t")
            labels = dict(kv.split("=", 1) for kv in raw.split(",") if "=" in kv)
            found.append(RunningDesktop(name=name.strip(), labels=labels))
        return found
