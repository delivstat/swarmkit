"""Desktop stacks: a desktop that comes up with the services it needs (desktop-stacks.md §2).

A stack is an operator-written compose file in the workspace. Its desktop service (``desktop``
unless the profile names another) is the server's: whatever the file says about it beyond
``depends_on`` and ``environment`` is refused, and the server writes that service itself (the
profile's image, user, limits, labels, and the desktop's id as the container name, so every desktop
tool keeps addressing it by name). The other services
are the operator's, with three things the server always decides:

- **Networks.** Every service's ``networks``, ``network_mode`` and ``ports`` are replaced by the
  profile's: one internal network for the stack, plus the egress proxy's network for the desktop
  under ``allowlist`` and ``internet``.
- **Names.** ``container_name`` is dropped, so two desktops from one stack don't collide.
- **Paths.** Build contexts, bind mounts, ``env_file``, ``secrets`` and ``configs`` resolve inside
  the stack's folder.

Everything else in an operator's file stands: the operator who wrote it can already run anything
on the host. What it asks for (privileges, capabilities, devices…) is reported in the findings,
never hidden.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ._profiles import DesktopProfile

DESKTOP_SERVICE = "desktop"
STACK_OF = "swarmkit.stack-of"
_STACK_NETWORK = "stack"
_EGRESS_NETWORK = "egress"
_DESKTOP_KEYS = frozenset({"depends_on", "environment"})
_REPLACED = ("networks", "network_mode", "ports", "container_name")
#: Compose settings worth a reviewer's attention: each reaches past an ordinary container.
_ASKS = (
    "privileged", "cap_add", "devices", "pid", "ipc", "userns_mode", "security_opt", "sysctls",
    "volumes_from", "cgroup_parent",
)  # fmt: skip


@dataclass(frozen=True)
class AgentStackRules:
    """What a profile lets an agent's stack contain (``agent_stacks:``)."""

    images: tuple[str, ...] = ()
    build: bool = False


#: The service settings an agent's stack may use; anything else is refused with its name. A
#: closed list, because compose keeps growing ways to reach the host (desktop-stacks.md §3).
_AGENT_SERVICE_KEYS = frozenset({
    "image", "build", "command", "entrypoint", "environment", "env_file", "depends_on",
    "healthcheck", "volumes", "working_dir", "user", "tmpfs", "labels", "restart", "stop_signal",
    "stop_grace_period", "ulimits", "init", "read_only", "shm_size", "hostname", "expose",
    "stdin_open", "tty", "mem_limit", "cpus", "secrets", "configs",
    # replaced by the profile's network either way
    "ports", "networks", "container_name",
})  # fmt: skip
_AGENT_BUILD_KEYS = frozenset({"context", "dockerfile", "dockerfile_inline", "args", "target"})
_AGENT_TOP_KEYS = frozenset({"services", "volumes", "networks", "secrets", "configs", "name"})


def agent_refusals(
    data: dict[str, Any], rules: AgentStackRules, *, desktop_service: str = DESKTOP_SERVICE
) -> list[str]:
    """Every reason an agent-written compose document can't run, so one proposal can fix them all.

    A build or a startup script runs inside containers; it escapes only through how they're run,
    which is what this refuses: privileges, capabilities, devices, host namespaces, the Docker
    socket, mounts from outside the stack and images the profile didn't pin.
    """
    out = _top_refusals(data)
    declared = data.get("volumes") or {}
    for name, raw in (data.get("services") or {}).items():
        if name != desktop_service:
            out += _service_refusals(str(name), raw or {}, rules, declared)
    return out


def _top_refusals(data: dict[str, Any]) -> list[str]:
    out = [
        f"top-level {key!r} isn't allowed in an agent's stack"
        for key in sorted(set(data) - _AGENT_TOP_KEYS)
        if not str(key).startswith("x-")
    ]
    for name, volume in (data.get("volumes") or {}).items():
        extra = sorted(set(volume) - {"labels"}) if isinstance(volume, dict) else []
        if extra:
            out.append(f"volume {name!r}: only plain named volumes; not {', '.join(extra)}")
    for key in ("secrets", "configs"):
        for name, entry in (data.get(key) or {}).items():
            if not isinstance(entry, dict) or set(entry) != {"file"}:
                out.append(f"{key} {name!r}: only `file:` inside the stack's folder")
    return out


