"""CLI commands — validate, gaps, init, the review queue, conversational authoring, edit."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any
from uuid import uuid4

if TYPE_CHECKING:
    pass

import typer

from swarmkit_runtime._workspace_runtime import (
    MissingMCPServerError,
    WorkspaceRuntime,
)
from swarmkit_runtime.authoring._prompts import AuthoringMode
from swarmkit_runtime.errors import ResolutionErrors
from swarmkit_runtime.gaps import SkillGapLog
from swarmkit_runtime.resolver import resolve_workspace
from swarmkit_runtime.review import FileReviewQueue, ReviewItem
from swarmkit_runtime.review._multiparty import membership_error

from ._app import app, author_app, review_app
from ._cmd_observability import _local_identity
from ._common import (
    _EXIT_RESOLUTION_ERROR,
    _EXIT_USAGE,
    _emit_errors,
    _emit_success,
    _print_banner,
    _stderr,
    _suppress_noisy_logs,
)
from ._render import should_colour

# ---- validate -----------------------------------------------------------


@app.command()
def validate(
    path: Annotated[
        Path,
        typer.Argument(
            help="Workspace root (directory containing workspace.yaml).",
            show_default=False,
        ),
    ] = Path("."),
    json_output: Annotated[
        bool,
        typer.Option("--json", help="Emit JSONL instead of human-formatted output."),
    ] = False,
    tree: Annotated[
        bool,
        typer.Option("--tree", help="On success, print the fully-expanded resolved agent tree."),
    ] = False,
    quiet: Annotated[
        bool,
        typer.Option("--quiet", "-q", help="Suppress the success summary; errors still print."),
    ] = False,
    require_verified: Annotated[
        bool,
        typer.Option(
            "--require-verified",
            help=(
                "Exit non-zero when any topology's ROOT agent has no funnel. A STRICT bar — for "
                "many workspaces the honest answer is that most outputs are unchecked, so turn it "
                "on where that matters. Successor to `swarmkit gates --require`; separate from "
                "--require because 'is my config wired' and 'is my output checked' are different "
                "questions a CI job may want independently."
            ),
        ),
    ] = False,
    require: Annotated[
        bool,
        typer.Option(
            "--require",
            help=(
                "Exit non-zero when anything declared is reached by no code path. For CI. Off by "
                "default: turning green pipelines red on upgrade is not this check's job."
            ),
        ),
    ] = False,
    color: Annotated[
        bool | None,
        typer.Option(
            "--color/--no-color",
            help=(
                "Override TTY auto-detection for coloured output. "
                "NO_COLOR env var always suppresses."
            ),
        ),
    ] = None,
) -> None:
    """Validate a SwarmKit workspace and print a resolved tree or errors."""
    use_colour = should_colour(sys.stdout.isatty(), color)
    workspace_root = path.resolve()

    try:
        workspace = resolve_workspace(workspace_root)
    except ResolutionErrors as exc:
        _emit_errors(
            list(exc.errors), json_mode=json_output, workspace_root=workspace_root, color=use_colour
        )
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc
    except FileNotFoundError as exc:
        _stderr(f"error: {exc}")
        raise typer.Exit(_EXIT_USAGE) from exc

    # Reachability is reported ALWAYS, because the complaint in every bug of this family is that
    # `validate` accepted the binding and displayed it while nothing loaded it
    # (design/details/declared-but-unreachable.md).
    report = _reachability_report(workspace_root)

    verification = _verification_report(workspace_root)

    if not quiet:
        _emit_success(workspace, json_mode=json_output, tree=tree, color=use_colour)
        if report is not None:
            _emit_reachability(report, json_mode=json_output)
        if verification is not None:
            _emit_verification(verification, json_mode=json_output)

    # Any unreachable declaration fails under `--require`, not only the REQUIRED ones: funnel
    # layers carry no `required` flag, so gating on that alone would pass a workspace whose every
    # validate layer is inert. REQUIRED stays as emphasis in the report, not as the gate.
    if require_verified and verification is not None and not verification.ok:
        raise typer.Exit(_EXIT_RESOLUTION_ERROR)
    if require and report is not None and not report.ok:
        raise typer.Exit(_EXIT_RESOLUTION_ERROR)


def _reachability_report(workspace_root: Path) -> Any:
    """Compile every topology with a wiring ledger and diff against what is declared.

    Returns None when a runtime cannot be built at all (unconfigured MCP servers, missing
    credentials). `validate`'s job is to report what it can; a workspace that cannot be wired is a
    different failure, and losing the resolution result to it would be a worse outcome than a
    missing section.
    """
    from swarmkit_runtime._workspace_runtime import WorkspaceRuntime  # noqa: PLC0415

    try:
        return WorkspaceRuntime.from_workspace_path(workspace_root).reachability()
    except Exception:
        return None


def _reachable_line(decl: Any) -> str:
    """One wired declaration, shaped like an unreachable one so the two read as a single list."""
    required = "  REQUIRED" if getattr(decl, "required", False) else ""
    detail = f" — {decl.detail}" if getattr(decl, "detail", "") else ""
    return f"{decl.kind} {decl.key!r} declared on {decl.declared_on}{detail}: wired{required}"


def _verification_report(workspace_root: Path) -> Any:
    """How strongly each agent's output is checked. None when no runtime can be built — same
    posture as the reachability report: say what can be said rather than lose the whole run."""
    from swarmkit_runtime._workspace_runtime import WorkspaceRuntime  # noqa: PLC0415

    try:
        return WorkspaceRuntime.from_workspace_path(workspace_root).verification()
    except Exception:
        return None


def _emit_verification(report: Any, *, json_mode: bool) -> None:
    """Report verification strength, roots first.

    Only ROOTS are findings. A leaf worker returning a fact to its parent is not producing a
    reviewable artifact, and flagging every agent would make a report nobody reads — which is how
    `swarmkit gates` would have failed if it had been per-agent.
    """
    if json_mode:
        typer.echo(json.dumps({"event": "validate.verification", **report.to_dict()}))
        return

    roots = [a for a in report.agents if a.is_root]
    typer.echo(f"\nverification: {len(roots)} topology root(s)")
    for agent in roots:
        typer.echo(f"  {agent.line()}")

    inert = [a for a in report.agents if a.inert and not a.is_root]
    for agent in inert:
        typer.echo(f"  {agent.line()}")

    if report.unverified_roots:
        typer.echo(
            f"\n  {len(report.unverified_roots)} topology root(s) produce an output that nothing "
            f"checks — the run's answer is whatever the model said."
        )


def _emit_reachability(report: Any, *, json_mode: bool) -> None:
    if json_mode:
        typer.echo(json.dumps({"event": "validate.reachability", **report.to_dict()}))
        return
    # Named, not counted. "all 12 declared bindings are wired" is a summary OF a check, not the
    # check: with per-kind funnels a reader wants to know WHICH twelve, and an aggregate hides the
    # case where the twelve are not the twelve they meant to declare.
    if report.ok:
        typer.echo(f"\nreachability: {len(report.reachable)} declared, all wired")
        for decl in report.reachable:
            typer.echo(f"  {_reachable_line(decl)}")
        return
    typer.echo(
        f"\nreachability: {len(report.reachable) + len(report.unreachable)} declared, "
        f"{len(report.unreachable)} reached by nothing"
    )
    for decl in report.reachable:
        typer.echo(f"  {_reachable_line(decl)}")
    for item in report.unreachable:
        typer.echo(f"  {item.line()}")
    if report.blocking:
        typer.echo(
            f"\n  {len(report.blocking)} of these is REQUIRED — the workspace believes a check "
            f"is enforcing something that has never run."
        )


# ---- review + gaps -------------------------------------------------------


@review_app.command("gate")
def review_gate(
    gate_id: Annotated[str, typer.Argument(help="Gate id, e.g. wms-design:designer.")],
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
    author: Annotated[
        str,
        typer.Option(
            "--author",
            help="Artifact's author — needed when the policy excludes the author from approving.",
        ),
    ] = "",
    json_output: Annotated[bool, typer.Option("--json", help="Emit JSON.")] = False,
) -> None:
    """Whether a gate is resolved, with its approval policy applied.

    Under `review`, not `gates`: `swarmkit gates` is pipeline gate COVERAGE — a static analysis of
    which edges are verified — and this is a live question about one queue.
    """
    from swarmkit_runtime.gate_state import (  # noqa: PLC0415
        PolicyUnresolvedError,
        UnknownGateError,
        compute_gate_state,
    )
    from swarmkit_runtime.resolver import resolve_workspace  # noqa: PLC0415
    from swarmkit_runtime.review import FileReviewQueue  # noqa: PLC0415

    root = workspace_path.resolve()
    workspace = resolve_workspace(root)
    try:
        state = compute_gate_state(
            FileReviewQueue(root),
            workspace.role_registry,
            workspace,
            gate_id,
            author=author or None,
        )
    except UnknownGateError:
        _stderr(f"error: no gate {gate_id!r} in this workspace's review queue.")
        raise typer.Exit(1) from None
    except PolicyUnresolvedError as exc:
        _stderr(f"error: {exc}")
        raise typer.Exit(1) from None

    if json_output:
        typer.echo(json.dumps(state.to_dict()))
        return

    typer.echo(f"{state.status}  {state.gate_id}")
    typer.echo(f"  funnel {state.funnel_id or '-'} on {state.topology_id}/{state.agent_id}")
    if state.artifact_ref:
        typer.echo(f"  about  {state.artifact_ref} (round {state.round})")
    for res in state.resolutions:
        mark = "  (stale — decided on an earlier artifact)" if res.stale else ""
        who = f" by {res.resolved_by}" if res.resolved_by else ""
        typer.echo(f"  {res.status:<18} {res.role} ({res.scope}){who}{mark}")
    if state.outstanding:
        typer.echo(f"  waiting on: {', '.join(state.outstanding)}")
    if state.exclude_author_unapplied:
        # Never silently: this policy discounts the author's own approval, and without an identity
        # that rule was not applied — so `approved` here may not be the real verdict.
        typer.echo(
            "  note: this policy excludes the author, and no --author was given, so that rule "
            "was NOT applied."
        )


_KINDS = {
    "harness-approval": "permission",
    "harness-input": "input",
    "multi-party-approval": "role_task",
}


@review_app.command("list")
def review_list(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
    kind: Annotated[
        str,
        typer.Option("--kind", help="Filter by kind: permission | input | role_task | other."),
    ] = "",
    gate: Annotated[str, typer.Option("--gate", help="Filter role-tasks to one gate id.")] = "",
) -> None:
    """List pending review items."""
    queue = FileReviewQueue(workspace_path.resolve())
    pending = queue.list_pending()
    if kind:
        pending = [i for i in pending if _KINDS.get(i.skill_id, "other") == kind]
    if gate:
        pending = [i for i in pending if i.output.get("gate_id") == gate]
    if not pending:
        typer.echo("No pending reviews.")
        return
    for item in pending:
        # A role-task's role is the decision being asked for; the skill id is the same for all of
        # them, so showing it alone would make sibling tasks indistinguishable.
        detail = (
            f"role={item.output.get('role', '')} scope={item.output.get('scope', '')}"
            if item.skill_id == "multi-party-approval"
            else item.reason
        )
        typer.echo(f"  {item.id[:8]}  {item.agent_id:<16} {item.skill_id:<24} {detail}")


@review_app.command("show")
def review_show(
    item_id: str,
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
) -> None:
    """Show full details of a review item."""
    queue = FileReviewQueue(workspace_path.resolve())
    for item in queue.list_all():
        if item.id.startswith(item_id):
            typer.echo(f"ID:       {item.id}")
            typer.echo(f"Agent:    {item.agent_id}")
            typer.echo(f"Skill:    {item.skill_id}")
            typer.echo(f"Status:   {item.status}")
            typer.echo(f"Reason:   {item.reason}")
            # Friendly rendering for harness gates (§6.2 permission / §6.3 input).
            if item.skill_id == "harness-approval":
                typer.echo(f"Capability: {item.output.get('capability', '')}")
                typer.echo("Resolve with: swarmkit review approve|reject <id>")
            elif item.skill_id == "harness-input":
                typer.echo(f"Question:   {item.output.get('question', '')}")
                options = item.output.get("options") or []
                for i, opt in enumerate(options):
                    typer.echo(f"  [{i}] {opt}")
                if item.output.get("free_text_allowed", True):
                    typer.echo("  (free text also accepted)")
                typer.echo('Resolve with: swarmkit review answer <id> "<your answer>"')
            elif item.skill_id == "multi-party-approval":
                typer.echo(f"Gate:       {item.output.get('gate_id', '')}")
                typer.echo(f"Role:       {item.output.get('role', '')}")
                typer.echo(f"Scope:      {item.output.get('scope', '')}")
                if item.resolved_by or item.answer:
                    typer.echo(f"Resolved by: {item.resolved_by or item.answer}")
                if item.artifact_ref:
                    typer.echo(f"About:      {item.artifact_ref} (round {item.round})")
                if item.comment:
                    typer.echo(f"Comment:    {item.comment}")
                typer.echo("Resolve with: swarmkit review resolve <id> --as <identity> --approve")
            else:
                output = dict(item.output)
                details = str(output.pop("details", ""))
                typer.echo(f"Output:   {json.dumps(output, indent=2)}")
                typer.echo(f"Verdict:  {json.dumps(item.verdict, indent=2)}")
                if details:
                    # What the call will run, as the person should read it: an agent-written
                    # desktop stack, every file included (desktop-stacks.md §3).
                    typer.echo("What it will run:")
                    typer.echo(details)
            return
    _stderr(f"Review item '{item_id}' not found.")
    raise typer.Exit(1)


def _refuse_if_not_owner(item: ReviewItem) -> None:
    """An item only its owner may answer can't be answered from a local CLI, whose identity is
    the OS user, never the person a desktop is being created for (agent-designed-desktops §2)."""
    from swarmkit_runtime.mcp._approvals import owner_only_refusal  # noqa: PLC0415

    if refusal := owner_only_refusal(item, _local_identity()):
        _stderr(f"{refusal}. They answer it in the chat, or on the Gates page signed in as them.")
        raise typer.Exit(1)


@review_app.command("approve")
def review_approve(
    item_id: str,
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
    comment: Annotated[
        str,
        typer.Option(
            "--comment", "-m", help="Why. Relayed to the agent and recorded on the audit."
        ),
    ] = "",
) -> None:
    """Approve a pending review item."""
    queue = FileReviewQueue(workspace_path.resolve())
    for item in queue.list_all():
        if item.id.startswith(item_id):
            _refuse_if_not_owner(item)
            queue.resolve(item.id, "approved", comment, resolved_by=_local_identity())
            note = f' — "{comment}"' if comment else ""
            typer.echo(f"✓ Approved {item.id[:8]}{note}")
            return
    _stderr(f"Review item '{item_id}' not found.")
    raise typer.Exit(1)


@review_app.command("reject")
def review_reject(
    item_id: str,
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
    comment: Annotated[
        str,
        typer.Option(
            "--comment", "-m", help="Why. Relayed to the agent and recorded on the audit."
        ),
    ] = "",
) -> None:
    """Reject a pending review item."""
    queue = FileReviewQueue(workspace_path.resolve())
    for item in queue.list_all():
        if item.id.startswith(item_id):
            _refuse_if_not_owner(item)
            queue.resolve(item.id, "rejected", comment, resolved_by=_local_identity())
            note = f' — "{comment}"' if comment else ""
            typer.echo(f"✗ Rejected {item.id[:8]}{note}")
            return
    _stderr(f"Review item '{item_id}' not found.")
    raise typer.Exit(1)


@review_app.command("request-changes")
def review_request_changes(
    item_id: str,
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
    comment: Annotated[
        str,
        typer.Option(
            "--comment",
            "-m",
            help="What to change. Required: the agent reads it and tries again with that change.",
        ),
    ] = "",
) -> None:
    """Ask for a change to a pending tool call: not this, but something like it.

    The call doesn't run; the agent is told what to change, and its next call is reviewed again.
    """
    if not comment.strip():
        _stderr("A change request needs --comment saying what to change.")
        raise typer.Exit(2)
    queue = FileReviewQueue(workspace_path.resolve())
    for item in queue.list_all():
        if item.id.startswith(item_id):
            if item.status != "pending":
                _stderr(f"Review item {item.id[:8]} is already {item.status}.")
                raise typer.Exit(1)
            _refuse_if_not_owner(item)
            queue.request_changes(item.id, comment, resolved_by=_local_identity())
            typer.echo(f'↺ Changes requested on {item.id[:8]} — "{comment}"')
            return
    _stderr(f"Review item '{item_id}' not found.")
    raise typer.Exit(1)


@review_app.command("resolve")
def review_resolve(
    item_id: str,
    identity: Annotated[
        str,
        typer.Option(
            "--as",
            help="Resolver identity — must be a member of the role in the workspace registry.",
        ),
    ],
    approve: Annotated[
        bool, typer.Option("--approve/--reject", help="Approve or reject this role-task.")
    ] = True,
    changes_requested: Annotated[
        bool,
        typer.Option(
            "--changes-requested",
            help="Send it back for revision. Unlike --reject this does NOT end the run: the stage "
            "re-runs with your comment.",
        ),
    ] = False,
    comment: Annotated[
        str,
        typer.Option(
            "--comment", "-m", help="Why. Relayed to the agent and recorded on the audit."
        ),
    ] = "",
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
) -> None:
    """Resolve a multi-party approval role-task as *identity*.

    Unlike `approve`/`reject`, the resolver identity is recorded and checked — the approval engine
    counts a resolution only from a registry member of that role. Local resolution is filesystem
    trust: the CLI has no serve credential, so `--as` is asserted, not authenticated. Anyone who can
    run this can already edit the queue on disk. Over HTTP the identity comes from the session
    instead (design/details/pipeline-gate-approval-ui.md).
    """
    root = workspace_path.resolve()
    queue = FileReviewQueue(root)
    matches = [i for i in queue.list_all() if i.id.startswith(item_id)]
    if not matches:
        _stderr(f"Review item '{item_id}' not found.")
        raise typer.Exit(1)
    item = matches[0]
    if item.skill_id != "multi-party-approval":
        _stderr(
            f"Review item '{item.id}' is not a multi-party approval role-task "
            f"(skill_id={item.skill_id!r}). Use `swarmkit review approve|reject|answer`."
        )
        raise typer.Exit(_EXIT_USAGE)

    role = str(item.output.get("role", ""))
    scope = str(item.output.get("scope", ""))
    try:
        workspace = resolve_workspace(root)
    except ResolutionErrors as exc:
        _stderr(f"Workspace did not resolve ({len(exc.errors)} error(s)); cannot check roles.")
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc
    error = membership_error(workspace.role_registry, role=role, scope=scope, identity=identity)
    if error is not None:
        _stderr(f"{identity} may not resolve {item.id}: {error}")
        raise typer.Exit(_EXIT_USAGE)

    if changes_requested:
        status, verb, mark = "changes-requested", "Requested changes on", "↻"
    elif approve:
        status, verb, mark = "approved", "Approved", "✓"
    else:
        status, verb, mark = "rejected", "Rejected", "✗"
    if changes_requested and not comment:
        _stderr("note: --changes-requested without --comment leaves the agent nothing to act on.")
    queue.record_resolution(item.id, status, identity, comment=comment)  # type: ignore[arg-type]
    typer.echo(f"{mark} {verb} {item.id} as {identity} (role={role}, scope={scope})")
    if comment:
        typer.echo(f'  comment: "{comment}"')


@review_app.command("answer")
def review_answer(
    item_id: str,
    answer: Annotated[str, typer.Argument(help="The answer text (or an option shown by `show`).")],
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
) -> None:
    """Answer a harness input request (§6.3) with text. Inspect it first with `review show <id>`.

    An answer that is a bare integer selects that option index from the request; otherwise the text
    is used verbatim (when the request allows free text)."""
    queue = FileReviewQueue(workspace_path.resolve())
    for item in queue.list_all():
        if not item.id.startswith(item_id):
            continue
        resolved = answer
        options = item.output.get("options") or []
        if answer.isdigit() and 0 <= int(answer) < len(options):
            resolved = str(options[int(answer)])
        queue.answer_input(item.id, resolved)
        typer.echo(f"✓ Answered {item.id[:8]}: {resolved!r}")
        return
    _stderr(f"Review item '{item_id}' not found.")
    raise typer.Exit(1)


@app.command()
def gaps(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace root.", show_default=False)
    ] = Path("."),
    inert: Annotated[
        bool,
        typer.Option(
            "--inert",
            help=(
                "Instead of skill gaps: decision-skill bindings that were wired and have never "
                "once fired, against a denominator of applicable runs."
            ),
        ),
    ] = False,
) -> None:
    """List recorded skill gaps."""
    if inert:
        _echo_inert(workspace_path.resolve())
        return
    log = SkillGapLog(workspace_path.resolve())
    gap_list = log.list_gaps()
    if not gap_list:
        typer.echo("No skill gaps recorded.")
        return
    for gap in gap_list:
        typer.echo(
            f"  {gap.skill_id:<24} {gap.pattern:<40} ({gap.occurrences}x) → {gap.suggested_action}"
        )


def _echo_inert(workspace_root: Path) -> None:
    """`swarmkit gaps --inert` — wired is not fired (design/details/declared-but-unreachable.md).

    A `required: true` binding at 0/N is the loudest line this system can print, and it is the line
    bug 23 would have produced months before anyone noticed.
    """
    import asyncio  # noqa: PLC0415

    from swarmkit_runtime._workspace_runtime import WorkspaceRuntime  # noqa: PLC0415

    runtime = WorkspaceRuntime.from_workspace_path(workspace_root)
    rows = asyncio.run(runtime.inert_bindings())
    if not rows:
        typer.echo(
            "No inert bindings: every declared decision skill has fired at least once, or has "
            "had no applicable runs yet."
        )
        return
    typer.echo("Wired, and never fired:\n")
    for row in rows:
        typer.echo(f"  {row.line()}")


# ---- authoring -----------------------------------------------------------


@app.command()
def init(
    path: Annotated[
        Path, typer.Argument(help="Directory to create the workspace in.", show_default=False)
    ] = Path("."),
) -> None:
    """Create a new SwarmKit workspace through conversation."""
    _scaffold_env_file(path.resolve())
    _run_authoring("init", path.resolve(), thorough=False)


#: Written by `swarmkit init` when absent. Deterministic scaffolding, not authored by the model:
#: a workspace that has no place to put a connection string ends up with one hardcoded in
#: workspace.yaml, and a secret with no `secrets:` entry ends up on the System page.
_ENV_FILE_TEMPLATE = """# Workspace parameters — the values that differ between machines.
#
# Referenced from any artifact as ${dotted.path}, and ${ENV_VAR} here is resolved from the
# environment, so a secret can live in the environment while its NAME lives in version control.
#
# Per-environment overrides: workspace.env.<name>.yaml, selected with SWARMKIT_ENV=<name>.
#
# `secrets:` lists the paths whose values must never be displayed. `swarmkit system` and the
# web UI's System page show every other property resolved; these show only "set". Declare them —
# the fallback is a guess at the name, and it does not catch things like `db.dsn`.

