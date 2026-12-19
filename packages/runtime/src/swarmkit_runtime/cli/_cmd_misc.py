"""CLI commands — knowledge-server / docs-reader launchers + packaging stubs."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Annotated

if TYPE_CHECKING:
    pass

import typer

from ._app import app, deprecated_alias

# ---- docs-server (was knowledge-server) -----------------------------------
# Renamed in 1.273.0 (#1134): this serves SwarmKit's OWN docs, and `swarmkit knowledge` is for
# the user's knowledge bases (#1127). The old name stays as a hidden alias that says so.


@app.command(name="docs-server")
def docs_server(
    repo: Annotated[
        Path | None,
        typer.Option(
            "--repo",
            help="Override the repo root (default: auto-detected).",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Launch an MCP server (stdio) over SwarmKit's own docs, design notes and schemas."""
    from swarmkit_runtime.knowledge._server import run_server  # noqa: PLC0415

    run_server(repo_root=repo.resolve() if repo else None)


deprecated_alias("knowledge-server", "docs-server", docs_server)


# ---- desktop-server --------------------------------------------------------


@app.command(name="desktop-server")
def desktop_server(
    workspace: Annotated[
        Path,
        typer.Option(
            "--workspace",
            "-w",
            help="The workspace whose `desktops` block declares the profiles.",
        ),
    ] = Path("."),
) -> None:
    """Launch the disposable-desktops MCP server (stdio) over the workspace's desktop profiles.

    Agents create, operate and destroy sandboxed desktops through its tools
    (design/details/disposable-desktops.md)."""
    from swarmkit_runtime.desktops._server import run_server  # noqa: PLC0415

    run_server(workspace.resolve())


@app.command(name="connections-server")
def connections_server(
    workspace: Annotated[
        Path,
        typer.Option(
            "--workspace",
            "-w",
            help="The workspace whose `credentials` declare the accounts people connect.",
        ),
    ] = Path("."),
) -> None:
    """Launch the connections MCP server (stdio): which accounts the workspace offers (credentials
    with a `category`), and which the calling person has connected. Read only.

    An agent asked to "check my mail" uses it to ask "Gmail or Outlook?" only when there's a
    real choice (design/details/connect-in-chat.md §3)."""
    from swarmkit_runtime.credentials._connections_server import run_server  # noqa: PLC0415

    run_server(workspace.resolve())


@app.command(name="desktop-stacks")
def desktop_stacks(
    workspace: Annotated[
        Path,
        typer.Option("--workspace", "-w", help="The workspace the stacks were proposed in."),
    ] = Path("."),
    show: Annotated[
        str | None,
        typer.Option("--show", help="Print one stack in full: its hash, findings and every file."),
    ] = None,
) -> None:
    """List the stacks agents proposed with desktop_stack_propose, newest first
    (design/details/desktop-stacks.md §3). A desktop starts from one only after a person approves
    the desktop_create that names it."""
    from swarmkit_runtime.desktops import _agent_stacks  # noqa: PLC0415

    root = workspace.resolve()
    if show:
        try:
            typer.echo(_agent_stacks.show(_agent_stacks.load(root, show)))
        except _agent_stacks.AgentStackError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from exc
        return
    found = _agent_stacks.listed(root)
    if not found:
        typer.echo("No proposed stacks.")
        return
    for meta in found:
        findings = meta.get("findings")
        typer.echo(f"{meta['ref']}  profile {meta.get('profile')}  run {meta.get('run_id') or '-'}")
        for line in findings[1:] if isinstance(findings, list) else []:
            typer.echo(f"    {line}")


# ---- docs-reader ---------------------------------------------------------


@app.command(name="docs-reader")
def docs_reader(
    workspace: Annotated[
        Path | None,
        typer.Option(
            "--workspace",
            "-w",
            help="Workspace root for resolving relative paths.",
            show_default=False,
        ),
    ] = None,
) -> None:
    """Launch the Document Reader MCP Server (stdio).

    Reads PDF, DOCX, Excel, CSV, draw.io, SVG, and text files.
    Document parsing libraries are optional — install as needed.
    """
    from swarmkit_runtime.docs_reader._server import run_server  # noqa: PLC0415

    run_server(workspace=workspace.resolve() if workspace else None)


@app.command()
def install(
    package: Annotated[
        str,
        typer.Argument(help="Package to install (path, .tar.gz, or URL)."),
    ],
    upgrade: Annotated[
        bool,
        typer.Option("--upgrade", "-U", help="Upgrade if already installed."),
    ] = False,
) -> None:
    """Install a SwarmKit expertise package."""
    from swarmkit_runtime.packages._installer import install_package  # noqa: PLC0415

    install_package(package, upgrade=upgrade)


@app.command()
def packages(
    workspace_path: Annotated[
        Path,
        typer.Argument(help="Workspace root (or global packages dir)."),
    ] = Path("."),
) -> None:
    """List installed SwarmKit expertise packages."""
    from swarmkit_runtime.packages._installer import list_packages  # noqa: PLC0415

    list_packages(workspace_path)


@app.command()
def publish(
    workspace_path: Annotated[
        Path,
        typer.Argument(help="Workspace to package and publish."),
    ] = Path("."),
    output: Annotated[
        Path,
        typer.Option("--output", "-o", help="Output directory for the package tarball."),
    ] = Path("./dist"),
) -> None:
    """Package a workspace for distribution."""
    from swarmkit_runtime.packages._publisher import publish_package  # noqa: PLC0415

    publish_package(workspace_path.resolve(), output.resolve())
