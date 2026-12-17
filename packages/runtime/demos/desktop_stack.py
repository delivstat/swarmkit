"""Demo: a desktop that comes up with the services it needs (desktop-stacks.md §2, #1183).

A profile names an operator-written compose file: the desktop plus a stand-in CRM. The desktop
server rewrites the file so the desktop service is its own and every network is the profile's,
brings the stack up on real Docker, and the desktop reads the CRM over the stack's internal
network. It can't reach the internet, and destroying the desktop removes the whole stack.

    uv run python packages/runtime/demos/desktop_stack.py   # needs docker
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
import textwrap
from pathlib import Path

from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopManager
from swarmkit_runtime.desktops._stack import STACK_OF

FIXTURE = Path(__file__).parent / "fixtures" / "stack-demo"


def _sh(desktop: str, script: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", "exec", desktop, "bash", "-c", script],
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip


def _ids(*filters: str) -> list[str]:
    args = ["docker", "ps", "-aq"]
    for f in filters:
        args += ["--filter", f]
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout.split()


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="stack-demo-") as tmp:
        root = Path(tmp)
        shutil.copytree(FIXTURE, root / "stacks" / "crm")
        (root / "workspace.yaml").write_text(
            textwrap.dedent("""\
                apiVersion: swarmkit/v1
                kind: Workspace
                metadata: {id: stack-demo, name: Stack demo}
                desktops:
                  profiles:
                    - id: crm-desk
                      description: A desktop with the CRM it tests. No network.
                      stack: {compose: stacks/crm/compose.yaml}
                """),
            encoding="utf-8",
        )
        manager = DesktopManager(load_desktops_config(root), ContainerBackend("docker"))
        d = await manager.create("crm-desk")
        assert d.stack is not None
        print(f"created {d.id} with its stack:")
        for line in d.stack.findings:
            print(f"  {line}")
        try:
            services = _ids(f"label={STACK_OF}={d.id}")
            crm = _sh(
                d.id,
                "host=${CRM_URL#http://}; exec 3<>/dev/tcp/${host%:*}/${host#*:} "
                "&& printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3 && tail -n 1 <&3",
            ).stdout.strip()
            out = _sh(d.id, "exec 3<>/dev/tcp/1.1.1.1/443")
            print(f"stack services running: {len(services)} besides the desktop")
            print(f"desktop GET $CRM_URL → {crm}")
            print(f"desktop → 1.1.1.1:443: {'connected' if out.returncode == 0 else 'refused'}")
        finally:
            await manager.destroy(d.id)
        left = _ids(f"label=com.docker.compose.project={d.id}")
        print(f"after destroy: {len(left)} containers left in the stack")
    ok = "record 7193" in crm and out.returncode != 0 and len(services) == 1 and left == []
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
