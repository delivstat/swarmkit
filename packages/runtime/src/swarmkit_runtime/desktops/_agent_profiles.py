"""Agent-designed desktop profiles: propose, check, store, approve (agent-designed-desktops.md).

An agent works out the desktop a task needs and proposes it with ``desktop_profile_propose``. The
proposal is checked against the workspace's ceiling (``desktops.authoring``), every reason it's
refused reported at once, and stored content-addressed under
``.swarmkit/desktop-profiles/<sha16>/``. Its id, ``agent:<name>@<sha16>``, is what
``desktop_create(profile=…)`` takes.

- **Owned, private until shared.** A profile belongs to the person the proposing run acted for
  (its ``owner``). Only they see it, until they share it with named people or everyone. People it's
  shared with can create from it (approving their own first use) but can't change, share on or
  delete it; they can remove it from their own list.
- **A removed owner's shared profiles stay** with the people they were shared with, marked
  "owner removed": nobody can share them further, and the last such person removing it deletes
  it. An unshared profile is deleted with its owner (``remove_person``).
- **Approved per person.** The first create by a person waits for *that person's* approval; once
  it has run for them, their later creates follow the profile's own ``approve:`` list.
- **Content-addressed.** The hash covers the normalised proposal and its owner. A changed
  proposal is a new profile and a new approval; on load the stored proposal is hashed again and
  refused if it doesn't match.
- **Packages aren't limited**, so they're shown and audited instead: ``built`` records each
  package's installed version, the apt sources and the image, from the image that ran.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ._profiles import AuthoringCeiling

AGENT_PREFIX = "agent:"
_NAME = re.compile(r"^[a-z][a-z0-9-]{0,40}$")
_REF = re.compile(r"^agent:([a-z][a-z0-9-]{0,40})@([0-9a-f]{16})$")
_PACKAGE = re.compile(r"^[a-z0-9][a-z0-9+.-]*$")
_HOST = re.compile(
    r"^(?=.{1,253}$)[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
_ACTIONS = ("click", "type", "key", "scroll", "destroy")
_MAX_PACKAGES = 100
_MAX_START = 10
_MAX_ALLOW = 50
_MAX_DESCRIPTION = 500


class AgentProfileError(ValueError):
    """A proposal or id the server won't accept, with every reason."""


