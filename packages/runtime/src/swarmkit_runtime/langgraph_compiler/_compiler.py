"""Core compiler: ResolvedTopology → compiled LangGraph StateGraph.

See ``design/details/langgraph-compiler.md``.
"""

from __future__ import annotations

import logging
import os
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from swarmkit_runtime._run_scope import current_run_id
from swarmkit_runtime._stop_requests import stop_requested
from swarmkit_runtime.governance import AuditEvent, DecisionSkillBinding, GovernanceProvider
from swarmkit_runtime.mcp._approvals import parking_enabled
from swarmkit_runtime.model_providers import CompletionResponse, Message, MockModelProvider
from swarmkit_runtime.model_providers._registry import ModelProviderProtocol, ProviderRegistry
from swarmkit_runtime.resolver import ResolvedAgent, ResolvedTopology
from swarmkit_runtime.trace import AgentStep, RunTrace

from . import _parked as _parked_store
from ._dag import _has_dag_deps, _run_dag  # noqa: F401
from ._decision_gate import evaluate_post_output
from ._delegation import _dispatch_response
from ._drift import _create_drift_observer, _handle_drift_result, _is_error_passthrough
from ._harness_node import _harness_output_schema
from ._helpers import (
    _check_governance,
    _check_trust,
    _log_verbose_request,
    _log_verbose_response,
    _make_result,
    _progress,
    _record_completion,
)
from ._output_gov import _finalize_text_result, _validate_and_correct  # noqa: F401
from ._parked import ToolApprovalDeferredError, TurnParked
from ._prompts import (
    _build_completion_request,
    _build_prompt_messages,
    _build_system_prompt,
    _build_tools,
    _get_completed_children,
)
from ._resume_turn import resume_parked_turn
from ._run_context import (
    current_parent_agent,
    reset_parent_agent,
    set_current_agent,
    set_parent_agent,
)
from ._sentinels import (
    TASK_PLAN_ACTIVE,
    AgentStatus,
    delegated_child,
    is_delegated,
    is_task_plan_status,
)
from ._state import PlanningConfig, SwarmState

_logger = logging.getLogger("swarmkit.funnels")

# Per-run active state. ContextVar (not a module global) so concurrent runs in one
# process — e.g. several jobs under `swarmkit serve` — don't clobber each other: asyncio
# copies the context when a task is created, so each run sees its own trace.
_active_trace_var: ContextVar[RunTrace | None] = ContextVar("swarmkit_active_trace", default=None)
# Parent-agent attribution is a ContextVar (see _run_context), not a module global — so
# concurrent delegated children attribute their parent correctly under asyncio.gather.


def set_active_trace(trace: RunTrace | None) -> None:
    """Set the active run trace for the current execution context."""
    _active_trace_var.set(trace)


def get_active_trace() -> RunTrace | None:
    """Return the active run trace for the current execution context, if any."""
    return _active_trace_var.get()


def compile_topology(
    topology: ResolvedTopology,
    *,
    model_provider: ModelProviderProtocol | None = None,
    provider_registry: ProviderRegistry | None = None,
    governance: GovernanceProvider,
    mcp_manager: Any = None,
    command_packs: Any = None,
    checkpointer: Any = None,
    workspace_root: Any = None,
    decision_skill_bindings: list[DecisionSkillBinding] | None = None,
    planning_config: PlanningConfig | None = None,
    synthesis_config: Any = None,
    memory_store: Any = None,
    governed_memory_store: Any = None,
    review_queue: Any = None,
    role_registry: Any = None,
    #: when supplied, every wiring site below records what it built into it, so a caller can ask
    #: which declarations no code path reached (`swarmkit_runtime.reachability`). Optional and
    #: write-only — nothing in the compile depends on it.
    ledger: Any = None,
) -> CompiledStateGraph:  # type: ignore[type-arg]
    """Compile a resolved topology into a runnable LangGraph graph.

    Each agent becomes a node. The root node is the entry point.
    Children are reachable via ``delegate_to_<child>`` tool calls that
    the root's model produces. The graph runs until the root returns a
    text response (no more delegation).

    Pass ``provider_registry`` for per-agent model resolution (each agent
    resolves to its own provider based on ``model.provider``). Pass
    ``model_provider`` as a shortcut when all agents share one provider.
    Pass ``mcp_manager`` for MCP tool execution.
    Pass ``checkpointer`` for state persistence (resume after HITL defer).
    Pass ``workspace_root`` for task plan disk persistence.
    """
    graph: StateGraph[Any] = StateGraph(SwarmState)
    agents = _collect_agents(topology.root)

    _bindings = decision_skill_bindings or []
    _planning = planning_config or PlanningConfig()
    if ledger is not None:
        # Recorded here because THIS is where a binding reaches a node — the merge already ran, and
        # what remains to be answered is whether anything consumes the survivors.
        for _b in _bindings:
            ledger.wired("decision_skill", f"{topology.id}:{_b.id}:{_b.trigger}")
    for agent in agents.values():
        agent_provider = _resolve_agent_provider(agent, provider_registry, model_provider)
        node_fn = _build_agent_node(
            agent,
            agent_provider,
            governance,
            agents,
            mcp_manager,
            command_packs,
            provider_registry,
            workspace_root=workspace_root,
            decision_skill_bindings=_bindings,
            planning_config=_planning,
            synthesis_config=synthesis_config,
            memory_store=memory_store,
            governed_memory_store=governed_memory_store,
        )
        # In-node funnel gate: wrap the node so a live run produces -> validates -> judges,
        # retrying the agent with the critique on failure. The structural invariant lives in the
        # gate subgraph.
        #
        # This used to require `review_queue is not None` as well, and NOTHING in the runtime ever
        # passed one — `WorkspaceRuntime.compile()` did not, so the guard was False on every run
        # serve or the CLI ever made and the wrap never happened. A declared `validate` and `judge`
        # were resolved, attached, validated and then inert; three specs shipped violating their
        # own schema's enums, and the judge's bounded retry — which exists to fix a draft BEFORE a
        # human is asked to read it — had never executed.
        #
        # The guard was also on the wrong dependency. The review queue is used by exactly one
        # thing here, the multi-party approver; `validate` needs nothing and `judge` needs only
        # governance. Three layers that need no queue were gated behind the one that does.
        if agent.funnel is not None:
            node_fn = _wrap_with_funnel_gate(
                node_fn,
                agent,
                topology.id,
                governance=governance,
                workspace_root=workspace_root,
                ledger=ledger,
                review_queue=review_queue,
                role_registry=role_registry,
            )
        graph.add_node(agent.id, node_fn)

    graph.add_edge(START, topology.root.id)
    _add_routing_edges(graph, topology.root, agents)

    if checkpointer is not None:
        return graph.compile(checkpointer=checkpointer)
    return graph.compile()


