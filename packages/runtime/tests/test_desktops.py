"""Disposable desktops, slice 2 (design/details/disposable-desktops.md, #1155).

A fake backend stands in for docker everywhere except the last class, which runs a real desktop
when ``SWARMKIT_E2E=1``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from swarmkit_runtime.desktops import DesktopsConfigError, load_desktops_config
from swarmkit_runtime.desktops import _server as srv
from swarmkit_runtime.desktops._backend import (
    BackendError,
    ContainerBackend,
    GuestClock,
    RunningDesktop,
    desktop_dockerfile,
)
from swarmkit_runtime.desktops._manager import (
    L_CREATED,
    L_DEADLINE,
    L_EXPIRES,
    L_OWNER,
    L_RUN,
    L_WORKSPACE,
    DesktopError,
    DesktopManager,
)
from swarmkit_runtime.desktops._profiles import DesktopProfile

PNG = b"\x89PNG\r\n\x1a\nfake"


def _workspace(tmp_path: Path, desktops: str) -> Path:
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\n"
        "metadata: {id: desk-test, name: Desk test}\n" + textwrap.dedent(desktops)
    )
    return tmp_path


EDITOR = """
desktops:
  max_concurrent: 2
  profiles:
    - id: editor-desk
      description: Mousepad. No network.
      image: {packages: [mousepad]}
      start: [[mousepad]]
      screen: {width: 1024, height: 700}
      limits: {ttl_seconds: 120}
"""


class FakeBackend:
    runtime = "fake"

    def __init__(self) -> None:
        self.containers: dict[str, dict[str, str]] = {}
        self.inputs: list[tuple[str, ...]] = []
        self.removed: list[str] = []
        self.fail_start = False
        #: The guest's own clock: name → (expires, held_remaining).
        self.clocks: dict[str, tuple[int, int | None]] = {}
        self.stacks: dict[str, dict[str, Any]] = {}

    async def prepare(self, profile: DesktopProfile) -> str:
        return "swarmkit-desktop:fake"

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
        if self.fail_start:
            raise BackendError("no space left on device")
        self.containers[name] = {**labels, "_network": " ".join(network_args)}
        self.clocks[name] = (expires, None)

    async def start_stack(
        self, name: str, profile: DesktopProfile, compose: Mapping[str, Any], project_dir: Path
    ) -> None:
        if self.fail_start:
            raise BackendError("compose up failed")
        desk = next(v for v in compose["services"].values() if v.get("container_name") == name)
        self.containers[name] = {**desk["labels"], "_stack": "1"}
        self.stacks[name] = dict(compose)
        self.clocks[name] = (int(desk["environment"]["DESKTOP_EXPIRES"]), None)

    async def set_clock(self, name: str, expires: int, held_remaining: int | None = None) -> None:
        self.clocks[name] = (expires, held_remaining)

    def set_clock_now(self, name: str, expires: int, held_remaining: int | None = None) -> None:
        self.clocks[name] = (expires, held_remaining)

    async def guest_clock(self, name: str) -> GuestClock:
        expires, held = self.clocks.get(name, (None, None))
        return GuestClock(expires, held)

    async def screenshot(self, name: str) -> bytes:
        return PNG

    async def xdotool(self, name: str, *args: str) -> None:
        self.inputs.append((name, *args))

    async def remove(self, name: str) -> None:
        self.removed.append(name)
        self.containers.pop(name, None)

    def remove_now(self, names: Sequence[str]) -> None:
        for n in names:
            self.removed.append(n)
            self.containers.pop(n, None)

    async def running(self, label_filters: Mapping[str, str]) -> list[RunningDesktop]:
        return [
            RunningDesktop(n, labels)
            for n, labels in self.containers.items()
            if all(labels.get(k) == v for k, v in label_filters.items() if v)
        ]


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


def _manager(tmp_path: Path, desktops: str = EDITOR) -> tuple[DesktopManager, FakeBackend, Clock]:
    backend, clock = FakeBackend(), Clock()
    return (
        DesktopManager(load_desktops_config(_workspace(tmp_path, desktops)), backend, clock=clock),
        backend,
        clock,
    )


# ---- the workspace block -----------------------------------------------------------------


class TestProfiles:
    def test_internet_network_reaches_public_sites_with_approval_and_no_allowlist(
        self, tmp_path: Path
    ) -> None:
        """agent-designed-desktops.md §3: `internet` is any public site through the proxy, so
        `allow` can't apply; like any networked profile, creating one waits for a person."""
        cfg = load_desktops_config(
            _workspace(
                tmp_path,
                "desktops: {profiles: [{id: web, description: Firefox., network: internet}]}",
            )
        )
        p = cfg.profiles["web"]
        assert p.network == "internet" and p.approve == frozenset({"create"})
        assert "any public website, nothing on the local network" in p.summary()
        with pytest.raises(DesktopsConfigError, match="allow: doesn't apply"):
            load_desktops_config(
                _workspace(
                    tmp_path,
                    "desktops: {profiles: [{id: w, description: W., network: internet, "
                    "allow: [example.com]}]}",
                )
            )

    def test_host_network_is_a_profile_choice_with_approval_and_no_allowlist(
        self, tmp_path: Path
    ) -> None:
        """desktop-stacks.md §1: `host` reaches what the host reaches, so `allow` can't apply, and
        creating one waits for a person unless `approve:` says otherwise."""
        cfg = load_desktops_config(
            _workspace(
                tmp_path,
                "desktops: {profiles: [{id: vpn, description: Intranet., network: host}]}",
            )
        )
        p = cfg.profiles["vpn"]
        assert p.network == "host" and p.approve == frozenset({"create"})
        assert "the host's network" in p.summary()
        with pytest.raises(DesktopsConfigError, match="allow: doesn't apply"):
            load_desktops_config(
                _workspace(
                    tmp_path,
                    "desktops: {profiles: [{id: v, description: V., network: host, "
                    "allow: [wiki.corp.example]}]}",
                )
            )

    def test_the_image_keeps_the_display_socket_in_its_own_filesystem(self) -> None:
        """Abstract sockets are shared by everything in a network namespace, so under `host` two
        desktops would share a display. The image makes the socket directory; the session turns
        the abstract socket off."""
        profile = DesktopProfile("p", "d")
        assert "install -d -m 1777 /tmp/.X11-unix" in desktop_dockerfile(profile)
        start = (Path(srv.__file__).parent / "guest" / "start.sh").read_text()
        assert "-nolisten local" in start

    def test_defaults_are_filled_in(self, tmp_path: Path) -> None:
        cfg = load_desktops_config(
            _workspace(tmp_path, "desktops: {profiles: [{id: d, description: A desk.}]}")
        )
        p = cfg.profiles["d"]
        assert (p.base, p.width, p.height, p.network, p.ttl_seconds) == (
            "debian:bookworm-slim", 1280, 800, "deny", 1800,
        )  # fmt: skip
        assert cfg.max_concurrent == 2

    def test_a_workspace_without_desktops_says_so(self, tmp_path: Path) -> None:
        with pytest.raises(DesktopsConfigError, match="declares no desktops"):
            load_desktops_config(_workspace(tmp_path, ""))

    def test_a_file_outside_the_workspace_is_refused(self, tmp_path: Path) -> None:
        ws = tmp_path / "ws"
        ws.mkdir()
        (tmp_path / "secret.txt").write_text("key")
        _workspace(
            ws,
            """
        desktops:
          profiles:
            - id: d
              description: A desk.
              files: [{from: ../secret.txt, to: /home/user/secret.txt}]
        """,
        )
        with pytest.raises(DesktopsConfigError, match="outside the workspace"):
            load_desktops_config(ws)

    def test_allowlist_without_hosts_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(DesktopsConfigError, match="no hosts"):
            load_desktops_config(
                _workspace(
                    tmp_path,
                    """
            desktops:
              profiles: [{id: d, description: A desk., network: allowlist}]
            """,
                )
            )

    def test_the_schema_is_applied(self, tmp_path: Path) -> None:
        with pytest.raises(DesktopsConfigError, match="does not validate"):
            load_desktops_config(
                _workspace(
                    tmp_path,
                    """
            desktops:
              profiles: [{id: d, description: A desk., image: {packages: ["a && b"]}}]
            """,
                )
            )