secrets: []
#   - db.dsn
#   - openai.api_key

# db:
#   dsn: ${SWARMKIT_STORE_URL}
#   pool: 5
"""


def _scaffold_env_file(workspace_path: Path) -> None:
    """Create a starter workspace.env.yaml if the workspace has none. Never overwrites."""
    target = workspace_path / "workspace.env.yaml"
    if target.exists():
        return
    workspace_path.mkdir(parents=True, exist_ok=True)
    target.write_text(_ENV_FILE_TEMPLATE, encoding="utf-8")
    typer.echo(f"created {target} — put machine-specific values there, not in workspace.yaml")


def _run_authoring(
    mode: AuthoringMode,
    workspace_path: Path,
    thorough: bool,
    input_text: str = "",
) -> None:
    """Route authoring through the bundled ``swarmkit:author:<mode>`` topology.

    After #1045 PR 5 both CLI and serve route the authoring namespace through
    ``WorkspaceRuntime.run``. This shim is a multi-turn REPL that threads the SAME
    thread_id across every turn, so the LangGraph checkpointer resumes the author's
    conversation state turn-over-turn — the same mechanism serve's chat uses when
    a browser posts successive AG-UI runs with the same thread. One
    ``correlation_id`` groups every turn in the session under one row in
    ``/jobs/history``.

    ``--thorough`` still routes to the multi-agent ``skill-authoring`` topology if
    the workspace ships it.
    """
    _print_banner()
    _suppress_noisy_logs()
    try:
        runtime = WorkspaceRuntime.from_workspace_path(workspace_path)
    except Exception as exc:
        _stderr(f"error: cannot load workspace: {exc}")
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc

    if thorough:
        try:
            prompt = f"Create a new {mode}. {input_text}".strip()
            # noqa: service-layer
            result = asyncio.run(runtime.run("skill-authoring", prompt))
            if result.output:
                typer.echo(result.output)
        except KeyError:
            _stderr(
                "error: --thorough requires the skill-authoring topology in the workspace. "
                "Add it from reference/topologies/skill-authoring.yaml."
            )
            raise typer.Exit(_EXIT_USAGE) from None
        except Exception as exc:
            _stderr(f"error: authoring failed: {exc}")
            raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc
        return

    _author_repl(runtime, mode, workspace_path, initial=input_text.strip())


def _author_repl(
    runtime: WorkspaceRuntime,
    mode: AuthoringMode,
    workspace_path: Path,
    *,
    initial: str = "",
) -> None:
    """Multi-turn REPL that preserves the author's state across turns.

    Same mechanism serve chat uses in ``_routes_ag_ui.py``: one ``thread_id`` for
    the whole session (the LangGraph checkpointer resumes the author's prior
    messages + tool outputs on each turn) and ``correlation_id = thread_id`` so
    every turn's job row sits under one correlation in ``/jobs/history``. Each turn
    gets its own job id — not reused — because job id is a PK and the row records
    per-turn cost + outcome.

    One ``asyncio.run`` wraps the whole loop. Running one per turn would hand each
    ``WorkspaceRuntime.run`` call a fresh event loop; the storage connection would
    get bound to the dying loop and the next turn would hit "no active connection".
    """
    thread_id = str(uuid4())
    correlation_id = thread_id

    typer.echo(f"authoring: {mode} — thread {thread_id[:8]} — type /exit or Ctrl+D to end")

    first = initial or _elicit_requirement(mode)
    if not first:
        _stderr("error: no requirement provided; nothing to author")
        raise typer.Exit(_EXIT_USAGE)

    try:
        # noqa: service-layer
        asyncio.run(
            _author_repl_async(runtime, mode, workspace_path, thread_id, correlation_id, first)
        )
    except typer.Exit:
        raise
    except Exception as exc:
        _stderr(f"error: authoring failed: {exc}")
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc


async def _author_repl_async(
    runtime: WorkspaceRuntime,
    mode: AuthoringMode,
    workspace_path: Path,
    thread_id: str,
    correlation_id: str,
    first_input: str,
) -> None:
    """The async body of the REPL. Lives inside a single asyncio.run invocation so
    the runtime's storage connection stays bound to one event loop across turns."""
    from ._cmd_run import _finish_job, _job_store  # noqa: PLC0415

    store = _job_store(workspace_path)
    turn_input: str | None = first_input
    while turn_input is not None:
        job_id = str(uuid4())
        if store is not None:
            try:
                store.create_job(
                    job_id,
                    f"swarmkit:author:{mode}",
                    turn_input,
                    correlation_id,
                    "cli",
                    labels={"authoring.thread_id": thread_id},
                    parent_job_id=None,
                )
            except Exception as exc:
                _stderr(f"note: this turn will not appear in history: {exc}")
                store = None

        try:
            # The authoring REPL maintains its own job row above; the dispatch to the
            # bundled authoring runtime happens inside WorkspaceRuntime.run via the
            # swarmkit:author:* intercept, not through JobService.
            # noqa: service-layer
            result = await runtime.run(
                f"swarmkit:author:{mode}",
                turn_input,
                thread_id=thread_id,
                labels={"authoring.thread_id": thread_id},
            )
        except Exception as exc:
            _finish_job(store, job_id, "failed", error=str(exc))
            _stderr(f"error: authoring failed: {exc}")
            raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc

        _finish_job(store, job_id, "completed")
        if result.output:
            typer.echo(result.output)

        try:
            # input() blocks the event loop — a brief, bounded wait is fine here; the
            # REPL is paused on human input anyway.
            next_turn = (await asyncio.to_thread(input, "> ")).strip()
        except (EOFError, KeyboardInterrupt):
            typer.echo("")
            return
        if next_turn in ("/exit", "/quit", "exit", "quit"):
            return
        if not next_turn:
            continue
        turn_input = next_turn


