"""Agent-written desktop stacks (desktop-stacks.md §3, slice 4 of #1183).

Propose → a person approves the create → the create runs exactly the content the reference names.
Unit tests use the fake backend from ``test_desktops``; with ``SWARMKIT_E2E=1`` one test runs an
approved agent stack on real Docker.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
from swarmkit_runtime.cli import app
from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopError, DesktopManager
from swarmkit_runtime.mcp._approvals import InboxToolApprovals, ToolCallRequest
from swarmkit_runtime.review import FileReviewQueue
from test_desktops import FakeBackend
from typer.testing import CliRunner

PINNED = "busybox:1.36"

PROFILES = f"""
desktops:
  profiles:
    - id: lab
      description: A desktop plus the services the agent proposes. No network.
      approve: []
      agent_stacks: {{images: ["{PINNED}"]}}
    - id: builder
      description: May build.
      agent_stacks: {{images: [], build: true}}
    - id: closed
      description: Takes no agent stacks.
"""

GOOD = f"""
services:
  desktop:
    depends_on: [web]
    environment: {{APP_URL: "http://web:8080"}}
  web:
    image: {PINNED}
    command: [httpd, -f, -p, "8080", -h, /www]
    volumes: ["./www:/www:ro"]
"""


def _manager(tmp_path: Path, backend: FakeBackend | None = None) -> DesktopManager:
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\n"
        "metadata: {id: agent-stacks, name: Agent stacks}\n" + textwrap.dedent(PROFILES),
        encoding="utf-8",
    )
    return DesktopManager(load_desktops_config(tmp_path), backend or FakeBackend())


def _propose(m: DesktopManager, compose: str = GOOD, profile: str = "lab") -> str:
    files = {"www/index.html": "agent-seeded record 7193\n"}
    return m.propose_stack(profile, "lab-web", textwrap.dedent(compose), files).ref


class TestPropose:
    def test_a_good_stack_is_stored_by_its_content(self, tmp_path: Path) -> None:
        m = _manager(tmp_path)
        ref = _propose(m)
        assert ref.startswith("agent:lab-web@") and len(ref.rsplit("@", 1)[1]) == 16
        assert _propose(m) == ref  # the same content is the same reference
        shown = m.show_stack(ref)
        assert "web (busybox:1.36)" in shown and "agent-seeded record 7193" in shown
        assert "--- compose.yaml" in shown and "--- www/index.html" in shown

    def test_every_reason_is_reported_at_once(self, tmp_path: Path) -> None:
        bad = """
        services:
          desktop: {}
          web:
            image: alpine:3
            privileged: true
            cap_add: [SYS_ADMIN]
            devices: ["/dev/kvm"]
            pid: host
            network_mode: host
            security_opt: ["apparmor:unconfined"]
            extends: {file: ../../x.yaml, service: y}
          side: {build: ., image: mine}
        volumes:
          data: {driver_opts: {type: none, o: bind, device: /}}
        include: [../other.yaml]
        """
        with pytest.raises(DesktopError) as caught:
            _propose(_manager(tmp_path), bad)
        message = str(caught.value)
        for expected in (
            "'privileged' isn't allowed",
            "'cap_add' isn't allowed",
            "'devices' isn't allowed",
            "'pid' isn't allowed",
            "'network_mode' isn't allowed",
            "'security_opt' isn't allowed",
            "'extends' isn't allowed",
            "image 'alpine:3' isn't one the profile pins (busybox:1.36)",
            "this profile doesn't allow building images",
            "volume 'data': only plain named volumes",
            "top-level 'include' isn't allowed",
            "Fix every item and propose it again",
        ):
            assert expected in message, expected

    @pytest.mark.parametrize(
        "volume", ["/var/run/docker.sock:/var/run/docker.sock", "../../..:/host", "~/.ssh:/k"]
    )
    def test_a_mount_from_outside_the_stack_is_refused(self, tmp_path: Path, volume: str) -> None:
        compose = GOOD.replace('"./www:/www:ro"', f'"{volume}"')
        with pytest.raises(DesktopError, match="outside the"):
            _propose(_manager(tmp_path), compose)
        assert not (tmp_path / ".swarmkit" / "desktop-stacks").exists()  # nothing stored

    def test_a_file_path_may_not_climb_out(self, tmp_path: Path) -> None:
        m = _manager(tmp_path)
        with pytest.raises(DesktopError, match="without \\.\\."):
            m.propose_stack("lab", "x", textwrap.dedent(GOOD), {"../escape.sh": "echo"})

    def test_a_profile_without_agent_stacks_refuses_them(self, tmp_path: Path) -> None:
        with pytest.raises(DesktopError, match="doesn't take agent-written stacks"):
            _propose(_manager(tmp_path), profile="closed")

    def test_build_is_allowed_only_where_the_profile_says(self, tmp_path: Path) -> None:
        m = _manager(tmp_path)
        compose = "services:\n  desktop: {}\n  api: {build: ./api}\n"
        ref = m.propose_stack("builder", "api", compose, {"api/Dockerfile": "FROM busybox\n"}).ref
        assert ref.startswith("agent:api@")
        with pytest.raises(DesktopError, match="doesn't allow building"):
            m.propose_stack("lab", "api", compose, {"api/Dockerfile": "FROM busybox\n"})


@pytest.mark.asyncio
class TestCreate:
    async def test_an_approved_reference_runs_the_stored_content(self, tmp_path: Path) -> None:
        backend = FakeBackend()
        m = _manager(tmp_path, backend)
        ref = _propose(m)
        d = await m.create("lab", stack=ref)
        assert d.stack is not None and d.stack.sha256.startswith(ref.rsplit("@", 1)[1])
        assert set(backend.stacks[d.id]["services"]) == {"desktop", "web"}

    async def test_it_always_waits_for_a_person_even_with_approve_empty(
        self, tmp_path: Path
    ) -> None:
        m = _manager(tmp_path)
        ref = _propose(m)
        assert m.config.profiles["lab"].approve == frozenset()
        assert m.requires_approval("desktop_create", profile_id="lab", stack=ref)
        assert not m.requires_approval("desktop_create", profile_id="lab")

    async def test_content_changed_after_proposal_is_refused(self, tmp_path: Path) -> None:
        backend = FakeBackend()
        m = _manager(tmp_path, backend)
        ref = _propose(m)
        stored = tmp_path / ".swarmkit" / "desktop-stacks" / ref.rsplit("@", 1)[1]
        (stored / "www" / "index.html").write_text("swapped after approval\n")
        with pytest.raises(DesktopError, match="changed after it was proposed"):
            await m.create("lab", stack=ref)
        assert backend.containers == {}

    async def test_a_reference_runs_only_under_the_profile_it_was_proposed_for(
        self, tmp_path: Path
    ) -> None:
        m = _manager(tmp_path)
        ref = _propose(m)
        with pytest.raises(DesktopError, match="proposed for profile 'lab'"):
            await m.create("builder", stack=ref)
        with pytest.raises(DesktopError, match="doesn't take agent-written stacks"):
            await m.create("closed", stack=ref)

    async def test_the_person_sees_the_whole_stack_in_the_approval(self, tmp_path: Path) -> None:
        m = _manager(tmp_path)
        ref = _propose(m)
        queue = FileReviewQueue(tmp_path)
        approvals = InboxToolApprovals(queue, inline_wait_seconds=0, park=False)
        outcome = await approvals.request(
            ToolCallRequest(
                agent_id="tester",
                server_id="desktops",
                tool_name="desktop_create",
                arguments={"profile": "lab", "stack": ref},
                details=m.show_stack(ref),
            ),
            None,
        )
        assert not outcome.granted  # nobody answered in 0 s
        (item,) = queue.list_all()
        assert "agent-seeded record 7193" in item.output["details"]
        assert ref in item.output["details"]


_E2E = os.environ.get("SWARMKIT_E2E") == "1" and shutil.which("docker") is not None


@pytest.mark.asyncio
@pytest.mark.skipif(not _E2E, reason="set SWARMKIT_E2E=1 with docker on PATH")
async def test_a_real_agent_stack_runs_the_seeded_service(tmp_path: Path) -> None:
    m = _manager(tmp_path)
    m.backend = ContainerBackend("docker")
    ref = _propose(m)
    d = await m.create("lab", stack=ref)
    try:
        out = subprocess.run(
            ["docker", "exec", d.id, "bash", "-c",
             "exec 3<>/dev/tcp/web/8080 && printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3 && cat <&3"],
            capture_output=True, text=True, check=False, timeout=30,
        )  # fmt: skip
        assert "agent-seeded record 7193" in out.stdout
    finally:
        await m.destroy(d.id)
    left = subprocess.run(
        ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={d.id}"],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    assert left == []


def test_the_cli_lists_and_shows_proposals(tmp_path: Path) -> None:
    m = _manager(tmp_path)
    ref = _propose(m)
    runner = CliRunner()
    listed = runner.invoke(app, ["desktop-stacks", "-w", str(tmp_path)])
    assert listed.exit_code == 0 and ref in listed.output and "profile lab" in listed.output
    shown = runner.invoke(app, ["desktop-stacks", "-w", str(tmp_path), "--show", ref])
    assert shown.exit_code == 0 and "agent-seeded record 7193" in shown.output
    missing = runner.invoke(app, ["desktop-stacks", "-w", str(tmp_path), "--show", "agent:x@0"])
    assert missing.exit_code == 1
