"""The browser login flow for remote MCP servers.

`design/details/mcp-oauth.md` — the portal flow, steps 2 to 5. The person clicks Connect, is sent
to the provider, comes back with a code, and the runtime exchanges it for tokens it stores
encrypted and per-owner.

**What this deliberately does not expose.** No route here returns a token. `GET /api/oauth/…`
answers with metadata — provider, owner, expiry, scopes, whether a refresh token exists — because
a token readable over HTTP is a token exfiltratable by anything that can read as its owner.
"""

from __future__ import annotations

import html
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

from swarmkit_runtime.credentials._service import PER_USER, identity_of
from swarmkit_runtime.oauth import (
    PendingLogin,
    PendingLogins,
    TokenStore,
    authorization_url,
    discover_metadata,
    exchange_code,
    generate_verifier,
    register_client,
)
from swarmkit_runtime.oauth._client_store import CLIENT_TYPES, ClientStore
from swarmkit_runtime.server._public_url import opener_origin, public_base_url

logger = logging.getLogger("swarmkit.oauth")

CALLBACK_PATH = "/auth/mcp/callback"


@dataclass
class OAuthService:
    """Login state for one serve process."""

    store: TokenStore
    pending: PendingLogins
    clients: ClientStore | None = None


def _owner_of(request: Request) -> str:
    """Whose token this will be.

    Unauthenticated serve yields the none-provider's default identity, which is the
    single-operator case. The owner is recorded either way, so turning auth on later does not
    silently merge one person's grants into a shared pool — the rows stay distinguishable, and a
    token obtained before auth was enabled keeps the owner it was obtained under.
    """
    identity = getattr(request.state, "identity", None)
    return str(getattr(identity, "client_id", "") or "local")


async def _may_change_shared(request: Request) -> bool:
    """Whether the caller may set a `global` (shared) account: an administrator only.

    Storing a secret, or signing in, for your own `per-user` account is `run` work: the owner is
    you. A shared account is everyone's, and its first stored owner becomes the one every run
    uses (`_sole_owner`), so letting any `run` caller set it would let one person put their
    account, or a key of their choosing, behind everybody's runs.
    """
    auth = getattr(request.app.state, "auth_provider", None)
    identity = getattr(request.state, "identity", None)
    if auth is None or identity is None:
        return True
    return bool(await auth.authorize(identity, "serve", "admin"))


def _declared_credentials(request: Request) -> dict[str, Any]:
    """The workspace's `credentials` block, or empty when no workspace is loaded."""
    runtime = getattr(request.app.state, "runtime", None)
    workspace = getattr(runtime, "workspace", None)
    raw = getattr(getattr(workspace, "raw", None), "credentials", None) or {}
    if not hasattr(raw, "items"):
        return {}
    return {str(key): _as_mapping(value) for key, value in dict(raw).items()}


def _used_by_index(request: Request) -> dict[str, list[dict[str, str]]]:
    """``{credential_id: [{id, name}, …]}`` — skills in the loaded workspace that require each
    credential (design/details/skill-requires-credentials.md).

    Returns an empty mapping when no workspace is loaded or the registry cannot be read; the
    route still works, each row's `used_by` just reads as `[]`.
    """
    from pathlib import Path  # noqa: PLC0415

    from swarmkit_runtime.skills._registry import workspace_skills  # noqa: PLC0415

    workspace_path = getattr(request.app.state, "workspace_path", None)
    if not isinstance(workspace_path, Path):
        return {}
    try:
        skills = workspace_skills(workspace_path)
    except Exception as exc:
        logger.debug("used_by index: workspace_skills failed (%s): %s", type(exc).__name__, exc)
        return {}
    index: dict[str, list[dict[str, str]]] = {}
    for skill in skills:
        for cred in skill.requires_credentials:
            index.setdefault(cred, []).append({"id": skill.id, "name": skill.name})
    for rows in index.values():
        rows.sort(key=lambda r: r["id"])
    return index


def _as_mapping(entry: Any) -> dict[str, Any]:
    """A credential entry as a plain dict.

    The resolved workspace holds these as generated pydantic models, not dicts — reading them as
    mappings silently yields nothing, which renders every connection as an unconfigured `global`
    one. Enum members (`identity`) are flattened to their values so the JSON says `per-user`
    rather than a Python repr.
    """
    if hasattr(entry, "model_dump"):
        data = dict(entry.model_dump(mode="json"))
    elif hasattr(entry, "keys"):
        data = dict(entry)
    else:
        return {}
    identity = data.get("identity")
    if identity is not None:
        data["identity"] = getattr(identity, "value", identity)
    return data


