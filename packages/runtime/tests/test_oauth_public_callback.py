"""The OAuth redirect URI behind a proxy, and who the popup tells (connect-in-chat.md §7).

The redirect URI is where the provider sends a person's authorization code, so it may come only
from `server.public_url` or a trusted proxy's forwarded headers, never from any caller's. The
popup's "done" message goes to the page that started the login, not to `"*"`.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from swarmkit_runtime.oauth import KEY_ENV, PendingLogins, TokenStore
from swarmkit_runtime.server._config import ServerCfg
from swarmkit_runtime.server._public_url import trusted_peer
from swarmkit_runtime.server._routes_oauth import OAuthService, _register_oauth_routes
from test_oauth_routes import ENDPOINT, provider

_REAL_ASYNC_CLIENT = httpx.AsyncClient


def _install_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """Serve's OAuth client reaches the fake provider. It replaces `httpx.AsyncClient` for every
    importer, so a test that loads a workspace (which imports model SDKs) does that without it."""

    def factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(provider)
        return _REAL_ASYNC_CLIENT(*args, **kwargs)

    monkeypatch.setattr("swarmkit_runtime.server._routes_oauth.httpx.AsyncClient", factory)


@pytest.fixture(autouse=True)
def _stub_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_stub(monkeypatch)


def _client(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cfg: ServerCfg | None = None,
    peer: str = "10.1.2.3",
) -> TestClient:
    monkeypatch.delenv(KEY_ENV, raising=False)
    app = FastAPI()
    app.state.server_config = cfg or ServerCfg()
    _register_oauth_routes(app, OAuthService(store=TokenStore(tmp_path), pending=PendingLogins()))
    return TestClient(app, client=(peer, 40000))


def _redirect_uri(client: TestClient, headers: dict[str, str] | None = None) -> str:
    resp = client.post(
        "/api/oauth/login",
        json={"credential_id": "gmail", "endpoint": ENDPOINT},
        headers=headers or {},
    )
    assert resp.status_code == 200, resp.text
    query = parse_qs(urlparse(resp.json()["authorization_url"]).query)
    return str(query["redirect_uri"][0])


FORWARDED = {"x-forwarded-host": "dots.example.com", "x-forwarded-proto": "https"}


def test_without_settings_it_is_serves_own_address(tmp_path: Path, monkeypatch: Any) -> None:
    client = _client(tmp_path, monkeypatch)
    assert _redirect_uri(client) == "http://testserver/auth/mcp/callback"


def test_forwarded_headers_from_an_untrusted_peer_are_ignored(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # Believing them would let any caller choose where a sign-in's code is sent.
    client = _client(tmp_path, monkeypatch, peer="203.0.113.9")
    assert _redirect_uri(client, FORWARDED) == "http://testserver/auth/mcp/callback"


def test_a_trusted_proxy_sets_the_public_address(tmp_path: Path, monkeypatch: Any) -> None:
    cfg = ServerCfg(trusted_proxies=("10.0.0.0/8",))
    client = _client(tmp_path, monkeypatch, cfg)
    assert _redirect_uri(client, FORWARDED) == "https://dots.example.com/auth/mcp/callback"
    # A chain sends "a, b": the first is the one the browser used.
    chained = {"x-forwarded-host": "dots.example.com, internal:8000", "x-forwarded-proto": "https"}
    assert _redirect_uri(client, chained) == "https://dots.example.com/auth/mcp/callback"


@pytest.mark.parametrize(
    "headers",
    [
        {"x-forwarded-host": "evil.example/path", "x-forwarded-proto": "https"},
        {"x-forwarded-host": "dots.example.com", "x-forwarded-proto": "javascript"},
        {"x-forwarded-host": "a b", "x-forwarded-proto": "https"},
    ],
)
def test_a_malformed_forwarded_value_is_ignored(
    tmp_path: Path, monkeypatch: Any, headers: dict[str, str]
) -> None:
    client = _client(tmp_path, monkeypatch, ServerCfg(trusted_proxies=("10.0.0.0/8",)))
    assert _redirect_uri(client, headers) == "http://testserver/auth/mcp/callback"


def test_public_url_wins(tmp_path: Path, monkeypatch: Any) -> None:
    cfg = ServerCfg(public_url="https://chat.example.org", trusted_proxies=("10.0.0.0/8",))
    client = _client(tmp_path, monkeypatch, cfg)
    assert _redirect_uri(client, FORWARDED) == "https://chat.example.org/auth/mcp/callback"


def test_trusted_peer_matches_addresses_and_ranges() -> None:
    assert trusted_peer("127.0.0.1", ["127.0.0.1"])
    assert trusted_peer("172.18.0.4", ["172.16.0.0/12"])
    assert not trusted_peer("172.32.0.4", ["172.16.0.0/12"])
    assert not trusted_peer("testclient", ["0.0.0.0/0"])  # not an address at all
    assert not trusted_peer("10.0.0.1", ["not-a-range"])


def _finish(client: TestClient, headers: dict[str, str]) -> str:
    state = client.post(
        "/api/oauth/login", json={"credential_id": "gmail", "endpoint": ENDPOINT}, headers=headers
    ).json()["state"]
    return client.get("/auth/mcp/callback", params={"state": state, "code": "c"}).text


def test_the_popup_tells_only_the_page_that_started_the_login(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(tmp_path, monkeypatch)
    page = _finish(client, {"origin": "https://dots.example.com"})
    assert 'postMessage({swarmkitOAuth:true}, "https://dots.example.com")' in page
    assert '"*"' not in page


def test_with_no_origin_header_it_tells_serves_own_origin(tmp_path: Path, monkeypatch: Any) -> None:
    client = _client(tmp_path, monkeypatch, ServerCfg(public_url="https://chat.example.org"))
    page = _finish(client, {})
    assert 'postMessage({swarmkitOAuth:true}, "https://chat.example.org")' in page


def test_a_refusal_tells_the_opener_and_an_unknown_callback_tells_nobody(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client = _client(tmp_path, monkeypatch)
    state = client.post(
        "/api/oauth/login",
        json={"credential_id": "gmail", "endpoint": ENDPOINT},
        headers={"origin": "https://dots.example.com"},
    ).json()["state"]
    refused = client.get("/auth/mcp/callback", params={"state": state, "error": "access_denied"})
    assert 'postMessage({swarmkitOAuth:false}, "https://dots.example.com")' in refused.text

    stray = client.get("/auth/mcp/callback", params={"error": "access_denied"})
    assert "postMessage" not in stray.text and "access_denied" in stray.text


def test_trusted_proxies_set_in_workspace_yaml_are_believed(
    tmp_path: Path, monkeypatch: Any
) -> None:
    # #1236: the setting comes from workspace.yaml, where each entry parses as a generated
    # RootModel. Building ServerCfg by hand (as the tests above do) never saw that.
    from swarmkit_runtime._workspace_runtime import WorkspaceRuntime  # noqa: PLC0415
    from swarmkit_runtime.server._config import _parse_server_config  # noqa: PLC0415

    example = Path(__file__).resolve().parents[3] / "examples" / "hello-swarm" / "workspace"
    ws = tmp_path / "workspace"
    shutil.copytree(example, ws, ignore=shutil.ignore_patterns(".swarmkit"))
    manifest = ws / "workspace.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8")
        + "\nserver:\n  trusted_proxies: [10.0.0.0/8, '::1']\n",
        encoding="utf-8",
    )
    monkeypatch.undo()
    cfg = _parse_server_config(WorkspaceRuntime.from_workspace_path(ws).workspace)
    assert cfg.trusted_proxies == ("10.0.0.0/8", "::1")
    _install_stub(monkeypatch)

    client = _client(tmp_path / "tokens", monkeypatch, cfg)
    assert _redirect_uri(client, FORWARDED) == "https://dots.example.com/auth/mcp/callback"
