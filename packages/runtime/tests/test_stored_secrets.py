"""A secret a person enters once, for a provider without OAuth (connect-in-chat.md §5).

What matters:

- a `stored` credential resolves to the secret for the owner a call resolves to, by the same
  owner rule as an OAuth token, and a missing one is `NotConnected` (so the run asks for it);
- the secret is encrypted at rest: the database file never holds it in the clear;
- `PUT /api/connect/{credential}/secret` stores it for the caller, refuses a credential that
  isn't `stored`, an undeclared one and an empty or oversized value, audits without the value,
  and no route returns it;
- a parked call shows the chat a `stored` card with the workspace's hint, never the model's words;
- storing it is the `run` tier, like disconnecting: a person's own account, not administration.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from swarmkit_runtime._principal import reset_current_principal, set_current_principal
from swarmkit_runtime.credentials import CredentialError, NotConnected
from swarmkit_runtime.credentials._service import (
    MAX_SECRET_LENGTH,
    STORED,
    CredentialService,
    has_token,
)
from swarmkit_runtime.governance import AuditEvent
from swarmkit_runtime.mcp._approvals import ConnectRequest, InboxToolApprovals, ToolCallRequest
from swarmkit_runtime.oauth import KEY_ENV, PendingLogins, TokenStore
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.server._ag_ui_interrupts import _connect_interrupt
from swarmkit_runtime.server._helpers import _required_action
from swarmkit_runtime.server._routes_oauth import OAuthService, _register_oauth_routes

SECRET = "fm-app-password-9f3k2"  # pragma: allowlist secret

CREDENTIALS: dict[str, Any] = {
    "fastmail": {
        "source": STORED,
        "label": "Fastmail",
        "category": "mail",
        "config": {"hint": "An app password from Settings, Privacy & Security."},
    },
    "team-wiki": {"source": STORED, "identity": "per-user", "label": "Team wiki"},
    "shared-kb": {"source": STORED, "config": {"owner": "ops"}},
    "gmail": {"source": "oauth", "config": {"endpoint": "https://gmail.example/mcp"}},
}


@pytest.fixture(autouse=True)
def _no_key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY_ENV, raising=False)


@contextmanager
def bind_principal(who: str) -> Iterator[None]:
    token = set_current_principal(who)
    try:
        yield
    finally:
        reset_current_principal(token)


def _service(tmp_path: Path) -> CredentialService:
    return CredentialService(tmp_path, dict(CREDENTIALS))


# ---- the credential service -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_stored_secret_resolves_for_its_owner(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert service.store_secret("fastmail", f"  {SECRET}\n", requester="local") == "local"

    assert await service.resolve("fastmail") == SECRET
    assert service.resolve_sync("fastmail") == SECRET
    assert service.is_connected("fastmail") is True


@pytest.mark.asyncio
async def test_a_missing_secret_asks_to_connect(tmp_path: Path) -> None:
    service = _service(tmp_path)
    with pytest.raises(NotConnected) as missing:
        await service.resolve("fastmail")
    assert missing.value.credential == "fastmail" and missing.value.via == STORED
    assert service.is_connected("fastmail") is False


@pytest.mark.asyncio
async def test_per_user_is_the_callers_own(tmp_path: Path) -> None:
    service = _service(tmp_path)
    assert service.store_secret("team-wiki", SECRET, requester="alice") == "alice"

    with bind_principal("alice"):
        assert await service.resolve("team-wiki") == SECRET
    with bind_principal("bob"), pytest.raises(NotConnected) as missing:
        await service.resolve("team-wiki")
    assert missing.value.owner == "bob"
    with pytest.raises(CredentialError):  # nobody calling: never somebody's secret
        await service.resolve("team-wiki")


def test_a_global_one_with_an_owner_is_the_owners(tmp_path: Path) -> None:
    service = _service(tmp_path)
    # Entered by anyone, it's kept as the designated owner's, as a sign-in would be.
    assert service.store_secret("shared-kb", SECRET, requester="local") == "ops"
    assert has_token(service.token_store, "shared-kb", "ops")


@pytest.mark.parametrize(
    ("name", "secret", "words"),
    [
        ("gmail", SECRET, "isn't `source: stored`"),
        ("fastmail", "   ", "1 to"),
        ("fastmail", "x" * (MAX_SECRET_LENGTH + 1), "1 to"),
        ("nope", SECRET, "not declared"),
    ],
)
def test_store_refuses_what_it_cant_keep(
    tmp_path: Path, name: str, secret: str, words: str
) -> None:
    with pytest.raises(CredentialError, match=words):
        _service(tmp_path).store_secret(name, secret, requester="local")


def test_the_secret_is_encrypted_at_rest(tmp_path: Path) -> None:
    _service(tmp_path).store_secret("fastmail", SECRET, requester="local")
    raw = b"".join(p.read_bytes() for p in (tmp_path / ".swarmkit" / "state").glob("oauth.db*"))
    assert raw and SECRET.encode() not in raw


def test_the_connections_list_counts_a_stored_secret(tmp_path: Path) -> None:
    service = _service(tmp_path)
    before = {c["credential"]: c for c in service.connections()}
    service.store_secret("fastmail", SECRET, requester="local")
    after = {c["credential"]: c for c in service.connections()}

    assert before["fastmail"]["connected"] is False and after["fastmail"]["connected"] is True
    assert after["fastmail"]["kind"] == STORED
    assert SECRET not in repr(after)


# ---- the route --------------------------------------------------------------------------------


class _Governance:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record_event(self, event: AuditEvent) -> None:
        self.events.append(event)


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = FastAPI()
    service = _service(tmp_path)
    app.state.runtime = SimpleNamespace(_credential_service=service, governance=_Governance())
    store = TokenStore(tmp_path)
    _register_oauth_routes(app, OAuthService(store=store, pending=PendingLogins()))
    return TestClient(app)


def _governance(client: TestClient) -> _Governance:
    governance: _Governance = client.app.state.runtime.governance  # type: ignore[attr-defined]
    return governance


def test_put_stores_it_for_the_caller_and_audits_without_the_value(client: TestClient) -> None:
    resp = client.put("/api/connect/fastmail/secret", json={"secret": SECRET})

    assert resp.status_code == 200, resp.text
    assert resp.json() == {"credential": "fastmail", "connected": True}
    assert SECRET not in resp.text
    service = client.app.state.runtime._credential_service  # type: ignore[attr-defined]
    assert service.resolve_sync("fastmail") == SECRET
    (event,) = _governance(client).events
    assert event.event_type == "credential.secret_stored"
    assert event.payload == {"credential": "fastmail", "owner": "local", "identity": "local"}
    assert SECRET not in repr(event)


def test_no_route_gives_it_back(client: TestClient) -> None:
    client.put("/api/connect/fastmail/secret", json={"secret": SECRET})
    for path in ("/api/oauth/credentials", "/api/oauth/my-credentials"):
        resp = client.get(path)
        assert resp.status_code == 200 and SECRET not in resp.text, path


@pytest.mark.parametrize(
    ("path", "body", "status"),
    [
        ("/api/connect/nope/secret", {"secret": SECRET}, 404),
        ("/api/connect/gmail/secret", {"secret": SECRET}, 422),
        ("/api/connect/fastmail/secret", {"secret": ""}, 422),
        ("/api/connect/fastmail/secret", {"key": SECRET}, 422),
        ("/api/connect/fastmail/secret", ["not", "an", "object"], 422),
    ],
)
def test_put_refuses_bad_requests(client: TestClient, path: str, body: Any, status: int) -> None:
    resp = client.put(path, json=body)
    assert resp.status_code == status, resp.text
    assert SECRET not in resp.text
    assert _governance(client).events == []


def test_storing_your_own_secret_is_run_tier_not_admin() -> None:
    assert _required_action("PUT", "/api/connect/fastmail/secret") == "run"
    # The rest of /api/connect stays where /api/* writes are.
    assert _required_action("PUT", "/api/connect/fastmail") == "admin"


# ---- the chat's card ------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_parked_stored_call_shows_a_secret_card_with_the_workspace_hint(
    tmp_path: Path,
) -> None:
    queue = FileReviewQueue(tmp_path)
    approvals = InboxToolApprovals(queue, inline_wait_seconds=0, park=False)
    request = ConnectRequest(
        call=ToolCallRequest(
            agent_id="mail",
            server_id="fastmail",
            tool_name="list_mail",
            provider="mcp",
            arguments={"folder": "inbox"},
            run_id="run-1",
        ),
        credential="fastmail",
        owner="local",
        label="Fastmail",
        via=STORED,
        hint=CREDENTIALS["fastmail"]["config"]["hint"],
    )
    connected, _reason = await approvals.request_connect(
        request, None, connected_now=lambda: False, unavailable="not connected"
    )
    assert connected is False
    (item,) = queue.list_pending()

    interrupt = _connect_interrupt(item, "job-1")
    meta = interrupt["metadata"]
    assert interrupt["reason"] == "connect"
    assert meta["kind"] == STORED and meta["label"] == "Fastmail"
    assert meta["hint"] == "An app password from Settings, Privacy & Security."
    assert "endpoint" not in meta and "owner" not in meta and "arguments" not in meta


def _signed_in_client(tmp_path: Path) -> TestClient:
    """The route behind API keys: `alice` holds `run`, `root` holds `admin`."""
    from swarmkit_runtime.auth._api_key import APIKeyAuthProvider  # noqa: PLC0415
    from swarmkit_runtime.auth._provider import AuthRequest  # noqa: PLC0415

    keys = [
        {"client_id": "alice", "key_ref": "alice-key", "tier": "run"},  # pragma: allowlist secret
        {"client_id": "root", "key_ref": "root-key", "tier": "admin"},  # pragma: allowlist secret
    ]
    auth = APIKeyAuthProvider(keys)
    app = FastAPI()

    @app.middleware("http")
    async def authenticate(request: Any, call_next: Any) -> Any:
        request.state.identity = await auth.authenticate(
            AuthRequest(headers=dict(request.headers), path=request.url.path, method=request.method)
        )
        return await call_next(request)

    app.state.auth_provider = auth
    app.state.runtime = SimpleNamespace(
        _credential_service=_service(tmp_path), governance=_Governance()
    )
    _register_oauth_routes(app, OAuthService(store=TokenStore(tmp_path), pending=PendingLogins()))
    return TestClient(app)


@pytest.mark.parametrize(
    ("caller", "credential", "status"),
    [
        ("alice", "team-wiki", 200),  # her own per-user account
        ("alice", "shared-kb", 403),  # a shared account, owned by ops
        ("alice", "fastmail", 403),  # a shared account with no owner yet
        ("root", "shared-kb", 200),
        ("root", "fastmail", 200),
    ],
)
def test_only_an_administrator_sets_a_shared_accounts_secret(
    tmp_path: Path, caller: str, credential: str, status: int
) -> None:
    """A shared account's first stored owner is the one every run uses, so a `run` caller
    setting it would put their key behind everybody's runs."""
    client = _signed_in_client(tmp_path)
    response = client.put(
        f"/api/connect/{credential}/secret",
        json={"secret": SECRET},
        headers={"Authorization": f"Bearer {caller}-key"},
    )
    assert response.status_code == status
    owner = {"team-wiki": "alice", "shared-kb": "ops"}.get(credential, "")
    assert has_token(TokenStore(tmp_path), credential, owner) is (status == 200)