class ProfileAccessError(AgentProfileError):
    """The person may not do this: ``status`` 404 when they can't see the profile at all (so its
    existence isn't disclosed), 403 when they can see it but the action is its owner's."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


#: How many uses a profile remembers for its page (who, when, which run, which desktop).
_MAX_USES = 100


@dataclass(frozen=True)
class StoredProfile:
    id: str
    name: str
    sha256: str
    owner: str
    #: The profile as ``profile_from_proposal`` reads it (a written profile's shape).
    proposal: dict[str, Any]
    #: What was lowered or added to fit the ceiling, in words the agent and person read.
    notes: tuple[str, ...]
    proposed_at: int
    folder: Path
    approved_by: dict[str, int] = field(default_factory=dict)
    built: dict[str, Any] = field(default_factory=dict)
    shared_with: tuple[str, ...] = ()
    everyone: bool = False
    #: Its owner was removed from the workspace; it stays with the people it was shared with.
    owner_removed: bool = False
    #: People it's shared with who removed it from their own list.
    left_by: tuple[str, ...] = ()
    uses: tuple[dict[str, Any], ...] = ()

    def approved_for(self, person: str) -> bool:
        return person in self.approved_by


def is_agent_profile(profile_id: str) -> bool:
    return profile_id.startswith(AGENT_PREFIX)


def _root(workspace_root: Path) -> Path:
    return workspace_root / ".swarmkit" / "desktop-profiles"


def content_hash(proposal: Mapping[str, Any], owner: str) -> str:
    body = json.dumps({"owner": owner, "profile": proposal}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


def check_proposal(  # noqa: PLR0912, PLR0915 - one check per field, every reason at once
    ceiling: AuthoringCeiling,
    *,
    name: str,
    description: str,
    packages: Sequence[str],
    start: Sequence[Sequence[str]],
    network: str,
    allow: Sequence[str],
    limits: Mapping[str, Any],
    approve: Sequence[str],
    base: str = "",
    secrets: Sequence[str] = (),
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """The proposal as a profile, and notes on what was changed to fit; or every refusal."""
    refusals: list[str] = []
    notes: list[str] = []
    if not _NAME.match(name):
        refusals.append(f"name {name!r}: lowercase letters, digits and -, starting with a letter")
    if not description.strip():
        refusals.append("description: say what the desktop is for and what's on it")
    elif len(description) > _MAX_DESCRIPTION:
        refusals.append(f"description: at most {_MAX_DESCRIPTION} characters")
    chosen_base = base or ceiling.bases[0]
    if chosen_base not in ceiling.bases:
        refusals.append(f"base {chosen_base!r}: the allowed bases are {', '.join(ceiling.bases)}")
    bad = [p for p in packages if not _PACKAGE.match(p)]
    if bad:
        refusals.append(f"packages: not apt package names: {', '.join(bad)}")
    if len(packages) > _MAX_PACKAGES:
        refusals.append(f"packages: at most {_MAX_PACKAGES}")
    if len(start) > _MAX_START:
        refusals.append(f"start: at most {_MAX_START} programs")
    for argv in start:
        if not argv or not all(isinstance(a, str) and a for a in argv):
            refusals.append(f"start: each program is a non-empty list of strings, not {argv!r}")
    if network not in ("deny", "allowlist", "internet", "host"):
        refusals.append(f"network {network!r}: one of deny, allowlist, internet, host")
    elif network not in ceiling.network:
        refusals.append(
            f"network {network!r} isn't allowed here; this workspace allows "
            + ", ".join(sorted(ceiling.network))
        )
    if network == "allowlist":
        if not allow:
            refusals.append("allow: network allowlist needs the hosts it may reach")
        if len(allow) > _MAX_ALLOW:
            refusals.append(f"allow: at most {_MAX_ALLOW} hosts")
        if badhosts := [h for h in allow if not _HOST.match(h)]:
            refusals.append(f"allow: not host names: {', '.join(badhosts)}")
    elif allow:
        refusals.append(f"allow: only for network allowlist, not {network}")
    unknown = [a for a in approve if a not in _ACTIONS]
    if unknown:
        refusals.append(
            f"approve: unknown actions {', '.join(unknown)}; choose from {', '.join(_ACTIONS)}"
            " (creating it always waits for approval the first time)"
        )
    if extra := sorted(set(secrets) - ceiling.secrets):
        allowed = ", ".join(sorted(ceiling.secrets)) or "none"
        refusals.append(f"secrets: not allowed here: {', '.join(extra)} (allowed: {allowed})")
    cleaned_limits: dict[str, Any] = {}
    for key, cap, kind in (
        ("cpus", ceiling.cpus, float),
        ("memory_mb", ceiling.memory_mb, int),
        ("ttl_seconds", ceiling.ttl_seconds, int),
    ):
        if key not in limits:
            continue
        try:
            value = kind(limits[key])
        except (TypeError, ValueError):
            refusals.append(f"limits.{key}: a number, not {limits[key]!r}")
            continue
        if value <= 0:
            refusals.append(f"limits.{key}: must be above 0")
            continue
        if value > cap:
            notes.append(f"limits.{key} lowered from {value:g} to this workspace's {cap:g}")
            value = kind(cap)
        cleaned_limits[key] = value
    if unknown_limits := sorted(set(limits) - {"cpus", "memory_mb", "ttl_seconds"}):
        refusals.append(f"limits: unknown {', '.join(unknown_limits)}")
    if refusals:
        raise AgentProfileError("; ".join(refusals))
    forced = sorted(ceiling.approve_at_least - set(approve))
    if forced:
        notes.append(f"this workspace always asks before: {', '.join(forced)}")
    proposal: dict[str, Any] = {
        "id": name,
        "description": description.strip(),
        "image": {"base": chosen_base, "packages": sorted(dict.fromkeys(packages))},
        "start": [list(argv) for argv in start],
        "network": network,
        "approve": sorted(set(approve) | ceiling.approve_at_least),
    }
    if allow:
        proposal["allow"] = sorted(dict.fromkeys(allow))
    if cleaned_limits:
        proposal["limits"] = cleaned_limits
    if secrets:
        proposal["secrets"] = sorted(dict.fromkeys(secrets))
    return proposal, tuple(notes)


def store(
    workspace_root: Path,
    *,
    name: str,
    proposal: dict[str, Any],
    notes: tuple[str, ...],
    owner: str,
    run_id: str = "",
) -> StoredProfile:
    """Write a checked proposal; the same proposal by the same person always lands in one place."""
    sha = content_hash(proposal, owner)
    folder = _root(workspace_root) / sha[:16]
    meta_file = folder / "profile.json"
    if not meta_file.is_file():
        folder.mkdir(parents=True, exist_ok=True)
        meta = {
            "name": name,
            "owner": owner,
            "sha256": sha,
            "profile": proposal,
            "notes": list(notes),
            "run_id": run_id,
            "proposed_at": int(time.time()),
        }
        meta_file.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    return load(workspace_root, f"{AGENT_PREFIX}{name}@{sha[:16]}")


def _state(folder: Path) -> dict[str, Any]:
    path = folder / "state.json"
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _write_state(folder: Path, state: dict[str, Any]) -> None:
    tmp = folder / "state.json.tmp"
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(folder / "state.json")


def load(workspace_root: Path, profile_id: str) -> StoredProfile:
    """The stored profile an id names, only if its content still hashes to the id."""
    match = _REF.match(profile_id)
    if match is None:
        raise AgentProfileError(f"not an agent profile id: {profile_id!r} (agent:<name>@<16 hex>)")
    name, short = match.groups()
    folder = _root(workspace_root) / short
    meta_file = folder / "profile.json"
    if not meta_file.is_file():
        raise AgentProfileError(
            f"no proposed profile {profile_id}; propose it with desktop_profile_propose"
        )
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    owner = str(meta.get("owner", ""))
    proposal = meta.get("profile")
    if not isinstance(proposal, dict) or meta.get("name") != name:
        raise AgentProfileError(f"profile {profile_id} is unreadable; propose it again")
    sha = content_hash(proposal, owner)
    if not sha.startswith(short) or sha != meta.get("sha256"):
        raise AgentProfileError(
            f"profile {profile_id} changed after it was proposed; it won't run. Propose it again."
        )
    state = _state(folder)
    approved = state.get("approved_by")
    built = state.get("built")
    uses = state.get("uses")
    return StoredProfile(
        id=profile_id,
        name=name,
        sha256=sha,
        owner=owner,
        proposal=proposal,
        notes=tuple(str(n) for n in meta.get("notes") or ()),
        proposed_at=int(meta.get("proposed_at", 0)),
        folder=folder,
        approved_by={str(k): int(v) for k, v in approved.items()}
        if isinstance(approved, dict)
        else {},
        built=built if isinstance(built, dict) else {},
        shared_with=tuple(str(p) for p in state.get("shared_with") or ()),
        everyone=bool(state.get("everyone")),
        owner_removed=bool(state.get("owner_removed")),
        left_by=tuple(str(p) for p in state.get("left_by") or ()),
        uses=tuple(u for u in uses if isinstance(u, dict)) if isinstance(uses, list) else (),
    )


def record_use(
    stored: StoredProfile,
    person: str,
    built: Mapping[str, Any] | None,
    *,
    run_id: str = "",
    desktop_id: str = "",
) -> bool:
    """A desktop was created from it for ``person``: their first use is their approval (the
    create only ran because they approved it). Returns whether this was their first use."""
    state = _state(stored.folder)
    approved = state.setdefault("approved_by", {})
    first = person not in approved
    now = int(time.time())
    if first:
        approved[person] = now
    if built:
        state["built"] = dict(built)
    uses = [u for u in state.get("uses") or () if isinstance(u, dict)]
    uses.append({"person": person, "at": now, "run_id": run_id, "desktop_id": desktop_id})
    state["uses"] = uses[-_MAX_USES:]
    _write_state(stored.folder, state)
    return first


def role(stored: StoredProfile, person: str) -> str:
    """``owner``, ``shared`` (it's shared with them) or "" (they can't see it)."""
    if not person:
        return ""
    if person == stored.owner:
        return "" if stored.owner_removed else "owner"
    if person in stored.left_by:
        return ""
    return "shared" if stored.everyone or person in stored.shared_with else ""


def visible_to(stored: StoredProfile, person: str) -> bool:
    """Whether the person may see it and create desktops from it."""
    return bool(role(stored, person))


def all_profiles(workspace_root: Path) -> list[StoredProfile]:
    """Every readable profile, newest first. Unreadable or altered ones are skipped."""
    root = _root(workspace_root)
    out: list[StoredProfile] = []
    for meta_file in root.glob("*/profile.json") if root.is_dir() else ():
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
            out.append(
                load(workspace_root, f"{AGENT_PREFIX}{meta.get('name')}@{meta_file.parent.name}")
            )
        except (AgentProfileError, json.JSONDecodeError, OSError):
            continue
    return sorted(out, key=lambda s: s.proposed_at, reverse=True)


def listed(workspace_root: Path, person: str, scope: str = "all") -> list[StoredProfile]:
    """The profiles the person sees: ``mine``, ``shared`` (with them) or ``all`` of those."""
    wanted = {"mine": {"owner"}, "shared": {"shared"}}.get(scope, {"owner", "shared"})
    return [s for s in all_profiles(workspace_root) if role(s, person) in wanted]


def visible(workspace_root: Path, profile_id: str, person: str) -> StoredProfile:
    """The profile, if the person may see it; a 404-shaped refusal otherwise (never saying
    whether a profile they can't see exists)."""
    try:
        stored = load(workspace_root, profile_id)
    except AgentProfileError as exc:
        raise ProfileAccessError(str(exc), 404) from exc
    if not visible_to(stored, person):
        raise ProfileAccessError(f"no desktop profile {profile_id!r} of yours", 404)
    return stored


def _owned(workspace_root: Path, profile_id: str, person: str, action: str) -> StoredProfile:
    stored = visible(workspace_root, profile_id, person)
    if role(stored, person) != "owner":
        whose = "its owner was removed" if stored.owner_removed else f"it's {stored.owner}'s"
        raise ProfileAccessError(f"only its owner can {action} {profile_id}; {whose}", 403)
    return stored


def share(
    workspace_root: Path,
    profile_id: str,
    actor: str,
    *,
    people: Sequence[str] = (),
    everyone: bool = False,
) -> dict[str, Any]:
    """The owner shares it with named people, or everyone. Returns what changed."""
    stored = _owned(workspace_root, profile_id, actor, "share")
    names = [str(p).strip() for p in people]
    if not everyone and not any(names):
        raise AgentProfileError("name the people to share it with, or share it with everyone")
    if any(not n for n in names):
        raise AgentProfileError("a person to share with can't be empty")
    added = sorted({n for n in names if n != actor} - set(stored.shared_with))
    state = _state(stored.folder)
    state["shared_with"] = sorted({*stored.shared_with, *added})
    state["left_by"] = [p for p in stored.left_by if p not in names and not everyone]
    if everyone:
        state["everyone"] = True
    _write_state(stored.folder, state)
    return {"added": added, "everyone": bool(state.get("everyone"))}


def unshare(workspace_root: Path, profile_id: str, actor: str, person: str) -> bool:
    """The owner stops sharing it with one person, or with everyone (``person`` is ``*``).
    Returns whether anything changed. Their running desktops aren't touched."""
    stored = _owned(workspace_root, profile_id, actor, "unshare")
    state = _state(stored.folder)
    if person == "*":
        changed = stored.everyone
        state["everyone"] = False
    else:
        changed = person in stored.shared_with
        state["shared_with"] = [p for p in stored.shared_with if p != person]
    _write_state(stored.folder, state)
    return changed


def remove(workspace_root: Path, profile_id: str, actor: str, *, admin: bool = False) -> str:
    """``deleted`` when its owner (or an administrator) deletes it, or when the last person a
    removed owner's profile was shared with removes it; ``left`` when someone it's shared with
    removes it from their own list."""
    if admin:
        try:
            stored = load(workspace_root, profile_id)
        except AgentProfileError as exc:
            raise ProfileAccessError(str(exc), 404) from exc
    else:
        stored = visible(workspace_root, profile_id, actor)
    if admin or role(stored, actor) == "owner":
        shutil.rmtree(stored.folder, ignore_errors=True)
        return "deleted"
    left = {*stored.left_by, actor}
    if stored.owner_removed and not stored.everyone and set(stored.shared_with) <= left:
        shutil.rmtree(stored.folder, ignore_errors=True)
        return "deleted"
    state = _state(stored.folder)
    state["left_by"] = sorted(left)
    _write_state(stored.folder, state)
    return "left"


def remove_person(workspace_root: Path, person: str) -> dict[str, Any]:
    """Someone left the workspace (an administrator's action): their shared profiles stay with the
    people they were shared with, marked "owner removed"; their unshared ones are deleted; they're
    taken off everyone else's sharing lists."""
    kept: dict[str, list[str]] = {}
    deleted: list[str] = []
    unshared_from: list[str] = []
    for stored in all_profiles(workspace_root):
        state = _state(stored.folder)
        if stored.owner == person and not stored.owner_removed:
            remaining = [p for p in stored.shared_with if p not in stored.left_by]
            if stored.everyone or remaining:
                state["owner_removed"] = True
                _write_state(stored.folder, state)
                kept[stored.id] = ["everyone"] if stored.everyone else remaining
            else:
                shutil.rmtree(stored.folder, ignore_errors=True)
                deleted.append(stored.id)
        elif person in stored.shared_with or person in stored.left_by:
            state["shared_with"] = [p for p in stored.shared_with if p != person]
            state["left_by"] = [p for p in stored.left_by if p != person]
            _write_state(stored.folder, state)
            unshared_from.append(stored.id)
    return {"kept": kept, "deleted": deleted, "unshared_from": unshared_from}


def _network_words(proposal: Mapping[str, Any]) -> str:
    network = str(proposal.get("network", "deny"))
    return {
        "deny": "no network",
        "internet": "any public website, nothing on the local network",
        "host": "this machine's own network, local network and VPN included",
    }.get(network, "only " + ", ".join(proposal.get("allow") or ()))


def show(stored: StoredProfile, *, person: str = "") -> str:
    """Everything the person approving it reads, in plain words."""
    p = stored.proposal
    image = p.get("image") or {}
    limits = p.get("limits") or {}
    packages = image.get("packages") or []
    start = [" ".join(argv) for argv in p.get("start") or ()]
    asks = ["creating it, the first time each person uses it", *(p.get("approve") or ())]
    lines = [
        f"{stored.id}: {p.get('description', '')}",
        f"designed by an agent for {stored.owner or 'this workspace'} (sha256 {stored.sha256})",
        f"apps and packages ({len(packages)}): {', '.join(packages) or 'only the desktop itself'}",
        f"starts: {'; '.join(start) or 'nothing'}",
        f"network: {_network_words(p)}",
        f"base image: {image.get('base', '')}",
        "limits: "
        f"{limits.get('cpus', 2):g} CPUs, {limits.get('memory_mb', 2048)} MB memory, "
        f"{int(limits.get('ttl_seconds', 1800)) // 60} min",
        f"asks first before: {', '.join(asks)}",
    ]
    if p.get("secrets"):
        lines.append(f"may type these stored passwords: {', '.join(p['secrets'])}")
    lines += [f"note: {n}" for n in stored.notes]
    lines.append(f"sharing: {_sharing_words(stored, person)}")
    if person:
        state = "approved by you" if stored.approved_for(person) else "not yet approved by you"
        lines.append(f"status: {state}")
    if stored.built.get("packages"):
        lines.append("installed (last build):")
        lines += [
            f"  {b.get('name')} {b.get('version')}: {b.get('summary', '')}"
            for b in stored.built["packages"]
        ]
    return "\n".join(lines)


def _sharing_words(stored: StoredProfile, person: str) -> str:
    if stored.owner_removed:
        people = "everyone" if stored.everyone else ", ".join(stored.shared_with)
        return f"its owner, {stored.owner}, was removed; it stays shared with {people}"
    if person and role(stored, person) == "shared":
        return f"shared with you by {stored.owner}"
    if stored.everyone:
        return "shared with everyone in this workspace"
    return f"shared with {', '.join(stored.shared_with)}" if stored.shared_with else "private"


def summary(stored: StoredProfile, person: str = "") -> dict[str, Any]:
    """The machine-readable view (``desktop_profiles``, the HTTP API)."""
    p = stored.proposal
    return {
        "id": stored.id,
        "source": "agent",
        "description": p.get("description", ""),
        "owner": stored.owner,
        "sha256": stored.sha256,
        "packages": (p.get("image") or {}).get("packages") or [],
        "network": p.get("network", "deny"),
        "allow": p.get("allow") or [],
        "approved_by": sorted(stored.approved_by),
        "built": stored.built,
        "proposed_at": stored.proposed_at,
        "role": role(stored, person) if person else "",
        "approved_by_you": stored.approved_for(person) if person else False,
        "shared_with": list(stored.shared_with),
        "everyone": stored.everyone,
        "owner_removed": stored.owner_removed,
        "sharing": _sharing_words(stored, person),
        "limits": p.get("limits") or {},
        "approve": p.get("approve") or [],
        "start": p.get("start") or [],
        "uses": list(stored.uses),
        "card": show(stored, person=person),
    }
