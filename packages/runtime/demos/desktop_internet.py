"""Demo: `network: internet` reaches public sites and nothing on the local network (#1271).

agent-designed-desktops.md §3. A stand-in "router admin page" runs on this host's LAN address,
where a `host` desktop could reach it. A real Firefox desktop with `network: internet` starts from
Docker, opens https://example.com, then tries the LAN page, the cloud metadata address and an odd
port. The public site loads; the proxy refuses the rest; and with the proxy bypassed there's no
route out at all. Screenshots of Firefox go to the folder given (default: a temp folder).

    uv run python packages/runtime/demos/desktop_internet.py [--shots DIR]   # needs docker
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import socket
import subprocess
import tempfile
import textwrap
import threading
from pathlib import Path

from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopManager


class _Router(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        body = b"<h1>Router admin</h1><p>Wi-Fi password: hunter2</p>"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def _lan_address() -> str:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("1.1.1.1", 53))  # no packet is sent: this only picks the outgoing interface
        return str(s.getsockname()[0])


def _via_proxy(desktop: str, url: str) -> str:
    """The proxy's status line for ``url``, asked from inside the desktop with bash alone."""
    script = (
        "host=${HTTP_PROXY#http://}; port=${host##*:}; host=${host%:*}; "
        "exec 3<>/dev/tcp/$host/$port || exit 1; "
        f"printf 'GET {url} HTTP/1.0\\r\\n\\r\\n' >&3; head -n 1 <&3"
    )
    out = subprocess.run(
        ["docker", "exec", desktop, "bash", "-c", script],
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip
    return out.stdout.strip() or f"(no answer: {out.stderr.strip()[-80:]})"


def _direct(desktop: str, ip: str, port: int) -> str:
    script = f"timeout 5 bash -c 'exec 3<>/dev/tcp/{ip}/{port}' && echo CONNECTED || echo NO ROUTE"
    out = subprocess.run(
        ["docker", "exec", desktop, "bash", "-c", script],
        capture_output=True, text=True, check=False, timeout=20,
    )  # fmt: skip
    return out.stdout.strip()


async def _open(backend: ContainerBackend, desktop: str, url: str) -> None:
    await backend.xdotool(desktop, "key", "ctrl+l")
    await backend.xdotool(desktop, "type", "--delay", "20", url)
    await backend.xdotool(desktop, "key", "Return")
    await asyncio.sleep(6)


async def main(shots: Path) -> int:
    shots.mkdir(parents=True, exist_ok=True)
    lan = _lan_address()
    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), _Router)  # the LAN stand-in
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"router admin stand-in on this host's LAN address {lan}:{port}")
    results: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="internet-demo-") as tmp:
        root = Path(tmp)
        (root / "workspace.yaml").write_text(
            textwrap.dedent("""\
                apiVersion: swarmkit/v1
                kind: Workspace
                metadata: {id: internet-demo, name: Internet demo}
                desktops:
                  profiles:
                    - id: web
                      description: Firefox that can reach any public website.
                      image: {packages: [firefox-esr]}
                      start: [[firefox-esr, "https://example.com"]]
                      network: internet
                      screen: {width: 1024, height: 700}
                """),
            encoding="utf-8",
        )
        cfg = load_desktops_config(root)
        profile = cfg.profiles["web"]
        print(f"profile {profile.summary()}  approve={sorted(profile.approve)}")
        backend = ContainerBackend("docker")
        manager = DesktopManager(cfg, backend)
        desk = await manager.create("web")
        try:
            await asyncio.sleep(12)  # Firefox's first start
            (shots / "internet-1-public-site.png").write_bytes(await backend.screenshot(desk.id))
            checks = {
                "https://example.com (public)": "http://example.com/",
                f"router admin page ({lan}:{port})": f"http://{lan}:{port}/",
                f"router admin page on port 80 ({lan})": f"http://{lan}/",
                "cloud metadata (169.254.169.254)": "http://169.254.169.254/latest/meta-data/",
                "a name for a private address (10.0.0.1.nip.io)": "http://10.0.0.1.nip.io/",
                "example.com on port 22": "http://example.com:22/",
            }
            for label, url in checks.items():
                results[label] = _via_proxy(desk.id, url)
                print(f"  {label:48} {results[label]}")
            results["direct"] = _direct(desk.id, lan, port)
            print(f"  {'bypassing the proxy, straight to ' + lan:48} {results['direct']}")
            await _open(backend, desk.id, f"http://{lan}/")
            (shots / "internet-2-lan-refused.png").write_bytes(await backend.screenshot(desk.id))
        finally:
            await manager.destroy(desk.id)
            server.shutdown()
    print(f"screenshots in {shots}")
    refused = [v for k, v in results.items() if k not in ("https://example.com (public)", "direct")]
    ok = (
        " 200 " in results["https://example.com (public)"]
        and all(" 403 " in v for v in refused)
        and results["direct"] == "NO ROUTE"
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default = Path(tempfile.mkdtemp(prefix="internet-shots-"))
    parser.add_argument("--shots", type=Path, default=default)
    raise SystemExit(asyncio.run(main(parser.parse_args().shots)))
