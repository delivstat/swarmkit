"""connect-in-chat.md §4, slices 6b and 6c: a desktop when no connection fits, and signing in on it
with a credential the model never sees."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from swarmkit_runtime._run_scope import reset_current_run_id, set_current_run_id
from swarmkit_runtime.credentials import NotConnected
from swarmkit_runtime.credentials._connections_server import (
    desktop_fallback_of,
    list_connections,
)
from swarmkit_runtime.credentials._service import CredentialService
from swarmkit_runtime.desktops import _server as srv
from swarmkit_runtime.desktops._manager import DesktopManager
from swarmkit_runtime.desktops._profiles import DesktopsConfigError, load_desktops_config
from swarmkit_runtime.langgraph_compiler._skill_executor import _execute_mcp_tool
from swarmkit_runtime.resolver import resolve_workspace
from test_desktops import FakeBackend

SECRET = "pw-Qx7-not-for-models"  # pragma: allowlist secret

WEBMAIL = """
credentials:
  ledger-post:
    source: stored
    label: Ledger Post
    category: mail
    config: {hint: Your Ledger Post password.}
  github:
    source: env
    config: {var: GITHUB_TOKEN}
connections:
  desktop: webmail
desktops:
  profiles:
    - id: webmail
      description: Firefox on a webmail site.
      image: {packages: [firefox-esr]}
      secrets: [ledger-post]