@pytest.mark.parametrize(
    ("caller", "credential", "status"),
    [
        ("alice", "personal-mail", 200),  # her own per-user account
        ("alice", "gmail", 403),  # a shared account
        ("alice", "nothing-declared", 403),
        ("root", "gmail", 200),
    ],
)
def test_signing_in_to_a_shared_account_needs_an_administrator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caller: str, credential: str, status: int
) -> None:
    """The login route is `run` so a person can connect their own account from a chat; a
    shared one stays an administrator's, for the reason a shared secret does."""
    import swarmkit_runtime.server._routes_oauth as routes  # noqa: PLC0415

    async def fake_prepare(*_args: Any, **_kwargs: Any) -> tuple[Any, str]:
        return SimpleNamespace(state="s1"), "https://idp.example/authorize"

    monkeypatch.setattr(routes, "prepare_login", fake_prepare)
    client = _signed_in_client(tmp_path)
    declared = dict(CREDENTIALS)
    declared["personal-mail"] = {
        "source": "oauth",
        "identity": "per-user",
        "config": {"endpoint": "https://mail.example/mcp"},
    }
    client.app.state.runtime.workspace = SimpleNamespace(  # type: ignore[attr-defined]
        raw=SimpleNamespace(credentials=declared)
    )
    response = client.post(
        "/api/oauth/login",
        json={"credential_id": credential},
        headers={"Authorization": f"Bearer {caller}-key"},
    )
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["authorization_url"] == "https://idp.example/authorize"


def test_signing_in_is_run_tier() -> None:
    assert _required_action("POST", "/api/oauth/login") == "run"
    assert _required_action("POST", "/api/oauth/clients") == "admin"


def test_chatting_is_run_tier() -> None:
    """A chat starts a run, as POST /run does; it was admin by falling under /api/ (#1253)."""
    assert _required_action("POST", "/api/ag-ui/run") == "run"
    assert _required_action("POST", "/api/ag-ui/run/attach") == "run"
    assert _required_action("POST", "/run") == "run"
