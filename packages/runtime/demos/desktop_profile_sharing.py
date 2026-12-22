"""Demo: owning and sharing agent-designed desktop profiles (agent-designed-desktops.md §2, #1271).

A real `swarmkit serve` with three API keys (alice and bob at `run`, an admin), over HTTP:

1. an agent designed a profile for alice; bob can't see it (404);
2. alice shares it with bob; bob sees it "shared with you by alice", his first create would wait for
   him, and he can't share it on (403);
3. alice leaves: the administrator removes her; her shared profile stays with bob, her private one
   is deleted, and bob, as the last person it's shared with, removing it deletes it.

No Docker, no model calls.

    uv run python packages/runtime/demos/desktop_profile_sharing.py
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path
from typing import Any

import httpx
from swarmkit_runtime.desktops import load_desktops_config
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.desktops._manager import DesktopManager

KEYS = {"alice": "alice-demo-key", "bob": "bob-demo-key", "ops": "ops-demo-key"}


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _workspace(root: Path) -> None:
    (root / "workspace.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {id: sharing-demo, name: Sharing demo}
            desktops:
              authoring:
                network: [deny, allowlist, internet]
            server:
              auth:
                provider: api_key
                config:
                  keys:
                    - {key_ref: env:DEMO_ALICE_KEY, client_id: alice, tier: run}
                    - {key_ref: env:DEMO_BOB_KEY, client_id: bob, tier: run}
                    - {key_ref: env:DEMO_OPS_KEY, client_id: ops, tier: admin}
            """),
        encoding="utf-8",
    )


def _as(who: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {KEYS[who]}"}


def _serve(root: Path) -> tuple[subprocess.Popen[bytes], str]:
    port = _free_port()
    env = {
        **os.environ,
        "DEMO_ALICE_KEY": KEYS["alice"],
        "DEMO_BOB_KEY": KEYS["bob"],
        "DEMO_OPS_KEY": KEYS["ops"],
    }
    swarmkit = str(Path(sys.executable).with_name("swarmkit"))
    serve = subprocess.Popen(
        [swarmkit, "serve", str(root), "--port", str(port)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            if httpx.get(f"{base}/health", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.5)
    return serve, f"{base}/api/desktop-profiles"


def _steps(api: str, shared: str, private: str) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    print(f"== alice's designs: {shared}, {private}")
    code = httpx.get(f"{api}/{shared}", headers=_as("bob")).status_code
    print(f"bob asks for alice's private design: {code}")
    checks["private until shared"] = code == 404

    r = httpx.post(f"{api}/{shared}/share", json={"people": ["bob"]}, headers=_as("alice"))
    print(f"alice shares it with bob: {r.status_code}, with {r.json()['shared_with']}")
    mine = httpx.get(f"{api}?scope=shared", headers=_as("bob")).json()["profiles"]
    print(f"bob's 'shared with me': {[(p['id'], p['sharing']) for p in mine]}")
    checks["bob sees it"] = [p["id"] for p in mine] == [shared]
    checks["bob hasn't approved it"] = mine[0]["approved_by_you"] is False
    on = httpx.post(f"{api}/{shared}/share", json={"everyone": True}, headers=_as("bob"))
    print(f"bob tries to share it with everyone: {on.status_code}")
    checks["bob can't share it on"] = on.status_code == 403

    print("\n== alice leaves; the administrator removes her")
    r = httpx.post(f"{api}/people/alice/remove", headers=_as("bob"))
    print(f"bob tries: {r.status_code}")
    checks["only an admin removes people"] = r.status_code == 403
    out = httpx.post(f"{api}/people/alice/remove", headers=_as("ops")).json()
    print(f"ops removes alice: kept {out['kept']}, deleted {out['deleted']}")
    checks["shared one kept for bob"] = out["kept"] == {shared: ["bob"]}
    checks["private one deleted"] = out["deleted"] == [private]
    still = httpx.get(f"{api}/{shared}", headers=_as("bob")).json()
    print(f"bob still sees it: {still['sharing']}")
    gone = httpx.get(f"{api}/{shared}", headers=_as("alice"))
    print(f"alice (removed) asks for it: {gone.status_code}")
    checks["alice no longer sees it"] = gone.status_code == 404

    r = httpx.delete(f"{api}/{shared}", headers=_as("bob")).json()
    print(f"bob, the last person it's shared with, removes it: {r['outcome']}")
    checks["last person removing deletes it"] = r["outcome"] == "deleted"
    return checks


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="sharing-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        # What an agent's desktop_profile_propose stores, acting for alice: one to share, one not.
        # Proposing never touches the backend: nothing is built until a create.
        manager = DesktopManager(load_desktops_config(root), ContainerBackend("docker"))
        design: dict[str, Any] = {
            "description": "Firefox for reading public pages.",
            "packages": ["firefox-esr"],
            "start": [["firefox-esr"]],
            "network": "internet",
            "allow": [],
            "limits": {},
            "approve": [],
        }
        shared = manager.propose_profile(name="web-research", **design, person="alice").id
        private = manager.propose_profile(name="scratch", **design, person="alice").id
        serve, api = _serve(root)
        try:
            checks = _steps(api, shared, private)
        finally:
            serve.terminate()
            serve.wait(timeout=30)

    for name, ok in checks.items():
        print(f"  {'ok ' if ok else 'BAD'} {name}")
    passed = all(checks.values())
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
