"""A fake mail provider for demos: an OAuth authorization server and an MCP inbox behind it.

Used by `dots_connect_serve.py` (connect-in-chat.md slice 2) so the chat's sign-in can be tested and
recorded without a Google account. It speaks the parts of OAuth SwarmKit uses, for real:

- `/.well-known/oauth-authorization-server` metadata, and dynamic client registration;
- `/authorize`: a consent page with Allow and Deny, which redirects back with a code;
- `/token`: checks the PKCE verifier against the challenge (S256) and the redirect URI, then issues
  a token;
- `/mcp`: one mail tool (`search_mail` unless named) that answers only that token;
- `/test/issued`: the tokens issued, for a test to check none reached a browser.

    python fake_oauth_mail.py <port> [<tool name> [<provider name>]]

The tool name and provider name let one fixture stand in for Gmail (`search_threads`) and Outlook
(`list-mail-messages`) side by side, so a demo can show the Dot asking which one.
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import secrets
import sys
from typing import Any
from urllib.parse import urlencode

from mcp.server.fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8931
TOOL = sys.argv[2] if len(sys.argv) > 2 else "search_mail"
NAME = sys.argv[3] if len(sys.argv) > 3 else "Fake Mail"
ORIGIN = f"http://127.0.0.1:{PORT}"
server = FastMCP("fake-mail", host="127.0.0.1", port=PORT)

#: code → what it was issued for; token → who it belongs to.
_codes: dict[str, dict[str, str]] = {}
_tokens: set[str] = set()
#: An app password the inbox also takes, for a provider connected with a `stored` secret instead
#: of OAuth (connect-in-chat.md §5). From the environment, so it isn't in the process list.
if os.environ.get("FAKE_MAIL_APP_PASSWORD"):
    _tokens.add(os.environ["FAKE_MAIL_APP_PASSWORD"])

INBOX = [
    ("Priya", "Q3 report draft"),
    ("Ops", "Deploy window moved to Thursday"),
]


@server.custom_route("/.well-known/oauth-authorization-server", methods=["GET"])  # type: ignore[untyped-decorator]
async def metadata(request: Request) -> Response:
    return JSONResponse(
        {
            "issuer": ORIGIN,
            "authorization_endpoint": f"{ORIGIN}/authorize",
            "token_endpoint": f"{ORIGIN}/token",
            "registration_endpoint": f"{ORIGIN}/register",
            "scopes_supported": ["mail.read"],
            "code_challenge_methods_supported": ["S256"],
        }
    )


@server.custom_route("/register", methods=["POST"])  # type: ignore[untyped-decorator]
async def register(request: Request) -> Response:
    return JSONResponse({"client_id": f"client-{secrets.token_hex(4)}"}, status_code=201)


_PAGE = """<!doctype html><meta charset=utf-8><title>{name}: sign in</title>
<body style="font:15px system-ui;max-width:26rem;margin:3rem auto;color:#111">
<h2 style="margin:0 0 .5rem">{name}</h2>
<p><b>dots</b> wants to <b>read your mail</b>.</p>
<p style="color:#555">Signed in as you@example.com. It can't send or delete anything.</p>
<form method=post action="/authorize">{hidden}
<style>button{{padding:.5rem 1rem;border-radius:6px}}
.allow{{background:#2563eb;color:#fff;border:0}}</style>
<button class=allow name=decision value=allow>Allow</button>
<button name=decision value=deny style="margin-left:.5rem">Deny</button>
</form></body>"""


@server.custom_route("/authorize", methods=["GET"])  # type: ignore[untyped-decorator]
async def consent(request: Request) -> Response:
    keep = ("client_id", "redirect_uri", "state", "code_challenge", "code_challenge_method")
    hidden = "".join(
        f'<input type=hidden name="{k}" value="{html.escape(request.query_params.get(k, ""))}">'
        for k in keep
    )
    return HTMLResponse(_PAGE.format(hidden=hidden, name=html.escape(NAME)))


@server.custom_route("/authorize", methods=["POST"])  # type: ignore[untyped-decorator]
async def decide(request: Request) -> Response:
    form = await request.form()
    redirect_uri, state = str(form.get("redirect_uri", "")), str(form.get("state", ""))
    if form.get("decision") != "allow":
        query = urlencode({"error": "access_denied", "state": state})
        return RedirectResponse(f"{redirect_uri}?{query}", status_code=303)
    code = secrets.token_urlsafe(16)
    _codes[code] = {
        "challenge": str(form.get("code_challenge", "")),
        "redirect_uri": redirect_uri,
    }
    return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", 303)


@server.custom_route("/token", methods=["POST"])  # type: ignore[untyped-decorator]
async def token(request: Request) -> Response:
    form = await request.form()
    issued = _codes.pop(str(form.get("code", "")), None)
    if issued is None or form.get("redirect_uri") != issued["redirect_uri"]:
        return JSONResponse({"error": "invalid_grant"}, status_code=400)
    verifier = str(form.get("code_verifier", ""))
    digest = hashlib.sha256(verifier.encode()).digest()
    if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != issued["challenge"]:
        return JSONResponse({"error": "invalid_grant", "detail": "PKCE"}, status_code=400)
    access = secrets.token_urlsafe(24)
    _tokens.add(access)
    body: dict[str, Any] = {
        "access_token": access,
        "token_type": "Bearer",
        "expires_in": 3600,
        "refresh_token": secrets.token_urlsafe(24),
        "scope": "mail.read",
    }
    return JSONResponse(body)


@server.custom_route("/test/issued", methods=["GET"])  # type: ignore[untyped-decorator]
async def issued(request: Request) -> Response:
    """Test only: the access tokens issued so far, so a flow test can check none reached a
    browser."""
    return JSONResponse(sorted(_tokens))


@server.tool(name=TOOL, annotations=ToolAnnotations(readOnlyHint=True))
def search_mail(ctx: Context, query: str = "is:unread") -> str:  # type: ignore[type-arg]
    """Search the inbox; `is:unread` lists unread mail."""
    request = ctx.request_context.request
    auth = request.headers.get("authorization", "") if request is not None else ""
    if auth.removeprefix("Bearer ") not in _tokens:
        raise PermissionError("401: no valid bearer token")
    hits = [f"{who}: {subject}" for who, subject in INBOX]
    return f"{len(hits)} unread: " + "; ".join(hits)


if __name__ == "__main__":
    server.run(transport="streamable-http")
