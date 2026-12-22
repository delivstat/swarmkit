"""The ``desktops`` block of ``workspace.yaml``, read into typed profiles.

The schema is the shape (``workspace.schema.json`` ``$defs/desktops``). This module validates the
whole workspace against it first, then narrows the block to frozen dataclasses with every default
filled in, so the rest of the package never sees an optional it has to guess about.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_BASE = "debian:bookworm-slim"
# Network modes whose only way out is the egress proxy (an internal network plus a proxy).
PROXIED = frozenset({"allowlist", "internet"})


class DesktopsConfigError(ValueError):
    """The workspace has no usable ``desktops`` block, or it does not validate."""


@dataclass(frozen=True)
class DesktopFile:
    source: Path  # resolved, and inside the workspace
    target: str  # absolute path in the desktop


@dataclass(frozen=True)
class StackRef:
    """A compose file in the workspace and the service in it that is the desktop."""

    compose: Path  # resolved, and inside the workspace
    desktop: str = "desktop"


@dataclass(frozen=True)
class DesktopProfile:
    id: str
    description: str
    base: str = DEFAULT_BASE
    packages: tuple[str, ...] = ()
    start: tuple[tuple[str, ...], ...] = ()
    width: int = 1280
    height: int = 800
    cpus: float = 2.0
    memory_mb: int = 2048
    ttl_seconds: int = 1800
    #: The longest the desktop may live while calls to it wait for a person: waiting pauses the
    #: ttl clock, never past ``created + max_lifetime`` (resumable-approvals.md §4).
    hold_seconds: int = 7200
    #: After a rejected or expired call: ``keep``, ``destroy``, or ``stop`` the run.
    on_reject: str = "keep"
    #: Actions that wait for a person on desktops of this profile (``click``, ``type``, …).
    approve: frozenset[str] = frozenset()
    #: Credentials ``desktop_type_secret`` may type here (connect-in-chat.md §4, 6c).
    secrets: frozenset[str] = frozenset()
    network: str = "deny"
    allow: tuple[str, ...] = ()
    files: tuple[DesktopFile, ...] = ()
    #: The compose file a desktop of this profile comes up with by default (desktop-stacks.md §2).
    stack: StackRef | None = None
    #: Other stacks a call may name (a skill pins one with `implementation.arguments`).
    stacks: tuple[StackRef, ...] = ()
    #: Whether an agent may propose its own stacks, and with what (desktop-stacks.md §3): a
    #: tuple of pinned images and whether it may build. None: agent stacks are refused.
    agent_images: tuple[str, ...] | None = None
    agent_build: bool = False

    def allowed_stack(self, root: Path, name: str) -> StackRef | None:
        """The stack a call asked for, if this profile lists it; ``""`` means the default."""
        if not name:
            return self.stack
        try:
            wanted = _inside(root, name)
        except DesktopsConfigError:
            return None
        return next(
            (s for s in (self.stack, *self.stacks) if s is not None and s.compose == wanted), None
        )

    @property
    def max_lifetime(self) -> int:
        """Seconds from creation the desktop can never outlive, held or not."""
        return max(self.ttl_seconds, self.hold_seconds)

    def summary(self) -> str:
        """One line an agent reads when choosing a profile."""
        net = {
            "deny": "no network",
            "host": "the host's network, VPN included",
            "internet": "any public website, nothing on the local network",
        }.get(self.network, f"network: {', '.join(self.allow)}")
        return (
            f"{self.id}: {self.description} ({self.width}x{self.height}, {net}, "
            f"destroyed after {self.ttl_seconds // 60} min)"
        )


@dataclass(frozen=True)
class AuthoringCeiling:
    """What agents may propose (agent-designed-desktops.md §1): ``desktops.authoring``."""

    bases: tuple[str, ...] = (DEFAULT_BASE,)
    network: frozenset[str] = frozenset({"deny", "allowlist", "internet"})
    cpus: float = 2.0
    memory_mb: int = 4096
    ttl_seconds: int = 3600
    #: Actions that always wait on an agent profile's desktops, besides its first create.
    approve_at_least: frozenset[str] = frozenset({"type"})
    secrets: frozenset[str] = frozenset()


@dataclass(frozen=True)
class DesktopsConfig:
    workspace_root: Path
    max_concurrent: int
    profiles: dict[str, DesktopProfile]
    #: None: agents can't propose profiles (today's behaviour).
    authoring: AuthoringCeiling | None = None


def _stack_ref(root: Path, raw: dict[str, Any]) -> StackRef:
    return StackRef(_inside(root, str(raw["compose"])), str(raw.get("desktop") or "desktop"))


def _inside(root: Path, rel: str) -> Path:
    target = (root / rel).resolve()
    if target != root and not target.is_relative_to(root):
        raise DesktopsConfigError(
            f"desktop file {rel!r} resolves to {target}, outside the workspace {root}"
        )
    if not target.is_file():
        raise DesktopsConfigError(f"desktop file {rel!r} not found at {target}")
    return target


def _approve(raw: dict[str, Any], network: str) -> frozenset[str]:
    """The profile's ``approve:`` list. Unset, a desktop that can reach the network needs a
    person's approval to create (disposable-desktops.md, Governance); an explicit list, even an
    empty one, is the author's choice and wins."""
    if "approve" in raw:
        return frozenset(str(a) for a in raw.get("approve") or ())
    return frozenset({"create"}) if network != "deny" else frozenset()


