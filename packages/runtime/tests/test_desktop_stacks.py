"""Operator-written desktop stacks (desktop-stacks.md §2, slice 3 of #1183).

The plan's checks are unit-tested on files; the manager's choice of stack runs against the fake
backend from ``test_desktops``; one test brings a real stack up and down on Docker when
``SWARMKIT_E2E=1``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
from swarmkit_runtime.desktops import DesktopsConfigError, load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopError, DesktopManager
from swarmkit_runtime.desktops._profiles import DesktopProfile
from swarmkit_runtime.desktops._stack import STACK_OF, StackError, StackPlan, plan_stack
from test_desktops import FakeBackend

CRM = """
services:
  desktop:
    depends_on: [db]
    environment: {CRM_URL: "http://db:5432"}
  db:
    image: postgres:16-alpine
    container_name: fixed-name
    ports: ["5432:5432"]
    networks: [outside]
    volumes: ["./seed:/docker-entrypoint-initdb.d:ro"]
    environment: {POSTGRES_PASSWORD: example}
networks:
  outside: {}
"""


def _stack(tmp_path: Path, text: str = CRM, name: str = "compose.yaml") -> Path:
    folder = tmp_path / "stacks" / "crm"
    (folder / "seed").mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def _plan(
    path: Path, profile: DesktopProfile | None = None, egress: str | None = None
) -> StackPlan:
    return plan_stack(
        path,
        desktop_id="desk-1234abcd",
        profile=profile or DesktopProfile("crm", "CRM."),
        image="swarmkit-desktop:x",
        labels={"swarmkit.desktop": "desk-1234abcd"},
        env={"HTTPS_PROXY": "http://proxy:8888"} if egress else {},
        expires=1_900_000_000,
        egress_network=egress,
    )


class TestPlan:
    def test_the_desktop_service_is_the_servers(self, tmp_path: Path) -> None:
        plan = _plan(_stack(tmp_path))
        desk = plan.compose["services"]["desktop"]
        assert desk["image"] == "swarmkit-desktop:x"
        assert desk["container_name"] == "desk-1234abcd"  # every tool addresses it by name
        assert desk["cap_drop"] == ["ALL"] and "no-new-privileges:true" in desk["security_opt"]
        assert desk["environment"]["CRM_URL"] == "http://db:5432"  # the file's environment kept
        assert desk["environment"]["DESKTOP_EXPIRES"] == "1900000000"  # the self-enforced limit
        assert desk["depends_on"] == ["db"]

    def test_networks_names_and_ports_are_the_profiles(self, tmp_path: Path) -> None:
        plan = _plan(_stack(tmp_path))
        db = plan.compose["services"]["db"]
        assert db["networks"] == ["stack"]
        assert "ports" not in db and "container_name" not in db
        assert db["labels"][STACK_OF] == "desk-1234abcd"
        assert plan.compose["networks"] == {"stack": {"internal": True}}  # `outside` is gone
        assert any("replaced by the profile's network" in f for f in plan.findings)

    def test_allowlist_puts_only_the_desktop_on_the_proxy_network(self, tmp_path: Path) -> None:
        plan = _plan(
            _stack(tmp_path),
            DesktopProfile("crm", "CRM.", network="allowlist", allow=("x.example",)),
            egress="swarmkit-sbx-desk-1234",
        )
        assert plan.compose["services"]["desktop"]["networks"] == ["stack", "egress"]
        assert plan.compose["services"]["db"]["networks"] == ["stack"]
        assert plan.compose["networks"]["egress"] == {
            "external": True,
            "name": "swarmkit-sbx-desk-1234",
        }
        assert plan.compose["services"]["desktop"]["environment"]["HTTPS_PROXY"]

    def test_the_desktop_service_may_not_choose_its_own_image_or_privileges(
        self, tmp_path: Path
    ) -> None:
        path = _stack(tmp_path, "services:\n  desktop: {image: alpine, privileged: true}\n")
        with pytest.raises(StackError, match="may only set depends_on and environment"):
            _plan(path)

    @pytest.mark.parametrize(
        "volume",
        ["../../../etc:/host-etc", "/var/run/docker.sock:/var/run/docker.sock", "~/.ssh:/k"],
    )
    def test_a_bind_mount_outside_the_stack_folder_is_refused(
        self, tmp_path: Path, volume: str
    ) -> None:
        path = _stack(
            tmp_path,
            f"services:\n  desktop: {{}}\n  side:\n    image: alpine\n    volumes: ['{volume}']\n",
        )
        with pytest.raises(StackError, match="outside the"):
            _plan(path)

    def test_a_build_context_outside_the_folder_is_refused(self, tmp_path: Path) -> None:
        path = _stack(tmp_path, "services:\n  desktop: {}\n  side: {build: ../..}\n")
        with pytest.raises(StackError, match="build context"):
            _plan(path)

    def test_what_a_file_asks_for_is_reported_not_hidden(self, tmp_path: Path) -> None:
        path = _stack(
            tmp_path,
            "services:\n  desktop: {}\n"
            "  side: {image: alpine, privileged: true, cap_add: [NET_ADMIN]}\n",
        )
        plan = _plan(path)
        asks = next(f for f in plan.findings if f.startswith("asks for:"))
        assert "side: privileged" in asks and "side: cap_add" in asks
        assert plan.sha256 and plan.findings[0].startswith("compose.yaml (sha256 ")

    def test_a_file_without_the_desktop_service_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(StackError, match="no service 'desktop'"):
            _plan(_stack(tmp_path, "services:\n  db: {image: alpine}\n"))


def _workspace(tmp_path: Path, profiles: str) -> Path:
    _stack(tmp_path)
    _stack(tmp_path, CRM, "other.yaml")
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\n"
        "metadata: {id: stack-test, name: Stack test}\n" + textwrap.dedent(profiles),
        encoding="utf-8",
    )
    return tmp_path


PROFILES = """
desktops:
  profiles:
    - id: crm
      description: The CRM with its database.
      stack: {compose: stacks/crm/compose.yaml}
      stacks: [{compose: stacks/crm/other.yaml}]
    - id: plain
      description: No stack.
