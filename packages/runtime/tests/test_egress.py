"""Enforced egress for the container sandbox (executor-container-sandbox.md, task #14).

Unit-covers the proxy config/filter generation and the deny/allowlist wiring with no runtime; a
gated real-docker e2e proves `deny` blocks all egress and `allowlist` permits only listed hosts.
"""

from __future__ import annotations

import asyncio
import os
import shutil

import pytest
from swarmkit_runtime.executors import _egress as E
from swarmkit_runtime.executors._egress import EgressWiring, egress_for

# --- config generation --------------------------------------------------------------------------


def test_filter_file_anchors_each_allowed_host() -> None:
    f = E._filter_file(["api.anthropic.com", "example.org"])
    assert f == "^api\\.anthropic\\.com$\n^example\\.org$\n"  # dots escaped, anchored


def test_conf_is_default_deny_with_connect() -> None:
    conf = E._tinyproxy_conf(["api.anthropic.com"])
    assert "FilterDefaultDeny Yes" in conf  # everything not listed is refused
    assert 'Filter "/etc/tinyproxy/filter"' in conf
    assert "ConnectPort 443" in conf  # HTTPS CONNECT permitted


def test_proxy_image_tag_is_content_addressed() -> None:
    assert E._proxy_image_tag() == E._proxy_image_tag()  # stable
    assert E._proxy_image_tag().startswith("swarmkit-egress-proxy:")


# --- deny wiring (no runtime) -------------------------------------------------------------------


@pytest.mark.asyncio
async def test_deny_yields_network_none_without_provisioning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    called = []

    async def _boom(*a: object, **k: object) -> tuple[int, str, str]:
        called.append(a)
        return (0, "", "")

    monkeypatch.setattr(E, "_run", _boom)
    async with egress_for("docker", "deny", (), "run123") as wiring:
        assert wiring == EgressWiring(network_args=("--network", "none"))
    assert called == []  # deny provisions nothing


# --- allowlist wiring (fake runtime — assert the orchestration, not real docker) ----------------


@pytest.mark.asyncio
async def test_allowlist_provisions_proxy_and_yields_proxy_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[object, ...]] = []

    async def _fake_run(runtime: str, *args: str, stdin: str | None = None) -> tuple[int, str, str]:
        calls.append((runtime, *args))
        if args[:2] == ("image", "inspect"):
            return (1, "", "no such image")  # force a build
        return (0, "", "")

    monkeypatch.setattr(E, "_run", _fake_run)

    async with egress_for("docker", "allowlist", ["api.anthropic.com"], "abcdef012345") as wiring:
        assert wiring.network_args == ("--network", "swarmkit-sbx-abcdef012345")
        assert wiring.env["HTTPS_PROXY"] == "http://swarmkit-proxy-abcdef012345:8888"
        assert wiring.env["NO_PROXY"] == "localhost,127.0.0.1"

    flat = [" ".join(str(x) for x in c) for c in calls]
    assert any("build -t swarmkit-egress-proxy" in c for c in flat)  # built the proxy image
    assert any("network create --internal swarmkit-sbx-abcdef012345" in c for c in flat)
    created = next(c for c in flat if "create --name swarmkit-proxy-abcdef012345" in c)
    copied = next(c for c in flat if c.startswith("docker cp "))
    started = flat.index("docker start swarmkit-proxy-abcdef012345")
    assert flat.index(created) < flat.index(copied) < started  # filled before it starts
    assert copied.endswith(" swarmkit-proxy-abcdef012345:/etc/tinyproxy")
    assert not any(" -v " in c for c in flat)  # no bind mount: serve may be in a container (#1277)
    assert any("network connect bridge swarmkit-proxy-abcdef012345" in c for c in flat)
    # torn down on exit
    assert any("rm -f swarmkit-proxy-abcdef012345" in c for c in flat)
    assert any("network rm swarmkit-sbx-abcdef012345" in c for c in flat)


