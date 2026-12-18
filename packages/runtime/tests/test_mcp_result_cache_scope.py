"""The MCP tool-result cache is per session and per run (#1214).

Under `swarmkit serve` one manager serves every run and every person. Keyed by server, tool and
arguments alone, the first answer was everyone's for the life of the process: a per-user server's
result reached other people, and a read whose answer changed never changed.
"""

from __future__ import annotations

from typing import Any

from swarmkit_runtime._principal import reset_current_principal, set_current_principal
from swarmkit_runtime._run_scope import reset_current_run_id, set_current_run_id
from swarmkit_runtime.mcp._client import MCPClientManager, MCPServerConfig


class _PerUser:
    """A credential service whose `gmail` credential is per person."""

    def is_per_user(self, ref: str) -> bool:
        return ref == "gmail"


def _manager() -> MCPClientManager:
    return MCPClientManager(
        {
            "gmail": MCPServerConfig(
                server_id="gmail", transport="http", endpoint="http://x", credentials_ref="gmail"
            ),
            "docs": MCPServerConfig(server_id="docs", transport="http", endpoint="http://y"),
        },
        credential_service=_PerUser(),
    )


def _in(run: str, who: str | None, fn: Any) -> Any:
    run_token = set_current_run_id(run)
    who_token = set_current_principal(who)
    try:
        return fn()
    finally:
        reset_current_principal(who_token)
        reset_current_run_id(run_token)


ARGS = {"query": "invoice"}


def test_one_persons_result_never_reaches_another() -> None:
    m = _manager()
    _in("run-1", "alice", lambda: m.cache_result("gmail", "search", ARGS, "alice's mail"))
    assert _in("run-1", "alice", lambda: m.get_cached_result("gmail", "search", ARGS)) == (
        "alice's mail"
    )
    assert _in("run-1", "bob", lambda: m.get_cached_result("gmail", "search", ARGS)) is None


def test_a_result_lasts_only_for_its_run() -> None:
    m = _manager()
    _in("run-1", None, lambda: m.cache_result("docs", "search", ARGS, "first answer"))
    assert _in("run-1", None, lambda: m.get_cached_result("docs", "search", ARGS)) == (
        "first answer"
    )
    assert _in("run-2", None, lambda: m.get_cached_result("docs", "search", ARGS)) is None


def test_a_finished_run_is_forgotten() -> None:
    m = _manager()
    _in("run-1", None, lambda: m.cache_result("docs", "search", ARGS, "x"))
    m.forget_run("run-1")
    assert _in("run-1", None, lambda: m.get_cached_result("docs", "search", ARGS)) is None
    assert m.cache_stats["size"] == 0
