"""Demo: desktop actions in the audit log, screenshots by reference (#1165, slice 4).

Design: design/details/disposable-desktops.md ("Audit"). Real Docker, the real
`swarmkit desktop-server`, the real runtime and audit store; the model is scripted (no paid calls).
An agent creates a desktop and types a line into it; the run ends. Then the demo reads the audit
log back from the workspace's store:

  - `desktop.create` and `desktop.type`, each with the desktop and the outcome;
  - each screenshot as a reference and a sha256, never the bytes, and the reference resolves to
    the PNG in the artifact store;
  - the typed text redacted by the typing skill's own `audit: {redact: ["$.text"]}`;
  - `desktop.run_ended`, naming the desktop the run's end destroyed.

    uv run python packages/runtime/demos/desktop_audit.py   # needs docker
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from swarmkit_runtime._workspace_runtime import WorkspaceRuntime
from swarmkit_runtime.desktops._backend import ContainerBackend
from swarmkit_runtime.model_providers import CompletionResponse, ContentBlock, Usage
from swarmkit_runtime.persistence._service import storage_for_workspace

_SECRET = "order 7193 for Ada Lovelace"


class _Scripted:
    """Create a desktop; type a line into it; finish."""

    provider_id = "mock"

    def __init__(self) -> None:
        self.calls = 0

    def supports(self, model: str) -> bool:
        return True

    def _call(self, tool: str, args: dict[str, Any]) -> CompletionResponse:
        block = ContentBlock(
            type="tool_use", tool_name=tool, tool_input=args, tool_use_id=f"t{self.calls}"
        )
        return CompletionResponse(content=(block,), stop_reason="tool_use", usage=Usage())

    async def complete(self, request: Any) -> CompletionResponse:
        self.calls += 1
        if self.calls == 1:
            return self._call("desktop-create", {"profile": "editor"})
        if self.calls == 2:
            last = request.messages[-1].content
            said = " ".join(str(b.tool_result) for b in last if b.type == "tool_result")
            found = re.search(r"desk-[0-9a-f]{8}", said)
            return self._call(
                "desktop-type", {"desktop_id": found.group(0) if found else "", "text": _SECRET}
            )
        return CompletionResponse(
            content=(ContentBlock(type="text", text="typed it"),),
            stop_reason="end_turn",
            usage=Usage(),
        )


def _skill(skill_id: str, tool: str, audit: str = "") -> str:
    return (
        textwrap.dedent(f"""\
        apiVersion: swarmkit/v1
        kind: Skill
        metadata: {{id: {skill_id}, name: {skill_id}, description: The {tool} tool.}}
        category: capability
        implementation: {{type: mcp_tool, server: desktops, tool: {tool}}}
        provenance: {{authored_by: human, version: 1.0.0}}
        """)
        + audit
    )


def _workspace(root: Path) -> None:
    (root / "skills").mkdir()
    (root / "topologies").mkdir()
    swarmkit = Path(sys.executable).with_name("swarmkit")
    (root / "workspace.yaml").write_text(
        textwrap.dedent(f"""\
            apiVersion: swarmkit/v1
            kind: Workspace
            metadata: {{id: desktop-audit-demo, name: Desktop audit demo}}
            governance: {{provider: mock}}
            memory: {{enabled: false}}
            mcp_servers:
              - id: desktops
                transport: stdio
                command: ["{swarmkit}", "desktop-server", "--workspace", "{root}"]
                permission: cautious
            desktops:
              profiles:
                - id: editor
                  description: Mousepad.
                  image: {{packages: [mousepad]}}
                  start: [[mousepad]]
            """),
        encoding="utf-8",
    )
    (root / "skills" / "desktop-create.yaml").write_text(_skill("desktop-create", "desktop_create"))
    redact = "audit: {log_inputs: full, redact: [$.text]}\n"
    (root / "skills" / "desktop-type.yaml").write_text(
        _skill("desktop-type", "desktop_type", redact)
    )
    (root / "topologies" / "typist.yaml").write_text(
        textwrap.dedent("""\
            apiVersion: swarmkit/v1
            kind: Topology
            metadata: {name: typist, version: 0.1.0}
            agents:
              root:
                id: typist
                role: root
                model: {provider: mock, name: m}
                prompt: {system: Create a desktop and type the line.}
                skills: [desktop-create, desktop-type]
            """),
        encoding="utf-8",
    )


async def main() -> int:
    with tempfile.TemporaryDirectory(prefix="desktop-audit-demo-") as tmp:
        root = Path(tmp)
        _workspace(root)
        runtime = WorkspaceRuntime.from_workspace_path(root)
        model = _Scripted()
        registry = runtime._provider_registry
        for key in list(getattr(registry, "_providers", {})):
            registry._providers[key] = model

        print("$ run typist: create a desktop, type a line")
        result = await runtime.run("typist", "go", thread_id="run-audit")
        print(f"  agent said: {result.output}")

        audit = storage_for_workspace(root).audit_provider()
        events = [e async for e in audit.query(run_id="run-audit", limit=500)]
        desktop_events = sorted(
            (e for e in events if e.event_type.startswith("desktop.")), key=lambda e: e.timestamp
        )
        print(f"\naudit log for run-audit: {len(events)} events, desktop ones:")
        store = storage_for_workspace(root).artifact_store()
        typed_logged = False
        refs_ok = True
        ended: list[str] = []
        for event in desktop_events:
            payload = dict(event.payload)
            shots = payload.get("screenshots") or []
            short = [f"{s['ref']} (sha256 {str(s['sha256'])[:12]}…, {s['bytes']} B)" for s in shots]
            print(f"  {event.event_type}: desktop={payload.get('desktop_id') or '-'} "
                  f"outcome={payload.get('outcome', '-')}")  # fmt: skip
            if payload.get("inputs"):
                print(f"    inputs: {json.dumps(payload['inputs'])}")
            for line in short:
                print(f"    screenshot: {line}")
            for shot in shots:
                stored = store.get(shot["ref"]) if shot["ref"] else None
                png = base64.b64decode(stored) if stored else b""
                refs_ok &= png.startswith(b"\x89PNG") and (
                    hashlib.sha256(png).hexdigest() == shot["sha256"]
                )
            if event.event_type == "desktop.run_ended":
                ended = [d for ids in dict(payload["desktops"]).values() for d in ids]
                print(f"    desktops: {payload['desktops']}")
            typed_logged |= _SECRET in json.dumps(payload)

        actions = [e.event_type for e in desktop_events]
        print(f"\nevery screenshot ref resolves to its PNG: {refs_ok}")
        print(f"typed text in the log: {typed_logged}")
        await asyncio.sleep(1)
        still_up = [d for d in ended if await ContainerBackend().running({"swarmkit.desktop": d})]
        print(f"desktops still running after the run: {still_up}")

    ok = (
        "desktop.create" in actions
        and "desktop.type" in actions
        and "desktop.run_ended" in actions
        and refs_ok
        and not typed_logged
        and ended
        and not still_up
    )
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