def _elicit_requirement(mode: AuthoringMode) -> str:
    """Prompt the operator for the one-line requirement the bundled author needs."""
    prompts = {
        "init": "What should this swarm do? ",
        "topology": "Describe the topology you want: ",
        "skill": "Describe the skill you want: ",
        "archetype": "Describe the archetype you want: ",
        "mcp-server": "Describe the MCP server you want: ",
        "funnel": "Describe the human-approval funnel you want: ",
    }
    try:
        return input(prompts[mode]).strip()
    except (EOFError, KeyboardInterrupt):
        return ""


@author_app.command("topology")
def author_topology(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace directory.", show_default=False)
    ] = Path("."),
    thorough: Annotated[
        bool,
        typer.Option(
            "--thorough", help="Use the multi-agent authoring swarm instead of single agent."
        ),
    ] = False,
) -> None:
    """Author a new topology through conversation."""
    _run_authoring("topology", workspace_path, thorough)


@author_app.command("skill")
def author_skill(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace directory.", show_default=False)
    ] = Path("."),
    thorough: Annotated[
        bool,
        typer.Option(
            "--thorough", help="Use the multi-agent authoring swarm instead of single agent."
        ),
    ] = False,
) -> None:
    """Author a new skill through conversation."""
    _run_authoring("skill", workspace_path, thorough)


