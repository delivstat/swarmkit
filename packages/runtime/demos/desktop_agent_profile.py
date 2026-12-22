"""Demo: an agent designs the desktop a task needs (agent-designed-desktops.md §2, #1271).

Real Docker. The workspace has no written profiles, only `desktops.authoring` limits. Acting for
Alice, the agent proposes "Firefox and a calculator, any public website, 8 GB": the memory is
lowered to the workspace's limit and typing is made to ask first. What the person would read on
the approval card is printed. Alice's first create waits for her (and Bob can't even see the
design); the desktop is built, each package's installed version is audited, and her second
create needs no new approval.

    uv run python packages/runtime/demos/desktop_agent_profile.py [--shots DIR]   # needs docker
"""

from __future__ import annotations

import argparse
import asyncio
import tempfile
import textwrap
from pathlib import Path

from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopError, DesktopManager


async def main(shots: Path) -> int:
    shots.mkdir(parents=True, exist_ok=True)
    checks: dict[str, bool] = {}
    with tempfile.TemporaryDirectory(prefix="designed-desktop-") as tmp:
        root = Path(tmp)
        (root / "workspace.yaml").write_text(
            textwrap.dedent("""\
                apiVersion: swarmkit/v1
                kind: Workspace
                metadata: {id: designed-demo, name: Designed desktops}
                desktops:
                  authoring:
                    network: [deny, allowlist, internet]
                    limits: {cpus: 2, memory_mb: 4096, ttl_seconds: 1800}
                    approve_at_least: [type]
                """),
            encoding="utf-8",
        )
        backend = ContainerBackend("docker")
        manager = DesktopManager(load_desktops_config(root), backend)

        print("== the agent proposes, acting for alice")
        stored = manager.propose_profile(
            name="price-check",
            description="Firefox to read a public shop page, and a calculator.",
            packages=["firefox-esr", "galculator"],
            start=[["firefox-esr", "https://example.com"]],
            network="internet",
            allow=[],
            limits={"memory_mb": 8192},
            approve=[],
            person="alice",
        )
        print(f"id: {stored.id}")
        print(f"notes: {list(stored.notes)}")
        checks["memory lowered"] = any("memory_mb lowered" in n for n in stored.notes)

        print("\n== what alice reads on the approval card")
        print(manager.show_profile(stored.id, "alice"))

        first_asks = manager.requires_approval(
            "desktop_create", profile_id=stored.id, person="alice"
        )
        print(f"\nalice's first create waits for her approval: {first_asks}")
        checks["first create waits"] = first_asks
        try:
            manager.show_profile(stored.id, "bob")
            checks["bob can't see it"] = False
        except DesktopError as exc:
            print(f"bob asks for it: {exc}")
            checks["bob can't see it"] = True

        print("\n== alice approved: the desktop is built and started")
        desk = await manager.create(stored.id, run_id="demo-run-1", person="alice")
        try:
            info = desk.agent_profile or {}
            built = info.get("built")
            print(f"desktop {desk.id}, first use by alice: {info.get('first_use')}")
            if isinstance(built, dict):
                print(f"image {built.get('image_id')}")
                for pkg in built.get("packages") or []:
                    print(f"  {pkg['name']} {pkg['version']}: {pkg['summary']}")
                print(f"apt sources: {built.get('sources')}")
                checks["packages audited"] = len(built.get("packages") or []) == 2
            await asyncio.sleep(25)  # Firefox's first start, then the page through the proxy
            (shots / "designed-desktop.png").write_bytes(await backend.screenshot(desk.id))
            checks["typing asks first"] = manager.requires_approval(
                "desktop_type", desktop_id=desk.id
            )
        finally:
            await manager.destroy(desk.id)

        again = manager.requires_approval("desktop_create", profile_id=stored.id, person="alice")
        print(f"\nalice's next create waits again: {again}")
        checks["reuse doesn't ask"] = not again
        second = await manager.create(stored.id, run_id="demo-run-2", person="alice")
        checks["second is not a first use"] = (second.agent_profile or {}).get("first_use") is False
        await manager.destroy(second.id)

    print(f"\nscreenshot in {shots}")
    for name, ok in checks.items():
        print(f"  {'ok ' if ok else 'BAD'} {name}")
    passed = all(checks.values())
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default = Path(tempfile.mkdtemp(prefix="designed-shots-"))
    parser.add_argument("--shots", type=Path, default=default)
    raise SystemExit(asyncio.run(main(parser.parse_args().shots)))
