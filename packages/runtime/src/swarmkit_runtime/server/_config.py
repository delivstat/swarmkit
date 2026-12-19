"""Parsed ``server:`` block from workspace.yaml + the workspace→dict projections the app
factory feeds to the scheduler and canary router."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

_DEFAULT_MAX_CONCURRENT = 5
_DEFAULT_TIMEOUT_SECONDS = 300
_DEFAULT_MCP_ENABLED = True
_DEFAULT_A2A_ENABLED = False


@dataclass(frozen=True)
class ServerCfg:
    """Parsed ``server:`` block from workspace.yaml."""

    max_concurrent: int = _DEFAULT_MAX_CONCURRENT
    timeout_seconds: int = _DEFAULT_TIMEOUT_SECONDS
    mcp_enabled: bool = _DEFAULT_MCP_ENABLED
    #: `server.a2a` — off by default: publishing an Agent Card is an authoring act
    #: (design/details/a2a-interop.md "Discovery"), not something a workspace does by existing.
    a2a_enabled: bool = _DEFAULT_A2A_ENABLED
    #: `server.a2a.identity` as a plain dict (name / description / url / organization); the card
    #: builder fills what is missing from the workspace.
    a2a_identity: dict[str, str] = field(default_factory=dict)
    #: `server.public_url`: scheme and host people reach serve at; builds the OAuth redirect URI.
    public_url: str = ""
    #: `server.trusted_proxies`: addresses or CIDRs whose forwarded headers serve believes.
    trusted_proxies: tuple[str, ...] = ()


def _parse_server_config(workspace: Any) -> ServerCfg:
    """Extract server config from the resolved workspace's raw model."""
    server_raw = getattr(workspace.raw, "server", None)
    if server_raw is None:
        return ServerCfg()
    jobs = getattr(server_raw, "jobs", None)
    mcp = getattr(server_raw, "mcp", None)
    a2a = getattr(server_raw, "a2a", None)
    identity_raw = getattr(a2a, "identity", None) if a2a is not None else None
    identity = (
        {k: v for k, v in identity_raw.model_dump(exclude_none=True).items() if isinstance(v, str)}
        if identity_raw is not None
        else {}
    )
    return ServerCfg(
        max_concurrent=(getattr(jobs, "max_concurrent", None) or _DEFAULT_MAX_CONCURRENT),
        timeout_seconds=(getattr(jobs, "timeout_seconds", None) or _DEFAULT_TIMEOUT_SECONDS),
        mcp_enabled=(
            bool(getattr(mcp, "enabled", _DEFAULT_MCP_ENABLED))
            if mcp is not None
            else _DEFAULT_MCP_ENABLED
        ),
        a2a_enabled=(
            bool(getattr(a2a, "enabled", _DEFAULT_A2A_ENABLED))
            if a2a is not None
            else _DEFAULT_A2A_ENABLED
        ),
        a2a_identity=identity,
        public_url=str(getattr(server_raw, "public_url", None) or "").rstrip("/"),
        trusted_proxies=tuple(
            # Each entry is a generated `RootModel[str]`: its value, not its repr (#1236).
            str(getattr(p, "root", p))
            for p in (getattr(server_raw, "trusted_proxies", None) or [])
        ),
    )


def _parse_canary_routes(workspace: Any) -> list[dict[str, Any]]:
    """Extract canary route configs from workspace.yaml server.canary block."""
    server_raw = getattr(workspace.raw, "server", None)
    if server_raw is None:
        return []
    canary = getattr(server_raw, "canary", None)
    if canary is None:
        return []
    routes = getattr(canary, "routes", None) or []
    result: list[dict[str, Any]] = []
    for route in routes:
        versions = []
        for v in route.versions:
            entry: dict[str, Any] = {"version": v.version, "weight": v.weight}
            if v.promote_when is not None:
                entry["promote_when"] = v.promote_when.model_dump(exclude_none=True)
            versions.append(entry)
        result.append({"topology": route.topology, "versions": versions})
    return result


def _parse_trigger_configs(workspace: Any) -> list[dict[str, Any]]:
    """Convert resolved triggers to plain dicts for the scheduler + the webhook receivers.

    ``targets`` carries the topology-id targets (the cron scheduler + the topology webhook path).
    ``pipeline_targets`` carries the pipeline-event targets — ``{pipeline, emit, correlation_id}``
    — the webhook→pipeline ingress receiver signals a StageGraph with
    (design/details/pipeline-triggering.md).
    """
    configs: list[dict[str, Any]] = []
    triggers = getattr(workspace, "triggers", ()) or ()
    for rt in triggers:
        raw = rt.raw
        config_obj = getattr(raw, "config", None)
        config_dict: dict[str, Any] = {}
        if config_obj is not None:
            config_dict = dict(config_obj.model_dump(exclude_none=True))
        pipeline_targets = [
            pt.model_dump(exclude_none=True) for pt in getattr(rt, "pipeline_targets", ()) or ()
        ]
        configs.append(
            {
                "id": rt.id,
                "type": raw.type.value,
                "enabled": raw.enabled if raw.enabled is not None else True,
                "targets": list(rt.targets),
                "pipeline_targets": pipeline_targets,
                "config": config_dict,
            }
        )
    return configs