def _service_refusals(
    name: str, svc: dict[str, Any], rules: AgentStackRules, declared: dict[str, Any]
) -> list[str]:
    out = [
        f"service {name!r}: {key!r} isn't allowed in an agent's stack"
        for key in sorted(set(svc) - _AGENT_SERVICE_KEYS)
    ]
    build = svc.get("build")
    if build is not None and not rules.build:
        out.append(f"service {name!r}: this profile doesn't allow building images")
    elif isinstance(build, dict):
        out += [
            f"service {name!r}: build {key!r} isn't allowed"
            for key in sorted(set(build) - _AGENT_BUILD_KEYS)
        ]
    elif build is None and svc.get("image") not in rules.images:
        pinned = ", ".join(rules.images) or "none"
        out.append(
            f"service {name!r}: image {svc.get('image')!r} isn't one the profile pins ({pinned})"
        )
    for volume in svc.get("volumes") or ():
        if isinstance(volume, dict):
            if volume.get("type") not in ("bind", "volume", "tmpfs"):
                out.append(f"service {name!r}: volume type {volume.get('type')!r} isn't allowed")
        elif _bind_source(volume) is None and ":" in str(volume):
            named = str(volume).split(":", 1)[0]
            if named not in declared:
                out.append(f"service {name!r}: volume {named!r} isn't declared in the file")
    return out


class StackError(ValueError):
    """A stack file the server won't run, with the reason."""


@dataclass(frozen=True)
class StackPlan:
    """A stack ready to start: the compose document to run, where relative paths resolve, the
    file's hash, and what it asks for in words."""

    source: Path
    project_dir: Path
    compose: dict[str, Any]
    sha256: str
    findings: tuple[str, ...] = field(default=())