def _profile(root: Path, raw: dict[str, Any]) -> DesktopProfile:
    image = raw.get("image") or {}
    screen = raw.get("screen") or {}
    limits = raw.get("limits") or {}
    network = raw.get("network") or "deny"
    allow = tuple(raw.get("allow") or ())
    if network == "allowlist" and not allow:
        raise DesktopsConfigError(
            f"desktop profile {raw['id']!r} has network: allowlist but no hosts in allow"
        )
    stack = _stack_ref(root, raw["stack"]) if raw.get("stack") else None
    stacks = tuple(_stack_ref(root, s) for s in raw.get("stacks") or ())
    agent_raw = raw.get("agent_stacks")
    if network == "host" and (stack or stacks or agent_raw is not None):
        raise DesktopsConfigError(
            f"desktop profile {raw['id']!r}: a stack under network: host isn't supported yet"
        )
    if network == "internet" and allow:
        raise DesktopsConfigError(
            f"desktop profile {raw['id']!r} has network: internet, which reaches any public site; "
            "allow: doesn't apply to it. Remove allow, or use network: allowlist to name the sites"
        )
    if network == "host" and allow:
        raise DesktopsConfigError(
            f"desktop profile {raw['id']!r} has network: host, which reaches everything the host "
            "can; allow: doesn't apply to it. Remove allow, or use network: allowlist"
        )
    return DesktopProfile(
        id=raw["id"],
        description=raw["description"],
        base=image.get("base") or DEFAULT_BASE,
        packages=tuple(image.get("packages") or ()),
        start=tuple(tuple(argv) for argv in raw.get("start") or ()),
        width=int(screen.get("width", 1280)),
        height=int(screen.get("height", 800)),
        cpus=float(limits.get("cpus", 2)),
        memory_mb=int(limits.get("memory_mb", 2048)),
        ttl_seconds=int(limits.get("ttl_seconds", 1800)),
        hold_seconds=int(limits.get("hold_seconds", 7200)),
        on_reject=str(raw.get("on_reject", "keep")),
        approve=_approve(raw, network),
        secrets=frozenset(str(c) for c in raw.get("secrets") or ()),
        network=network,
        allow=allow,
        files=tuple(DesktopFile(_inside(root, f["from"]), f["to"]) for f in raw.get("files") or ()),
        stack=stack,
        stacks=stacks,
        agent_images=None if agent_raw is None else tuple(agent_raw.get("images") or ()),
        agent_build=bool((agent_raw or {}).get("build", False)),
    )


def load_desktops_config(workspace_root: Path | str) -> DesktopsConfig:
    """Read and validate ``workspace.yaml``; return its desktop profiles with defaults applied."""
    from swarmkit_schema import validate  # noqa: PLC0415

    root = Path(workspace_root).resolve()
    path = root / "workspace.yaml"
    if not path.is_file():
        raise DesktopsConfigError(f"no workspace.yaml in {root}")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        validate("workspace", data)
    except Exception as exc:
        raise DesktopsConfigError(f"{path} does not validate: {exc}") from exc
    block = data.get("desktops")
    if not block:
        raise DesktopsConfigError(f"{path} declares no desktops: add a `desktops:` block")
    written = block.get("profiles") or []
    if not written and not block.get("authoring"):
        raise DesktopsConfigError(
            f"{path}: `desktops` has no profiles and no `authoring`, so no desktop can be made"
        )
    profiles = {p["id"]: _profile(root, p) for p in written}
    if len(profiles) != len(written):
        raise DesktopsConfigError(f"{path}: two desktop profiles share an id")
    declared = set((data.get("credentials") or {}).keys())
    for profile in profiles.values():
        if unknown := sorted(profile.secrets - declared):
            raise DesktopsConfigError(
                f"desktop profile {profile.id!r} lists secrets the workspace doesn't declare in "
                f"credentials: {', '.join(unknown)}"
            )
    authoring = _authoring(block.get("authoring"))
    if authoring and (unknown := sorted(authoring.secrets - declared)):
        raise DesktopsConfigError(
            "desktops.authoring lists secrets the workspace doesn't declare in credentials: "
            + ", ".join(unknown)
        )
    fallback = (data.get("connections") or {}).get("desktop")
    if fallback and fallback not in profiles:
        raise DesktopsConfigError(
            f"connections.desktop names {fallback!r}, which isn't one of the desktop profiles"
        )
    return DesktopsConfig(
        workspace_root=root,
        max_concurrent=int(block.get("max_concurrent", 2)),
        profiles=profiles,
        authoring=authoring,
    )


def _authoring(raw: dict[str, Any] | None) -> AuthoringCeiling | None:
    if raw is None:
        return None
    limits = raw.get("limits") or {}
    return AuthoringCeiling(
        bases=tuple(raw.get("bases") or (DEFAULT_BASE,)),
        network=frozenset(raw.get("network") or ("deny", "allowlist", "internet")),
        cpus=float(limits.get("cpus", 2)),
        memory_mb=int(limits.get("memory_mb", 4096)),
        ttl_seconds=int(limits.get("ttl_seconds", 3600)),
        approve_at_least=frozenset(raw.get("approve_at_least", ("type",))),
        secrets=frozenset(str(c) for c in raw.get("secrets") or ()),
    )


def profile_from_proposal(root: Path, raw: dict[str, Any]) -> DesktopProfile:
    """A profile from an agent's proposal, built by the same rules as a written one. The
    proposal has no ``files``, ``stack`` or ``stacks``: nothing that reads the workspace."""
    return _profile(root, raw)