@author_app.command("archetype")
def author_archetype(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace directory.", show_default=False)
    ] = Path("."),
    thorough: Annotated[
        bool,
        typer.Option(
            "--thorough", help="Use the multi-agent authoring swarm instead of single agent."
        ),
    ] = False,
) -> None:
    """Author a new archetype through conversation."""
    _run_authoring("archetype", workspace_path, thorough)


@author_app.command("mcp-server")
def author_mcp_server(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace directory.", show_default=False)
    ] = Path("."),
    thorough: Annotated[
        bool,
        typer.Option(
            "--thorough", help="Use the multi-agent authoring swarm instead of single agent."
        ),
    ] = False,
) -> None:
    """Author a new MCP server through conversation."""
    _run_authoring("mcp-server", workspace_path, thorough)


@author_app.command("funnel")
def author_funnel(
    workspace_path: Annotated[
        Path, typer.Argument(help="Workspace directory.", show_default=False)
    ] = Path("."),
    thorough: Annotated[
        bool,
        typer.Option(
            "--thorough", help="Use the multi-agent authoring swarm instead of single agent."
        ),
    ] = False,
) -> None:
    """Author a new human-approval Funnel through conversation."""
    _run_authoring("funnel", workspace_path, thorough)


# ---- edit (M7 — Skill Authoring Swarm in edit mode) ----------------------