@pytest.mark.asyncio
class TestSelfEnforcedLimit:
    async def test_the_container_keeps_its_own_time_limit(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """#1159: --rm, and the guest is told its limit, so no SwarmKit process has to be alive."""
        backend = ContainerBackend("docker")
        calls: list[tuple[str, ...]] = []

        async def _ok(*args: str, **_kw: Any) -> bytes:
            calls.append(args)
            return b"DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/x\n" if "cat" in args else b""

        async def _ready(_name: str) -> None:
            return None

        monkeypatch.setattr(backend, "_ok", _ok)
        monkeypatch.setattr(backend, "_wait_ready", _ready)
        await backend.start(
            "desk-1", DesktopProfile("d", "x", ttl_seconds=90), "img",
            labels={}, network_args=("--network", "none"), env={}, expires=1_900_000_000,
        )  # fmt: skip
        create = calls[0]
        assert create[:2] == ("create", "--rm")
        assert "DESKTOP_EXPIRES=1900000000" in create


class TestImage:
    def test_the_image_installs_the_packages_and_runs_as_a_user(self) -> None:
        text = desktop_dockerfile(DesktopProfile("d", "x", packages=("mousepad",)))
        assert "mousepad" in text and "xdotool" in text and "\nUSER user\n" in text

    def test_a_package_name_cannot_carry_a_command(self) -> None:
        with pytest.raises(BackendError, match="not a package name"):
            desktop_dockerfile(DesktopProfile("d", "x", packages=("vim;curl x|sh",)))


# ---- leases ------------------------------------------------------------------------------


@pytest.mark.asyncio
class TestLeases:
    async def test_create_labels_the_lease(self, tmp_path: Path) -> None:
        m, backend, clock = _manager(tmp_path)
        d = await m.create("editor-desk")
        labels = backend.containers[d.id]
        # The hard deadline: ttl 120, default hold 7200, so the longest it may ever live is 7200.
        assert labels[L_DEADLINE] == str(int(clock.now + 7200))
        assert labels[L_CREATED] == str(int(clock.now))
        assert backend.clocks[d.id] == (int(clock.now + 120), None)  # the guest ends at the ttl
        assert labels[L_OWNER] == f"{socket.gethostname()}:{os.getpid()}"
        assert labels["_network"] == "--network none"  # deny: no network at all

    async def test_an_unknown_profile_names_the_real_ones(self, tmp_path: Path) -> None:
        m, _, _ = _manager(tmp_path)
        with pytest.raises(DesktopError, match="the profiles are: editor-desk"):
            await m.create("browser")

    async def test_the_limit_refuses_with_a_reason(self, tmp_path: Path) -> None:
        m, _, _ = _manager(tmp_path)
        await m.create("editor-desk")
        await m.create("editor-desk")
        with pytest.raises(DesktopError, match=r"limit \(desktops.max_concurrent: 2\)"):
            await m.create("editor-desk")

    async def test_the_limit_counts_other_servers_desktops(self, tmp_path: Path) -> None:
        m, backend, _ = _manager(tmp_path)
        workspace = m._workspace
        backend.containers["desk-other1"] = {L_WORKSPACE: workspace, L_OWNER: "elsewhere:1"}
        backend.containers["desk-other2"] = {L_WORKSPACE: workspace, L_OWNER: "elsewhere:2"}
        with pytest.raises(DesktopError, match="limit"):
            await m.create("editor-desk")

    async def test_a_failed_start_leaves_nothing_behind(self, tmp_path: Path) -> None:
        m, backend, _ = _manager(tmp_path)
        backend.fail_start = True
        with pytest.raises(DesktopError, match="could not start a editor-desk desktop: no space"):
            await m.create("editor-desk")
        assert backend.removed and not m.owned()

    async def test_an_expired_desktop_refuses_input(self, tmp_path: Path) -> None:
        m, _, clock = _manager(tmp_path)
        d = await m.create("editor-desk")
        clock.now += 121
        with pytest.raises(DesktopError, match="time limit"):
            m.get(d.id)

    async def test_the_reaper_removes_expired_desktops_whoever_owns_them(
        self, tmp_path: Path
    ) -> None:
        m, backend, clock = _manager(tmp_path)
        mine = await m.create("editor-desk")
        expired_elsewhere = {L_WORKSPACE: m._workspace, L_EXPIRES: str(int(clock.now + 60))}
        live_elsewhere = {L_WORKSPACE: m._workspace, L_EXPIRES: str(int(clock.now + 9999))}
        backend.containers["desk-old"] = expired_elsewhere
        backend.containers["desk-live"] = live_elsewhere
        clock.now += 121
        assert sorted(await m.reap()) == sorted([mine.id, "desk-old"])
        assert list(backend.containers) == ["desk-live"]

    async def test_sweep_removes_a_dead_owners_desktops_only(self, tmp_path: Path) -> None:
        m, backend, clock = _manager(tmp_path)
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        far = str(int(clock.now + 9999))
        host = socket.gethostname()
        backend.containers["desk-orphan"] = {
            L_WORKSPACE: m._workspace, L_OWNER: f"{host}:{dead.pid}", L_EXPIRES: far,
        }  # fmt: skip
        backend.containers["desk-alive"] = {
            L_WORKSPACE: m._workspace, L_OWNER: f"{host}:{os.getpid()}", L_EXPIRES: far,
        }  # fmt: skip
        backend.containers["desk-remote"] = {
            L_WORKSPACE: m._workspace, L_OWNER: "another-host:1", L_EXPIRES: far,
        }  # fmt: skip
        backend.containers["desk-other-ws"] = {
            L_WORKSPACE: "0123456789ab", L_OWNER: f"{host}:{dead.pid}", L_EXPIRES: far,
        }  # fmt: skip
        assert await m.sweep() == ["desk-orphan"]
        assert "swarmkit-proxy-desk-orphan" in backend.removed  # its egress proxy too
        assert set(backend.containers) == {"desk-alive", "desk-remote", "desk-other-ws"}

    async def test_shutdown_removes_what_this_server_owns(self, tmp_path: Path) -> None:
        m, backend, _ = _manager(tmp_path)
        a = await m.create("editor-desk")
        backend.containers["desk-foreign"] = {L_WORKSPACE: m._workspace, L_OWNER: "x:1"}
        m.shutdown_now()
        assert a.id in backend.removed and "desk-foreign" in backend.containers
        assert not m.owned()


# ---- the MCP tools -----------------------------------------------------------------------


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[DesktopManager, FakeBackend]:
    m, backend, _ = _manager(tmp_path)
    monkeypatch.setattr(srv, "_manager", m)
    monkeypatch.setattr(srv, "_SETTLE_S", 0)
    return m, backend


def _texts(content: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in content)


@pytest.mark.asyncio
class TestTools:
    async def test_reads_and_writes_are_labelled(self) -> None:
        tools = {t.name: t for t in await srv.server.list_tools()}
        reads = {n for n, t in tools.items() if t.annotations and t.annotations.readOnlyHint}
        assert reads == {
            "desktop_profiles", "desktop_list", "desktop_screenshot", "desktop_stack_show",
            "desktop_profile_show",
            "desktop_approval",  # the runtime asking whether a call needs a person
            "desktop_secret_allowed",  # the runtime asking whether a profile types a credential
        }  # fmt: skip
        assert set(tools) - reads == {
            "desktop_create", "desktop_click", "desktop_type", "desktop_type_secret", "desktop_key",
            "desktop_scroll", "desktop_destroy",
            "desktop_stack_propose",  # stores a stack; starts nothing, but it's still a write
            "desktop_profile_propose",  # stores a design; the same
            "desktop_rejected", "desktop_end_run",  # the runtime's lifecycle calls
        }  # fmt: skip

    async def test_create_returns_the_id_and_a_screenshot(self, served: Any) -> None:
        out = await srv.desktop_create("editor-desk")
        assert '"screen": "1024x700"' in _texts(out)
        assert out[1].type == "image" and out[1].mimeType == "image/png"

    async def test_a_click_reaches_xdotool_and_returns_a_screenshot(self, served: Any) -> None:
        m, backend = served
        d = await m.create("editor-desk")
        out = await srv.desktop_click(d.id, 10, 20, double=True)
        assert backend.inputs[-1] == (d.id, "mousemove", "10", "20", "click", "--repeat", "2", "1")
        assert [c.type for c in out] == ["text", "image"]
        out = await srv.desktop_click(d.id, 10, 20, screenshot=False)
        assert [c.type for c in out] == ["text"]

    async def test_a_click_off_the_screen_is_refused(self, served: Any) -> None:
        m, backend = served
        d = await m.create("editor-desk")
        assert "off the 1024x700 screen" in _texts(await srv.desktop_click(d.id, 1024, 5))
        assert not backend.inputs

    async def test_typed_text_is_one_argument_after_the_end_of_options(self, served: Any) -> None:
        m, backend = served
        d = await m.create("editor-desk")
        await srv.desktop_type(d.id, "--help; rm -rf / $(id)")
        assert backend.inputs[-1][-2:] == ("--", "--help; rm -rf / $(id)")

    async def test_keys_must_be_key_names(self, served: Any) -> None:
        m, backend = served
        d = await m.create("editor-desk")
        assert "not a key name" in _texts(await srv.desktop_key(d.id, "ctrl+s; reboot"))
        await srv.desktop_key(d.id, "ctrl+s Return")
        assert backend.inputs[-1] == (d.id, "key", "--", "ctrl+s", "Return")

    async def test_scroll_uses_the_wheel_buttons(self, served: Any) -> None:
        m, backend = served
        d = await m.create("editor-desk")
        await srv.desktop_scroll(d.id, dy=-3, dx=2, screenshot=False)
        assert backend.inputs[-2:] == [
            (d.id, "click", "--repeat", "3", "4"),
            (d.id, "click", "--repeat", "2", "7"),
        ]

    async def test_an_unknown_desktop_is_an_error_the_agent_can_read(self, served: Any) -> None:
        assert "no desktop 'desk-nope'" in _texts(await srv.desktop_screenshot("desk-nope"))

    async def test_destroy_and_list(self, served: Any) -> None:
        m, _ = served
        d = await m.create("editor-desk")
        assert d.id in await srv.desktop_list()
        assert await srv.desktop_destroy(d.id) == f"Destroyed {d.id}."
        assert await srv.desktop_list() == "No desktops running."


# ---- a real desktop ----------------------------------------------------------------------

_E2E = os.environ.get("SWARMKIT_E2E") == "1" and shutil.which("docker") is not None


@pytest.mark.asyncio
@pytest.mark.skipif(not _E2E, reason="set SWARMKIT_E2E=1 with docker on PATH for a real desktop")
class TestRealDesktop:
    async def test_host_network_desktops_reach_the_host_and_keep_their_own_display(
        self, tmp_path: Path
    ) -> None:
        """desktop-stacks.md §1. Two `host` desktops at once each draw on their own display (with
        the abstract socket they shared one), and reach a service on the host's loopback that a
        `deny` desktop can't."""
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        cfg = load_desktops_config(
            _workspace(
                tmp_path,
                """
        desktops:
          max_concurrent: 3
          profiles:
            - {id: host-a, description: A., network: host, screen: {width: 800, height: 600}}
            - {id: host-b, description: B., network: host, screen: {width: 1024, height: 700}}
            - {id: closed, description: C.}
        """,
            )
        )
        backend = ContainerBackend("docker")
        m = DesktopManager(cfg, backend)
        made = [await m.create(p) for p in ("host-a", "host-b", "closed")]
        try:

            def run(desk: str, *cmd: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["docker", "exec", desk, *cmd], capture_output=True, text=True, check=False
                )

            a, b, closed = (d.id for d in made)
            assert "800x600" in run(a, "xdpyinfo").stdout
            assert "1024x700" in run(b, "xdpyinfo").stdout  # its own display, not a's
            reach = f"exec 3<>/dev/tcp/127.0.0.1/{port}"
            assert run(a, "bash", "-c", reach).returncode == 0  # the host's loopback
            assert run(closed, "bash", "-c", reach).returncode != 0  # network: deny
        finally:
            listener.close()
            for d in made:
                await m.destroy(d.id)

    async def test_type_save_read_back_and_destroy(self, tmp_path: Path) -> None:
        (tmp_path / "form.txt").write_text("Name: ")
        cfg = load_desktops_config(
            _workspace(
                tmp_path,
                """
        desktops:
          profiles:
            - id: editor-desk
              description: Mousepad. No network.
              image: {packages: [mousepad]}
              start: [[mousepad, /home/user/form.txt]]
              screen: {width: 1024, height: 700}
              files: [{from: form.txt, to: /home/user/form.txt}]
        """,
            )
        )
        backend = ContainerBackend("docker")
        m = DesktopManager(cfg, backend)
        d = await m.create("editor-desk")
        try:
            # #1175: the app is drawn by the time create returns, so the first look isn't empty
            # (an empty 1024x700 frame is a few hundred bytes).
            first = await backend.screenshot(d.id)
            assert first.startswith(b"\x89PNG") and len(first) > 5_000, len(first)
            await backend.xdotool(d.id, "key", "--", "ctrl+End")
            await backend.xdotool(d.id, "type", "--delay", "20", "--", "Ada; $(id)")
            await backend.xdotool(d.id, "key", "--", "ctrl+s")
            await asyncio.sleep(1)
            saved = subprocess.run(
                ["docker", "exec", d.id, "cat", "/home/user/form.txt"],
                capture_output=True, text=True, check=True,
            ).stdout  # fmt: skip
            assert saved.strip() == "Name: Ada; $(id)"  # typed as text, never run
            lookup = subprocess.run(
                ["docker", "exec", d.id, "getent", "hosts", "example.com"],
                capture_output=True, check=False,
            )  # fmt: skip
            assert lookup.returncode != 0  # network: deny
        finally:
            await m.destroy(d.id)
        assert not await backend.running({"swarmkit.desktop": d.id})

    async def test_a_desktop_ends_at_its_time_limit_with_no_server_alive(
        self, tmp_path: Path
    ) -> None:
        """#1159: kill the server, run no sweep, and the desktop still goes at its time limit."""
        _workspace(
            tmp_path,
            """
        desktops:
          profiles: [{id: d, description: A desk., image: {packages: [mousepad]}}]
        """,
        )
        script = textwrap.dedent(f"""
            import asyncio, dataclasses, os
            from swarmkit_runtime.desktops import load_desktops_config
            from swarmkit_runtime.desktops._backend import ContainerBackend
            from swarmkit_runtime.desktops._manager import DesktopManager
            async def main():
                cfg = load_desktops_config({str(tmp_path)!r})
                short = dataclasses.replace(cfg.profiles["d"], ttl_seconds=5)
                cfg = dataclasses.replace(cfg, profiles={{"d": short}})
                m = DesktopManager(cfg, ContainerBackend("docker"))
                d = await m.create("d")
                print(d.id, flush=True)
                os.kill(os.getpid(), 9)
            asyncio.run(main())
        """)
        out = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        desk = out.stdout.strip()
        assert desk.startswith("desk-"), out.stderr
        backend = ContainerBackend("docker")
        for _ in range(40):  # 5 s limit, measured from when the session became ready
            if not await backend.running({"swarmkit.desktop": desk}):
                break
            await asyncio.sleep(0.5)
        assert not await backend.running({"swarmkit.desktop": desk})  # stopped and removed

    async def test_a_killed_servers_desktop_is_swept_by_the_next(self, tmp_path: Path) -> None:
        _workspace(
            tmp_path,
            """
        desktops:
          profiles: [{id: d, description: A desk., image: {packages: [mousepad]}}]
        """,
        )
        script = textwrap.dedent(f"""
            import asyncio, os, sys
            from swarmkit_runtime.desktops import load_desktops_config
            from swarmkit_runtime.desktops._backend import ContainerBackend
            from swarmkit_runtime.desktops._manager import DesktopManager
            async def main():
                cfg = load_desktops_config({str(tmp_path)!r})
                m = DesktopManager(cfg, ContainerBackend("docker"))
                d = await m.create("d")
                print(d.id, flush=True)
                os.kill(os.getpid(), 9)  # no shutdown: the desktop is orphaned
            asyncio.run(main())
        """)
        out = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        orphan = out.stdout.strip()
        assert orphan.startswith("desk-"), out.stderr
        backend = ContainerBackend("docker")
        assert await backend.running({"swarmkit.desktop": orphan})
        m = DesktopManager(load_desktops_config(tmp_path), backend)
        assert orphan in await m.sweep()
        assert not await backend.running({"swarmkit.desktop": orphan})

    async def test_a_kept_desktop_outlives_its_limit_and_server_and_is_adopted(
        self, tmp_path: Path
    ) -> None:
        """resumable-approvals.md §4, for real: a 5 s desktop that a person is deciding about
        survives its limit and its server's exit, and the next server adopts it."""
        _workspace(
            tmp_path,
            """
        desktops:
          profiles: [{id: d, description: A desk., image: {packages: [mousepad]}}]
        """,
        )
        script = textwrap.dedent(f"""
            import asyncio, dataclasses
            from swarmkit_runtime.desktops import load_desktops_config
            from swarmkit_runtime.desktops._backend import ContainerBackend
            from swarmkit_runtime.desktops._manager import DesktopManager
            awaited = set()
            async def main():
                cfg = load_desktops_config({str(tmp_path)!r})
                short = dataclasses.replace(cfg.profiles["d"], ttl_seconds=5, hold_seconds=300)
                cfg = dataclasses.replace(cfg, profiles={{"d": short}})
                m = DesktopManager(cfg, ContainerBackend("docker"), awaited=lambda: awaited)
                d = await m.create("d")
                awaited.add(d.id)  # a call to it is waiting for a person
                await m.hold()
                print(d.id, flush=True)
                m.shutdown_now()  # the CLI run parked and exited
            asyncio.run(main())
        """)
        out = subprocess.run(
            [sys.executable, "-c", script], capture_output=True, text=True, check=False
        )
        desk = out.stdout.strip()
        assert desk.startswith("desk-"), out.stderr
        backend = ContainerBackend("docker")
        try:
            await asyncio.sleep(12)  # well past its 5 s limit
            assert await backend.running({"swarmkit.desktop": desk}), "a kept desktop ended"
            clock = await backend.guest_clock(desk)
            assert clock.held_remaining is not None  # marked kept, with its working time

            m = DesktopManager(load_desktops_config(tmp_path), backend, awaited=set)
            assert await m.sweep() == []
            assert m.adopted() == [desk]
            assert (await backend.guest_clock(desk)).held_remaining is None  # adopted: unmarked
        finally:
            await backend.remove(desk)
            await backend.remove(f"swarmkit-proxy-{desk[:12]}")


# ---- holds (design/details/resumable-approvals.md §4) ----------------------------------------


def _held_manager(
    tmp_path: Path,
    awaited: set[str],
    *,
    clock: Clock | None = None,
    backend: FakeBackend | None = None,
) -> tuple[DesktopManager, FakeBackend, Clock]:
    backend, clock = backend or FakeBackend(), clock or Clock()
    cfg = load_desktops_config(_workspace(tmp_path, EDITOR))
    return DesktopManager(cfg, backend, clock=clock, awaited=lambda: awaited), backend, clock


@pytest.mark.asyncio
class TestHolds:
    async def test_waiting_for_a_person_pauses_the_clock(self, tmp_path: Path) -> None:
        awaited: set[str] = set()
        m, backend, clock = _held_manager(tmp_path, awaited)
        d = await m.create("editor-desk")  # ttl 120
        awaited.add(d.id)
        # A person takes 10 minutes; the reaper passes every 15 s. The desktop's 120 s of working
        # time would have run out at 120 s; held, it's still there, and has its time left after.
        for _ in range(40):
            clock.now += 15
            assert await m.reap() == []
        awaited.clear()
        clock.now += 15
        await m.reap()
        left = m.get(d.id).expires - clock.now
        assert 0 < left <= 120
        assert backend.clocks[d.id][0] == int(m.get(d.id).expires)  # the guest was told

    async def test_a_hold_never_passes_the_deadline(self, tmp_path: Path) -> None:
        awaited: set[str] = set()
        m, _backend, clock = _held_manager(tmp_path, awaited)
        d = await m.create("editor-desk")
        awaited.add(d.id)
        deadline = d.deadline
        while clock.now < deadline + 60:
            clock.now += 15
            await m.reap()
        assert d.id not in [x.id for x in m.owned()]  # removed at the deadline, held or not

    async def test_a_desktop_nobody_is_deciding_about_is_not_held(self, tmp_path: Path) -> None:
        m, _backend, clock = _held_manager(tmp_path, {"desk-someone-else"})
        d = await m.create("editor-desk")
        clock.now += 121
        assert await m.reap() == [d.id]

    async def test_an_awaited_desktop_outlives_its_server_and_is_adopted(
        self, tmp_path: Path
    ) -> None:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        backend = FakeBackend()
        awaited: set[str] = set()
        first, _, clock = _held_manager(tmp_path, awaited, backend=backend)
        d = await first.create("editor-desk")
        kept_other = await first.create("editor-desk")
        awaited.add(d.id)
        clock.now += 30  # 90 s of working time left
        first.shutdown_now()

        # Kept: the guest now ends at the deadline, marked with the 90 s it had left. The other
        # desktop was removed, as before.
        assert d.id in backend.containers and kept_other.id not in backend.containers
        assert backend.clocks[d.id] == (int(d.deadline), 90)

        # The server was a CLI run that parked and exited; its owner is now a dead process.
        backend.containers[d.id][L_OWNER] = f"{socket.gethostname()}:{dead.pid}"
        clock.now += 3600  # an hour later, someone approves and the run resumes
        awaited.clear()
        second, _, _ = _held_manager(tmp_path, awaited, clock=clock, backend=backend)
        assert await second.sweep() == []
        assert second.adopted() == [d.id]
        adopted = second.get(d.id)
        assert adopted.expires == clock.now + 90  # its working time, given back
        assert backend.clocks[d.id] == (int(adopted.expires), None)  # no longer marked kept

        # Destroying an adopted desktop removes its egress proxy too (not in this process's stack).
        await second.destroy(d.id)
        assert f"swarmkit-proxy-{d.id[:12]}" in backend.removed

    async def test_an_orphan_that_was_not_kept_is_still_removed(self, tmp_path: Path) -> None:
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        m, backend, clock = _held_manager(tmp_path, set())
        backend.containers["desk-orphan"] = {
            L_WORKSPACE: m._workspace,
            L_OWNER: f"{socket.gethostname()}:{dead.pid}",
            L_CREATED: str(int(clock.now)),
            L_DEADLINE: str(int(clock.now + 7200)),
            "swarmkit.desktop.profile": "editor-desk",
        }
        backend.clocks["desk-orphan"] = (int(clock.now + 100), None)  # never marked kept
        assert await m.sweep() == ["desk-orphan"]


def test_awaited_desktops_reads_pending_desktop_calls(tmp_path: Path) -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    from swarmkit_runtime.desktops._manager import awaited_desktops  # noqa: PLC0415
    from swarmkit_runtime.review import FileReviewQueue, ReviewItem  # noqa: PLC0415

    queue = FileReviewQueue(tmp_path)

    def item(item_id: str, tool: str, arguments: str) -> ReviewItem:
        return ReviewItem(
            id=item_id, topology_id="t", agent_id="a", skill_id="s", verdict={}, reason="",
            output={"provider": "mcp", "server": "desktop", "tool": tool, "arguments": arguments},
            timestamp=datetime.now(tz=UTC),
        )  # fmt: skip

    queue.submit(item("a", "desktop_click", '{"desktop_id": "desk-0a1b2c3d", "x": 1, "y": 2}'))
    # Cut short by the inbox: the id comes first, so it's still found.
    queue.submit(item("b", "desktop_type", '{"desktop_id": "desk-deadbeef", "text": "long… (9'))
    queue.submit(item("c", "append_note", '{"desktop_id": "desk-11111111"}'))  # not a desktop tool
    queue.submit(item("d", "desktop_key", '{"desktop_id": "desk-22222222", "keys": "Return"}'))
    queue.resolve("d", "approved")  # answered: nobody is deciding any more
    assert awaited_desktops(tmp_path) == {"desk-0a1b2c3d", "desk-deadbeef"}


# ---- the run's lifecycle (resumable-approvals.md §3, §5) --------------------------------------

_ON_REJECT = """
desktops:
  profiles:
    - {id: keep-desk, description: K., image: {packages: [mousepad]}}
    - {id: gone-desk, description: D., image: {packages: [mousepad]}, on_reject: destroy}
    - {id: stop-desk, description: S., image: {packages: [mousepad]}, on_reject: stop}
"""


@pytest.mark.asyncio
class TestRunLifecycle:
    async def test_a_desktop_is_labelled_with_its_run(self, tmp_path: Path) -> None:
        m, backend, _ = _manager(tmp_path)
        d = await m.create("editor-desk", run_id="run-1")
        assert backend.containers[d.id][L_RUN] == "run-1"
        assert d.run_id == "run-1"

    async def test_ending_a_run_ends_only_its_desktops(self, tmp_path: Path) -> None:
        m, backend, _ = _manager(tmp_path)
        mine = await m.create("editor-desk", run_id="run-1")
        other = await m.create("editor-desk", run_id="run-2")
        assert await m.end_run("run-1") == [mine.id]
        assert mine.id not in backend.containers and other.id in backend.containers
        assert await m.end_run("") == []  # a call that carried no run ends nothing

    async def test_on_reject_keep_destroy_and_stop(self, tmp_path: Path) -> None:
        m, backend, _ = _manager(tmp_path, _ON_REJECT)
        kept = await m.create("keep-desk")
        gone = await m.create("gone-desk")
        assert await m.rejected(kept.id) == ("keep", "")
        assert kept.id in backend.containers

        action, message = await m.rejected(gone.id)
        assert action == "destroy" and "Don't use it again" in message
        assert gone.id not in backend.containers
        assert await m.rejected(gone.id) == ("keep", "")  # already gone: nothing to do

        stop = await m.create("stop-desk")
        action, message = await m.rejected(stop.id)
        # The runtime stops the run; the run's end destroys the desktop, not this call.
        assert action == "stop" and "The run stops" in message
        assert stop.id in backend.containers

    async def test_the_server_reads_the_run_from_the_calls_meta(
        self, served: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _m, backend = served
        monkeypatch.setattr(srv, "_calling_run", lambda: "run-7")
        out = await srv.desktop_create("editor-desk")
        desk = json.loads(out[0].text)["id"]
        assert backend.containers[desk][L_RUN] == "run-7"
        assert json.loads(await srv.desktop_end_run()) == {"ended": [desk]}
        assert desk not in backend.containers
        assert json.loads(await srv.desktop_rejected("desk-nope")) == {
            "on_reject": "keep",
            "message": "",
        }

    async def test_outside_a_request_there_is_no_run(self) -> None:
        assert srv._calling_run() == ""


_APPROVE = """
desktops:
  profiles:
    - {id: guarded, description: G., image: {packages: [mousepad]}, approve: [create, type, key]}
    - {id: free, description: F., image: {packages: [mousepad]}}
"""


@pytest.mark.asyncio
class TestApprove:
    async def test_the_profile_decides_which_actions_wait_for_a_person(
        self, tmp_path: Path
    ) -> None:
        m, _, _ = _manager(tmp_path, _APPROVE)
        assert m.requires_approval("desktop_create", profile_id="guarded")
        assert not m.requires_approval("desktop_create", profile_id="free")
        guarded = await m.create("guarded")
        free = await m.create("free")
        assert m.requires_approval("desktop_type", desktop_id=guarded.id)
        assert m.requires_approval("desktop_key", desktop_id=guarded.id)
        assert not m.requires_approval("desktop_click", desktop_id=guarded.id)
        assert not m.requires_approval("desktop_type", desktop_id=free.id)
        assert not m.requires_approval("desktop_type", desktop_id="desk-unknown")

    async def test_the_server_answers_strict_or_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        m, _, _ = _manager(tmp_path, _APPROVE)
        monkeypatch.setattr(srv, "_manager", m)
        assert await srv.desktop_approval("desktop_create", profile="guarded") == "strict"
        assert await srv.desktop_approval("desktop_create", profile="free") == ""


def test_an_unknown_action_in_approve_is_refused_by_the_schema(tmp_path: Path) -> None:
    from swarmkit_schema import validate  # noqa: PLC0415

    doc = {
        "apiVersion": "swarmkit/v1",
        "kind": "Workspace",
        "metadata": {"id": "w", "name": "W"},
        "desktops": {
            "profiles": [
                {"id": "d", "description": "D.", "image": {"packages": ["x"]}, "approve": ["rm"]}
            ]
        },
    }
    with pytest.raises(Exception, match="rm"):
        validate("workspace", doc)


@pytest.mark.asyncio
async def test_create_waits_for_a_started_program_to_show_a_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#1175: with `start` programs, start() waits (bounded) for a visible window; without, it
    doesn't. A program that never shows one doesn't fail the desktop."""
    import swarmkit_runtime.desktops._backend as backend_mod  # noqa: PLC0415

    calls: list[tuple[str, ...]] = []

    async def fake_run(runtime: str, *args: str, **_: object) -> tuple[int, bytes, str]:
        calls.append(args)
        if "xdotool" in args:
            raise backend_mod.BackendError("docker exec timed out after 15s")
        return 0, b"ready\nDBUS_SESSION_BUS_ADDRESS=unix:path=/x\n", ""

    monkeypatch.setattr(backend_mod, "_run", fake_run)
    monkeypatch.setattr(backend_mod, "_PAINT_S", 0)
    backend = ContainerBackend("docker")
    for start, waits in (([["mousepad"]], True), ([], False)):
        calls.clear()
        profile = DesktopProfile("p", "d", packages=("mousepad",), start=tuple(map(tuple, start)))
        await backend.start("desk-1", profile, "img", labels={}, network_args=[], env={}, expires=0)
        searched = [c for c in calls if "xdotool" in c]
        assert bool(searched) is waits
        if waits:
            assert "--sync" in searched[0] and "--onlyvisible" in searched[0]


@pytest.mark.asyncio
async def test_a_host_network_desktop_runs_on_the_host_network(tmp_path: Path) -> None:
    cfg = load_desktops_config(
        _workspace(
            tmp_path,
            "desktops: {profiles: [{id: vpn, description: Intranet., network: host}]}",
        )
    )
    backend = FakeBackend()
    m = DesktopManager(cfg, backend)
    d = await m.create("vpn")
    assert backend.containers[d.id]["_network"] == "--network host"
