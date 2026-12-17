"""Harness-executor node execution (executor-abstraction §5-§6.2, P2 PR6).

`_build_agent_node` runs the model tool-loop for `executor.kind == "model"` (byte-identical to
before the executor seam) and, for any other kind, hands off here — the harness runner:

    preflight → provision worktree sandbox → inject TaskSpec → run() streaming ExecEvents
    → enforce budget/idle → collect the diff artifact → teardown → hand back to the graph

Interaction is **deny / abort only** in P2 (§6.2): a request outside the launch grant (an approval
or an input question) never relays to a human and never hangs — it terminates the run with
``exec.result{status: needs_approval}``. The budget guard's idle timeout is the never-hang backstop.

Checkpointing in P2 = audit events: ``executor.started`` before launch and ``executor.result`` at
the terminal event. The richer OTel/cost projection of the *inner* ExecEvents is P2 PR7.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from swarmkit_runtime.executors import (
    REPORT_FILE_NAME,
    BudgetEnvelope,
    DeclarativeExecutor,
    ExecApprovalRequested,
    ExecInputRequested,
    ExecMessage,
    ExecResult,
    ExecStarted,
    ExecToolCall,
    ExecUsage,
    Executor,
    ExecutorError,
    InteractionDriver,
    NoInteractionDriver,
    ResolvedExecutor,
    SandboxError,
    SandboxHandle,
    SandboxSpec,
    TaskSpec,
    collect_diff,
    container_sandbox,
    deliver_context_files,
    enforce_budget,
    is_launch_approved,
    load_adapter_specs,
    load_workspace_adapter_specs,
    system_prompt_delivery,
    worktree_sandbox,
)
from swarmkit_runtime.governance import AuditEvent
from swarmkit_runtime.model_providers._pricing import estimate_cost
from swarmkit_runtime.progress import ProgressEvent, emit_progress, summarize
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.trace import AgentStep, ToolCall
from swarmkit_runtime.trust import TrustStore

from ._helpers import _make_failure, _make_result
from ._input_classifier import classify_input_request, should_classify
from ._relay import resolve_input, resolve_relay
from ._run_context import current_parent_agent

if TYPE_CHECKING:
    from swarmkit_runtime.governance import GovernanceProvider
    from swarmkit_runtime.langgraph_compiler._state import SwarmState
    from swarmkit_runtime.model_providers._registry import ModelProviderProtocol
    from swarmkit_runtime.resolver import ResolvedAgent
    from swarmkit_runtime.review import ReviewQueue

# Default idle timeout (seconds): the never-hang backstop when a harness config sets none.
_DEFAULT_IDLE_SECONDS = 120.0
# Park-resume: cap the run → resolve → relaunch loop so a harness that keeps requesting new
# capabilities can't spin forever (each round is a real relaunch + spend).
_MAX_RELAY_ROUNDS = 5

_logger = logging.getLogger(__name__)


def _build_executor(resolved: ResolvedExecutor, workspace_root: Path | None) -> Executor:
    """Construct a runnable executor for a resolved block by looking its ``kind`` up among the
    declarative adapters (bundled + the workspace's ``adapters/``). ``model`` never reaches here —
    the compiler runs it via its own node.

    Every harness is a declarative ``adapter.yaml`` (bundled or workspace-local) — no harness is
    special-cased in code. An otherwise-unknown kind raises.
    """
    specs = load_adapter_specs(workspace_root)
    adapter_id = resolved.adapter_id  # `ref` for `kind: harness`, else the kind itself
    spec = specs.get(adapter_id)
    if spec is None:
        raise ExecutorError(
            f"no adapter for executor kind {resolved.kind!r} (ref={resolved.ref!r}); "
            f"known adapters: {sorted(specs)}"
        )
    # Launch-block review gate (§5.2): a workspace-authored adapter's launch surface — a command
    # line run on the host — must be human-approved (and re-approved on change). Bundled reference
    # adapters are pre-vetted, so they bypass. This is a human-only scope: approval is a CLI action
    # (`swarmkit adapters approve`), never something an agent can grant.
    if workspace_root is not None and adapter_id in load_workspace_adapter_specs(workspace_root):  # noqa: SIM102
        if not is_launch_approved(workspace_root, spec):
            raise ExecutorError(
                f"adapter {adapter_id!r} launch block is not approved — a workspace adapter's "
                f"launch command must be human-reviewed before it can run. Approve it with "
                f"`swarmkit adapters approve {adapter_id}` after inspecting its launch."
            )
    credential = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CODEX_API_KEY")
    return DeclarativeExecutor(spec, config=resolved.config, model_provider_credential=credential)


def _budget_from_config(config: dict[str, Any]) -> BudgetEnvelope:
    budget = config.get("budget") or {}
    return BudgetEnvelope(
        max_cost_usd=budget.get("max_cost_usd"),
        max_turns=budget.get("max_turns"),
        max_wall_clock_minutes=budget.get("max_wall_clock_minutes"),
        max_idle_seconds=budget.get("max_idle_seconds", _DEFAULT_IDLE_SECONDS),
    )


def _harness_output_schema(agent: ResolvedAgent) -> dict[str, Any] | None:
    """The schema enforced on a harness node's output — an EXPLICIT one only.

    Deliberately not :func:`get_effective_output_schema`, which the model path uses. That falls back
    to the worker platform default (``{findings: [{fact, source}], …}``) for any ``role: worker``
    without an explicit schema. Applying it here would silently impose a findings-schema on every
    harness worker — `examples/sdlc-pipeline` alone has a `developer` archetype that is
    ``role: worker`` + ``kind: harness`` with no schema, and it produces a diff, not findings. Every
    run of it would start failing validation and burning full harness retries to satisfy a contract
    nobody wrote.

    The platform default exists for structured inter-agent communication between model workers in
    the delegation pattern. A harness node produces artifacts. So: enforce what the author actually
    declared, and nothing more.
    """
    # Read defensively. This is optional metadata, and it is now read during PROMPT ASSEMBLY —
    # an AttributeError from a missing field would fail the whole node rather than the one thing
    # that could not be determined.
    if getattr(agent, "output_schema_disabled", False):
        return None
    schema = getattr(agent, "output_schema", None)
    return dict(schema) if schema is not None else None


def _artifact_from_session(
    final: str, messages: Sequence[str], schema: dict[str, Any]
) -> tuple[str, bool]:
    """The schema-conforming artifact this session produced, and whether it came from a message.

    A harness's captured output is its FINAL message — the adapter maps `output` from Claude Code's
    ``$.result``. An agent that emits a large artifact and then signs off ("the nine documents are
    above…") therefore hands the runtime a closing remark, and schema enforcement, seeing no JSON,
    spends whole sessions correcting an artifact that was already correct and already in hand.

    The messages were collected all along and used for one question-detection check. This looks
    back through them for the last one carrying an object that CONFORMS — conformance, not merely
    braces, so a tool-call echo or an intermediate sketch cannot outrank the real artifact.

    Returns the canonical object rather than the message that held it. The declared contract is the
    object; carrying its surrounding prose forward would put commentary into the stage artifact and
    the next stage's input. Selecting is not the same as annotating (bug 16) — nothing is added.
    """
    from swarmkit_runtime.skills._output_validator import (  # noqa: PLC0415
        extract_json_object,
        validate_all_skill_output,
    )

    def _conforming(text: str) -> dict[str, Any] | None:
        parsed = extract_json_object(text)
        if parsed is None or validate_all_skill_output(parsed, schema):
            return None
        return parsed

    if _conforming(final) is not None:
        return final, False
    for text in reversed(list(messages)):
        found = _conforming(text)
        if found is not None:
            return json.dumps(found), True
    # Nothing conformed anywhere. The final output stands, and enforcement reports on it as before —
    # this recovers a lost artifact, it does not invent one.
    return final, False


def _output_contract(schema: dict[str, Any]) -> str:
    """The declared output schema, stated to the agent as a contract.

    Delimited and labelled for the same reason retry envelopes are (`review/_prior_output.py`):
    the statement above it is the user's, this is the runtime's, and an agent that cannot tell them
    apart is being asked to trust unattributed instructions.
    """
    return (
        "<output-contract>\n"
        "Your final message must be a single JSON object conforming to this JSON Schema, "
        "with no prose, code fences or commentary around it:\n\n"
        f"{json.dumps(schema, indent=2)}\n"
        "</output-contract>"
    )


def _task_spec(agent: ResolvedAgent, state: SwarmState, workspace_root: Path | None) -> TaskSpec:
    """Assemble the checkpointed task (§6.0): the statement, workspace CLAUDE.md as a context file,
    the agent's declared skills as tool grants, and the base ref."""
    # NO fallback to agent.role. Running an agent with its own role name as the prompt is never
    # intended, costs real money, and produces a plausible-looking artifact that hides the fact that
    # the node received nothing. An empty statement is surfaced as such.
    statement = state.get("input", "") or ""
    context_files: dict[str, str] = {}
    if workspace_root is not None:
        claude_md = workspace_root / "CLAUDE.md"
        if claude_md.is_file():
            context_files["CLAUDE.md"] = claude_md.read_text()
    # Tell the agent the shape it is being held to. `output_schema` was a POST-HOC check only, so
    # a harness agent was never shown its contract and had to discover it from correction feedback
    # — one run invented its own 7-key document against a declared 22-field schema, which is a
    # reasonable thing to do when nothing said otherwise. Each correction is a full agent session,
    # so learning the shape by failing it costs two of them before the first plausible attempt.
    schema = _harness_output_schema(agent)
    if schema is not None and statement:
        statement = f"{statement}\n\n{_output_contract(schema)}"
    # The GATEWAY's names, not skill ids. This field held `skill.id` — a name that exists nowhere
    # downstream: the gateway advertises `<server>__<tool>` and the harness mangles that again. A
    # grant built from skill ids matches nothing, so constraining an agent denied every real tool.
    # Only `mcp_tool` skills appear; a prompt-only or built-in skill has no gateway tool to grant.
    from swarmkit_runtime.mcp._gateway import AGENT_SERVER_ID, GATEWAY_NAME_SEP  # noqa: PLC0415

    mcp_tools = tuple(
        # A skill with pinned arguments is advertised under its own id (desktop-stacks.md §2).
        f"{server}{GATEWAY_NAME_SEP}{skill_id if pinned else tool}"
        for server, tool, _, skill_id, pinned in _granted_mcp_tools(agent)
    ) + tuple(
        f"{AGENT_SERVER_ID}{GATEWAY_NAME_SEP}{skill.id}" for skill in _granted_agent_skills(agent)
    )
    # The archetype's (or the agent's own) `prompt.system`. It was never read here, so a harness
    # agent ran without the instructions its author wrote — tutorial 17's "You implement exactly
    # the change described" included — and nothing said so (#1098).
    system_prompt = str((getattr(agent, "prompt", None) or {}).get("system") or "").strip()
    return TaskSpec(
        statement=statement,
        context_files=context_files,
        mcp_tools=mcp_tools,
        base_ref="HEAD",
        system_prompt=system_prompt,
    )


def _usage_summary(event: Any) -> str:
    """Token/cost tick for the progress stream — counts only, never content."""
    parts = []
    if getattr(event, "input_tokens", 0) or getattr(event, "output_tokens", 0):
        parts.append(f"{event.input_tokens:,} in / {event.output_tokens:,} out")
    cost = getattr(event, "cost_usd", 0.0) or 0.0
    if cost:
        parts.append(f"${cost:.4f}")
    return " · ".join(parts) or "usage"


#: Written into the sandbox by the runtime, never by the agent — excluded from the collected diff
#: so it is not presented as authored work. It also carries the gateway's bearer token.
_MCP_CONFIG_NAME = ".swarmkit-mcp.json"
#: The harness's exit report (`spec.report`) lands in the sandbox root too; the executor deletes it
#: once read, but a run cancelled mid-read must not leave it to be diffed as authored work.
_RUNTIME_WRITTEN: tuple[str, ...] = (_MCP_CONFIG_NAME, REPORT_FILE_NAME)


async def _record(
    governance: GovernanceProvider, event_type: str, agent_id: str, payload: dict[str, Any]
) -> None:
    await governance.record_event(
        AuditEvent(
            event_type=event_type,
            agent_id=agent_id,
            timestamp=datetime.now(tz=UTC),
            payload=payload,
        )
    )


@asynccontextmanager
async def _persistent_dir(path: Path) -> AsyncIterator[SandboxHandle]:
    """A non-isolated, persistent working directory. Unlike the worktree it is NOT torn down and NOT
    reset to a base ref — the harness edits it in place, so a session-scoped harness (e.g. Claude
    Code, whose project memory is keyed to cwd) accumulates state across runs. The isolation of the
    worktree is traded for persistence; the diff it produces is informational, not an isolation
    boundary."""
    path.mkdir(parents=True, exist_ok=True)
    yield SandboxHandle(root=path, kind="directory", network="deny")


@dataclass(frozen=True)
class _RelayCtx:
    """Everything the relay path needs, bundled. ``on_unanswerable``/``driver``/``max_wait`` come
    from the adapter's ``interaction`` block; a harness with no relay driver leaves this at defaults
    and an out-of-grant request aborts (unchanged)."""

    on_unanswerable: str = "abort"
    driver_mode: str | None = None  # the adapter's interaction.driver (e.g. "park-resume")
    driver: InteractionDriver = field(default_factory=NoInteractionDriver)
    review_queue: ReviewQueue | None = None
    max_wait_seconds: float | None = None
    topology_id: str = ""
    # §6.3 input escalation: a model provider + classifier model enable question detection. Absent ⇒
    # input requests are not detected (the harness node stays permission-relay + abort).
    model_provider: ModelProviderProtocol | None = None
    classifier_model: str | None = None
    # §6.2.3 trust accrual: repeated operator approvals of an (archetype, capability) accrue toward
    # an allowlist-changeset proposal. Absent (no root / no archetype) ⇒ no accrual.
    trust: TrustStore | None = None
    archetype: str | None = None


def _relay_ctx(
    agent: ResolvedAgent,
    root: Path | None,
    driver: InteractionDriver | None,
    review_queue: ReviewQueue | None,
    model_provider: ModelProviderProtocol | None = None,
) -> _RelayCtx:
    """Assemble the relay context from the adapter spec + injected (test) overrides."""
    on_unanswerable = "abort"
    driver_mode: str | None = None
    max_wait: float | None = None
    if root is not None:
        spec = load_adapter_specs(root).get(agent.executor.adapter_id)
        if spec is not None:
            on_unanswerable = spec.on_unanswerable
            driver_mode = spec.interaction_driver
            max_wait = spec.max_approval_wait_seconds
    return _RelayCtx(
        on_unanswerable=on_unanswerable,
        driver_mode=driver_mode,
        driver=driver if driver is not None else NoInteractionDriver(),
        model_provider=model_provider,
        classifier_model=agent.executor.config.get("classifier_model"),
        review_queue=review_queue
        if review_queue is not None
        else (FileReviewQueue(root) if root else None),
        max_wait_seconds=max_wait,
        trust=TrustStore(root, threshold=_trust_threshold(agent)) if root else None,
        archetype=agent.source_archetype,
    )


def _trust_threshold(agent: ResolvedAgent) -> int:
    """Operator-tunable N (approvals before an allowlist proposal) — from the archetype's
    ``executor.config.trust_threshold``; defaults to the store's built-in (5)."""
    raw = agent.executor.config.get("trust_threshold")
    try:
        return int(raw) if raw is not None else 5
    except (TypeError, ValueError):
        return 5


def _container_disabled() -> bool:
    """The global kill-switch: ``SWARMKIT_DISABLE_CONTAINER_SANDBOX`` forces the native worktree for
    every archetype regardless of adapter config (executor-container-sandbox.md). Always wins, so an
    environment with no container runtime is never trapped by an archetype that insists on one."""
    return os.environ.get("SWARMKIT_DISABLE_CONTAINER_SANDBOX", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _sandbox_for(
    agent: ResolvedAgent,
    root: Path,
    base_ref: str,
    sandbox_spec: SandboxSpec | None = None,
    env_keys: tuple[str, ...] = (),
    mcp_configs: Mapping[str, Any] | None = None,
) -> tuple[Any, bool]:
    """Choose the harness's execution sandbox. Precedence (most-specific first, but *disable always
    wins*):

    1. ``SWARMKIT_DISABLE_CONTAINER_SANDBOX`` set → native worktree, whatever the adapter says.
    2. adapter/config ``sandbox.kind == container`` → the container tier (opt-in).
    3. ``executor.config.working_dir`` set → a persistent directory (session-scoped harness).
    4. else → an isolated, ephemeral git worktree (the default; today's behaviour).

    Returns ``(context_manager, persistent)``."""
    spec = _effective_sandbox(agent, sandbox_spec)
    if spec is not None and spec.is_container and not _container_disabled():
        cm = container_sandbox(
            root,
            base_ref,
            spec,
            adapter_id=agent.executor.adapter_id,
            env_keys=env_keys,
            mcp_configs=mcp_configs,
        )
        return cm, False
    if spec is not None and spec.is_container and _container_disabled():
        _logger.info("container sandbox disabled by env; using native worktree for %s", agent.id)

    working_dir = agent.executor.config.get("working_dir")
    if working_dir:
        wd = Path(working_dir)
        resolved = wd if wd.is_absolute() else (root / wd)
        return _persistent_dir(resolved.resolve()), True
    return worktree_sandbox(root, base_ref), False


def _effective_sandbox(
    agent: ResolvedAgent, from_adapter: SandboxSpec | None
) -> SandboxSpec | None:
    """Merge the adapter's ``sandbox`` block with a per-archetype ``executor.config.sandbox``
    override. The override wins (same pattern as ``working_dir`` / ``allowed_tools``); absent both
    ⇒ ``None`` (worktree)."""
    override = agent.executor.config.get("sandbox")
    if override:
        return SandboxSpec.from_raw(dict(override))
    return from_adapter


async def run_harness_node(
    agent: ResolvedAgent,
    state: SwarmState,
    governance: GovernanceProvider,
    *,
    workspace_root: Path | Any = None,
    executor: Executor | None = None,
    driver: InteractionDriver | None = None,
    review_queue: ReviewQueue | None = None,
    model_provider: ModelProviderProtocol | None = None,
    mcp_manager: Any = None,
) -> dict[str, Any]:
    """Execute an agent whose ``executor.kind`` is not ``model``.

    Returns the standard node result dict. Errors (preflight, sandbox, no result) become a failure
    result, never an exception — a harness node fails on an edge rather than crashing the graph.
    ``executor`` / ``driver`` / ``review_queue`` are injectable for testing; in production they are
    built from ``agent.executor`` + the workspace. ``mcp_manager`` supplies the workspace's MCP
    server configs so a container-sandboxed harness can reach http MCP servers (stdio ones warn).
    """
    agent_id = agent.id
    # Label harness runs by the adapter id (`claude-code`), not the generic `harness` kind.
    kind = agent.executor.adapter_id
    root = Path(workspace_root) if workspace_root is not None else None

    try:
        runner = executor if executor is not None else _build_executor(agent.executor, root)
    except ExecutorError as exc:
        await _record(governance, "executor.failed", agent_id, {"kind": kind, "reason": str(exc)})
        return _make_failure(agent_id, f"[harness:{kind}] unavailable: {exc}")

    if root is None:
        reason = "no workspace root available to provision a harness sandbox"
        await _record(governance, "executor.failed", agent_id, {"kind": kind, "reason": reason})
        return _make_failure(agent_id, f"[harness:{kind}] {reason}")

    budget = _budget_from_config(dict(agent.executor.config))
    task = _task_spec(agent, state, root)
    if not task.statement.strip():
        # Refuse to launch a harness with no task. This used to fall back to the agent's ROLE NAME
        # as the prompt, so a node that received nothing still spawned the CLI, answered a one-word
        # question, returned success and wrote a plausible artifact — a run that got no input was
        # indistinguishable from one that did its job, for real money. A harness with an empty
        # statement is always a wiring mistake; say so instead of guessing.
        reason = "empty input: nothing to work on (no upstream artifact and no pipeline payload)"
        await _record(governance, "executor.failed", agent_id, {"kind": kind, "reason": reason})
        return _make_failure(agent_id, f"[harness:{kind}] {reason}")
    relay = _relay_ctx(agent, root, driver, review_queue, model_provider)
    return await _execute(
        agent, state, governance, runner, task, budget, root, kind, relay, mcp_manager
    )


class _Meter:
    """Accumulates the harness run's usage for the trace step (§5 observability parity)."""

    def __init__(self) -> None:
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_tokens = 0
        self.vendor_cost = 0.0
        self.has_vendor_cost = False
        self.tool_calls: list[ToolCall] = []

    def add_usage(self, event: ExecUsage) -> None:
        self.input_tokens += event.input_tokens
        self.output_tokens += event.output_tokens
        self.cached_tokens += event.cached_tokens
        if event.cost_usd is not None:
            self.vendor_cost += event.cost_usd
            self.has_vendor_cost = True

    def cost(self, ref: str) -> float:
        """Vendor-reported cost is authoritative; else fall back to the price table by ``ref`` (the
        exact model/harness fallback model nodes already use). Unpriced ⇒ 0.0, never guessed."""
        if self.has_vendor_cost:
            return self.vendor_cost
        return estimate_cost(ref, self.input_tokens, self.output_tokens) if ref else 0.0


def _price_key(config: Mapping[str, Any], ref: str) -> str:
    """What a harness run is priced by: the MODEL it ran, when the archetype names one. ``ref`` is
    the adapter id (``copilot``, ``claude-code``), which no price table has an entry for, so a
    harness that reports tokens but no cost of its own was always recorded as $0.00 (#1096)."""
    model = config.get("model")
    return model if isinstance(model, str) and model else ref


def _record_trace_step(
    agent: ResolvedAgent,
    kind: str,
    ref: str,
    start_ts: float,
    meter: _Meter,
    cost_usd: float,
    terminal: ExecResult | None,
    diff: str,
) -> None:
    """Append an :class:`AgentStep` to the active run trace so a harness node's tokens, cost, and
    tool calls roll into the run totals, the OTel span tree, and the metrics — just like a model
    node. No-op when there is no active trace (e.g. a direct unit-test call)."""
    from swarmkit_runtime.langgraph_compiler._compiler import get_active_trace  # noqa: PLC0415

    trace = get_active_trace()
    if trace is None:
        return
    end_ts = datetime.now(tz=UTC).timestamp()
    status = terminal.status if terminal is not None else "failure"
    output = terminal.output if terminal is not None else None
    # The RESULT's length, which is what the field is documented as and what a reader needs. It
    # was `len(diff) or len(output)`, so a run that touched any file reported its DIFF size: two
    # executions producing a 56 KB artifact and a 14 KB one both recorded 400 — the size of the
    # runtime's own scratch files in a fresh worktree. The one field an operator would reach for to
    # tell a full artifact from an empty one could not tell them apart. The diff has its own size.
    result_length = len(output) if isinstance(output, str) else 0
    diff_length = len(diff)
    trace.add_step(
        AgentStep(
            agent_id=agent.id,
            model=ref or kind,
            parent_agent=current_parent_agent(),
            role=agent.role,
            start_time=start_ts,
            end_time=end_ts,
            duration_ms=int((end_ts - start_ts) * 1000),
            input_tokens=meter.input_tokens,
            output_tokens=meter.output_tokens,
            total_tokens=meter.input_tokens + meter.output_tokens,
            cost_usd=cost_usd,
            tool_calls=meter.tool_calls,
            result_length=result_length,
            diff_length=diff_length,
            error=None if status == "success" else status,
            executor_kind=kind,
            executor_ref=ref,
        )
    )


def _granted_mcp_tools(agent: ResolvedAgent) -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """The agent's granted MCP tools as ``(server_id, tool_name, description, skill_id)`` — one per
    ``mcp_tool`` skill. These are exactly what the gateway re-exposes to the harness.

    The skill id rides along because `requires:` names skills while the permission seam sees tools;
    this is the one place both are known without re-deriving anything."""
    from swarmkit_runtime.skills import impl_get  # noqa: PLC0415
    from swarmkit_runtime.skills._pinned import pinned_arguments  # noqa: PLC0415

    out: list[tuple[str, str, str, str, dict[str, Any]]] = []
    for skill in agent.skills:
        impl = getattr(skill.raw, "implementation", None)
        if impl is None or impl_get(impl, "type") != "mcp_tool":
            continue
        server = str(impl_get(impl, "server") or "")
        tool = str(impl_get(impl, "tool") or "")
        desc = str(getattr(getattr(skill.raw, "metadata", None), "description", "") or "")
        if server and tool:
            out.append((server, tool, desc, skill.id, pinned_arguments(skill)))
    return out


def _granted_agent_skills(agent: ResolvedAgent) -> list[Any]:
    """The agent's granted `agent` skills — offered to the harness as `agent__<skill>` gateway
    tools (a2a-interop.md), so a harness node can delegate to another topology or a remote agent
    under the same governance a model node would."""
    from swarmkit_runtime.skills import impl_get  # noqa: PLC0415

    return [
        skill
        for skill in agent.skills
        if impl_get(getattr(skill.raw, "implementation", None), "type") == "agent"
    ]


async def _wire_mcp_gateway(
    stack: AsyncExitStack,
    agent: ResolvedAgent,
    adapter_spec: Any,
    mcp_manager: Any,
    governance: GovernanceProvider,
    sandbox: SandboxHandle,
    task: TaskSpec,
) -> tuple[TaskSpec, Any]:
    """If the adapter opts into ``task.mcp_config`` and the agent has granted MCP tools, start the
    ephemeral governed gateway (on ``stack``, torn down with the run), write the harness-native MCP
    config into the sandbox, and return the task with ``mcp_config`` pointing at it. Otherwise the
    task is unchanged (no gateway, no config) — a harness with no MCP grants is untouched."""
    if adapter_spec is None:
        return task, None
    if not any(g.when == "task.mcp_config" for g in adapter_spec.launch.optional_args):
        return task, None  # the adapter's harness has no --mcp-config seam
    granted = _granted_mcp_tools(agent) if mcp_manager is not None else []
    agent_skills = _granted_agent_skills(agent)
    if not granted and not agent_skills:
        return task, None

    from swarmkit_runtime.executors._container import _HOST_ALIAS  # noqa: PLC0415
    from swarmkit_runtime.mcp._gateway import (  # noqa: PLC0415
        build_agent_gateway_tools,
        build_gateway_tools,
        mcp_gateway,
    )

    # In a container, bind all interfaces + advertise host.docker.internal so the container reaches
    # the gateway on the host (the container adds --add-host + allowlists the alias); else loopback.
    in_container = sandbox.kind == "container"
    bind_host = "0.0.0.0" if in_container else "127.0.0.1"
    advertise = _HOST_ALIAS if in_container else None

    tools = (
        build_gateway_tools(granted, mcp_manager) if mcp_manager is not None else []
    ) + build_agent_gateway_tools(agent_skills)
    gw = await stack.enter_async_context(
        mcp_gateway(
            tools,
            mcp_manager,
            governance,
            agent_id=agent.id,
            host=bind_host,
            advertise_host=advertise,
            # The same ordering rules the model path enforces. A `requires:` that held on one
            # executor and not the other would make the guarantee depend on how a node happens to
            # run, which is exactly what the executor seam exists to prevent.
            requires=agent.requires,
        )
    )
    # Prove it SERVES before handing its config to the harness. A gateway that bound, reported a
    # port and was audited with all its tools can still serve nothing — and the cost of finding
    # that out later is a whole harness session that ran without any of them.
    from swarmkit_runtime.mcp._gateway import gateway_serves  # noqa: PLC0415

    if not await gateway_serves(gw.url, gw.token):
        await _record(
            governance,
            "executor.mcp_gateway_dead",
            agent.id,
            {"tools": len(tools), "url": gw.url},
        )
        raise ExecutorError(
            f"the MCP gateway for {agent.id!r} came up on {gw.url} but does not serve its "
            f"endpoint — the agent would run without any of its {len(tools)} granted tools"
        )

    config_path = Path(sandbox.root) / _MCP_CONFIG_NAME
    config_path.write_text(json.dumps(gw.harness_config(), indent=2), encoding="utf-8")
    await _record(
        governance,
        "executor.mcp_gateway",
        agent.id,
        {"tools": [t.name for t in tools], "url": gw.url},
    )
    return replace(task, mcp_config=str(config_path)), gw


async def _execute(  # noqa: PLR0912, PLR0915
    agent: ResolvedAgent,
    state: SwarmState,
    governance: GovernanceProvider,
    runner: Executor,
    task: TaskSpec,
    budget: BudgetEnvelope,
    root: Path,
    kind: str,
    relay: _RelayCtx,
    mcp_manager: Any = None,
) -> dict[str, Any]:
    agent_id = agent.id
    mcp_configs = getattr(mcp_manager, "configs", None)
    ref = agent.executor.ref or ""
    holder: dict[str, str | None] = {"run_id": None}
    meter = _Meter()
    start_ts = datetime.now(tz=UTC).timestamp()

    async def _cancel() -> None:
        run_id = holder["run_id"]
        if run_id is not None:
            await runner.cancel(run_id)

    adapter_spec = load_adapter_specs(root).get(agent.executor.adapter_id)
    sandbox_spec = adapter_spec.sandbox if adapter_spec is not None else None
    env_keys = adapter_spec.env_keys() if adapter_spec is not None else ()
    sandbox_cm, persistent = _sandbox_for(
        agent, root, task.base_ref or "HEAD", sandbox_spec, env_keys, mcp_configs
    )
    try:
        async with sandbox_cm as sandbox, AsyncExitStack() as gateway_stack:
            report = runner.preflight(task, sandbox)
            if not report.ok:
                await _record(
                    governance, "executor.failed", agent_id, {"kind": kind, "reason": report.reason}
                )
                return _make_failure(
                    agent_id, f"[harness:{kind}] preflight failed: {report.reason}"
                )

            # Stand up the governed MCP gateway (if the adapter opts in + the agent has MCP grants)
            # and point the harness at it via task.mcp_config; torn down with the run.
            task, gateway = await _wire_mcp_gateway(
                gateway_stack, agent, adapter_spec, mcp_manager, governance, sandbox, task
            )

            # Deliver the task's context files into the working tree. A harness reads its context
            # from there — that is why `CLAUDE.md` works at all — and this field was assembled and
            # then never delivered, so a harness agent ran without the conventions a model agent is
            # given. Recorded, because "the agent had the project's rules" is an auditable claim.
            delivered = deliver_context_files(sandbox, task.context_files)
            if delivered:
                await _record(
                    governance,
                    "executor.context_delivered",
                    agent_id,
                    {"kind": kind, "files": list(delivered)},
                )

            started: dict[str, Any] = {"kind": kind}
            if task.system_prompt:
                # How, not what: the prompt's text is the author's, and its length is enough to
                # show it was delivered.
                started["system_prompt"] = {
                    "delivery": system_prompt_delivery(adapter_spec),
                    "chars": len(task.system_prompt),
                }
            await _record(governance, "executor.started", agent_id, started)

            park_resume = (
                relay.on_unanswerable == "relay"
                and relay.driver_mode == "park-resume"
                and relay.review_queue is not None
            )
            terminal: ExecResult | None = None
            resume_token: str | None = None
            pending_answer: str | None = None
            granted: list[str] = []
            answered: dict[str, str] = {}  # §6.3 session memo: never ask the same question twice
            rounds = 0
            #: Every assistant message of the SESSION. A round's messages were collected, used for
            #: one yes/no question-detection check, and dropped — so an agent that emitted its
            #: artifact in a message and then signed off left the runtime holding 68 KB it threw
            #: away, keeping only the closing remark.
            session_messages: list[str] = []
            while True:
                round_denials: list[ExecApprovalRequested] = []
                round_messages: list[str] = []
                round_native_input: ExecInputRequested | None = None
                round_did_work = False
                aborted = False
                stream = runner.run(
                    task,
                    sandbox,
                    budget,
                    resume_token=resume_token,
                    granted=tuple(granted),
                    answer=pending_answer,
                )
                async for event in enforce_budget(stream, budget, cancel=_cancel):
                    if isinstance(event, ExecStarted):
                        holder["run_id"] = event.run_id
                        emit_progress(ProgressEvent(agent_id, "started", f"{kind} started"))
                    elif isinstance(event, ExecUsage):
                        meter.add_usage(event)
                        emit_progress(ProgressEvent(agent_id, "usage", _usage_summary(event)))
                    elif isinstance(event, ExecMessage):
                        round_messages.append(event.text)
                        session_messages.append(event.text)
                        # summary is the first line only; the full text is `detail`, which serve
                        # never publishes — a harness message can quote a file, and a file can
                        # quote a credential.
                        emit_progress(
                            ProgressEvent(
                                agent_id, "message", summarize(event.text), detail=event.text
                            )
                        )
                    elif isinstance(event, ExecToolCall):
                        round_did_work = True
                        # `result_length` is the length of the RESULT. It used to be given
                        # len(input_summary) — the length of the ARGUMENTS — so a tool that
                        # returned nothing still showed a healthy-looking number, purely because
                        # its input was long. A `view_image` on a path that does not resolve
                        # recorded exactly like one that returned an image, which is how a design
                        # agent could describe screens it never saw with nothing in the trace to
                        # say so. Carry the outcome instead of inventing one.
                        # `event.status` is already normalized to ok/error/"" across harnesses
                        # (see `normalize_tool_status`), so this stays vendor-agnostic.
                        meter.tool_calls.append(
                            ToolCall(
                                tool_name=event.tool,
                                arguments={"input": event.input_summary}
                                if event.input_summary
                                else {},
                                error="tool reported failure" if event.status == "error" else None,
                            )
                        )
                        # Most harnesses report a tool's invocation and its OUTCOME as two separate
                        # events, so the live stream would otherwise print the same tool twice with
                        # nothing to tell the two lines apart. Mark the outcome when there is one —
                        # a watching operator needs to see the failure, not a repeated name.
                        outcome = {"ok": " ✓", "error": " ✗"}.get(event.status, "")
                        emit_progress(
                            ProgressEvent(
                                agent_id,
                                "tool",
                                f"{event.tool}({summarize(str(event.input_summary), 60)}){outcome}",
                                detail=str(event.input_summary),
                            )
                        )
                    elif isinstance(event, ExecApprovalRequested):
                        emit_progress(
                            ProgressEvent(
                                agent_id,
                                "interaction",
                                f"awaiting approval: {event.capability}",
                                detail=event.rationale or "",
                            )
                        )
                        if park_resume:
                            round_denials.append(event)  # resolve after the stream, then relaunch
                            continue
                        await _cancel()  # no relay driver: deny / abort — never hang.
                        terminal = ExecResult(
                            status="needs_approval",
                            exit_metadata={"denied": _interaction_summary(event)},
                        )
                        aborted = True
                        break
                    elif isinstance(event, ExecInputRequested):
                        if park_resume:
                            round_native_input = event  # a native question event; resolve below
                            continue
                        await _cancel()
                        terminal = ExecResult(
                            status="needs_approval",
                            exit_metadata={"denied": _interaction_summary(event)},
                        )
                        aborted = True
                        break
                    elif isinstance(event, ExecResult):
                        terminal = event

                if aborted or not park_resume or rounds >= _MAX_RELAY_ROUNDS:
                    break

                # (a) permission denials → relaunch with the expanded grant (§6.2)
                if round_denials:
                    newly, notes = await _resolve_denials(
                        round_denials, agent_id, governance, relay, set(granted)
                    )
                    token = runner.resume_token(holder["run_id"] or "")
                    if not newly or token is None:
                        break  # nothing new approved / can't resume — denied terminal stands
                    granted.extend(newly)
                    # A comment becomes the resume statement, so the harness reads the condition
                    # attached to its permission rather than just finding the tool unblocked.
                    resume_token, pending_answer = token.value, (notes or None)
                    rounds += 1
                    continue

                # (b) input request → relaunch with the resolved answer (§6.3)
                request = round_native_input or await _detect_input(
                    round_messages, did_work=round_did_work, relay=relay
                )
                if request is None or request.question in answered:
                    break  # no question (or already answered this session) — done
                ans = await resolve_input(
                    request,
                    agent_id=agent_id,
                    topology_id=relay.topology_id,
                    governance=governance,
                    review_queue=relay.review_queue,  # type: ignore[arg-type]
                    max_wait_seconds=relay.max_wait_seconds,
                )
                token = runner.resume_token(holder["run_id"] or "")
                if not ans or token is None:
                    break  # no answer / can't resume — never hangs
                answered[request.question] = ans
                resume_token, pending_answer = token.value, ans
                rounds += 1

            # A harness that reached NONE of its granted tools is not a successful run of that
            # agent — it is a successful run of a different, toolless agent. One run's gateway
            # advertised 33 tools, recorded them in `executor.mcp_gateway`, and then served none:
            # the session's own probes came back empty, the agent wrote nine "no source access"
            # stubs, and because that output was well-formed JSON satisfying `output_schema`, every
            # downstream check passed and it replaced a complete artifact from a prior execution.
            #
            # `listed` is the signal, not `called`: an MCP client asks for the tool list at session
            # init, so it is non-zero for any session that CONNECTED, while an agent legitimately
            # needing no tool would still have listed them.
            if terminal is not None and terminal.status == "success" and gateway is not None:
                if not gateway.reached:
                    detail = (
                        f"the MCP gateway advertised {len(gateway.tools)} tool(s) and no session "
                        f"reached it — this agent ran without any of its granted tools"
                    )
                    await _record(
                        governance,
                        "executor.mcp_unreachable",
                        agent_id,
                        {
                            "kind": kind,
                            "advertised": len(gateway.tools),
                            "listed": gateway.listed,
                            "called": gateway.called,
                            "url": gateway.url,
                        },
                    )
                    return _make_failure(agent_id, f"[harness:{kind}] failure: {detail}")
                await _record(
                    governance,
                    "executor.mcp_usage",
                    agent_id,
                    {"kind": kind, "advertised": len(gateway.tools), "calls": gateway.called},
                )

            diff = ""
            if terminal is not None and terminal.status == "success":
                try:
                    # Excluding what the RUNTIME wrote. The diff is the agent's output artifact —
                    # it becomes the stage's artifact, the next stage's input, and what a human
                    # approves at a gate — so a runtime-written file appearing in it would be
                    # presented as authored work.
                    #
                    # `delivered` covers context files only. The MCP gateway config is written into
                    # the sandbox root too, and was NOT excluded — so every gated harness diff
                    # opened with `diff --git a/.swarmkit-mcp.json`, which is the runtime's own
                    # bearer token rendered as the agent's first change.
                    diff = await collect_diff(sandbox, [*delivered, *_RUNTIME_WRITTEN])
                except SandboxError:
                    # A persistent working_dir need not be a git repo — the diff is informational
                    # there, not an isolation boundary, so a missing repo is not a failure.
                    if not persistent:
                        raise

            cost_usd = meter.cost(_price_key(agent.executor.config, ref))
            _record_trace_step(agent, kind, ref, start_ts, meter, cost_usd, terminal, diff)
            return await _finish(
                governance,
                agent_id,
                kind,
                terminal,
                cost_usd,
                diff,
                _harness_output_schema(agent),
                session_messages,
            )
    except SandboxError as exc:
        await _record(governance, "executor.failed", agent_id, {"kind": kind, "reason": str(exc)})
        return _make_failure(agent_id, f"[harness:{kind}] sandbox error: {exc}")
    except ExecutorError as exc:
        # A harness failure is a NODE failure, not an exception out of the node. Only SandboxError
        # was caught here, so an executor problem raised after the sandbox opened — a gateway that
        # will not serve — escaped and killed the graph, and never reached the caller as
        # `node_errors`, which is what tells a retry loop the executor is broken rather than the
        # answer wrong.
        await _record(governance, "executor.failed", agent_id, {"kind": kind, "reason": str(exc)})
        return _make_failure(agent_id, f"[harness:{kind}] unavailable: {exc}")


async def _resolve_denials(
    denials: list[ExecApprovalRequested],
    agent_id: str,
    governance: GovernanceProvider,
    relay: _RelayCtx,
    already_granted: set[str],
) -> tuple[list[str], str]:
    """Resolve each denied capability via the relay orchestrator (policy → inbox → wait).

    Returns the newly-approved capabilities to expand the grant on the next relaunch, plus the
    operator's comments rendered for the agent — a conditional approval ("yes, but staging only")
    is a normal sign-off and is worthless if flattened to a boolean
    (design/details/human-decision-comments.md).
    """
    from swarmkit_runtime.review._decisions import (  # noqa: PLC0415
        HumanDecision,
        render_decisions,
    )

    assert relay.review_queue is not None  # park_resume guarantees it
    newly: list[str] = []
    decisions: list[HumanDecision] = []
    for req in denials:
        if not req.capability or req.capability in already_granted or req.capability in newly:
            continue
        decision = await resolve_relay(
            req,
            agent_id=agent_id,
            topology_id=relay.topology_id,
            governance=governance,
            review_queue=relay.review_queue,
            max_wait_seconds=relay.max_wait_seconds,
            trust=relay.trust,
            archetype=relay.archetype,
        )
        if decision.granted:
            newly.append(req.capability)
        if decision.comment:
            decisions.append(
                HumanDecision(
                    outcome="approve" if decision.granted else "reject",
                    identity=decision.responder,
                    comment=decision.comment,
                    scope=req.capability,
                )
            )
    return newly, render_decisions(decisions)


async def _detect_input(
    messages: list[str], *, did_work: bool, relay: _RelayCtx
) -> ExecInputRequested | None:
    """Detect a §6.3 input request from the harness's final message via the shared classifier —
    only when a model provider + classifier model are configured, the run took no action
    (structural pre-filter), and there is a final message. No model ⇒ no detection (opt-in)."""
    if relay.model_provider is None or not relay.classifier_model or not messages:
        return None
    if not should_classify(artifact_present=did_work):
        return None
    return await classify_input_request(
        messages[-1], model_provider=relay.model_provider, model=relay.classifier_model
    )


def _interaction_summary(event: ExecApprovalRequested | ExecInputRequested) -> str:
    if isinstance(event, ExecApprovalRequested):
        return f"approval:{event.capability}"
    return f"input:{event.question}"


async def _finish(
    governance: GovernanceProvider,
    agent_id: str,
    kind: str,
    terminal: ExecResult | None,
    cost_usd: float,
    diff: str,
    schema: dict[str, Any] | None = None,
    session_messages: Sequence[str] = (),
) -> dict[str, Any]:
    if terminal is None:
        # The executor emits a synthetic terminal carrying the exit code + stderr tail, so reaching
        # here means the stream ended without even that. Keep the bare message as the last resort.
        await _record(governance, "executor.result", agent_id, {"kind": kind, "status": "failure"})
        return _make_failure(agent_id, f"[harness:{kind}] failure: no result event")

    await _record(
        governance,
        "executor.result",
        agent_id,
        {
            "kind": kind,
            "status": terminal.status,
            "cost_usd": cost_usd,
            "diff_bytes": len(diff),
            "exit_metadata": dict(terminal.exit_metadata),
        },
    )

    if terminal.status == "success":
        # A harness whose terminal event carries no answer (Copilot CLI's `result` is status and
        # usage only; opencode's is a step marker) said it in its last message. "completed" was all
        # such a run returned, with the answer sitting in the session it had already recorded.
        last = next((m for m in reversed(session_messages) if m.strip()), None)
        summary = terminal.output if isinstance(terminal.output, str) else (last or "completed")
        if schema is not None:
            summary, recovered = _artifact_from_session(summary, session_messages, schema)
            if recovered:
                # Never silent. A run whose artifact came from an earlier message is a run whose
                # final message was NOT the artifact, and that is worth seeing — it is the shape
                # that used to cost a full correction session to discover.
                await _record(
                    governance,
                    "executor.artifact_recovered",
                    agent_id,
                    {"kind": kind, "chars": len(summary), "messages": len(session_messages)},
                )
        # NOTHING is appended to a SUCCESSFUL result, and nothing prefixed. Both ends were display
        # artifacts the recorder added; the agent wrote neither. Baked into the output they become
        # part of the artifact — a design spec whose first bytes are a provenance claim its author
        # can prove false, and whose last bytes are ` (+N bytes diff)`.
        #
        # The suffix was the same bug as the prefix, at the other end of the string, and it was
        # worse: for a schema-bound agent whose contract is JSON it makes the artifact unparseable,
        # so `_enforce_harness_output_schema` reports "output is not valid JSON" instead of the
        # field-specific errors it exists to produce. The correction retries then carry the one
        # message the agent cannot act on, and cannot succeed by construction — two full harness
        # sessions spent re-sending it. On non-schema runs it was merely cosmetic, which is how it
        # survived: harmless noise until the contract is machine-checked.
        #
        # `diff_bytes` is telemetry and is already in the `executor.result` audit payload above,
        # which is where a display annotation belongs.
        #
        # Failure results keep the prefix (see `_make_failure` above): those ARE the runtime
        # speaking, and saying so is the point.
        result = _make_result(agent_id, summary)
        # Surface the produced diff (not just its byte count) so a funnel gate's deterministic
        # validate layers — slice_budget, cited_change — can enforce on the change itself.
        if diff:
            result["diff"] = diff
            # AND into graph state. The line above feeds the funnel's validate layers, which read
            # this dict directly; without the state key the diff stopped at the node boundary.
            result["diffs"] = {agent_id: diff}
        return result

    reason = terminal.exit_metadata.get("reason") or terminal.exit_metadata.get("denied") or ""
    # A harness that died before emitting its own result carries the process exit + stderr tail.
    # Without them the record was the 46-character "failure: no result event" and the actual cause
    # — a bad flag, a missing credential, a crash — sat unread in a pipe nobody drained.
    rc = terminal.exit_metadata.get("returncode")
    tail = str(terminal.exit_metadata.get("stderr_tail") or "")
    if not reason and rc is not None:
        reason = f"exit {rc}"
        if tail:
            reason = f"{reason}: {_tail_snippet(tail)}"
    return _make_failure(agent_id, f"[harness:{kind}] {terminal.status}: {reason}".rstrip(": "))


def _tail_snippet(tail: str, *, lines: int = 5, limit: int = 600) -> str:
    """The last few stderr lines, bounded — enough to name the cause without pasting a log."""
    snippet = " | ".join(tail.strip().splitlines()[-lines:])
    return snippet if len(snippet) <= limit else snippet[-limit:]