def _close_window(message: str, *, ok: bool, opener_origin: str = "") -> HTMLResponse:
    """The callback lands in a popup. Say what happened, then close.

    A bare JSON body here would leave the person staring at `{"saved": true}` in a window they have
    to dismiss themselves, unsure whether the page behind them knows.

    ``message`` is escaped: callers pass text from the callback's query string (the provider's
    `error_description`) and from exception messages, and this page is served on the portal's
    origin (#1233).
    """
    message = html.escape(message)
    # Told only to the page that started the login (connect-in-chat.md §7). A callback that can't
    # be matched to a login tells nobody: the window still says what happened.
    notify = (
        f"if (window.opener) {{ window.opener.postMessage({{swarmkitOAuth:{str(ok).lower()}}}, "
        f"{json.dumps(opener_origin)}); }}"
        if opener_origin
        else ""
    )
    colour = "#16a34a" if ok else "#dc2626"
    return HTMLResponse(
        f"""<!doctype html><meta charset=utf-8>
<title>SwarmKit</title>
<body style="font:14px system-ui;padding:2rem;color:{colour}">
<p>{message}</p>
<p style="color:#666">You can close this window.</p>
<script>
  {notify}
  setTimeout(() => window.close(), {1200 if ok else 6000});
</script>
</body>""",
        status_code=200 if ok else 400,
    )


async def prepare_login(
    body: dict[str, Any],
    redirect_uri: str,
    owner: str,
    *,
    clients: ClientStore | None = None,
    opener_origin: str = "",
) -> tuple[PendingLogin, str]:
    """Discover, register if needed, and build the authorization URL.

    Separate from the route so the discovery-and-registration path is testable without an app,
    which is where the fiddly parts are.

    Resolution order for the OAuth client identity:
      1. Body-supplied `client_id` wins (explicit over implicit). Logged at INFO so operators
         can spot drift from a persistent registration.
      2. Dynamic client registration via the provider's metadata.
      3. A persistent client registered via `POST /api/oauth/clients` (if the client store is
         bound). Carries a `client_secret` through to the token exchange when present.
    """
    credential_id = str(body.get("credential_id", "")).strip()
    endpoint = str(body.get("endpoint", "")).strip()
    if not credential_id or not endpoint:
        raise HTTPException(400, "credential_id and endpoint are required")

    client_secret: str | None = None
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        try:
            metadata = await discover_metadata(endpoint, client=client)
        except LookupError as exc:
            raise HTTPException(400, str(exc)) from exc

        client_id = str(body.get("client_id", "")).strip()
        # Issuer-keyed lookup (design/details/oauth-persistent-clients.md "Update: issuer-keyed").
        # One GCP OAuth client can serve every Google API in the workspace instead of needing
        # one row per MCP endpoint. The authorization-server URL comes straight from the
        # discovery metadata we already have in hand.
        issuer = str(metadata.get("issuer", "")).strip() or endpoint
        stored = clients.get(issuer) if clients else None
        if client_id and stored:
            logger.info(
                "OAuth login for %s (issuer %s): body client_id overrides persistent registration",
                endpoint,
                issuer,
            )
        if not client_id:
            try:
                client_id = await register_client(
                    metadata, redirect_uri=redirect_uri, client=client
                )
            except PermissionError as exc:
                if not stored:
                    raise HTTPException(400, str(exc)) from exc
        if not client_id and stored:
            client_id = stored.client_id
            client_secret = stored.client_secret
        if not client_id:
            raise HTTPException(
                400,
                "This provider does not support dynamic client registration. Register the "
                "OAuth client via POST /api/oauth/clients, or pass client_id in the login body.",
            )

    verifier = generate_verifier()
    login = PendingLogin(
        state=generate_verifier()[:32],
        verifier=verifier,
        credential_id=credential_id,
        endpoint=endpoint,
        owner=owner,
        redirect_uri=redirect_uri,
        opener_origin=opener_origin,
        metadata={
            **metadata,
            "client_id": client_id,
            # Kept in memory on the PendingLogin only; dropped once the window closes or the
            # callback consumes it. The authoritative home is the ClientStore.
            "client_secret": client_secret or "",
        },
    )
    scopes = body.get("scopes") or metadata.get("scopes_supported") or []
    url = authorization_url(
        metadata,
        client_id=client_id,
        redirect_uri=redirect_uri,
        state=login.state,
        verifier=verifier,
        scopes=[str(x) for x in scopes],
        # RFC 8707: without it a provider may issue a token valid for more than this one server.
        resource=endpoint,
    )
    return login, url