# ---- agent collection ---------------------------------------------------


def _resolve_agent_provider(
    agent: ResolvedAgent,
    registry: ProviderRegistry | None,
    fallback: ModelProviderProtocol | None,
) -> ModelProviderProtocol:
    """Resolve the model provider for a single agent.

    Uses the agent's ``model.provider`` field to look up in the registry.
    Falls back to the explicit ``fallback`` provider if no registry is
    given or the provider isn't found.
    """
    if registry is not None:
        provider_id = os.environ.get("SWARMKIT_PROVIDER") or (agent.model or {}).get("provider")
        if provider_id:
            provider = registry.get(provider_id)
            if provider is not None:
                return provider
    if fallback is not None:
        return fallback
    return MockModelProvider()


def _collect_agents(root: ResolvedAgent) -> dict[str, ResolvedAgent]:
    agents: dict[str, ResolvedAgent] = {}

    def walk(agent: ResolvedAgent) -> None:
        agents[agent.id] = agent
        for child in agent.children:
            walk(child)

    walk(root)
    return agents


# ---- node construction --------------------------------------------------


def _build_agent_node(  # noqa: PLR0915
    agent: ResolvedAgent,
    model_provider: ModelProviderProtocol,
    governance: GovernanceProvider,
    all_agents: dict[str, ResolvedAgent],
    mcp_manager: Any = None,
    command_packs: Any = None,
    provider_registry: ProviderRegistry | None = None,
    workspace_root: Any = None,
    decision_skill_bindings: list[DecisionSkillBinding] | None = None,
    planning_config: PlanningConfig | None = None,
    synthesis_config: Any = None,
    memory_store: Any = None,
    governed_memory_store: Any = None,
) -> Any:
    """Build an async node function for one agent."""
    drift_observer = _create_drift_observer(agent)
    _ds_bindings = decision_skill_bindings or []
    _planning = planning_config or PlanningConfig()
    _synthesis = synthesis_config
    _memory = memory_store
    # This agent writes governed memory only if it carries the `governed-memory` persistence skill.
    _governed_memory = (
        governed_memory_store if any(s.id == "governed-memory" for s in agent.skills) else None
    )

    async def node_fn(state: SwarmState) -> dict[str, Any]:  # noqa: PLR0911, PLR0912, PLR0915
        agent_id = agent.id
        set_current_agent(agent_id)

        # Did a human ask this run to stop? Checked HERE — before the node does any work, after the
        # previous super-step checkpointed its result — because that is what makes "stop without
        # losing what you already paid for" true rather than aspirational. A stop is therefore
        # cooperative: a run inside a long harness session stops when that call returns.
        if stop_requested():
            from swarmkit_runtime.review._hitl import RunStoppedError  # noqa: PLC0415

            raise RunStoppedError(current_run_id() or "", agent_id)

        # The circuit breaker (`governance.limits`): one step per node entry, counted per agent and
        # per run. Raises `CircuitBreakerError`, which ends the run with the limit named — never a
        # silent timeout. Until 1.227.0 nothing called this and the limits block was decorative.
        from swarmkit_runtime.governance import current_tracker  # noqa: PLC0415

        _tracker = current_tracker()
        if _tracker is not None:
            _tracker.check_agent_step(agent_id)

        _start = datetime.now(tz=UTC)
        await governance.record_event(
            AuditEvent(
                event_type="agent.started",
                agent_id=agent_id,
                timestamp=_start,
                payload={"role": agent.role},
            )
        )

        # ---- governance + trust gates --------------------------------
        denial = await _check_governance(agent_id, agent, governance)
        if denial is not None:
            return denial

        denial = await _check_trust(agent_id, agent, governance)
        if denial is not None:
            return denial

        # ---- pre_input decision skills (relevance gate) ----------------
        if _ds_bindings:
            user_input = state.get("input", "")
            if user_input:
                from swarmkit_runtime.langgraph_compiler._decision_gate import (  # noqa: PLC0415
                    evaluate_pre_input,
                )

                should_proceed, rejection, _ = await evaluate_pre_input(
                    agent_id=agent_id,
                    user_input=user_input,
                    bindings=_ds_bindings,
                    governance=governance,
                )
                if not should_proceed:
                    return _make_result(
                        agent_id,
                        rejection or "I can only help with questions in my domain.",
                    )

        # ---- workspace memory (pre_input context injection) ----------------
        # `or governed_memory_store`: a workspace can curate facts without configuring workspace
        # memory at all, and this gate used to require the latter — so the curated store was never
        # even consulted.
        if (_memory or governed_memory_store) and _ds_bindings:
            from swarmkit_runtime.memory._gate import memory_pre_input  # noqa: PLC0415

            memory_context = await memory_pre_input(
                agent_id=agent_id,
                user_input=state.get("input", ""),
                bindings=_ds_bindings,
                store=_memory,
                # The RAW store, not `_governed_memory`: that is gated on carrying the
                # `governed-memory` WRITE skill, and requiring it to read would mean granting
                # `kb:write` to every agent that should merely see curated facts — precisely the
                # workaround a curated store exists to prevent. Reading is gated by the
                # `memory-reader` binding instead, which the gate already checks.
                governed_store=governed_memory_store,
            )
            if memory_context:
                _progress(f"  [{agent_id}] memory context injected")
                state = {**state, "input": f"{memory_context}\n\n{state.get('input', '')}"}

        # ---- executor dispatch (executor-abstraction §5) ---------------
        # `model` runs the tool-loop below, unchanged. Any other kind is a harness executor and
        # hands off to its runner. This sits BELOW the pre_input gates deliberately: a relevance
        # gate is about the input, which is executor-agnostic, and refusing after paying for a
        # harness run would be a strange way to decline. Memory context injection is above for the
        # same reason — the harness has to see what was injected.
        #
        # The gates used to sit below this dispatch, so a harness node reached NONE of them: a
        # `required: true` decision skill was computed, discarded, and the unvalidated output
        # returned as success. An executor chooses the mechanism, not the contract.
        if agent.executor.kind != "model":
            return await _run_harness_with_gates(
                agent,
                state,
                governance,
                agent_id=agent_id,
                bindings=_ds_bindings,
                workspace_root=workspace_root,
                model_provider=model_provider,
                mcp_manager=mcp_manager,
                command_packs=command_packs,
            )

        # ---- already-delegated fast path (resume scenarios) ------------
        _agent_result = state.get("agent_results", {}).get(agent_id, "")
        _child_has_task_plan = any(
            is_task_plan_status(state.get("agent_results", {}).get(c.id, ""))
            for c in agent.children
        )
        if is_delegated(_agent_result) and _child_has_task_plan:
            return {
                "current_agent": agent_id,
                "agent_results": {agent_id: _agent_result},
                "messages": [],
            }

        # ---- task plan execution (structured delegation v2) -----------
        if is_task_plan_status(_agent_result) and _agent_result in TASK_PLAN_ACTIVE:
            from swarmkit_runtime.langgraph_compiler._task_executor import (  # noqa: PLC0415
                execute_task_batch,
                get_plan_from_state,
            )

            plan = get_plan_from_state(state)
            if plan:
                runnable = plan.get_runnable_tasks()
                if runnable:
                    batch_result = await execute_task_batch(
                        plan,
                        agent,
                        agent_id,
                        model_provider,
                        governance,
                        all_agents or {},
                        mcp_manager,
                        command_packs,
                        provider_registry,
                        workspace_root=workspace_root,
                        decision_skill_bindings=_ds_bindings,
                        synthesis_config=_synthesis,
                        original_input=state.get("input", ""),
                        synthesizer_role=_planning.synthesizer_role,
                    )
                    # If more tasks remain, let coordinator review
                    # by falling through to LLM call on next re-entry
                    return batch_result

        # ---- message + tool construction -----------------------------
        messages = _build_prompt_messages(agent, state, planning_config=_planning)
        tools = _build_tools(
            agent,
            mcp_manager=mcp_manager,
            planning_config=_planning,
            synthesis_config=_synthesis,
        )
        agent_results = state.get("agent_results", {})
        completed_children = _get_completed_children(agent, agent_results)
        all_children_done = len(completed_children) == len(agent.children) and agent.children
        _max_delegations = int(os.environ.get("SWARMKIT_MAX_DELEGATIONS_PER_CHILD", "2"))
        if all_children_done:
            tools = [t for t in tools if not t.name.startswith("delegate_to_")]
        elif completed_children and _max_delegations > 0:
            delegation_counts: dict[str, int] = state.get("delegation_counts", {})
            exhausted = {
                cid
                for cid in completed_children
                if delegation_counts.get(cid, 0) >= _max_delegations
            }
            if exhausted:
                tools = [
                    t
                    for t in tools
                    if not (
                        t.name.startswith("delegate_to_")
                        and t.name[len("delegate_to_") :] in exhausted
                    )
                ]

        model_name = os.environ.get("SWARMKIT_MODEL") or (agent.model or {}).get("name", "mock")
        _tool_model_name = (agent.model or {}).get("tool_model")
        _tool_provider_name = (agent.model or {}).get("tool_provider")
        _tool_model_provider = None
        if _tool_model_name and provider_registry and _tool_provider_name:
            _tool_model_provider = provider_registry.get(_tool_provider_name)
        elif _tool_model_name and provider_registry:
            _tool_model_provider = model_provider

        system_prompt = _build_system_prompt(
            agent,
            tools,
            planning_config=_planning,
            synthesis_config=_synthesis,
        )
        _verbose = os.environ.get("SWARMKIT_VERBOSE", "")

        _short_model = model_name.rsplit("/", 1)[-1] if "/" in model_name else model_name
        _progress(f"[{agent_id}] thinking... ({_short_model})")

        if _verbose:
            _log_verbose_request(agent_id, model_name, tools, messages)

        # A turn parked on a person's approval resumes HERE, before any model call: the model
        # isn't asked again for the turn the person approved (resumable-approvals.md §2).
        _run_for_park = current_run_id()
        _root_for_park = Path(workspace_root) if workspace_root else None
        _can_park = bool(_run_for_park) and _root_for_park is not None
        _parked_turn = (
            _parked_store.load(_root_for_park, _run_for_park, agent_id)  # type: ignore[arg-type]
            if _can_park
            else None
        )
        if _parked_turn is None:
            request = _build_completion_request(model_name, messages, system_prompt, tools, agent)
            response = await model_provider.complete(request)
        else:
            response = _parked_turn.response  # zero usage: it was paid for before the park

        _trace_step = AgentStep(
            agent_id=agent_id,
            model=model_name,
            provider=str(getattr(model_provider, "provider_id", "") or ""),
            parent_agent=current_parent_agent(),
            role=agent.role,
            start_time=_start.timestamp(),
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            total_tokens=response.usage.input_tokens + response.usage.output_tokens,
            cost_usd=response.usage.cost_usd,
        )
        _trace = get_active_trace()
        if _trace is not None:
            _trace.add_step(_trace_step)
        _parent_token = set_parent_agent(agent_id)

        if _verbose:
            _log_verbose_response(response)

        # ---- retry / delegation / tool-loop dispatch -----------------
        result: dict[str, Any] | tuple[CompletionResponse, list[Message]]
        try:
            with parking_enabled(_can_park):
                if _parked_turn is not None:
                    result = await resume_parked_turn(
                        _parked_turn,
                        agent=agent,
                        agent_id=agent_id,
                        tools=tools,
                        model_name=model_name,
                        system_prompt=system_prompt,
                        model_provider=model_provider,
                        mcp_manager=mcp_manager,
                        command_packs=command_packs,
                        governance=governance,
                        verbose=_verbose,
                        workspace_root=_root_for_park,  # type: ignore[arg-type]
                        run_id=_run_for_park or "",
                        tool_model_name=_tool_model_name,
                        tool_model_provider=_tool_model_provider,
                    )
                else:
                    result = await _dispatch_response(
                        response,
                        agent,
                        agent_id,
                        messages,
                        tools,
                        model_name,
                        system_prompt,
                        model_provider,
                        mcp_manager,
                        command_packs,
                        governance,
                        _verbose,
                        state=state,
                        all_agents=all_agents,
                        provider_registry=provider_registry,
                        planning_config=_planning,
                        synthesis_config=_synthesis,
                        tool_model_name=_tool_model_name,
                        tool_model_provider=_tool_model_provider,
                    )
        except TurnParked as parked:
            # Save the turn's place, then park the run: the job goes `deferred`, and resolving the
            # review item resumes it at this call.
            _parked_store.save(_root_for_park, _run_for_park, agent_id, parked)  # type: ignore[arg-type]
            reset_parent_agent(_parent_token)
            raise ToolApprovalDeferredError(
                agent_id, parked.parked.tool_name or "", parked.review_id
            ) from None
        except ToolApprovalDeferredError:
            reset_parent_agent(_parent_token)
            raise
        if isinstance(result, dict):
            _elapsed = (datetime.now(tz=UTC) - _start).total_seconds()
            _output = result.get("output", "")
            _is_final_text = bool(_output) and not (
                is_delegated(_output) or _output == AgentStatus.DELEGATED_PARALLEL
            )
            # Everything that applies to a FINAL ANSWER applies to this one too. A turn that
            # called a tool comes back through the loop as a dict, and this branch used to return
            # before any of it: the post_output gate, drift scoring, the memory writer and the
            # governed-memory write all lived on the text path only. So an agent that did its work
            # with tools was never judged, never scored, and never remembered — the four features
            # were bypassed exactly when the agent had done something worth checking.
            if _is_final_text:
                _output = await _after_final_answer(_output, state, messages)
                result = {**result, "output": _output}
                _progress(f"[{agent_id}] done ({_elapsed:.1f}s)")
            await _record_completion(
                governance,
                agent_id,
                agent.role,
                _output,
                _start,
            )
            delegated_to: list[str] = []
            for k, v in result.get("agent_results", {}).items():
                if is_delegated(v):
                    delegated_to.append(delegated_child(v))
                elif isinstance(v, str) and v == AgentStatus.DELEGATED_PARALLEL:
                    delegated_to.extend(
                        ck for ck in result.get("agent_results", {}) if ck not in {k, agent_id}
                    )
            _trace_step.delegations = delegated_to
            _trace_step.end_time = datetime.now(tz=UTC).timestamp()
            _trace_step.duration_ms = int((_trace_step.end_time - _trace_step.start_time) * 1000)
            reset_parent_agent(_parent_token)
            return result

        # Text path -- result is (final_response, final_messages).
        final_response, final_messages = result
        result_text = await _finalize_text_result(
            final_response,
            final_messages,
            agent,
            agent_id,
            model_provider,
            model_name,
            system_prompt,
            governance,
            agent_results,
            completed_children,
        )
        _elapsed = (datetime.now(tz=UTC) - _start).total_seconds()
        _progress(f"[{agent_id}] done ({_elapsed:.1f}s)")
        await _record_completion(governance, agent_id, agent.role, result_text, _start)

        _trace_step.end_time = datetime.now(tz=UTC).timestamp()
        _trace_step.duration_ms = int((_trace_step.end_time - _trace_step.start_time) * 1000)
        _trace_step.result_length = len(result_text)
        reset_parent_agent(_parent_token)

        result_text = await _after_final_answer(result_text, state, messages)

        return _make_result(agent_id, result_text)

    async def _after_final_answer(text: str, state: SwarmState, messages: list[Message]) -> str:
        """What happens to an agent's final answer, whichever path produced it.

        In order: intent-drift scoring, the post_output decision gates (which may revise the
        text), the workspace memory writer, the governed-memory candidate write. One function so
        the text path and the tool-loop path cannot drift apart again.
        """
        if drift_observer and drift_observer.config.enabled:
            if not drift_observer.anchor_text:
                drift_observer.set_anchor(state.get("input", ""))
            # Skip drift scoring for error passthroughs — they are not
            # agent reasoning and would distort the drift signal.
            if not _is_error_passthrough(text):
                drift_result = drift_observer.observe(step=len(drift_observer.history), output=text)
                await _handle_drift_result(
                    drift_result, drift_observer, governance, agent.id, messages
                )

        if _ds_bindings:
            from swarmkit_runtime.langgraph_compiler._task_executor import (  # noqa: PLC0415
                _make_retry_fn,
            )

            _retry = _make_retry_fn(state.get("input", ""), text, model_provider, agent)
            text, _ = await evaluate_post_output(
                agent_id=agent.id,
                output=text,
                bindings=_ds_bindings,
                governance=governance,
                retry_fn=_retry,
            )

        # ---- workspace memory (post_output insight extraction) --------
        if _memory and _ds_bindings:
            from swarmkit_runtime.memory._gate import memory_post_output  # noqa: PLC0415

            await memory_post_output(
                agent_id=agent.id,
                user_input=state.get("input", ""),
                agent_output=text,
                bindings=_ds_bindings,
                store=_memory,
                model_provider=model_provider,
                model_name=(agent.model or {}).get("name", "default"),
            )

        # ---- governed memory (post_output candidate write) ------------
        if _governed_memory is not None:
            from swarmkit_runtime.governed_memory._hook import (  # noqa: PLC0415
                governed_memory_post_output,
            )

            summary = await governed_memory_post_output(
                agent_id=agent.id, agent_output=text, store=_governed_memory
            )
            if summary["written"]:
                _progress(f"  [{agent.id}] governed memory: {summary['by_op']}")
        return text

    node_fn.__name__ = f"agent_{agent.id}"
    return node_fn


