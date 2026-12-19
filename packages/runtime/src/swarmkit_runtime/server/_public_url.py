"""The address people reach serve at, for links that leave serve and come back.

`design/details/connect-in-chat.md` §7. An OAuth redirect URI is the one place this matters: the
provider sends the person's authorization code to it. Behind a proxy, or an app that forwards the
callback (dots), serve's own `request.base_url` is an internal address, so the URI comes from:

1. `server.public_url`, when set;
2. `X-Forwarded-Host` / `X-Forwarded-Proto`, **only** from a peer in `server.trusted_proxies`;
3. the request's own base URL.

A forwarded header from anyone else is ignored: believing it would let a caller choose where a
sign-in's code is sent.
"""

from __future__ import annotations

import ipaddress
import re

from starlette.requests import Request

from ._config import ServerCfg

_HOST = re.compile(r"^[A-Za-z0-9.\-]+(:[0-9]{1,5})?$|^\[[0-9A-Fa-f:.]+\](:[0-9]{1,5})?$")
_ORIGIN = re.compile(r"^https?://[^/\s?#]+$")


def _cfg(request: Request) -> ServerCfg:
    cfg: ServerCfg | None = getattr(request.app.state, "server_config", None)
    return cfg or ServerCfg()


def trusted_peer(peer: str, proxies: tuple[str, ...] | list[str]) -> bool:
    """Is this peer address one of the trusted proxies (an address or a CIDR range)?"""
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    for entry in proxies:
        try:
            if address in ipaddress.ip_network(entry, strict=False):
                return True
        except ValueError:
            continue
    return False


def _first(value: str) -> str:
    """A proxy chain sends `a, b`: the first is what the person's browser used."""
    return value.split(",", maxsplit=1)[0].strip()


def public_base_url(request: Request) -> str:
    """Scheme and host people reach serve at, with no trailing slash."""
    cfg = _cfg(request)
    if cfg.public_url:
        return cfg.public_url.rstrip("/")
    peer = request.client.host if request.client else ""
    host = _first(request.headers.get("x-forwarded-host", ""))
    if host and trusted_peer(peer, cfg.trusted_proxies) and _HOST.match(host):
        proto = _first(request.headers.get("x-forwarded-proto", "")) or request.url.scheme
        if proto in ("http", "https"):
            return f"{proto}://{host}"
    return str(request.base_url).rstrip("/")


def opener_origin(request: Request, base_url: str) -> str:
    """The origin of the page that started a login: its `Origin` header, else serve's own public
    origin. The popup posts its result there and nowhere else."""
    origin = request.headers.get("origin", "").strip()
    if _ORIGIN.match(origin):
        return origin
    match = re.match(r"^(https?://[^/]+)", base_url)
    return match.group(1) if match else ""


__all__ = ["opener_origin", "public_base_url", "trusted_peer"]
