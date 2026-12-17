"""Record the desktop-stacks demo video (docs/site/guides/desktop-stacks.md).

A longer task than the first desktop video, end to end through the real runtime: an agent writes
the web app its desktop needs as its own stack, gets it approved, and operates it in a browser.

1. The agent proposes a stack: a stand-in order desk (busybox httpd with three CGI scripts). Its
   first proposal asks for `privileged: true` and an image the profile doesn't pin, and is
   refused with both reasons; it fixes them and proposes again.
2. It calls `desktop_create(profile, stack=<reference>)`. The profile says `approve: []`, but a
   desktop from an agent's stack always waits for a person, who reads every file and approves it
   with `swarmkit review approve` from another process.
3. The desktop comes up with Firefox on the order desk, over the stack's internal network (no
   internet). The agent opens order 7193, types a tracking number, marks it shipped, and goes
   back to the list, where the order now shows as shipped.
4. The run ends and takes the desktop and its whole stack with it.

Real Docker, the real `swarmkit desktop-server`, runtime, governance path, review inbox and CLI.
The agent's moves are scripted so the recording is repeatable and no model is called. The screen
is recorded inside the desktop with ffmpeg (x11grab), with a caption saying what's happening.

The workspace is examples/desktop-order-desk/workspace, as it is, except that the model is the
scripted one; the stack the agent proposes is examples/desktop-order-desk/proposed-stack.

    uv run python packages/runtime/demos/desktop_stack_video.py [OUT_DIR]   # needs docker
    # default OUT_DIR: docs/site/img/desktops
"""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.review import FileReviewQueue

EXAMPLE = Path(__file__).parents[3] / "examples" / "desktop-order-desk"
FIXTURE = EXAMPLE / "proposed-stack"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
SWARMKIT = str(Path(sys.executable).with_name("swarmkit"))
TRACKING = "1Z999AA10123456784"

#: The agent's files: the order desk's CGI scripts, read from the fixture.
APP_FILES = {
    f"app/cgi-bin/{p.name}": p.read_text(encoding="utf-8")
    for p in sorted((FIXTURE / "app" / "cgi-bin").iterdir())
}
GOOD = (FIXTURE / "compose.yaml").read_text(encoding="utf-8")
BAD = GOOD.replace("    image: busybox:1.36\n", "    image: nginx:latest\n    privileged: true\n")


def _results(request: Any) -> str:
    return " ".join(
        str(b.tool_result) for b in request.messages[-1].content if b.type == "tool_result"
    )


class _Recorder:
    def __init__(self) -> None:
        self.ctr = ""

    def caption(self, text: str) -> None:
        if not self.ctr:
            return
        subprocess.run(
            ["docker", "exec", "-i", self.ctr, "sh", "-c",
             "cat > /tmp/cap.new && mv /tmp/cap.new /tmp/cap.txt"],
            input=text.encode(), check=True,
        )  # fmt: skip

    def start(self, desktop_id: str, first: str) -> None:
        self.ctr = desktop_id  # the desktop service's container is named after the desktop
        self.caption(first)
        caption = (
            f"drawtext=fontfile={FONT}:textfile=/tmp/cap.txt:reload=1:x=(w-text_w)/2:y=h-70:"
            "fontsize=24:fontcolor=white:box=1:boxcolor=black@0.78:boxborderw=14"
        )
        subprocess.run(
            ["docker", "exec", "-d", self.ctr, "ffmpeg", "-loglevel", "error", "-y",
             "-f", "x11grab", "-framerate", "12", "-video_size", "1280x800", "-i", ":1",
             "-vf", f"{caption},scale=1280:800", "-c:v", "libx264", "-profile:v", "high",
             "-level:v", "4.0", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "26",
             "-movflags", "+faststart", "-an", "/tmp/demo.mp4"],
            check=True,
        )  # fmt: skip

    def poster(self, out: Path) -> None:
        png = subprocess.run(
            ["docker", "exec", self.ctr, "import", "-window", "root", "png:-"],
            capture_output=True, check=True,
        ).stdout  # fmt: skip
        out.write_bytes(png)

    def stop(self, out: Path) -> None:
        subprocess.run(["docker", "exec", self.ctr, "pkill", "-INT", "ffmpeg"], check=False)
        for _ in range(40):
            alive = subprocess.run(
                ["docker", "exec", self.ctr, "pgrep", "ffmpeg"], capture_output=True, check=False
            )
            if alive.returncode != 0:
                break
            subprocess.run(["sleep", "0.25"], check=True)
        subprocess.run(["docker", "cp", f"{self.ctr}:/tmp/demo.mp4", str(out)], check=True)


