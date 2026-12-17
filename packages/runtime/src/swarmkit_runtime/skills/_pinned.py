"""Pinned arguments on an `mcp_tool` skill (desktop-stacks.md §2).

A skill can fix some of its tool's arguments in YAML:

    implementation: {type: mcp_tool, server: desktops, tool: desktop_create,
                     arguments: {profile: crm-desk, stack: stacks/crm/compose.yaml}}

A pinned argument is merged into every call and **wins** over anything the model sent, so a model
can't widen what the skill was granted for. It is removed from the input schema the model is shown,
so the model isn't asked for something it can't set. It is part of the call's inputs, so policy
checks and the audit see it like any other argument.

`implementation.arguments` was in the skill schema from 1.2.48 but nothing applied it until here.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from swarmkit_runtime.skills import impl_get


def pinned_arguments(skill_or_impl: Any) -> dict[str, Any]:
    """The pinned arguments of an `mcp_tool` skill (its resolved form, raw model, or the
    implementation itself). ``{}`` for anything else."""
    impl = skill_or_impl
    raw = getattr(impl, "raw", None)
    if raw is not None:
        impl = raw
    if getattr(impl, "implementation", None) is not None:
        impl = impl.implementation
    elif isinstance(impl, Mapping) and "implementation" in impl:
        impl = impl["implementation"]
    if impl is None or impl_get(impl, "type") != "mcp_tool":
        return {}
    pinned = impl_get(impl, "arguments", None)
    return dict(pinned) if isinstance(pinned, Mapping) else {}


def with_pinned(arguments: Mapping[str, Any], pinned: Mapping[str, Any]) -> dict[str, Any]:
    """The call's arguments with the pinned ones applied over them."""
    return {**arguments, **pinned}


def schema_without_pinned(schema: Mapping[str, Any], pinned: Mapping[str, Any]) -> dict[str, Any]:
    """The tool's input schema minus the pinned properties, so the model isn't asked for them.
    The caller's schema is never modified (it's the manager's shared cache)."""
    out = copy.deepcopy(dict(schema))
    if not pinned:
        return out
    props = out.get("properties")
    if isinstance(props, dict):
        out["properties"] = {k: v for k, v in props.items() if k not in pinned}
    required = out.get("required")
    if isinstance(required, list):
        out["required"] = [r for r in required if r not in pinned]
    return out
