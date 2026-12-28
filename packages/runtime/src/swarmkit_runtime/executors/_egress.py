"""Enforced egress for the container sandbox (executor-container-sandbox.md, task #14).

``network: deny`` is trivial — ``--network none``, no route out. ``network: allowlist`` is the piece
worth building: the harness must reach *only* the named hosts (its model API, an HTTP MCP server)
and nothing else. Docker has no per-host egress ACL, so we stand up the standard shape:

  - an **internal** docker network (``--internal``: no internet route) the harness attaches to;
  - a small **forward proxy** (tinyproxy) on that internal network *and* a normal network, so it is
    the only path out — configured to allow only the ``allow`` hosts (default-deny);
  - ``HTTPS_PROXY`` / ``HTTP_PROXY`` / ``NO_PROXY`` injected into the harness so a well-behaved
    client routes through it, while the missing default route means a client that ignores the proxy
    simply can't reach anything.

``network: internet`` (desktops only, agent-designed-desktops.md §3) is the same shape with a
different filter: **squid** instead of tinyproxy, admitting any host *except* private, loopback,
link-local (cloud metadata included), CGNAT, multicast and reserved addresses, on ports 80 and 443.
The check is on the *resolved* address, so a public name that resolves to a private one is
refused too; squid resolves and connects itself, from the same lookup.

Consistent with the rest of the feature, **SwarmKit publishes no proxy image**: the proxy is an
inline Dockerfile built locally, once, content-addressed + cached (same idea as build-in-sandbox).
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import shutil
import tempfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ._protocol import ExecutorError

_PROXY_PORT = 8888
# The proxy image is data, not a published artifact: a minimal alpine + tinyproxy, built locally.
_PROXY_DOCKERFILE = "FROM alpine:3.20\nRUN apk add --no-cache tinyproxy\n"
_PROXY_IMAGE_PREFIX = "swarmkit-egress-proxy"
_INTERNET_DOCKERFILE = "FROM alpine:3.20\nRUN apk add --no-cache squid\n"
_INTERNET_IMAGE_PREFIX = "swarmkit-egress-internet"

# Never reachable under `network: internet`: everything that isn't the public internet. IPv4
# this-network, private (RFC 1918), CGNAT, loopback, link-local (169.254.169.254, the cloud
# metadata address, is in it), IETF protocol assignments, benchmarking, multicast and reserved;
# IPv6 unspecified, loopback, unique-local, link-local and multicast.
PRIVATE_RANGES: tuple[str, ...] = (
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "224.0.0.0/4",
    "240.0.0.0/4",
    "::/128",
    "::1",
    "fc00::/7",
    "fe80::/10",
    "ff00::/8",
)


@dataclass(frozen=True)
class EgressWiring:
    """What the egress layer contributes to the harness launch: extra ``docker run`` args (network),
    inline env (proxy vars), and the container/network names to tear down."""

    network_args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)


async def _run(runtime: str, *args: str, stdin: str | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        runtime,
        *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate(stdin.encode() if stdin is not None else None)
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


def _proxy_image_tag() -> str:
    digest = hashlib.sha256(_PROXY_DOCKERFILE.encode()).hexdigest()[:12]
    return f"{_PROXY_IMAGE_PREFIX}:{digest}"


def _tinyproxy_conf(allow: Sequence[str]) -> str:
    """tinyproxy config: default-deny, allow only the listed hosts (exact match), permit HTTPS
    CONNECT. The ``allow`` hosts become anchored regexes in the filter file."""
    return (
        f"Port {_PROXY_PORT}\n"
        "Listen 0.0.0.0\n"
        "Timeout 600\n"
        "Allow 0.0.0.0/0\n"  # who may connect *to* the proxy (the harness); egress filtered below
        "FilterDefaultDeny Yes\n"
        "FilterExtended On\n"
        'Filter "/etc/tinyproxy/filter"\n'
        "ConnectPort 443\n"
        "ConnectPort 563\n"
    )


def _filter_file(allow: Sequence[str]) -> str:
    """One anchored regex per allowed host — default-deny means everything else is refused."""
    return "".join(f"^{re.escape(host)}$\n" for host in allow)


def _squid_conf() -> str:
    """squid config for ``network: internet``: any public host on 80/443, nothing private. Logs go
    to files inside the container (squid drops root before opening them, and can't open the
    container's stdout as its own user)."""
    return (
        f"http_port {_PROXY_PORT}\n"
        f"acl to_private dst {' '.join(PRIVATE_RANGES)}\n"
        "acl web_ports port 80 443\n"
        "acl tls_port port 443\n"
        "acl CONNECT method CONNECT\n"
        "http_access deny !web_ports\n"
        "http_access deny CONNECT !tls_port\n"
        "http_access deny to_private\n"
        "http_access allow all\n"
        "cache deny all\n"
        "access_log stdio:/tmp/access.log\n"
        "cache_log /tmp/cache.log\n"
        "pid_filename none\n"
        "coredump_dir /tmp\n"
    )


def _internet_image_tag() -> str:
    digest = hashlib.sha256(_INTERNET_DOCKERFILE.encode()).hexdigest()[:12]
    return f"{_INTERNET_IMAGE_PREFIX}:{digest}"


async def _ensure_proxy_image(runtime: str, *, internet: bool = False) -> str:
    """Build the proxy image once (content-addressed); reuse if the tag already exists."""
    tag = _internet_image_tag() if internet else _proxy_image_tag()
    dockerfile = _INTERNET_DOCKERFILE if internet else _PROXY_DOCKERFILE
    code, _out, _err = await _run(runtime, "image", "inspect", tag)
    if code == 0:
        return tag
    code, _out, err = await _run(runtime, "build", "-t", tag, "-", stdin=dockerfile)
    if code != 0:
        raise ExecutorError(f"failed to build the egress proxy image {tag}: {err.strip()}")
    return tag


@asynccontextmanager
async def egress_for(
    runtime: str,
    network: str,
    allow: Sequence[str],
    run_id: str,
    *,
    ttl_seconds: int | None = None,
) -> AsyncIterator[EgressWiring]:
    """Provision the egress wiring for one harness run and tear it down on exit.

    - ``deny`` → ``--network none`` (no provisioning, nothing to clean up).
    - ``allowlist`` → an internal network + a filtered forward proxy; yields the network arg + the
      ``*_PROXY`` env the harness needs. Torn down (proxy container + network + temp conf) on exit.
    - ``internet`` → the same, with squid admitting any public host and no private one.

    ``ttl_seconds`` bounds the proxy without relying on this process: it runs under ``timeout`` and
    with ``--rm``, so it stops and is removed when the time passes even if the caller was killed
    (disposable desktops, #1159). Executors don't pass it, and are unchanged.
    """
    if network not in ("allowlist", "internet"):
        yield EgressWiring(network_args=("--network", "none"))
        return
    internet = network == "internet"

    net = f"swarmkit-sbx-{run_id[:12]}"
    proxy = f"swarmkit-proxy-{run_id[:12]}"
    conf_dir = Path(tempfile.mkdtemp(prefix="swarmkit-egress-"))
    try:
        if internet:
            (conf_dir / "squid.conf").write_text(_squid_conf(), encoding="utf-8")
            command: tuple[str, ...] = ("squid", "-N", "-f", "/etc/swarmkit-egress/squid.conf")
        else:
            (conf_dir / "tinyproxy.conf").write_text(_tinyproxy_conf(allow), encoding="utf-8")
            (conf_dir / "filter").write_text(_filter_file(allow), encoding="utf-8")
            command = ("tinyproxy", "-d", "-c", "/etc/tinyproxy/tinyproxy.conf")
        image = await _ensure_proxy_image(runtime, internet=internet)

        code, _out, err = await _run(runtime, "network", "create", "--internal", net)
        if code != 0:
            raise ExecutorError(f"failed to create egress network {net}: {err.strip()}")
        bounded = ("--rm",) if ttl_seconds else ()
        if ttl_seconds:
            command = ("timeout", str(ttl_seconds), *command)
        # The config is copied in, not bind-mounted: a bind mount names a path on the machine the
        # daemon runs on, which isn't serve's when serve runs in a container and drives the host's
        # Docker through its socket (#1277). Created, filled, then started.
        code, _out, err = await _run(
            runtime, "create", *bounded, "--name", proxy, "--network", net, image, *command
        )
        if code != 0:
            raise ExecutorError(f"failed to create egress proxy {proxy}: {err.strip()}")
        target = "/etc/swarmkit-egress" if internet else "/etc/tinyproxy"
        code, _out, err = await _run(runtime, "cp", f"{conf_dir}/.", f"{proxy}:{target}")
        if code != 0:
            raise ExecutorError(f"failed to configure egress proxy {proxy}: {err.strip()}")
        code, _out, err = await _run(runtime, "start", proxy)
        if code != 0:
            raise ExecutorError(f"failed to start egress proxy {proxy}: {err.strip()}")
        # Give the proxy a route to the internet (it is dual-homed: internal net + default bridge).
        code, _out, err = await _run(runtime, "network", "connect", "bridge", proxy)
        if code != 0:
            raise ExecutorError(f"failed to connect egress proxy to bridge: {err.strip()}")

        proxy_url = f"http://{proxy}:{_PROXY_PORT}"
        yield EgressWiring(
            network_args=("--network", net),
            env={
                "HTTPS_PROXY": proxy_url,
                "HTTP_PROXY": proxy_url,
                "https_proxy": proxy_url,
                "http_proxy": proxy_url,
                "NO_PROXY": "localhost,127.0.0.1",
                "no_proxy": "localhost,127.0.0.1",
            },
        )
    finally:
        await _run(runtime, "rm", "-f", proxy)
        await _run(runtime, "network", "rm", net)
        shutil.rmtree(conf_dir, ignore_errors=True)


__all__ = ["PRIVATE_RANGES", "EgressWiring", "egress_for"]