class _Scripted:
    """The agent's moves, one tool call a turn, with captions between them."""

    provider_id = "mock"

    def __init__(self, rec: _Recorder, out_dir: Path) -> None:
        self.rec, self.out_dir, self.calls = rec, out_dir, 0
        self.desk = self.ref = self.refusal = self.final_list = ""

    def supports(self, model: str) -> bool:
        return True

    def _call(self, tool: str, args: dict[str, Any]) -> CompletionResponse:
        block = ContentBlock(
            type="tool_use", tool_name=tool, tool_input=args, tool_use_id=f"t{self.calls}"
        )
        return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())

    def _click(self, x: int, y: int) -> CompletionResponse:
        return self._call("desktop-click", {"desktop_id": self.desk, "x": x, "y": y})

    async def _say(self, text: str, hold: float) -> None:
        self.rec.caption(text)
        await asyncio.sleep(hold)

    async def complete(self, request: Any) -> CompletionResponse:  # noqa: PLR0911
        self.calls += 1
        propose = {"profile": "order-desk", "name": "order-desk", "files": APP_FILES}
        if self.calls == 1:
            return self._call("desktop-stack-propose", {**propose, "compose": BAD})
        if self.calls == 2:
            self.refusal = _results(request)
            return self._call("desktop-stack-propose", {**propose, "compose": GOOD})
        if self.calls == 3:
            found = re.search(r"agent:order-desk@[0-9a-f]{16}", _results(request))
            self.ref = found.group(0) if found else ""
            return self._call("desktop-create", {"profile": "order-desk", "stack": self.ref})
        if self.calls == 4:
            found = re.search(r"desk-[0-9a-f]{8}", _results(request))
            self.desk = found.group(0) if found else ""
            self.rec.start(self.desk, "The agent wrote this order desk as its own stack")
            await asyncio.sleep(3)
            await self._say("Its first try (privileged: true, nginx) was refused; it fixed it", 3)
            await self._say("A person read every file and approved it: swarmkit review approve", 3)
            await self._say("Firefox reaches the app on the stack's network. No internet", 3)
            await self._say("desktop_click: open order 7193", 1.5)
            return self._click(1042, 438)
        if self.calls == 5:
            await self._say("desktop_click: the tracking number field", 1.5)
            return self._click(292, 466)
        if self.calls == 6:
            await self._say("desktop_type: the tracking number", 0.5)
            return self._call("desktop-type", {"desktop_id": self.desk, "text": TRACKING})
        if self.calls == 7:
            await self._say("desktop_click: Mark shipped", 1.5)
            return self._click(614, 466)
        if self.calls == 8:
            await self._say("The app recorded it. desktop_click: back to the orders", 2.5)
            return self._click(136, 330)
        if self.calls == 9:
            await asyncio.sleep(1)
            self.rec.poster(self.out_dir / "desktop-stack-demo.png")
            await self._say("Order 7193 now shows as shipped", 2.5)
            self.final_list = subprocess.run(
                ["docker", "exec", self.desk, "bash", "-c",
                 "exec 3<>/dev/tcp/orders/8080 && printf 'GET /cgi-bin/orders HTTP/1.0\\r\\n\\r\\n'"
                 " >&3 && cat <&3"],
                capture_output=True, text=True, check=False, timeout=30,
            ).stdout  # fmt: skip
            await self._say("The run ends, and its desktop and whole stack go with it", 3)
            self.rec.stop(self.out_dir / "desktop-stack-demo.mp4")
        return CompletionResponse(
            content=(ContentBlock(type="text", text="order 7193 marked shipped"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _workspace(root: Path) -> None:
    """The example workspace as it is, with two changes for a recording: the desktop server is
    named by absolute path, and the model is the scripted one (`provider: mock`)."""
    shutil.copytree(EXAMPLE / "workspace", root, dirs_exist_ok=True)
    ws = root / "workspace.yaml"
    ws.write_text(
        ws.read_text(encoding="utf-8").replace(
            "command: [swarmkit, desktop-server, --workspace, .]",
            f'command: ["{SWARMKIT}", desktop-server, --workspace, "{root}"]',
        ),
        encoding="utf-8",
    )
    topo = root / "topologies" / "order-clerk.yaml"
    topo.write_text(
        topo.read_text(encoding="utf-8").replace(
            "model: {provider: openrouter, name: moonshotai/kimi-k3}",
            "model: {provider: mock, name: m}",
        ),
        encoding="utf-8",
    )
    assert "mock" in topo.read_text(encoding="utf-8")
    assert str(root) in ws.read_text(encoding="utf-8")


async def _person(root: Path) -> tuple[str, str]:
    """A person, in another terminal: reads the stack in the inbox and approves it."""
    queue = FileReviewQueue(root)
    while True:
        pending = [i for i in queue.list_pending() if i.output.get("tool") == "desktop_create"]
        if pending:
            item = pending[0]
            await asyncio.sleep(2)
            cmd = [SWARMKIT, "review", "approve", item.id, str(root), "-m", "order desk only; ok"]
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE)
            out, _ = await proc.communicate()
            return str(item.output.get("details", "")), out.decode().strip()
        await asyncio.sleep(0.3)


async def main() -> int:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/site/img/desktops").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="desktop-stack-video-") as tmp:
        root = Path(tmp)
        _workspace(root)
        runtime = WorkspaceRuntime.from_workspace_path(root)
        rec = _Recorder()
        model = _Scripted(rec, out_dir)
        registry = runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model
        person = asyncio.create_task(_person(root))
        result = await runtime.run("order-clerk", "go", thread_id="video")
        details, said = await asyncio.wait_for(person, 5)
        left = subprocess.run(
            ["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={model.desk}"],
            capture_output=True, text=True, check=True,
        ).stdout.split()  # fmt: skip
    video = out_dir / "desktop-stack-demo.mp4"
    print(f"first proposal: {model.refusal.splitlines()[0] if model.refusal else ''}")
    for line in model.refusal.splitlines()[1:3]:
        print(f"  {line}")
    print(f"second proposal: {model.ref}")
    print(f"the person read {len(details.splitlines())} lines; {said}")
    print(f"agent said: {result.output}")
    shipped = re.search(r"7193.*?badge done'>shipped", model.final_list, re.S) is not None
    print(f"order list after: 7193 shipped={shipped}")
    print(f"after the run: {len(left)} containers left in the stack")
    size = video.stat().st_size if video.exists() else 0
    print(f"video: {video} ({size} bytes)")
    ok = (
        "'privileged' isn't allowed" in model.refusal
        and model.ref
        and json.dumps(model.ref)[1:-1] in details
        and shipped
        and left == []
        and size > 50_000
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
