"""Record the disposable-desktops demo video (docs/site/guides/disposable-desktops.md).

Real Docker, the real `swarmkit desktop-server`, the real runtime, review inbox and `swarmkit
review` CLI; the agent's moves are scripted (no paid model calls). An agent creates a desktop,
clicks into the editor, types a note, and presses Ctrl+S, which the profile's `approve: [key]`
holds for a person. The demo answers with `swarmkit review approve` from a separate process, the
save goes ahead, and the run's end destroys the desktop. The desktop's screen is recorded from
inside the container with ffmpeg (x11grab) and a caption saying what's happening.

    uv run python packages/runtime/demos/desktop_video.py [OUT_DIR]   # needs docker
    # default OUT_DIR: docs/site/img/desktops
"""

from __future__ import annotations

import asyncio
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.review import FileReviewQueue

NOTE = "Order 7193 approved. Ship on Monday."
PATH = "/home/user/note.txt"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
SWARMKIT = str(Path(sys.executable).with_name("swarmkit"))


def _container(desktop_id: str) -> str:
    out = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"label=swarmkit.desktop={desktop_id}"],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    return out[0]


class _Recorder:
    def __init__(self) -> None:
        self.ctr = ""

    def caption(self, text: str) -> None:
        subprocess.run(
            ["docker", "exec", "-i", self.ctr, "sh", "-c",
             "cat > /tmp/cap.new && mv /tmp/cap.new /tmp/cap.txt"],
            input=text.encode(), check=True,
        )  # fmt: skip

    def start(self, desktop_id: str, first: str) -> None:
        self.ctr = _container(desktop_id)
        self.caption(first)
        caption = (
            f"drawtext=fontfile={FONT}:textfile=/tmp/cap.txt:reload=1:x=(w-text_w)/2:y=h-70:"
            "fontsize=26:fontcolor=white:box=1:boxcolor=black@0.75:boxborderw=14"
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
        self.rec, self.out_dir, self.calls, self.desk = rec, out_dir, 0, ""
        self.saved = ""

    def supports(self, model: str) -> bool:
        return True

    def _call(self, tool: str, args: dict[str, Any]) -> CompletionResponse:
        block = ContentBlock(
            type="tool_use", tool_name=tool, tool_input=args, tool_use_id=f"t{self.calls}"
        )
        return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())

    async def _say(self, text: str, hold: float) -> None:
        self.rec.caption(text)
        await asyncio.sleep(hold)

    async def complete(self, request: Any) -> CompletionResponse:  # noqa: PLR0911
        self.calls += 1
        if self.calls == 1:
            return self._call("desktop-create", {"profile": "editor"})
        if self.calls == 2:
            said = " ".join(
                str(b.tool_result) for b in request.messages[-1].content if b.type == "tool_result"
            )
            found = re.search(r"desk-[0-9a-f]{8}", said)
            self.desk = found.group(0) if found else ""
            self.rec.start(self.desk, f"The agent created a desktop: {self.desk}, no network")
            await asyncio.sleep(3)
            await self._say("desktop_click: it clicks into the editor", 1.5)
            return self._call("desktop-click", {"desktop_id": self.desk, "x": 640, "y": 400})
        if self.calls == 3:
            await self._say("desktop_type: it types the note", 0.5)
            return self._call("desktop-type", {"desktop_id": self.desk, "text": NOTE})
        if self.calls == 4:
            await asyncio.sleep(1.5)
            self.rec.poster(self.out_dir / "desktop-demo.png")
            await self._say(
                "desktop_key ctrl+s is on the profile's approve: list. Waiting for a person", 0.5
            )
            return self._call("desktop-key", {"desktop_id": self.desk, "keys": "ctrl+s"})
        if self.calls == 5:
            await self._say("Approved with `swarmkit review approve`. Ctrl+S ran", 2.5)
            await self._say("desktop_type: it names the file", 0.5)
            return self._call("desktop-type", {"desktop_id": self.desk, "text": PATH})
        if self.calls == 6:
            await asyncio.sleep(1)
            await self._say("desktop_click: it clicks Save", 1)
            return self._call("desktop-click", {"desktop_id": self.desk, "x": 1139, "y": 771})
        if self.calls == 7:
            await asyncio.sleep(1.5)
            self.saved = subprocess.run(
                ["docker", "exec", self.rec.ctr, "cat", PATH],
                capture_output=True,
                text=True,
                check=False,
            ).stdout
            await self._say(f"Saved {PATH}. The run ends, and its desktop goes with it", 3)
            self.rec.stop(self.out_dir / "desktop-demo.mp4")
        return CompletionResponse(
            content=(ContentBlock(type="text", text="saved the note"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _skill(skill_id: str, tool: str) -> str:
    return textwrap.dedent(f"""\
        apiVersion: swarmkit/v1
        kind: Skill
        metadata: {{id: {skill_id}, name: {skill_id}, description: The {tool} tool.}}
        category: capability
        implementation: {{type: mcp_tool, server: desktops, tool: {tool}}}
        provenance: {{authored_by: human, version: 1.0.0}}
        """)


def _workspace(root: Path) -> None:
    (root / "skills").mkdir()
    (root / "topologies").mkdir()
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: desktop-video, name: Desktop video}}
            governance: {{provider: mock}}
            memory: {{enabled: false}}
            mcp_servers:
              - id: desktops
                transport: stdio
                command: ["{SWARMKIT}", "desktop-server", "--workspace", "{root}"]
                permission: cautious
            desktops:
              profiles:
                - id: editor
                  description: Mousepad, recorded.
                  image: {{packages: [mousepad, ffmpeg, fonts-dejavu-core]}}
                  start: [[mousepad]]
                  approve: [key]
            """),
        encoding="utf-8",
    )
    for tool in ("create", "click", "type", "key"):
        (root / "skills" / f"desktop-{tool}.yaml").write_text(
            _skill(f"desktop-{tool}", f"desktop_{tool}")
        )
    (root / "topologies" / "note-taker.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: note-taker, version: 0.1.0}
            agents:
              root:
                id: note-taker
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Write the note in the editor and save it.}
                skills: [desktop-create, desktop-click, desktop-type, desktop-key]
            """),
        encoding="utf-8",
    )


async def _answer(root: Path) -> str:
    """A person, in another terminal: waits for the Ctrl+S request and approves it."""
    queue = FileReviewQueue(root)
    while True:
        pending = [i for i in queue.list_pending() if i.output.get("tool") == "desktop_key"]
        if pending:
            await asyncio.sleep(3)
            cmd = [SWARMKIT, "review", "approve", pending[0].id, str(root), "-m", "fine, save it"]
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE)
            out, _ = await proc.communicate()
            return out.decode().strip()
        await asyncio.sleep(0.3)


async def main() -> int:
    out_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "docs/site/img/desktops").resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="desktop-video-") as tmp:
        root = Path(tmp)
        _workspace(root)
        runtime = WorkspaceRuntime.from_workspace_path(root)
        rec = _Recorder()
        model = _Scripted(rec, out_dir)
        registry = runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model
        answer = asyncio.create_task(_answer(root))
        result = await runtime.run("note-taker", "go", thread_id="video")
        said = await asyncio.wait_for(answer, 5)
    video = out_dir / "desktop-demo.mp4"
    print(f"agent said: {result.output}")
    print(f"person: {said}")
    print(f"file saved: {model.saved!r}")
    print(f"video: {video} ({video.stat().st_size if video.exists() else 0} bytes)")
    ok = model.saved.strip() == NOTE and video.exists() and video.stat().st_size > 10_000
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