def _register_oauth_routes(app: FastAPI, service: OAuthService) -> None:  # noqa: PLR0915
    @app.get("/api/oauth/credentials")
    async def list_credentials() -> dict[str, Any]:
        """Stored tokens, as metadata. Never bytes."""
        return {
            "credentials": [
                {
                    "credential_id": m.credential_id,
                    "owner": m.owner,
                    "provider": m.provider,
                    "endpoint": m.endpoint,
                    "scopes": m.scopes,
                    "expires_at": m.expires_at,
                    "seconds_remaining": m.seconds_remaining,
                    "expired": m.expired,
                    "has_refresh_token": m.has_refresh_token,
                    "refreshed_at": m.refreshed_at,
                }
                for m in service.store.list_metadata()
            ]
        }

    @app.get("/api/oauth/my-credentials")
    async def my_credentials(request: Request) -> dict[str, Any]:
        """What *this caller* has connected — and nothing about anybody else.

        A deliberately separate route from ``/api/oauth/credentials`` rather than that listing
        filtered for non-admins. The operator inventory answers "who has connected what", which in
        a multi-user deployment is a roster: in some organisations more sensitive than any single
        connection. Filtering it in the browser would not help — the data is disclosed the moment
        it is serialised, and `view-source` is the whole exploit.

        **This handler takes no owner parameter.** The owner comes from the authenticated identity,
        there is no argument to tamper with, and no query it can express that names anyone else —
        not *permitted* to read another owner's rows, structurally unable to ask. A query string
        that tries is ignored, because nothing reads one.

        Declared connections are listed whether or not the caller has connected them, so the page
        can show what the agent will use as them. A `global` connection carries no personal state:
        its token belongs to whoever the operator designated, so `connected` is null rather than a
        misleading false. See design/details/per-caller-credential-delegation.md.
        """
        owner = _owner_of(request)
        declared = _declared_credentials(request)
        mine = {m.credential_id: m for m in service.store.list_metadata() if m.owner == owner}
        used_by_index = _used_by_index(request)

        rows: list[dict[str, Any]] = []
        for credential_id, entry in sorted(declared.items()):
            config = entry.get("config") or {}
            identity = str(entry.get("identity") or "global")
            token = mine.get(credential_id) if identity == "per-user" else None
            rows.append(
                {
                    "credential_id": credential_id,
                    # What a person calls it ("Outlook"), when the workspace names it.
                    "label": str(entry.get("label") or "") or None,
                    "source": str(entry.get("source", "")),
                    "identity": identity,
                    "endpoint": config.get("endpoint"),
                    # null for a global connection: it is not this person's to connect.
                    "connected": (token is not None) if identity == "per-user" else None,
                    "scopes": token.scopes if token else [],
                    "expires_at": token.expires_at if token else None,
                    "seconds_remaining": token.seconds_remaining if token else None,
                    "expired": token.expired if token else None,
                    # Skills that need this credential — see
                    # design/details/skill-requires-credentials.md. Powers the
                    # "Used by N skills" chip + the disconnect warning.
                    "used_by": used_by_index.get(credential_id, []),
                }
            )
        return {"owner": owner, "credentials": rows}

    @app.post("/api/oauth/login")
    async def start_login(request: Request) -> dict[str, Any]:
        """Begin a login. Returns the URL the portal should open in a popup."""
        body = await request.json()
        credential_id = str(body.get("credential_id", "")).strip() if isinstance(body, dict) else ""
        declared = _declared_credentials(request).get(credential_id)
        if (declared is None or identity_of(dict(declared)) != PER_USER) and not (
            await _may_change_shared(request)
        ):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"{credential_id!r} is a shared account (or not declared); only an "
                    "administrator can sign in to it"
                ),
            )
        # The redirect URI is derived from the request rather than configured: it must match
        # byte-for-byte what the provider was told at registration, and a hand-set value that
        # drifts from the actual origin fails at the redirect with a provider-side error nobody
        # can read.
        # The redirect URI is the address people reach serve at, not its internal one: behind a
        # proxy or an app that forwards the callback, that comes from `server.public_url` or a
        # trusted proxy's forwarded headers, never from an untrusted caller's (_public_url.py).
        base = public_base_url(request)
        redirect_uri = base + CALLBACK_PATH
        login, url = await prepare_login(
            body,
            redirect_uri,
            _owner_of(request),
            clients=service.clients,
            opener_origin=opener_origin(request, base),
        )
        service.pending.add(login)
        return {"authorization_url": url, "state": login.state}

    @app.get(CALLBACK_PATH)
    async def callback(request: Request) -> Any:
        """Where the provider sends the person back."""
        params = request.query_params
        if error := params.get("error"):
            detail = params.get("error_description") or error
            refused = service.pending.take(params.get("state", ""))
            origin = refused.opener_origin if refused is not None else ""
            return _close_window(f"The provider refused: {detail}", ok=False, opener_origin=origin)

        state = params.get("state", "")
        code = params.get("code", "")
        login = service.pending.take(state)
        if login is None:
            # Unknown, replayed, or expired. All three are the same answer: this callback does not
            # belong to a login we started.
            return _close_window(
                "This login could not be matched to a request from this session. Start again.",
                ok=False,
            )
        if not code:
            return _close_window(
                "The provider returned no authorization code.",
                ok=False,
                opener_origin=login.opener_origin,
            )

        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            try:
                tokens = await exchange_code(
                    login.metadata,
                    code=code,
                    verifier=login.verifier,
                    client_id=str(login.metadata.get("client_id", "")),
                    client_secret=str(login.metadata.get("client_secret", "")) or None,
                    redirect_uri=login.redirect_uri,
                    client=client,
                )
            except PermissionError as exc:
                logger.warning("OAuth exchange failed for %s: %s", login.credential_id, exc)
                return _close_window(
                    f"Token exchange failed: {exc}", ok=False, opener_origin=login.opener_origin
                )

        service.store.save(
            credential_id=login.credential_id,
            owner=login.owner,
            provider=str(login.metadata.get("issuer", "")) or login.endpoint,
            endpoint=login.endpoint,
            token_response=tokens,
            metadata={
                "client_id": login.metadata.get("client_id", ""),
                "token_endpoint": login.metadata.get("token_endpoint", ""),
                "revocation_endpoint": login.metadata.get("revocation_endpoint", ""),
            },
        )
        logger.info("OAuth credential %r stored for %s", login.credential_id, login.owner)
        return _close_window(
            f"Connected {login.credential_id}.", ok=True, opener_origin=login.opener_origin
        )

    @app.delete("/api/oauth/credentials/{credential_id}")
    async def delete_credential(credential_id: str, request: Request) -> dict[str, Any]:
        """Forget a token, and revoke it upstream where the provider supports revocation."""
        async with httpx.AsyncClient(timeout=10.0) as client:
            return await service.store.delete(credential_id, _owner_of(request), client=client)

    @app.put("/api/connect/{credential_id}/secret")
    async def store_secret(credential_id: str, request: Request) -> dict[str, Any]:
        """Keep a secret a person entered for a `stored` credential (connect-in-chat.md §5).

        The chat's secret card posts here, never to the run, so the value never reaches a
        message, the model or the run's input. It is encrypted at rest, audited without its
        value, and returned by nothing.
        """
        from swarmkit_runtime.credentials import CredentialError  # noqa: PLC0415
        from swarmkit_runtime.governance import AuditEvent  # noqa: PLC0415

        runtime = getattr(request.app.state, "runtime", None)
        credentials = getattr(runtime, "_credential_service", None)
        if credentials is None:
            raise HTTPException(status_code=503, detail="no workspace is loaded")
        try:
            body = await request.json()
        except ValueError:
            body = None
        secret = body.get("secret") if isinstance(body, dict) else None
        if not isinstance(secret, str):
            raise HTTPException(status_code=422, detail='send {"secret": "…"}')
        requester = _owner_of(request)
        try:
            entry = credentials.entry(credential_id)
        except CredentialError as exc:
            raise HTTPException(status_code=404, detail=f"no credential {credential_id!r}") from exc
        if identity_of(entry) != PER_USER and not await _may_change_shared(request):
            raise HTTPException(
                status_code=403,
                detail=f"{credential_id!r} is a shared account; only an administrator can set it",
            )
        try:
            owner = credentials.store_secret(credential_id, secret, requester=requester)
        except CredentialError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        governance = getattr(runtime, "governance", None)
        if governance is not None:
            await governance.record_event(
                AuditEvent(
                    event_type="credential.secret_stored",
                    agent_id=requester,
                    timestamp=datetime.now(tz=UTC),
                    payload={"credential": credential_id, "owner": owner, "identity": requester},
                )
            )
        logger.info("secret for credential %r stored for %s", credential_id, owner)
        return {"credential": credential_id, "connected": True}

    @app.get("/api/oauth/clients")
    async def list_oauth_clients() -> dict[str, Any]:
        """Registered OAuth clients, scrubbed of secrets.

        See design/details/oauth-persistent-clients.md.
        """
        if service.clients is None:
            return {"clients": []}
        return {
            "clients": [
                {
                    "issuer": c.issuer,
                    "client_id": c.client_id,
                    "client_type": c.client_type,
                    "display_name": c.display_name,
                    "scopes": c.scopes,
                    "created_at": c.created_at,
                }
                for c in service.clients.list_display()
            ]
        }

    @app.post("/api/oauth/clients")
    async def register_oauth_client(request: Request) -> dict[str, Any]:
        """Register an OAuth client the runtime will use to drive logins against a provider that
        does not support dynamic client registration.

        The body carries EITHER ``issuer`` (the authorization-server URL — the honest grain)
        OR ``endpoint`` (an MCP server URL, from which the runtime discovers the issuer).
        Operators who paste a GCP OAuth client with the Gmail MCP URL get the issuer resolved
        to ``https://accounts.google.com`` automatically, so the same registration serves
        every Google API in the workspace.
        """
        if service.clients is None:
            raise HTTPException(503, "persistent OAuth clients disabled (no workspace path)")
        body = await request.json()
        issuer = str(body.get("issuer", "")).strip()
        endpoint = str(body.get("endpoint", "")).strip()
        client_id = str(body.get("client_id", "")).strip()
        client_type = str(body.get("client_type", "")).strip() or "desktop"
        secret = body.get("client_secret")
        scopes = body.get("scopes") or []
        if not client_id:
            raise HTTPException(400, "client_id is required")
        if not issuer and not endpoint:
            raise HTTPException(400, "issuer or endpoint is required")
        if client_type not in CLIENT_TYPES:
            raise HTTPException(400, f"client_type must be one of {CLIENT_TYPES}")
        if not issuer:
            async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
                try:
                    metadata = await discover_metadata(endpoint, client=client)
                except LookupError as exc:
                    raise HTTPException(
                        400,
                        f"cannot discover issuer from endpoint {endpoint}: {exc}",
                    ) from exc
            issuer = str(metadata.get("issuer", "")).strip()
            if not issuer:
                raise HTTPException(
                    400,
                    f"endpoint {endpoint} discovered no issuer; pass issuer explicitly",
                )
        display_name = str(body.get("display_name", "")).strip() or issuer
        display = service.clients.save(
            issuer=issuer,
            client_id=client_id,
            client_secret=str(secret) if secret else None,
            client_type=client_type,
            display_name=display_name,
            scopes=[str(s) for s in scopes],
        )
        return {
            "issuer": display.issuer,
            "client_id": display.client_id,
            "client_type": display.client_type,
            "display_name": display.display_name,
            "scopes": display.scopes,
            "created_at": display.created_at,
        }

    @app.delete("/api/oauth/clients")
    async def delete_oauth_client(issuer: str) -> dict[str, Any]:
        """Forget a registered OAuth client. Takes the issuer as a query parameter."""
        if service.clients is None:
            raise HTTPException(503, "persistent OAuth clients disabled (no workspace path)")
        deleted = service.clients.delete(issuer)
        return {"deleted": deleted}

    @app.get("/auth/mcp/probe")
    async def probe(endpoint: str) -> dict[str, Any]:
        """Does this server speak OAuth, and where? Step 2 of the portal flow.

        Separate from starting a login so the page can tell someone *before* a popup opens that a
        server needs a client_id it cannot get by itself.
        """
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
            try:
                metadata = await discover_metadata(endpoint, client=client)
            except LookupError as exc:
                return {"supported": False, "detail": str(exc)}
        return {
            "supported": True,
            "issuer": metadata.get("issuer", ""),
            "authorization_endpoint": metadata.get("authorization_endpoint", ""),
            "scopes_supported": metadata.get("scopes_supported", []),
            "supports_registration": bool(metadata.get("registration_endpoint")),
        }