@pytest.mark.asyncio
async def test_allowlist_reuses_existing_proxy_image(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    async def _fake_run(runtime: str, *args: str, stdin: str | None = None) -> tuple[int, str, str]:
        calls.append(" ".join(args))
        return (0, "", "")  # image inspect succeeds → no build

    monkeypatch.setattr(E, "_run", _fake_run)
    async with egress_for("docker", "allowlist", ["h"], "runid0000000"):
        pass
    assert not any(c.startswith("build ") for c in calls)  # cached image reused


# --- gated real-docker e2e: deny blocks, allowlist permits only listed hosts ---------------------

_E2E = os.environ.get("SWARMKIT_E2E") == "1"


@pytest.mark.asyncio
async def test_e2e_deny_blocks_egress() -> None:
    if not _E2E or shutil.which("docker") is None:
        pytest.skip("set SWARMKIT_E2E=1 with docker on PATH to run the real egress e2e")
    async with egress_for("docker", "deny", (), "e2edeny00000") as wiring:
        # --network none: even a raw TCP dial to a public IP must fail.
        argv = [
            "docker",
            "run",
            "--rm",
            *wiring.network_args,
            "alpine:latest",
            "sh",
            "-c",
            "wget -T 5 -q -O- http://1.1.1.1 || echo BLOCKED",
        ]
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out, _err = await proc.communicate()
        assert b"BLOCKED" in out


@pytest.mark.asyncio
async def test_e2e_allowlist_permits_only_listed_hosts() -> None:
    if not _E2E or shutil.which("docker") is None:
        pytest.skip("set SWARMKIT_E2E=1 with docker on PATH to run the real egress e2e")
    async with egress_for("docker", "allowlist", ["example.com"], "e2eallow0000") as wiring:
        # Inject the full proxy env the real launch does (busybox wget honours lowercase *_proxy).
        proxy_args: list[str] = []
        for key, value in wiring.env.items():
            proxy_args += ["-e", f"{key}={value}"]

        async def _reach(host: str) -> str:
            argv = [
                "docker",
                "run",
                "--rm",
                *wiring.network_args,
                *proxy_args,
                "alpine:latest",
                "sh",
                "-c",
                f"wget -T 8 -q -O- https://{host}/ >/dev/null 2>&1 && echo OK || echo DENIED",
            ]
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            out, _err = await proc.communicate()
            return out.decode()

        assert "OK" in await _reach("example.com")  # allowlisted
        assert "DENIED" in await _reach("api.github.com")  # not on the list


@pytest.mark.asyncio
async def test_a_time_limit_bounds_the_proxy_without_this_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Disposable desktops (#1159): the proxy stops and is removed at the limit even if the
    process that started it is killed. Without a limit (executors), the launch is unchanged."""
    runs: list[str] = []

    async def _fake_run(runtime: str, *args: str, stdin: str | None = None) -> tuple[int, str, str]:
        if args[:1] == ("create",):
            runs.append(" ".join(args))
        return (0, "", "")

    monkeypatch.setattr(E, "_run", _fake_run)
    async with egress_for("docker", "allowlist", ["a.example"], "desk-1234567", ttl_seconds=600):
        pass
    async with egress_for("docker", "allowlist", ["a.example"], "abcdef012345"):
        pass
    bounded, unbounded = runs
    assert bounded.startswith("create --rm --name swarmkit-proxy-desk-1234567")
    assert " timeout 600 tinyproxy -d " in bounded
    assert "--rm" not in unbounded and "timeout" not in unbounded


# --- network: internet (agent-designed-desktops.md §3) ------------------------------------------


def test_internet_conf_refuses_every_private_range_and_odd_ports() -> None:
    conf = E._squid_conf()
    acl = next(line for line in conf.splitlines() if line.startswith("acl to_private dst "))
    ranges = set(acl.split()[3:])
    for must in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "127.0.0.0/8",
        "169.254.0.0/16",  # cloud metadata lives here
        "100.64.0.0/10",
        "::1",
        "fc00::/7",
        "fe80::/10",
    ):
        assert must in ranges, must
    lines = conf.splitlines()
    # The denies come before the one allow, so nothing private or off-port can fall through.
    allow = lines.index("http_access allow all")
    for deny in (
        "http_access deny !web_ports",
        "http_access deny CONNECT !tls_port",
        "http_access deny to_private",
    ):
        assert lines.index(deny) < allow
    assert "acl web_ports port 80 443" in lines


def test_internet_image_is_content_addressed_and_separate() -> None:
    assert E._internet_image_tag().startswith("swarmkit-egress-internet:")
    assert E._internet_image_tag() != E._proxy_image_tag()


@pytest.mark.asyncio
async def test_internet_provisions_squid_and_ignores_allow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    stdins: list[str | None] = []

    async def _fake_run(runtime: str, *args: str, stdin: str | None = None) -> tuple[int, str, str]:
        calls.append(" ".join(args))
        stdins.append(stdin)
        if args[:2] == ("image", "inspect"):
            return (1, "", "no such image")
        return (0, "", "")

    monkeypatch.setattr(E, "_run", _fake_run)
    async with egress_for("docker", "internet", (), "desk-abcdef01", ttl_seconds=600) as wiring:
        assert wiring.network_args == ("--network", "swarmkit-sbx-desk-abcdef0")
        assert wiring.env["HTTPS_PROXY"] == "http://swarmkit-proxy-desk-abcdef0:8888"
    build = next(c for c in calls if c.startswith("build -t swarmkit-egress-internet:"))
    built = calls.index(build)
    assert "squid" in (stdins[built] or "")
    run = next(c for c in calls if c.startswith("create "))
    assert run.endswith("timeout 600 squid -N -f /etc/swarmkit-egress/squid.conf")
    copied = next(c for c in calls if c.startswith("cp "))
    assert copied.endswith(" swarmkit-proxy-desk-abcdef0:/etc/swarmkit-egress")
    assert not any(" -v " in c for c in calls)
    assert "rm -f swarmkit-proxy-desk-abcdef0" in calls
    assert "network rm swarmkit-sbx-desk-abcdef0" in calls


@pytest.mark.asyncio
async def test_e2e_internet_reaches_public_sites_and_nothing_private() -> None:
    if not _E2E or shutil.which("docker") is None:
        pytest.skip("set SWARMKIT_E2E=1 with docker on PATH to run the real egress e2e")
    async with egress_for("docker", "internet", (), "e2einternet0") as wiring:
        proxy = wiring.env["HTTPS_PROXY"]

        async def _status(url: str) -> str:
            argv = [
                "docker", "run", "--rm", *wiring.network_args, "curlimages/curl:8.11.1",
                "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "15", "-x", proxy, url,
            ]  # fmt: skip
            proc = await asyncio.create_subprocess_exec(
                *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )
            out, _err = await proc.communicate()
            return out.decode().strip()

        assert await _status("https://example.com/") == "200"
        assert await _status("http://example.com/") == "200"
        # Private, loopback, link-local (metadata), CGNAT and the Docker bridge: refused by squid
        # (403 for plain HTTP; curl reports 000 when the proxy refuses a CONNECT).
        for url in (
            "http://192.168.0.1/",
            "http://10.0.0.1/",
            "http://127.0.0.1/",
            "http://localhost/",
            "http://169.254.169.254/latest/meta-data/",
            "http://100.64.0.1/",
            "http://172.17.0.1/",
            "http://[::1]/",
            "http://10.0.0.1.nip.io/",  # a public name that resolves to a private address
            "http://example.com:22/",  # not 80 or 443
        ):
            assert await _status(url) == "403", url
        for url in ("https://192.168.0.1/", "https://localtest.me/", "https://example.com:8443/"):
            assert await _status(url) == "000", url

        # And without the proxy there's no way out at all.
        argv = ["docker", "run", "--rm", *wiring.network_args, "curlimages/curl:8.11.1",
                "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "8",
                "https://example.com/"]  # fmt: skip
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        out, _err = await proc.communicate()
        assert out.decode().strip() == "000"
