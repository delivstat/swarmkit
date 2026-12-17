"""Demo: `network: host` lets a desktop reach the host's network (desktop-stacks.md §1, #1183).

A stand-in for an intranet service runs on the host's 127.0.0.1, where no container can normally
reach it. Two host-network desktops and one `deny` desktop start from real Docker. Both host
desktops fetch the page and each keeps its own screen; the `deny` desktop can't connect.

    uv run python packages/runtime/demos/desktop_host_network.py   # needs docker
"""

from __future__ import annotations

import asyncio
import http.server
import subprocess
import tempfile
import textwrap
import threading
from pathlib import Path

from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopManager


class _Intranet(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"wiki.corp.example: quarterly plan (internal)\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def _fetch(desktop: str, port: int) -> str:
    script = (
        f"exec 3<>/dev/tcp/127.0.0.1/{port} && printf 'GET / HTTP/1.0\\r\\n\\r\\n' >&3 "
        "&& tail -n 1 <&3"
    )
    out = subprocess.run(
        ["docker", "exec", desktop, "bash", "-c", script],
        capture_output=True, text=True, check=False, timeout=20,
    )  # fmt: skip
    return out.stdout.strip() or f"(refused: {out.stderr.strip().splitlines()[-1]})"


def _screen(desktop: str) -> str:
    out = subprocess.run(
        ["docker", "exec", desktop, "xdpyinfo"], capture_output=True, text=True, check=False
    ).stdout
    return next((line.split()[1] for line in out.splitlines() if "dimensions:" in line), "?")


async def main() -> int:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Intranet)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"intranet stand-in on the host's 127.0.0.1:{port}")
    with tempfile.TemporaryDirectory(prefix="host-net-demo-") as tmp:
        root = Path(tmp)
        (root / "workspace.yaml").write_text(
            textwrap.dedent("""\
                apiVersion: swarmkit/v1
                kind: Workspace
                metadata: {id: host-net-demo, name: Host network demo}
                desktops:
                  max_concurrent: 3
                  profiles:
                    - {id: vpn-a, description: A., network: host, screen: {width: 800, height: 600}}
                    - {id: vpn-b, description: B., network: host,
                       screen: {width: 1024, height: 700}}
                    - {id: closed, description: No network.}
                """),
            encoding="utf-8",
        )
        cfg = load_desktops_config(root)
        for p in cfg.profiles.values():
            print(f"  profile {p.summary()}  approve={sorted(p.approve)}")
        manager = DesktopManager(cfg, ContainerBackend("docker"))
        made = [await manager.create(p) for p in ("vpn-a", "vpn-b", "closed")]
        results = {}
        try:
            for d in made:
                results[d.profile.id] = (_fetch(d.id, port), _screen(d.id))
                print(f"{d.profile.id:7} {d.id}: screen {results[d.profile.id][1]:9} "
                      f"GET / → {results[d.profile.id][0]}")  # fmt: skip
        finally:
            for d in made:
                await manager.destroy(d.id)
            server.shutdown()
    ok = (
        "quarterly plan" in results["vpn-a"][0]
        and "quarterly plan" in results["vpn-b"][0]
        and "refused" in results["closed"][0]
        and results["vpn-a"][1] == "800x600"
        and results["vpn-b"][1] == "1024x700"
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
