"""MCP servers scoped to the run (design/details/dots-files.md §5, #1209).

A workspace MCP server's ``endpoint`` may contain ``{run.context.<key>}``, for a key the server
declares under ``run_context`` with the pattern its value must match. The value comes from the
run's labels, ``context.<key>``, which an AG-UI run's ``context`` entries become. So dots can give
each chat's agent ``http://skb:8765/mcp/dots-3f9a…`` and nothing else.

The value only narrows: the server's credential still decides what the connection may do. That is
why the caller may choose it, and why nothing but ``endpoint`` is templated: a header or a command
built from caller input would be a way in, not a way to narrow.
"""

from __future__ import annotations

import re

from swarmkit_runtime._run_scope import current_labels

__all__ = [
    "LABEL_PREFIX",
    "RunContextError",
    "placeholders",
    "resolve_endpoint",
    "validate_run_context",
]

#: A run's context value for ``kb`` is its label ``context.kb``.
LABEL_PREFIX = "context."
_PLACEHOLDER = re.compile(r"\{run\.context\.([a-z][a-z0-9_]*)\}")
_ANY_PLACEHOLDER = re.compile(r"\{run\.[^}]*\}")


class RunContextError(LookupError):
    """This run can't connect to a run-scoped server: its context lacks the value, or the value
    doesn't match the server's pattern. Said to the agent as the tool's error."""


def placeholders(endpoint: str) -> list[str]:
    """The run-context keys an endpoint reads, in order."""
    return _PLACEHOLDER.findall(endpoint)


def validate_run_context(
    server_id: str,
    transport: str,
    endpoint: str,
    run_context: dict[str, str],
    headers: dict[str, str],
) -> None:
    """Refuse a configuration the runtime would resolve unsafely, when the workspace loads.

    - every ``{run.context.<key>}`` in the endpoint is declared in ``run_context``, and every
      declared key is used;
    - only ``transport: http``: a stdio command built from a run's input is a way in;
    - no ``{run.…}`` anywhere but the endpoint;
    - each pattern compiles.
    """
    used = placeholders(endpoint)
    stray = [m for m in _ANY_PLACEHOLDER.findall(endpoint) if not _PLACEHOLDER.fullmatch(m)]
    if stray:
        raise ValueError(
            f"MCP server '{server_id}': {stray[0]} isn't a run-context placeholder; "
            f"use {{run.context.<key>}} with a lowercase key"
        )
    for name, value in headers.items():
        if _ANY_PLACEHOLDER.search(value):
            raise ValueError(
                f"MCP server '{server_id}': header {name!r} uses {{run.…}}; only `endpoint` "
                f"may read the run's context"
            )
    if not used and not run_context:
        return
    if transport != "http":
        raise ValueError(
            f"MCP server '{server_id}': run_context needs transport: http "
            f"(a command built from a run's input would be a way in)"
        )
    undeclared = sorted(set(used) - set(run_context))
    if undeclared:
        raise ValueError(
            f"MCP server '{server_id}': endpoint reads {{run.context.{undeclared[0]}}} but "
            f"run_context doesn't declare {undeclared[0]!r} and the pattern its value must match"
        )
    unused = sorted(set(run_context) - set(used))
    if unused:
        raise ValueError(
            f"MCP server '{server_id}': run_context declares {unused[0]!r} but endpoint "
            f"doesn't read {{run.context.{unused[0]}}}"
        )
    for key, pattern in run_context.items():
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(
                f"MCP server '{server_id}': run_context {key!r} pattern doesn't compile: {exc}"
            ) from exc


def resolve_endpoint(server_id: str, endpoint: str, run_context: dict[str, str]) -> str:
    """The endpoint for the calling run, or :class:`RunContextError` saying what's missing.

    A value must match its pattern in full, so ``dots-3f9a/../admin`` can't ride in on a pattern
    meant for one base id."""
    if not run_context:
        return endpoint
    labels = current_labels()

    def value(match: re.Match[str]) -> str:
        key = match.group(1)
        given = labels.get(f"{LABEL_PREFIX}{key}", "")
        if not given:
            raise RunContextError(
                f"MCP server '{server_id}' is scoped to the run's `{key}`, and this run has none: "
                f"start it with context `{key}` (an AG-UI context entry, or the label "
                f"`{LABEL_PREFIX}{key}`)"
            )
        if not re.fullmatch(run_context[key], given):
            raise RunContextError(
                f"MCP server '{server_id}': this run's `{key}` doesn't match the pattern the "
                f"workspace allows, so the server isn't connected"
            )
        return given

    return _PLACEHOLDER.sub(value, endpoint)