class ExecutorUnavailable(Exception):
    """A re-invocation did not run: the sandbox, gateway or harness failed before the agent could
    answer.

    A bare ``str`` return cannot express this. `_reinvoke` reads `node_errors`, correctly discards
    the failed run and keeps the previous text — and then the caller sees the same string it had,
    re-validates it, gets the identical errors, and spends its next attempt the same way. Every
    remaining attempt is a full harness session that cannot succeed, and the run is finally recorded
    as an `output.schema_violation`: a schema problem that was never the cause.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


async def _enforce_harness_output_schema(
    text: str,
    schema: dict[str, Any],
    *,
    agent_id: str,
    governance: GovernanceProvider,
    reinvoke: Any,
    max_retries: int = 2,
) -> str:
    """Validate a harness result against its declared schema, correcting through the harness.

    Same shape as the model path's ``_validate_and_correct``, with the correction driven by the
    agent's own executor: a model asked to fix the JSON would be editing a description of work done
    in a sandbox it cannot reach. Field-specific errors go back as the correction, so the harness is
    told which fields are wrong rather than "try again".

    Bounded, and on exhaustion the text passes through ANNOTATED rather than silently — the whole
    point of this gap was output that failed a declared contract and looked fine.
    """
    from swarmkit_runtime.skills._output_validator import (  # noqa: PLC0415
        extract_json_object,
        format_correction_prompt,
        validate_all_skill_output,
    )

    current = text
    errors: list[Any] = []
    for attempt in range(max_retries + 1):
        parsed = extract_json_object(current)
        if parsed is None:
            errors = [
                type("FieldError", (), {"field": "(root)", "message": "output is not valid JSON"})()
            ]
        else:
            errors = validate_all_skill_output(parsed, schema)
        if not errors:
            # The FIRST passing attempt, not the last. Enforcement used to return whatever came
            # back most recently, so a valid-but-empty artifact beat a valid-and-complete one purely
            # by arriving second — and on one run a $1.44, 13-minute, fully-cited document was
            # replaced by nine "no source access" stubs that also validated.
            return current
        if attempt >= max_retries:
            break
        # A re-invocation is a WHOLE new harness session — minutes and dollars. It used to happen
        # with no record at all: `output.schema_violation` is written only when retries are
        # exhausted, so a re-run that then succeeded left an operator looking at two executions and
        # no reason for the second. The draft size is here because "correction" silently degrading
        # into "start over" is the failure that made this expensive.
        await governance.record_event(
            AuditEvent(
                event_type="output.schema_reinvoke",
                agent_id=agent_id,
                timestamp=datetime.now(tz=UTC),
                payload={
                    "attempt": attempt + 1,
                    "errors": [f"{e.field}: {e.message}" for e in errors],
                    "prior_draft_chars": len(current),
                },
            )
        )
        previous = current
        try:
            current = await reinvoke(format_correction_prompt(errors))
        except ExecutorUnavailable as exc:
            # The executor is broken, not the answer. Retrying spends whole harness sessions that
            # cannot succeed — measured at $0.55 across two of them on the reported run — and then
            # blames the output. Stop, and attribute it to what actually happened.
            await governance.record_event(
                AuditEvent(
                    event_type="output.schema_abandoned",
                    agent_id=agent_id,
                    timestamp=datetime.now(tz=UTC),
                    payload={
                        "attempt": attempt + 1,
                        "reason": exc.detail,
                        "schema_errors": [f"{e.field}: {e.message}" for e in errors],
                    },
                )
            )
            return f"{current}\n\n---\nOUTPUT SCHEMA NOT ENFORCED: {exc.detail}"
        if current == previous:
            # Byte-identical across a correction means the re-invocation changed nothing — an
            # executor failing the same way each time, whether or not it reported `node_errors`.
            # Independent of the signal above, and cheap: spending the remaining budget to receive
            # the same string a third time helps nobody.
            # `stalled`, not `abandoned`: the executor worked and the answer did not improve.
            # That is the agent failing its contract, so the violation below still stands — unlike
            # a dead executor, where nothing was ever checked.
            await governance.record_event(
                AuditEvent(
                    event_type="output.schema_stalled",
                    agent_id=agent_id,
                    timestamp=datetime.now(tz=UTC),
                    payload={
                        "attempt": attempt + 1,
                        "reason": "the re-invocation returned an identical draft",
                    },
                )
            )
            break

    await governance.record_event(
        AuditEvent(
            event_type="output.schema_violation",
            agent_id=agent_id,
            timestamp=datetime.now(tz=UTC),
            payload={"errors": [f"{e.field}: {e.message}" for e in errors]},
        )
    )
    flags = "\n".join(f"  - {e.field}: {e.message}" for e in errors)
    return f"{current}\n\n---\nOUTPUT SCHEMA VIOLATIONS:\n{flags}"


async def _run_harness_with_gates(
    agent: ResolvedAgent,
    state: SwarmState,
    governance: GovernanceProvider,
    *,
    agent_id: str,
    bindings: list[DecisionSkillBinding],
    workspace_root: Any = None,
    model_provider: Any = None,
    mcp_manager: Any = None,
    command_packs: Any = None,
) -> dict[str, Any]:
    """Run a harness node and apply its ``post_output`` decision skills.

    A harness node is a NODE: everything the declarative layer says about a node is supposed to hold
    whichever executor runs it. `required: true` used to mean nothing here, silently.

    The retry re-invokes the **harness**, not a model. `_make_retry_fn` re-prompts a model with the
    previous output — "the agent doesn't re-run tools, it revises using data it already has" — which
    is wrong twice over for a harness: it needs a `model_provider` a harness agent may not have, and
    a harness's output is the product of work in a sandbox, so revising its *text* with some other
    model produces a description of a fix rather than the fix. Each retry is therefore a full
    harness run, bounded by the binding's own ``max_retries``. A cheap retry that cannot fix
    anything would be worse than none.
    """
    from swarmkit_runtime.langgraph_compiler._harness_node import (  # noqa: PLC0415
        run_harness_node,
    )

    async def _invoke(node_state: SwarmState) -> dict[str, Any]:
        return await run_harness_node(
            agent,
            node_state,
            governance,
            workspace_root=workspace_root,
            model_provider=model_provider,
            mcp_manager=mcp_manager,
        )

    result = await _invoke(state)

    # A harness that FAILED is not a non-conforming output. Gating it would ask a decision skill to
    # judge an error string, and a `required` skill would then retry — paying for a full harness run
    # to fix a sandbox that could not start. Return the failure as the failure it is.
    if result.get("node_errors"):
        return result

    original_input = str(state.get("input", "") or "")
    # The draft the NEXT retry is correcting — the latest attempt, not the first. Tracked here
    # because the gate hands the retry callback only its feedback.
    latest_draft = {"text": str(result.get("output", "") or "")}
    retry_round = {"n": 0}

    async def _reinvoke(feedback: str, source: str) -> str:
        """Re-run the harness with its own prior draft and the critique, both attributed.

        A harness retry is a NEW PROCESS with no memory of the earlier turn. This used to append
        "your previous attempt requires changes" and then supply only the critique — referring a
        fresh process to work it could neither see nor verify — while the draft itself, where it
        arrived at all, came concatenated with upstream artifacts and carrying a `[harness:…]`
        prefix the agent never wrote.

        That is the shape of a prompt-injection attempt, and an agent refused a revision on exactly
        those grounds: it inspected the worktree, found no such content and no such component, and
        declined. It was right to. So the draft is now attributed, delimited and unprefixed, in the
        same shape `render_decisions` already uses for reviewer comments.
        """
        from swarmkit_runtime.review._prior_output import (  # noqa: PLC0415
            render_retry_statement,
        )

        retry_round["n"] += 1
        revised = render_retry_statement(
            original_input,
            latest_draft["text"],
            feedback,
            agent_id=agent_id,
            round_=retry_round["n"],
            source=source,
        )
        retry_state: SwarmState = {**state, "input": revised}
        retried = await _invoke(retry_state)
        # A harness that fails on the retry leaves the previous text in place, so an infrastructure
        # failure is never mistaken for the agent's revised answer — and it is RAISED, not returned,
        # because a bare str cannot tell the caller "this did not run". Returning the old text made
        # the schema loop re-validate it, get the same errors, and spend every remaining attempt on
        # an executor that was broken, before blaming the output.
        if retried.get("node_errors"):
            why = "; ".join(f"{node}: {reason}" for node, reason in retried["node_errors"].items())
            raise ExecutorUnavailable(why or "the retry did not run")
        revised_text = str(retried.get("output", "") or "")
        latest_draft["text"] = revised_text
        return revised_text

    # `output_schema` was ignored entirely on this path, so a harness agent had neither a schema
    # constraint nor a post-hoc check — the two independent mechanisms that would each have caught
    # a non-conforming output. This restores the first; the decision skills below are the second.
    text = str(result.get("output", "") or "")
    schema = _harness_output_schema(agent)
    if schema is not None and text:
        text = await _enforce_harness_output_schema(
            text,
            schema,
            agent_id=agent_id,
            governance=governance,
            reinvoke=lambda fb: _reinvoke(fb, "output-schema"),
        )
        if text != result.get("output"):
            result = _replace_node_text(result, agent_id, text)

    if not bindings:
        return result

    from swarmkit_runtime.langgraph_compiler._decision_gate import (  # noqa: PLC0415
        evaluate_post_output,
    )

    checked, _ = await evaluate_post_output(
        agent_id=agent_id,
        output=str(result.get("output", "") or ""),
        bindings=bindings,
        governance=governance,
        retry_fn=lambda fb: _reinvoke(fb, "decision-skill"),
    )
    if checked == result.get("output"):
        return result
    return _replace_node_text(result, agent_id, checked)


def _replace_node_text(result: dict[str, Any], agent_id: str, text: str) -> dict[str, Any]:
    """Put revised text everywhere the node's answer flows.

    Output, the per-agent result AND the message: leaving the original in any of them would hand
    the next node the text that was just rejected.
    """
    from langchain_core.messages import AIMessage  # noqa: PLC0415

    return {
        **result,
        "output": text,
        "agent_results": {agent_id: text},
        "messages": [AIMessage(content=text, name=agent_id)],
    }


def _wrap_with_funnel_gate(
    node_fn: Any,
    agent: ResolvedAgent,
    topology_id: str,
    *,
    governance: GovernanceProvider,
    workspace_root: Any = None,
    ledger: Any = None,
    review_queue: Any = None,
    role_registry: Any = None,
) -> Any:
    """Wrap a gated agent's node so a live run routes its output through its funnel.

    The wrapped node runs the funnel's ADVISORY layers — validate -> judge -> review, with a
    bounded retry that re-invokes the agent carrying the gate critique. On retry exhaustion the
    artifact proceeds with the failure recorded in provenance and in the audit log, rather than
    failing the run: a schema contract that the output violates is worth a rewrite and a record,
    and turning every currently-passing pipeline into a failing one is not what a quality gate is
    for.

    Human approval is the `approve` layer, and it does not wait in-node: with a review queue and
    a role registry to open onto, the node raises `HITLDeferredError` — the run checkpoints, the
    job goes `deferred`, and a resolved gate resumes it (gate-state-and-deferring-approval.md).
    Without those (a bare CLI run, or roles the workspace does not define) the layer stays
    advisory: `build_advisory_approver` records the deferral in the audit rather than polling
    inside the agent's coroutine for up to seven days and losing the wait on a restart.
    """
    from swarmkit_runtime.langgraph_compiler._gate_funnel import (  # noqa: PLC0415
        build_advisory_approver,
        build_decision_judge,
        build_deferring_approver,
        build_deterministic_validator,
        run_agent_funnel_gate,
    )

    funnel = agent.funnel
    assert funnel is not None
    declares_approve = "approve" in funnel.spec

    # The layers are built ONCE, here, rather than on every invocation of the node — and the ledger
    # records each on the line that builds it. That is the whole mechanism: the claim and the act
    # are one statement, so this cannot report a layer that was not built. Under bug 25 the wrap
    # itself never happened, so nothing below ran and the report would have named the funnel.
    spec = dict(funnel.spec)
    judge = build_decision_judge(
        spec,
        governance=governance,
        agent_id=agent.id,
        declared_in=getattr(funnel, "source_path", None),
        workspace_root=workspace_root,
    )
    validator = build_deterministic_validator(
        spec,
        declared_in=getattr(funnel, "source_path", None),
        workspace_root=workspace_root,
    )
    if ledger is not None:
        key = f"{agent.id}:{funnel.id}"
        ledger.wired("funnel", key)
        if validator is not None:
            ledger.wired("funnel_layer", f"{key}:validate")
        if judge is not None:
            ledger.wired("funnel_layer", f"{key}:judge")
        ledger.wired("funnel_layer", f"{key}:approve")
        # No `review` entry, deliberately: `run_agent_funnel_gate` builds no reviewer at all, on
        # either binding. That omission is this check's own acceptance test — a declared `review:`
        # reports as unreachable on day one, with nothing reconstructed.
    if "review" in spec:
        # Said where the run happens, not only in `swarmkit validate`'s reachability report: a
        # funnel declared validate → judge → review → approve runs validate → judge → approve,
        # and before this nothing in the run said so (#1117). A warning rather than a refusal,
        # because a refusal would stop every workspace that declares one, and the rest of the
        # funnel is still worth running.
        _logger.warning(
            "funnel %r on agent %r declares a `review:` layer, and this runtime does not run it "
            "yet: the funnel runs %s without it (#1117). Findings a reviewer would have routed "
            "back are not produced.",
            funnel.id,
            agent.id,
            " → ".join(layer for layer in ("validate", "judge", "approve") if layer in spec)
            or "approve",
        )
    # A real human gate needs a queue to open onto and a registry to count quorum against. Absent
    # either, the layer stays advisory, exactly as it behaved before. Resolved once here, not per
    # invocation.
    approver_deps = _approver_deps(funnel, review_queue, role_registry)
    if declares_approve and approver_deps is None:
        # Said, not hidden — at INFO, because a bare `swarmkit run` has no queue and this would
        # otherwise fire as a warning on every CLI run of every gated topology. The durable "never
        # silently" guarantee is the audit record: `funnel.advisory_completed` states the deferral
        # on every run, which survives log levels and can be queried after the fact.
        _logger.info(
            "funnel %r on agent %r: its `approve` layer is advisory in this run — no review queue "
            "and role registry to park a human decision on (under `swarmkit serve` with a role "
            "registry whose roles the policy names, the run defers on the gate instead).",
            funnel.id,
            agent.id,
        )

    async def gated_node(state: SwarmState) -> dict[str, Any]:
        # Re-entry first, and this is the load-bearing part. LangGraph checkpoints at super-step
        # boundaries, so a node that raised is RE-RUN on resume — a naive defer would re-draft the
        # artifact after approval (~$2.40 on a design agent), and the human would have approved
        # something that no longer exists. So: read the gate before producing anything.
        gate_id = _in_node_gate_id(agent.id)
        enforcing = approver_deps is not None and _enforces_gate(funnel.id)
        if enforcing:
            decided = _gate_decision(approver_deps or {}, gate_id, agent.id)
            if decided is not None:
                return decided

        captured: dict[str, Any] = {}

        async def produce(critique: str | None) -> str:
            run_state = state
            if critique:
                revised = f"{state.get('input', '')}\n\n[Revise per gate critique]: {critique}"
                run_state = {**state, "input": revised}
            out = await node_fn(run_state)
            captured["out"] = out
            return str((out.get("agent_results") or {}).get(agent.id, ""))

        def diff_source() -> str | None:
            # The gated node's produced diff (a harness executor surfaces it; a model node won't).
            diff = captured.get("out", {}).get("diff")
            return diff if isinstance(diff, str) else None

        gate_state = await run_agent_funnel_gate(
            dict(funnel.spec),
            produce=produce,
            governance=governance,
            topology_id=topology_id,
            agent_id=agent.id,
            diff_source=diff_source,
            funnel_source_path=getattr(funnel, "source_path", None),
            workspace_root=workspace_root,
            judge=judge,
            validator=validator,
            approver=(
                build_deferring_approver(
                    governance=governance,
                    queue=approver_deps["queue"],
                    policy=approver_deps["policy"],
                    topology_id=topology_id,
                    agent_id=agent.id,
                    gate_id=gate_id,
                    funnel_id=funnel.id,
                )
                if enforcing and approver_deps is not None
                else build_advisory_approver(
                    governance=governance,
                    topology_id=topology_id,
                    agent_id=agent.id,
                    gate_id=gate_id,
                    declares_approve=declares_approve,
                )
            ),
        )
        out: dict[str, Any] = captured.get("out", {})
        if gate_state.get("outcome") != "approved":
            critique = (gate_state.get("provenance") or {}).get("critique") or ""
            return _make_result(agent.id, f"[GATE REJECTED] {critique}".strip())
        return _annotate_escalation(out, agent.id, gate_state)

    gated_node.__name__ = f"gated_{agent.id}"
    return gated_node


def _approver_deps(funnel: Any, review_queue: Any, role_registry: Any) -> dict[str, Any] | None:
    """The COMPILE-time deps a real approve layer needs, or None to stay advisory.

    Only facts known at compile time belong here — the funnel declares `approve`, a queue and a
    registry exist, and the registry can actually satisfy the policy. Whether this particular RUN
    should enforce is decided in the node by :func:`_enforces_gate`, because `compile()` runs before
    the run scope is entered and reading it here would always see an empty one.
    """
    from swarmkit_runtime.governance._approval import ApprovalPolicy  # noqa: PLC0415

    approve = (dict(funnel.spec).get("approve") if funnel is not None else None) or None
    if approve is None or review_queue is None or role_registry is None:
        return None
    try:
        policy = ApprovalPolicy.from_dict(approve)
    except (KeyError, TypeError, ValueError):
        _logger.exception(
            "funnel %r has an unusable `approve` policy; its gate will not be enforced", funnel.id
        )
        return None
    # A gate whose roles the workspace does not define cannot be satisfied by anyone. Parking on
    # it would be the "stall nobody can release" — every run of this topology waiting forever on an
    # approver who does not exist, which is worse than the advisory behaviour it replaces. So: warn
    # and stay advisory. `swarmkit validate` is where this should be caught before a run.
    known = set(getattr(role_registry, "roles", {}) or {})
    named = {role for rule in policy.rules for role in rule.roles}
    missing = named - known
    if missing:
        _logger.warning(
            "funnel %r names role(s) %s that no RoleRegistry in this workspace defines, so its "
            "gate could never be satisfied. The approve layer stays ADVISORY for this run — "
            "define the roles to enforce it.",
            funnel.id,
            ", ".join(sorted(missing)),
        )
        return None
    return {"queue": review_queue, "registry": role_registry, "policy": policy}


def _enforces_gate(funnel_id: str) -> bool:
    """Whether THIS run should enforce its funnel's gate. Run-time, so it lives outside `compile`.

    Advisory only when there is **no run id**: a gate is identified by its run, and resuming means
    finding the same gate again — without one, every invocation opens a fresh gate and no approval
    is ever found on re-entry, stranding the caller. Production always has one; a direct
    `compile_topology` + `ainvoke` does not.

    (It also stood down for a pipeline stage, which opened its own gate. The bundled sequencer is
    gone, so a funnel's approve layer is now the only gate there is.)
    """
    if current_run_id() is None:
        _logger.warning(
            "funnel %r declares an `approve` layer but this run has no run id, so its gate could "
            "not be resumed. The approve layer stays ADVISORY.",
            funnel_id,
        )
        return False
    return True


def _in_node_gate_id(agent_id: str) -> str:
    """`{run_id}:{agent_id}` — unique to THIS run of this agent.

    It used to be `{topology_id}:{agent_id}`, which is not unique per run: every run of `wms-design`
    produced the gate `wms-design:designer`, so two tickets in flight would share review items, have
    quorum counted across both, and approving one would release the other. Latent only while the
    approve layer was advisory and opened nothing.

    The RUN, not the correlation: a correlation groups several runs (a retry, a second attempt at
    one ticket), and a gate keyed on it would let approvals cast against a PREVIOUS artifact satisfy
    a new one — the hazard `open_gate` documents. A re-run gets a fresh gate, structurally.
    """
    return f"{current_run_id() or 'run'}:{agent_id}"


def _gate_decision(deps: dict[str, Any], gate_id: str, agent_id: str) -> dict[str, Any] | None:
    """What the gate already says, or None when there is no gate yet and the agent should produce.

    Approved returns the artifact the human actually saw — read back off the gate rather than
    re-drafted. Rejected returns the rejection with the resolver's comment. Pending defers again,
    which is the same code path as the first defer rather than a special case.
    """
    from swarmkit_runtime.gate_state import UnknownGateError, gate_state_for_policy  # noqa: PLC0415
    from swarmkit_runtime.review._hitl import GateDeferredError  # noqa: PLC0415

    try:
        state = gate_state_for_policy(deps["queue"], deps["registry"], deps["policy"], gate_id)
    except UnknownGateError:
        return None  # nothing opened yet: this is the first pass, go and produce

    if state.status == "approved":
        _logger.info("gate %r approved — resuming without re-drafting", gate_id)
        return _make_result(agent_id, _approved_artifact(deps["queue"], gate_id))
    if state.status in {"rejected", "changes-requested"}:
        comments = "; ".join(r.comment for r in state.resolutions if r.comment)
        return _make_result(agent_id, f"[GATE REJECTED] {comments}".strip())
    raise GateDeferredError(agent_id, gate_id, "still awaiting approval")


def _approved_artifact(queue: Any, gate_id: str) -> str:
    """The artifact the gate was opened on, off its newest round's items."""
    items = [i for i in queue.list_all() if (i.output or {}).get("gate_id") == gate_id]
    if not items:  # pragma: no cover - guarded by the caller having just read the gate
        return ""
    newest = max(getattr(i, "round", 0) for i in items)
    for item in items:
        if getattr(item, "round", 0) == newest and (item.output or {}).get("artifact"):
            return str(item.output["artifact"])
    return ""


def _annotate_escalation(out: dict[str, Any], agent_id: str, gate_state: Any) -> dict[str, Any]:
    """Mark an artifact the funnel escalated with the reason it escalated.

    The funnel's own schema says `max_retries` is "retries before the funnel escalates to a human
    with the last critique attached — it never drops or silently passes". The escalation happened
    and the critique reached only the audit log, so a reviewer opened a spec the system already knew
    violated its own schema with nothing on the page to say so — and the saga parked exactly as a
    clean run does.

    Annotating the artifact puts it where the reviewer is already looking, and carries onward for
    free: the stage's artifact IS this text, so the gate's review item and the next stage's input
    both inherit it. Same shape as `_enforce_harness_output_schema`, which is the comparable
    "escalate on exhaustion" path and already did this — two mechanisms that behave differently at
    the point a person is looking is the defect, not the missing string.
    """
    provenance = gate_state.get("provenance") or {}
    judge = provenance.get("judge") or {}
    review = provenance.get("review") or {}
    failed = [
        name
        for name, ok in (
            ("validate", provenance.get("validate_ok", True)),
            ("judge", judge.get("passed", True)),
            ("review", not review.get("route_back")),
        )
        if not ok
    ]
    if not failed:
        return out

    results = dict(out.get("agent_results") or {})
    current = str(results.get(agent_id, ""))
    retries = provenance.get("retries", 0)
    critique = str(provenance.get("critique") or "").strip()
    body = f"\n  {critique}" if critique else ""
    results[agent_id] = (
        f"{current}\n\n---\nFUNNEL GATE ESCALATED: "
        f"{' and '.join(failed)} failed after {retries} "
        f"{'retry' if retries == 1 else 'retries'}; a human is being asked to review it "
        f"anyway.{body}"
    )
    return {**out, "agent_results": results}


# ---- routing / edges ----------------------------------------------------


def _add_routing_edges(
    graph: StateGraph[Any],
    root: ResolvedAgent,
    agents: dict[str, ResolvedAgent],
) -> None:
    """Wire conditional edges so delegation tool calls route to children."""

    def walk(agent: ResolvedAgent, parent_id: str | None = None) -> None:
        if not agent.children:
            graph.add_edge(agent.id, parent_id or END)
            return

        child_ids = {c.id for c in agent.children}
        destinations: dict[str, str] = {cid: cid for cid in child_ids}
        destinations[agent.id] = agent.id
        # Route to parent when done (or END if this is root)
        _done_target = parent_id or END
        destinations[AgentStatus.DONE] = _done_target

        def router(
            state: SwarmState,
            *,
            _agent_id: str = agent.id,
            _dests: dict[str, str] = destinations,
        ) -> str:
            results = state.get("agent_results", {})
            agent_result = results.get(_agent_id, "")

            if is_delegated(agent_result):
                target = delegated_child(agent_result)
                if target in _dests:
                    return target

            if agent_result == AgentStatus.DELEGATED_PARALLEL:
                return _agent_id

            if is_task_plan_status(agent_result):
                return _agent_id

            return AgentStatus.DONE

        graph.add_conditional_edges(agent.id, router, destinations)  # type: ignore[arg-type]

        for child in agent.children:
            if child.children:
                # Non-leaf child has its own conditional edges that
                # route back to this agent via __done__. A fixed edge
                # would conflict and cause duplicate parent invocations.
                walk(child, parent_id=agent.id)
            else:
                graph.add_edge(child.id, agent.id)
                walk(child, parent_id=agent.id)

    walk(root)


def _parent_of(agent: ResolvedAgent, root: ResolvedAgent) -> str | None:
    """Find the parent id of an agent in the tree. Returns None for root."""

    def search(node: ResolvedAgent, target_id: str) -> str | None:
        for child in node.children:
            if child.id == target_id:
                return node.id
            found = search(child, target_id)
            if found:
                return found
        return None

    return search(root, agent.id)
