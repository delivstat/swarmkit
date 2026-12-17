"""Agent-written stacks: propose, show, and load exactly what was approved (desktop-stacks.md §3).

A proposal is stored content-addressed under ``.swarmkit/desktop-stacks/<sha>/``: the compose file
and the files beside it (build contexts, startup scripts, seed data), all written by the server as
regular files. The reference an agent gets back, ``agent:<name>@<sha>``, names that content. A
person approves a ``desktop_create`` naming the reference; at start the server hashes what's on
disk again and refuses if it isn't the content the reference names.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

AGENT_PREFIX = "agent:"
COMPOSE_NAME = "compose.yaml"
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_REF = re.compile(r"^agent:([a-z][a-z0-9-]{0,40})@([0-9a-f]{16})$")
_MAX_FILES = 64
_MAX_BYTES = 1_000_000


class AgentStackError(ValueError):
    """A proposal or reference the server won't accept, with the reason."""


@dataclass(frozen=True)
class StoredStack:
    ref: str
    name: str
    sha256: str  # the full hash over the compose file and every file beside it
    folder: Path
    profile: str
    findings: tuple[str, ...]

    @property
    def compose(self) -> Path:
        return self.folder / COMPOSE_NAME


def is_agent_ref(stack: str) -> bool:
    return stack.startswith(AGENT_PREFIX)


def _root(workspace_root: Path) -> Path:
    return workspace_root / ".swarmkit" / "desktop-stacks"


def _clean(path: str) -> str:
    parts = PurePosixPath(path).parts
    if not parts or path.startswith("/") or any(p in ("..", ".", "") for p in parts):
        raise AgentStackError(f"file {path!r}: use a relative path inside the stack, without ..")
    if parts[0] == COMPOSE_NAME and len(parts) == 1:
        raise AgentStackError(f"file {path!r}: the compose file is passed as `compose`")
    return "/".join(parts)


def content_hash(compose: str, files: Mapping[str, str]) -> str:
    digest = hashlib.sha256()
    for path, text in [(COMPOSE_NAME, compose), *sorted(files.items())]:
        data = text.encode()
        digest.update(f"{path}\0{len(data)}\0".encode() + data)
    return digest.hexdigest()


def check_proposal(name: str, compose: str, files: Mapping[str, str]) -> dict[str, str]:
    """The proposal's name and files, checked; returns the files under clean paths."""
    if not _NAME.match(name):
        raise AgentStackError(f"stack name {name!r}: lowercase letters, digits and -, up to 41")
    if len(files) > _MAX_FILES:
        raise AgentStackError(f"a stack may carry at most {_MAX_FILES} files")
    cleaned = {_clean(p): t for p, t in files.items()}
    size = len(compose.encode()) + sum(len(t.encode()) for t in cleaned.values())
    if size > _MAX_BYTES:
        raise AgentStackError(f"a stack's files may total at most {_MAX_BYTES:,} bytes")
    return cleaned


def store(
    workspace_root: Path,
    *,
    name: str,
    profile: str,
    compose: str,
    files: Mapping[str, str],
    findings: tuple[str, ...],
    run_id: str = "",
) -> StoredStack:
    """Write a checked proposal; the same content always lands in the same folder."""
    sha = content_hash(compose, files)
    folder = _root(workspace_root) / sha[:16]
    if not (folder / "proposal.json").is_file():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / COMPOSE_NAME).write_text(compose, encoding="utf-8")
        for path, text in files.items():
            target = folder / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        meta = {
            "name": name,
            "profile": profile,
            "sha256": sha,
            "files": sorted(files),
            "findings": list(findings),
            "run_id": run_id,
            "proposed_at": int(time.time()),
        }
        (folder / "proposal.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return StoredStack(f"{AGENT_PREFIX}{name}@{sha[:16]}", name, sha, folder, profile, findings)


def _read(folder: Path) -> tuple[str, dict[str, str], dict[str, object]]:
    meta = json.loads((folder / "proposal.json").read_text(encoding="utf-8"))
    compose = (folder / COMPOSE_NAME).read_text(encoding="utf-8")
    files: dict[str, str] = {}
    for path in meta.get("files", []):
        target = folder / path
        if target.is_symlink() or not target.is_file():
            raise AgentStackError(f"stored file {path!r} is missing or isn't a regular file")
        files[path] = target.read_text(encoding="utf-8")
    return compose, files, meta


def load(workspace_root: Path, ref: str) -> StoredStack:
    """The stored stack a reference names, only if its content still hashes to the reference."""
    match = _REF.match(ref)
    if match is None:
        raise AgentStackError(f"not an agent stack reference: {ref!r} (agent:<name>@<16 hex>)")
    name, short = match.groups()
    folder = _root(workspace_root) / short
    if not (folder / "proposal.json").is_file():
        raise AgentStackError(f"no proposed stack {ref}; propose it with desktop_stack_propose")
    compose, files, meta = _read(folder)
    sha = content_hash(compose, files)
    if not sha.startswith(short) or sha != meta.get("sha256"):
        raise AgentStackError(
            f"stack {ref} changed after it was proposed (now {sha[:16]}); it won't run. "
            "Propose it again and have the new reference approved."
        )
    findings = meta.get("findings")
    return StoredStack(
        ref, name, sha, folder, str(meta.get("profile", "")),
        tuple(str(f) for f in findings) if isinstance(findings, list) else (),
    )  # fmt: skip


def show(stack: StoredStack) -> str:
    """Everything a person approving it should read: the hash, findings, and every file."""
    compose, files, _meta = _read(stack.folder)
    parts = [
        f"{stack.ref} (sha256 {stack.sha256}), for profile {stack.profile}",
        *(f"  {f}" for f in stack.findings),
        f"--- {COMPOSE_NAME}",
        compose.rstrip(),
    ]
    for path, text in sorted(files.items()):
        parts += [f"--- {path}", text.rstrip()]
    return "\n".join(parts)


def listed(workspace_root: Path) -> list[dict[str, object]]:
    """Every proposal in the workspace, newest first, for ``swarmkit desktop-stacks``."""
    out: list[dict[str, object]] = []
    root = _root(workspace_root)
    for meta_file in root.glob("*/proposal.json") if root.is_dir() else ():
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
        meta["ref"] = f"{AGENT_PREFIX}{meta.get('name')}@{meta_file.parent.name}"
        out.append(meta)
    return sorted(out, key=lambda m: int(str(m.get("proposed_at", 0))), reverse=True)
