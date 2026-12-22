"""The Typer application objects — the root ``app`` plus the ``review`` / ``author`` / ``auth``
sub-command groups. Command modules import these and attach handlers via decorator; the package
``__init__`` imports those modules for their registration side effects."""

from __future__ import annotations

import functools
from typing import Any

import typer

app = typer.Typer(
    name="swarmkit",
    help="Compose, run, and grow multi-agent swarms.",
    no_args_is_help=True,
)

review_app = typer.Typer(help="Human-in-the-loop review queue.")
author_app = typer.Typer(help="Conversational authoring for topologies, skills, archetypes.")
auth_app = typer.Typer(help="Manage serve API auth (token minting).")
fleet_app = typer.Typer(help="Fleet enrollment — mint join codes, list memberships (design 19).")
adapters_app = typer.Typer(help="Declarative harness adapters — inspect + approve launch blocks.")
providers_app = typer.Typer(help="Declarative model providers — list, show, and check readiness.")
trust_app = typer.Typer(help="Trust accrual — apply repeated-approval capabilities to allowlists.")
memory_app = typer.Typer(help="Governed memory — search, inspect history, resolve contradictions.")
storage_app = typer.Typer(help="Storage — show where data lives, migrate sqlite to postgres.")
eval_runs_app = typer.Typer(help="Eval runs — list, show, stop and resume runs of `swarmkit eval`.")
artifacts_app = typer.Typer(help="Artifacts — list and fetch run outputs by correlation id.")
desktop_app = typer.Typer(help="Disposable desktops.")
desktop_profiles_app = typer.Typer(
    help="Desktop profiles agents designed: list, show, delete, and remove a person who left."
)
desktop_app.add_typer(desktop_profiles_app, name="profiles")
skill_app = typer.Typer(
    help="Skills — find, add, import, check and remove (the catalogue + SKILL.md)."
)

app.add_typer(review_app, name="review")
app.add_typer(author_app, name="author")
app.add_typer(auth_app, name="auth")
app.add_typer(fleet_app, name="fleet")
app.add_typer(storage_app, name="storage")
app.add_typer(eval_runs_app, name="eval-runs")
app.add_typer(adapters_app, name="adapters")
app.add_typer(providers_app, name="providers")
app.add_typer(trust_app, name="trust")
app.add_typer(memory_app, name="memory")
app.add_typer(artifacts_app, name="artifacts")
app.add_typer(skill_app, name="skill")
app.add_typer(desktop_app, name="desktop")


def deprecated_alias(old: str, new: str, command: Any) -> None:
    """Keep ``swarmkit <old>`` working as a hidden alias of ``swarmkit <new>``, saying so once.

    Scripts and MCP client configs that name the old command keep running; the note on stderr
    leaves stdout (an MCP stdio stream, a pack being redirected) untouched.
    """

    @functools.wraps(command)
    def alias(*args: Any, **kwargs: Any) -> Any:
        typer.echo(
            f"note: `swarmkit {old}` is now `swarmkit {new}`; the old name will be removed in a "
            "later release.",
            err=True,
        )
        return command(*args, **kwargs)

    app.command(name=old, hidden=True)(alias)