"""


@pytest.mark.asyncio
class TestManager:
    async def test_the_profiles_default_stack_comes_up_with_the_desktop(
        self, tmp_path: Path
    ) -> None:
        backend = FakeBackend()
        m = DesktopManager(load_desktops_config(_workspace(tmp_path, PROFILES)), backend)
        d = await m.create("crm")
        assert d.stack is not None and d.stack.source.name == "compose.yaml"
        assert backend.containers[d.id]["_stack"] == "1"
        assert set(backend.stacks[d.id]["services"]) == {"desktop", "db"}

    async def test_a_call_may_name_a_stack_the_profile_lists(self, tmp_path: Path) -> None:
        backend = FakeBackend()
        m = DesktopManager(load_desktops_config(_workspace(tmp_path, PROFILES)), backend)
        d = await m.create("crm", stack="stacks/crm/other.yaml")
        assert d.stack is not None and d.stack.source.name == "other.yaml"

    @pytest.mark.parametrize(
        ("profile", "stack"),
        [("crm", "stacks/crm/unlisted.yaml"), ("plain", "stacks/crm/compose.yaml")],
    )
    async def test_a_stack_the_profile_doesnt_list_is_refused(
        self, tmp_path: Path, profile: str, stack: str
    ) -> None:
        root = _workspace(tmp_path, PROFILES)
        _stack(tmp_path, CRM, "unlisted.yaml")  # it exists; it just isn't listed
        backend = FakeBackend()
        m = DesktopManager(load_desktops_config(root), backend)
        with pytest.raises(DesktopError, match="doesn't list the stack"):
            await m.create(profile, stack=stack)
        assert backend.containers == {}

    async def test_a_stack_with_host_network_is_refused_at_load(self, tmp_path: Path) -> None:
        root = _workspace(
            tmp_path,
            """
            desktops:
              profiles:
                - {id: h, description: H., network: host, stack: {compose: stacks/crm/compose.yaml}}
            """,
        )
        with pytest.raises(DesktopsConfigError, match="network: host"):
            load_desktops_config(root)

    async def test_a_refused_stack_leaves_nothing_behind(self, tmp_path: Path) -> None:
        root = _workspace(tmp_path, PROFILES)
        _stack(tmp_path, "services:\n  desktop: {image: alpine}\n")  # overwrite the default
        backend = FakeBackend()
        m = DesktopManager(load_desktops_config(root), backend)
        with pytest.raises(DesktopError, match="could not start"):
            await m.create("crm")
        assert backend.containers == {} and m.owned() == []


_E2E = os.environ.get("SWARMKIT_E2E") == "1" and shutil.which("docker") is not None


@pytest.mark.asyncio
@pytest.mark.skipif(not _E2E, reason="set SWARMKIT_E2E=1 with docker on PATH for a real stack")
async def test_a_real_stack_comes_up_reaches_its_service_and_goes_away(tmp_path: Path) -> None:
    folder = tmp_path / "stacks" / "web"
    (folder / "www").mkdir(parents=True)
    (folder / "www" / "index.html").write_text("seeded record 7193\n", encoding="utf-8")
    (folder / "compose.yaml").write_text(
        textwrap.dedent("""\
            services:
              desktop: {depends_on: [web]}
              web:
                image: busybox:1.36
                command: [httpd, -f, -p, "8080", -h, /www]
                volumes: ["./www:/www:ro"]
                ports: ["18080:8080"]
            """),
        encoding="utf-8",
    )
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\nmetadata: {id: stack-e2e, name: Stack e2e}\n"
        "desktops:\n  profiles:\n"
        "    - {id: web-desk, description: W., stack: {compose: stacks/web/compose.yaml}}\n",
        encoding="utf-8",
    )
    m = DesktopManager(load_desktops_config(tmp_path), ContainerBackend("docker"))
    d = await m.create("web-desk")
    try:
        fetch = subprocess.run(
            ["docker", "exec", d.id, "bash", "-c",
             "exec 3<>/dev/tcp/web/8080 && printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3 && cat <&3"],
            capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
        assert "seeded record 7193" in fetch.stdout  # the desktop reaches its stack's service
        outside = subprocess.run(
            ["docker", "exec", d.id, "bash", "-c", "exec 3<>/dev/tcp/1.1.1.1/443"],
            capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
        assert outside.returncode != 0  # network: deny → the stack's network is internal
        services = subprocess.run(
            ["docker", "ps", "-q", "--filter", f"label={STACK_OF}={d.id}"],
            capture_output=True, text=True, check=True,
        ).stdout.split()  # fmt: skip
        assert len(services) == 1
    finally:
        await m.destroy(d.id)
    left = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={d.id}"],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    nets = subprocess.run(
        ["docker", "network", "ls", "-q", "--filter", f"name={d.id}"],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert left == [] and nets == []
