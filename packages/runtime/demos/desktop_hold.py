"""Demo: a desktop waits for a person without using up its time, and outlives its server (#1165).

Design: design/details/resumable-approvals.md §4. Real Docker, no model. A desktop with a 10 s
working limit:

  1. a call to it waits in the review inbox: the reaper pauses its clock, and it is still up at
     20 s, well past its limit;
  2. its server exits (a CLI run that parked): the desktop is kept, marked with its time left;
  3. the next server for the workspace adopts it and gives that time back;
  4. a desktop nobody was deciding about is removed at exit, as before.

    SWARMKIT_E2E=1 uv run python packages/runtime/demos/desktop_hold.py   # needs docker
"""

from __future__ import annotations

import asyncio
import dataclasses
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopManager
from swarmkit_runtime.review import FileReviewQueue, ReviewItem


def _workspace(root: Path) -> None:
    (root / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\nmetadata: {id: hold-demo, name: Hold demo}\n"
        "desktops:\n  profiles:\n"
        "    - {id: d, description: A desk., image: {packages: [mousepad]},"
        " limits: {ttl_seconds: 60, hold_seconds: 600}}\n",
        encoding="utf-8",
    )


def _ask(root: Path, desktop_id: str) -> str:
    """What the runtime does for a `strict` desktop_click: put the call in the inbox."""
    item = ReviewItem(
        id="mcp-demo",
        topology_id="t",
        agent_id="clicker",
        skill_id="mcp:desktop/desktop_click",
        output={
            "provider": "mcp",
            "server": "desktop",
            "tool": "desktop_click",
            "arguments": f'{{"desktop_id": "{desktop_id}", "x": 10, "y": 10}}',
            "run_id": "run-1",
        },
        verdict={},
        reason="agent 'clicker' wants to call desktop/desktop_click (permission: strict)",
        timestamp=datetime.now(tz=UTC),
    )
    FileReviewQueue(root).submit(item)
    return item.id


async def first_server(root: Path) -> None:
    """The run's desktop server, in its own process, as under `swarmkit run`."""
    backend = ContainerBackend()
    cfg = load_desktops_config(root)
    short = dataclasses.replace(cfg.profiles["d"], ttl_seconds=10)
    cfg = dataclasses.replace(cfg, profiles={"d": short})
    first = DesktopManager(cfg, backend)
    awaited = await first.create("d")
    idle = await first.create("d")
    start = time.monotonic()
    print(f"created {awaited.id} and {idle.id}, each with a 10 s working limit")
    item = _ask(root, awaited.id)
    print(f"a call to {awaited.id} waits for a person (review item {item})")
    while time.monotonic() - start < 20:
        await asyncio.sleep(2)
        await first.hold()  # what the reaper does every pass
    alive = bool(await backend.running({"swarmkit.desktop": awaited.id}))
    left = first.get(awaited.id).expires - time.time()
    print(f"at 20 s: {awaited.id} up={alive}, {left:.0f} s of working time left")
    first.shutdown_now()
    print("the server exits (the run parked)")
    print(f"KEPT {awaited.id} {idle.id}", flush=True)


async def main() -> int:
    backend = ContainerBackend()
    with tempfile.TemporaryDirectory(prefix="hold-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        out = subprocess.run(
            [sys.executable, __file__, "--first", str(root)],
            capture_output=True,
            text=True,
            check=False,
        )
        lines = out.stdout.splitlines()
        print("\n".join(line for line in lines if not line.startswith("KEPT")))
        kept_line = next((line for line in lines if line.startswith("KEPT")), "")
        if not kept_line:
            print(out.stderr)
            return 1
        _, awaited, idle = kept_line.split()

        kept = bool(await backend.running({"swarmkit.desktop": awaited}))
        idle_gone = not await backend.running({"swarmkit.desktop": idle})
        print(f"  {awaited} kept: {kept};  {idle} (nobody waiting on it) removed: {idle_gone}")

        FileReviewQueue(root).resolve("mcp-demo", "approved", "go ahead")
        print("$ swarmkit review approve mcp-demo   … the run resumes with a new desktop server:")
        second = DesktopManager(load_desktops_config(root), backend)
        swept = await second.sweep()
        adopted = second.adopted()
        print(f"  adopted {adopted}, removed {swept}")
        back = second.get(awaited).expires - time.time() if adopted else 0
        print(f"  {awaited} has {back:.0f} s of working time back")
        if adopted:
            await second.destroy(awaited)

        ok = "up=True" in out.stdout and kept and idle_gone and adopted == [awaited] and back > 0
        print("PASS" if ok else "FAIL")
        return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--first"]:
        asyncio.run(first_server(Path(sys.argv[2])))
        raise SystemExit(0)
    raise SystemExit(asyncio.run(main()))