@app.command()
def edit(
    workspace_path: Annotated[
        Path,
        typer.Argument(help="Workspace to edit.", show_default=False),
    ] = Path("."),
    input_text: Annotated[
        str | None,
        typer.Option(
            "--input",
            "-i",
            help="Describe the change (or omit for interactive conversation).",
        ),
    ] = None,
    color: Annotated[bool | None, typer.Option("--color/--no-color")] = None,
) -> None:
    """Edit an existing workspace through conversation (M7 Skill Authoring Swarm).

    Reads the current workspace state, understands the requested change,
    drafts modifications, validates, and writes. The user never edits
    YAML directly.
    """
    use_colour = should_colour(sys.stdout.isatty(), color)

    try:
        runtime = WorkspaceRuntime.from_workspace_path(workspace_path)
    except ResolutionErrors as exc:
        _emit_errors(
            list(exc.errors),
            json_mode=False,
            workspace_root=workspace_path.resolve(),
            color=use_colour,
        )
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc
    except MissingMCPServerError as exc:
        for skill_id, server_id in exc.missing:
            _stderr(
                f"error: skill '{skill_id}' targets MCP server '{server_id}' "
                f"but the workspace declares no such server."
            )
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc

    user_input = input_text or ""
    if not user_input and not sys.stdin.isatty():
        user_input = sys.stdin.read().strip()
    if not user_input:
        user_input = "What would you like to change in this workspace?"

    try:
        # one-shot authoring run, same class as `swarmkit run`.
        # It leaves no job row, so a long authoring run has no history or cost record;
        # that gap is known and tracked, not intended (#980).
        # noqa: service-layer
        result = asyncio.run(runtime.run("skill-authoring", user_input))
    except KeyError:
        _stderr(
            "error: the skill-authoring topology is not available in this workspace. "
            "Add it from reference/topologies/skill-authoring.yaml, or use "
            "`swarmkit author` for single-agent authoring."
        )
        raise typer.Exit(_EXIT_USAGE) from None
    except Exception as exc:
        _stderr(f"error: edit failed: {exc}")
        raise typer.Exit(_EXIT_RESOLUTION_ERROR) from exc

    if result.output:
        typer.echo(result.output)