def _env_dict(raw: Any) -> dict[str, str]:
    if isinstance(raw, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        pairs = (str(item).partition("=") for item in raw)
        return {key: value for key, _sep, value in pairs}
    return {}


def _inside(base: Path, rel: str, what: str) -> Path:
    path = (base / rel).resolve()
    if path != base and base not in path.parents:
        raise StackError(f"{what} {rel!r} is outside the stack's folder ({base})")
    return path


def _bind_source(volume: Any) -> str | None:
    """The host path a volume entry binds, or None for a named volume or tmpfs."""
    if isinstance(volume, dict):
        return str(volume.get("source", "")) if volume.get("type") == "bind" else None
    text = str(volume)
    source = text.split(":", 1)[0] if ":" in text else ""
    return source if source.startswith((".", "/", "~")) else None


def _check_paths(base: Path, name: str, service: dict[str, Any]) -> list[str]:
    mounts: list[str] = []
    build = service.get("build")
    if build is not None:
        context = build if isinstance(build, str) else (build or {}).get("context", ".")
        _inside(base, str(context), f"service {name!r}: build context")
    for volume in service.get("volumes") or ():
        source = _bind_source(volume)
        if source is not None:
            if source.startswith("~"):
                raise StackError(f"service {name!r}: bind mount {source!r} is outside the folder")
            _inside(base, source, f"service {name!r}: bind mount")
            mounts.append(f"{name}: {volume if isinstance(volume, str) else source}")
    env_files = service.get("env_file") or ()
    for env_file in [env_files] if isinstance(env_files, str) else env_files:
        path = env_file.get("path") if isinstance(env_file, dict) else env_file
        _inside(base, str(path), f"service {name!r}: env_file")
    return mounts


def _desktop_service(source: Path, services: dict[str, Any], service: str) -> dict[str, Any]:
    desk = services.get(service)
    if desk is None:
        raise StackError(f"{source.name}: has no service {service!r}, the desktop's")
    extra = sorted(set(desk) - _DESKTOP_KEYS)
    if extra:
        raise StackError(
            f"{source.name}: the desktop service's image and settings come from the profile; "
            f"it may only set depends_on and environment, not {', '.join(extra)}"
        )
    return dict(desk)


def plan_stack(
    source: Path,
    *,
    service: str = DESKTOP_SERVICE,
    desktop_id: str,
    profile: DesktopProfile,
    image: str,
    labels: dict[str, str],
    env: dict[str, str],
    expires: int,
    egress_network: str | None,
    agent: AgentStackRules | None = None,
    sha256: str = "",
) -> StackPlan:
    """Read and check a stack, and produce the compose document the server runs.

    ``agent`` set means an agent wrote it (desktop-stacks.md §3): everything in
    :func:`agent_refusals` is refused rather than reported. ``sha256`` overrides the file's own
    hash with the stored stack's, which also covers the files beside it.
    """
    if profile.network == "host":
        raise StackError("a stack under network: host isn't supported yet (desktop-stacks.md §2)")
    text = source.read_text(encoding="utf-8")
    sha = sha256 or hashlib.sha256(text.encode()).hexdigest()
    data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("services"), dict):
        raise StackError(f"{source.name}: not a compose file with services")
    if agent is not None:
        refused = agent_refusals(data, agent, desktop_service=service)
        if refused:
            raise StackError(
                "this stack can't run as written:\n- "
                + "\n- ".join(refused)
                + "\nFix every item and propose it again."
            )
    base = source.parent.resolve()
    services: dict[str, Any] = {str(k): dict(v or {}) for k, v in data["services"].items()}
    desk = _desktop_service(source, services, service)

    findings: list[str] = []
    mounts: list[str] = []
    asks: list[str] = []
    others: list[str] = []
    for name, svc in services.items():
        if name == service:
            continue
        mounts += _check_paths(base, name, svc)
        asks += [f"{name}: {key}" for key in _ASKS if svc.get(key)]
        replaced = [key for key in _REPLACED if key in svc]
        if replaced:
            findings.append(f"{name}: {', '.join(replaced)} replaced by the profile's network")
        for key in _REPLACED:
            svc.pop(key, None)
        svc["networks"] = [_STACK_NETWORK]
        svc["labels"] = {**_env_dict(svc.get("labels")), STACK_OF: desktop_id}
        source_of = svc.get("image") or f"build: {svc.get('build')}"
        others.append(f"{name} ({source_of})")
    for key in ("secrets", "configs"):
        for entry_name, entry in (data.get(key) or {}).items():
            if isinstance(entry, dict) and entry.get("file"):
                _inside(base, str(entry["file"]), f"{key} {entry_name!r}")

    networks: dict[str, Any] = {_STACK_NETWORK: {"internal": True}}
    desktop_networks = [_STACK_NETWORK]
    if egress_network:
        networks[_EGRESS_NETWORK] = {"external": True, "name": egress_network}
        desktop_networks.append(_EGRESS_NETWORK)
    services[service] = {
        "image": image,
        "container_name": desktop_id,
        "hostname": "desktop",
        "labels": labels,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges:true"],
        "pids_limit": 512,
        "mem_limit": f"{profile.memory_mb}m",
        "cpus": profile.cpus,
        "environment": {
            **_env_dict(desk.get("environment")),
            **env,
            "DESKTOP_SCREEN": f"{profile.width}x{profile.height}",
            "DESKTOP_EXPIRES": str(int(expires)),
        },
        "networks": desktop_networks,
        **({"depends_on": desk["depends_on"]} if desk.get("depends_on") else {}),
    }
    compose = {k: v for k, v in data.items() if k not in ("services", "networks", "name")}
    compose["services"] = services
    compose["networks"] = networks

    net = {
        "deny": "internal only",
        "allowlist": "internal, the desktop through the proxy",
        "internet": "internal, the desktop through the proxy to public sites only",
    }
    summary = [
        f"{source.name} (sha256 {sha[:12]})",
        f"services: {service} (the desktop), {', '.join(others) or 'none'}",
        f"mounts: {'; '.join(mounts) or 'none'}",
        f"network: {net.get(profile.network, profile.network)} (profile: {profile.network})",
        f"asks for: {'; '.join(asks) or 'nothing beyond the defaults'}",
    ]
    return StackPlan(source, base, compose, sha, tuple(summary + findings))