"""


def _workspace(tmp_path: Path, body: str = WEBMAIL) -> Path:
    (tmp_path / "workspace.yaml").write_text(
        "apiVersion: swarmkit/v1\nkind: Workspace\n"
        "metadata: {id: webmail, name: Webmail}\n" + textwrap.dedent(body)
    )
    return tmp_path


# ---- profiles -----------------------------------------------------------------------------------


def test_a_profile_lists_the_credentials_it_may_type(tmp_path: Path) -> None:
    config = load_desktops_config(_workspace(tmp_path))
    assert config.profiles["webmail"].secrets == frozenset({"ledger-post"})


def test_a_secret_the_workspace_doesnt_declare_is_refused_at_load(tmp_path: Path) -> None:
    with pytest.raises(DesktopsConfigError, match="doesn't declare in credentials: bank"):
        load_desktops_config(_workspace(tmp_path, WEBMAIL.replace("[ledger-post]", "[bank]")))


def test_a_fallback_to_a_profile_that_doesnt_exist_is_refused_at_load(tmp_path: Path) -> None:
    with pytest.raises(DesktopsConfigError, match="isn't one of the desktop profiles"):
        load_desktops_config(
            _workspace(tmp_path, WEBMAIL.replace("desktop: webmail", "desktop: x"))
        )


# ---- 6b: the listing ----------------------------------------------------------------------------


def test_the_listing_ends_with_the_desktop_fallback(tmp_path: Path) -> None:
    ws = resolve_workspace(_workspace(tmp_path))
    fallback = desktop_fallback_of(ws)
    assert fallback == {
        "fallback": "desktop",
        "profile": "webmail",
        "label": "a disposable desktop",
        "description": "Firefox on a webmail site.",
        "connected": True,
    }
    service = CredentialService(tmp_path, {})
    rows = json.loads(list_connections(service, "", "calendar", desktop=fallback))
    assert rows == [fallback]  # whatever the category: it's the way when nothing else fits


def test_no_fallback_without_the_setting(tmp_path: Path) -> None:
    ws = resolve_workspace(
        _workspace(tmp_path, WEBMAIL.replace("connections:\n  desktop: webmail\n", ""))
    )
    assert desktop_fallback_of(ws) is None


# ---- 6c: the desktop server ---------------------------------------------------------------------


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[DesktopManager, FakeBackend]:
    backend = FakeBackend()
    m = DesktopManager(load_desktops_config(_workspace(tmp_path)), backend)
    monkeypatch.setattr(srv, "_manager", m)
    monkeypatch.setattr(srv, "_SETTLE_S", 0)
    return m, backend


def _texts(content: Any) -> str:
    return " ".join(getattr(c, "text", "") for c in content)


@pytest.mark.asyncio
async def test_the_server_types_the_value_from_meta_and_never_says_it(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, backend = served
    d = await m.create("webmail")
    monkeypatch.setattr(srv, "_meta", lambda key: SECRET if key == srv.SECRET_META_KEY else "")
    out = await srv.desktop_type_secret(d.id, "ledger-post")
    assert backend.inputs[-1][-2:] == ("--", SECRET)
    assert "Typed ledger-post" in _texts(out) and SECRET not in _texts(out)


@pytest.mark.asyncio
async def test_the_server_refuses_a_credential_the_profile_doesnt_list(
    served: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    m, backend = served
    d = await m.create("webmail")
    monkeypatch.setattr(srv, "_meta", lambda key: SECRET)
    out = await srv.desktop_type_secret(d.id, "github")
    assert "doesn't allow typing 'github'" in _texts(out)
    assert await srv.desktop_secret_allowed(d.id, "github") != ""
    assert await srv.desktop_secret_allowed(d.id, "ledger-post") == ""
    assert not backend.inputs


@pytest.mark.asyncio
async def test_without_a_value_from_the_runtime_nothing_is_typed(served: Any) -> None:
    m, backend = served
    d = await m.create("webmail")
    out = await srv.desktop_type_secret(d.id, "ledger-post")
    assert "only the SwarmKit runtime can fill it in" in _texts(out)
    assert not backend.inputs


@pytest.mark.asyncio
async def test_typing_a_secret_always_waits_for_a_person(served: Any) -> None:
    m, _ = served
    d = await m.create("webmail")
    assert m.requires_approval("desktop_type_secret", desktop_id=d.id)
    assert not m.requires_approval("desktop_type", desktop_id=d.id)


# ---- 6c: the runtime ----------------------------------------------------------------------------


class _Desktop:
    """A desktop server as the executor sees it, with a stored secret, or none."""

    def __init__(self, *, stored: bool = True, refusal: str = "") -> None:
        self.stored = stored
        self.refusal = refusal
        self.calls: list[tuple[str, dict[str, Any], str | None]] = []
        self._workspace_root = None
        self._cache_hits = 0
        self._cache_misses = 0
        self.approvals = None
        self._credential_service = None

    def is_desktop_server(self, server_id: str) -> bool:
        return True

    def get_permission(self, server_id: str, tool_name: str) -> str:
        return "cautious"

    def get_effects(self, server_id: str, tool_name: str) -> str:
        return "write"

    def get_server_cwd(self, server_id: str) -> None:
        return None

    def get_tool_input_schema(self, server_id: str, tool_name: str) -> dict[str, Any]:
        return {"type": "object"}

    def get_cached_result(self, *args: Any) -> None:
        return None

    def cache_result(self, *args: Any) -> None:
        return None

    async def desktop_secret_refusal(self, server_id: str, desktop_id: str, cred: str) -> str:
        return self.refusal

    async def missing_secret(self, credential: str) -> Exception | None:
        if self.stored:
            return None
        return NotConnected("no secret", credential=credential, owner="anonymous", via="stored")

    async def resolve_secret(self, credential: str) -> str:
        return SECRET

    async def call_tool(
        self, server_id: str, tool_name: str, arguments: Any, *, secret: str | None = None
    ) -> Any:
        self.calls.append((tool_name, dict(arguments), secret))
        content = [SimpleNamespace(type="text", text="Typed ledger-post (21 characters).")]
        return SimpleNamespace(
            data=SimpleNamespace(content=content, isError=False, structuredContent=None),
            metadata=SimpleNamespace(source=f"{server_id}:{tool_name}", duration_ms=1),
        )


class _Recorder:
    def __init__(self) -> None:
        self.events: list[Any] = []

    async def record_event(self, event: Any) -> None:
        self.events.append(event)

    async def evaluate_action(self, *args: Any, **kwargs: Any) -> Any:
        return SimpleNamespace(allowed=True, reason="")


def _skill() -> Any:
    impl = {"type": "mcp_tool", "server": "desktops", "tool": "desktop_type_secret"}
    return SimpleNamespace(id="type-password", raw=SimpleNamespace(implementation=impl, iam=None))


async def _type(manager: _Desktop, governance: _Recorder, **extra: Any) -> Any:
    token = set_current_run_id("run-6c")
    try:
        return await _execute_mcp_tool(
            _skill(),
            input_text=json.dumps({"desktop_id": "desk-1", "credential": "ledger-post", **extra}),
            mcp_manager=manager,  # type: ignore[arg-type]
            governance=governance,  # type: ignore[arg-type]
            agent_id="mail",
        )
    finally:
        reset_current_run_id(token)


@pytest.mark.asyncio
async def test_the_runtime_sends_the_value_out_of_band_and_audits_only_the_name() -> None:
    manager, governance = _Desktop(), _Recorder()
    out = await _type(manager, governance, value="whatever the model wrote")
    ((tool, arguments, secret),) = manager.calls
    assert tool == "desktop_type_secret" and secret == SECRET
    assert SECRET not in json.dumps(arguments)
    assert SECRET not in str(out)
    events = [e for e in governance.events if e.event_type.startswith("desktop.")]
    assert events and all(SECRET not in json.dumps(e.payload, default=str) for e in events)
    assert events[-1].payload["inputs"]["credential"] == "ledger-post"


@pytest.mark.asyncio
async def test_a_credential_the_profile_doesnt_allow_is_refused_before_anyone_is_asked() -> None:
    manager = _Desktop(refusal="profile 'webmail' doesn't allow typing 'github'")
    governance = _Recorder()
    out = await _type(manager, governance)
    assert "doesn't allow typing" in str(out)
    assert manager.calls == []
    (event,) = [e for e in governance.events if e.event_type == "desktop.type_secret"]
    assert event.payload["outcome"] == "denied"


@pytest.mark.asyncio
async def test_a_secret_not_stored_yet_asks_the_person_first() -> None:
    """With nobody to ask, the connect step refuses; the call is never made."""
    manager, governance = _Desktop(stored=False), _Recorder()
    out = await _type(manager, governance)
    assert "DENIED" in str(out)
    assert manager.calls == []
