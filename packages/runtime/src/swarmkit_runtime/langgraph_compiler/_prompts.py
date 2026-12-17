"""Prompt and tool construction for compiled agent nodes.

Builds system prompts, message lists, tool specs, and completion
requests for each agent's model call.
"""

from __future__ import annotations

import json as _json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from swarmkit_runtime.attachments import RENDERABLE_MEDIA_TYPES, AttachmentError
from swarmkit_runtime.model_providers import CompletionRequest, Message, ToolSpec
from swarmkit_runtime.model_providers._types import ContentBlock
from swarmkit_runtime.resolver import ResolvedAgent
from swarmkit_runtime.skills._pinned import pinned_arguments, schema_without_pinned

from ._run_context import run_state_dir
from ._sentinels import is_delegated, is_task_plan_status
from ._state import SwarmState

#: The tool schema of an `llm_prompt` skill that declares no `inputs`: one required string, the
#: text the prompt is applied to. A skill wanting structured arguments declares `inputs` itself.
_LLM_PROMPT_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "input": {
            "type": "string",
            "description": "The text this skill works on: the full content, not a reference.",
        }
    },
    "required": ["input"],
}


def _check_scope_exists() -> bool:
    """Check if scope.json exists in the current run's state dir."""
    return (run_state_dir() / "scope.json").exists()


def _find_tasks_json() -> Path | None:
    """Find tasks.json in the current run's state dir (resume scenarios)."""
    p = run_state_dir() / "tasks.json"
    return p if p.exists() else None


def _build_completion_request(
    model_name: str,
    messages: list[Message] | tuple[Message, ...],
    system_prompt: str | None,
    tools: list[ToolSpec],
    agent: ResolvedAgent,
) -> CompletionRequest:
    """Build a CompletionRequest -- single source for the repeated construction."""
    from ._output_schema import get_effective_output_schema  # noqa: PLC0415

    effective_schema = get_effective_output_schema(agent)
    # Carry the actual schema (not just "json_object") so providers can do
    # true schema-constrained generation: OpenAI/OpenRouter pass it through as
    # native structured output, Google maps it to ``response_schema``, and
    # Ollama maps it to ``format=<schema>``. Without the schema the model only
    # gets "produce some JSON", which small models satisfy with malformed or
    # off-schema output.
    #
    # NOT on a turn that carries tools. Under structured-output enforcement the reply is constrained
    # to the schema grammar, and a `tool_calls` response is not in that grammar — so a model handed
    # both has no legal way to call a tool. It complies the only way it can: by filling the schema
    # with stubs that SAY it needs the tools. Nothing errors, the document validates, and a reviewer
    # is shown a well-formed spec built from no evidence.
    #
    # The loop already has a turn for producing the document — the synthesis call passes no tools —
    # and that is the turn the schema is for.
    response_format: dict[str, object] | None = None
    if effective_schema and not tools:
        response_format = {
            "type": "json_schema",
            "json_schema": {"name": "agent_output", "schema": effective_schema},
        }

    model_cfg = agent.model or {}
    raw_options = model_cfg.get("options")
    options = dict(raw_options) if isinstance(raw_options, Mapping) else None

    return CompletionRequest(
        model=model_name,
        messages=tuple(messages),
        system=system_prompt,
        tools=tuple(tools) if tools else None,
        temperature=model_cfg.get("temperature"),
        # `max_tokens` is a documented field on both the topology and archetype schemas, validated
        # on load — and until now read by nobody, so an author who capped a node got no cap.
        max_tokens=model_cfg.get("max_tokens"),
        response_format=response_format,
        options=options,
    )


def _get_completed_children(
    agent: ResolvedAgent,
    agent_results: dict[str, Any],
) -> set[str]:
    """Return child IDs that have completed with meaningful results.

    Excludes delegated markers, error results, and short incomplete
    responses so the root can re-delegate on the next turn.
    """
    completed = set()
    for c in agent.children:
        if c.id not in agent_results:
            continue
        result = agent_results[c.id]
        if not isinstance(result, str):
            continue
        if is_delegated(result):
            continue
        if result.startswith("DENIED:"):
            continue
        if result == "(no response)":
            continue
        if len(result) < 100 and _looks_incomplete(result):
            continue
        completed.add(c.id)
    return completed


# Phrases that announce a tool action instead of taking it ("Let me search the config"). Bare
# "I'll" / "I will" / "I should" / "I want to" are not here: they are how a model acknowledges a
# request ("Got it — I'll keep that in mind"), and matching them made the tool loop strip a
# finished answer as "planning text", nudge, and finally replace it with a forced "## Analysis".
_INCOMPLETE_MARKERS = [
    "let me",
    "i need to",
    "next, i",
    "now i'll",
    "now i will",
    "i'll now",
    "i will now",
    "i'm going to",
    "to find out",
    "to examine",
    "to investigate",
    "to check",
    "let's look",
    "let's check",
    "let's search",
]


def _looks_incomplete(text: str) -> bool:
    """Check if a response contains planning language without actual results."""
    lower = text.lower().strip()
    if not lower or lower == "(no response)":
        return True
    import json as _json  # noqa: PLC0415

    try:
        _json.loads(text)
        return False
    except (ValueError, TypeError):
        pass
    return len(lower) < 500 and any(m in lower for m in _INCOMPLETE_MARKERS)


def _structured_output_instruction(
    effective_schema: Any, has_tools: bool, *, grammar_enforced: bool = False
) -> str:
    """The prompt half of structured output — and it has to say WHEN, and WHETHER.

    "Return ONLY the JSON object. No markdown, no explanation" on a turn that also offers tools
    tells a compliant model not to call them: the same suppression the grammar used to impose
    (fixed in 1.149.0), one layer up. A model obeying it produces a schema-shaped document
    explaining that it still needs to do the research — which validates, and looks finished.

    So when tools are on the table the schema describes the FINAL answer and says so. With no tools
    there is nothing to defer, and the original wording stands.

    ``grammar_enforced`` exists but is **not used by the compiler**, and the measurement behind that
    is worth keeping. Constrained decoding looked like it made the pasted schema redundant — the
    shape is guaranteed, and pasting it doubled one router's system prompt (2538 -> 5112 chars).
    Skipping the paste did shorten prompts and cut latency 27%. It also dropped that router's
    `query` intent from 55% to 29%.

    The reason is that a JSON Schema carries two things and the grammar carries one. GBNF constrains
    SHAPE; `description` is dropped on the way in. Those descriptions — "For query/snapshot: person,
    vehicle, animal, or open for an open-ended scene question" — are what teach a small model which
    intent it is looking at, and nothing else conveys them. Guaranteeing the shape of an answer does
    not help a model that no longer knows which answer to give.

    So the compiler always describes the schema. The parameter stays for a caller that has a schema
    with no descriptions worth carrying, and for the record of why the obvious optimisation is not
    one.
    """
    if not effective_schema:
        return ""
    import json as _json  # noqa: PLC0415

    if grammar_enforced:
        # The tool-bearing turn still needs the WHEN — the grammar cannot express "final answer
        # only" — but never the schema body.
        if has_tools:
            return (
                "\n\nSTRUCTURED OUTPUT: your FINAL answer must match the required schema. Use your "
                "tools first — call them as many times as the task needs. The format applies only "
                "to the final answer, not to the turns where you are calling tools."
            )
        return ""

    schema_json = _json.dumps(effective_schema, indent=2)
    if has_tools:
        return (
            "\n\nSTRUCTURED OUTPUT: your FINAL answer must be valid JSON matching this schema:\n"
            f"```json\n{schema_json}\n```\n"
            "Use your tools first — call them as many times as the task needs. This format applies "
            "only to the final answer you give once the research is done, not to the turns where "
            "you are calling tools."
        )
    return (
        "\n\nSTRUCTURED OUTPUT: You MUST respond with valid JSON matching this schema:\n"
        f"```json\n{schema_json}\n```\n"
        "Return ONLY the JSON object. No markdown, no explanation, no preamble."
    )


def _build_system_prompt(
    agent: ResolvedAgent,
    tools: list[ToolSpec],
    planning_config: Any = None,
    synthesis_config: Any = None,
) -> str | None:
    """Build the system prompt, injecting tool-use instructions when needed.

    The topology author's system prompt is preserved. The compiler appends
    a brief instruction block listing available tools so the model knows
    to call them instead of describing what it would do in text.
    """
    base = (agent.prompt or {}).get("system", "") or ""
    from ._output_schema import get_effective_output_schema  # noqa: PLC0415

    effective_schema = get_effective_output_schema(agent)
    if not tools and not effective_schema:
        return base or None

    _PLANNING_TOOL_NAMES = {
        "create-task-plan",
        "update-task-plan",
        "read-task-result",
        "create-scope",
        "update-scope",
        "read-scope",
    }
    planning_tools = [t for t in tools if t.name in _PLANNING_TOOL_NAMES]
    delegation_tools = [t for t in tools if t.name.startswith("delegate_to_")]
    skill_tools = [
        t for t in tools if not t.name.startswith("delegate_to_") and t not in planning_tools
    ]

    parts = [base.rstrip()] if base else []
    if tools:
        parts.append(
            "\nYou have the following tools available. "
            "Use them to act - do not describe what you would do."
        )

    if planning_tools:
        from ._state import PlanningConfig, SynthesisConfig  # noqa: PLC0415

        _config = planning_config or PlanningConfig()
        _needs_scope = _config.scope_required or _config.two_phase
        _scope_exists = _check_scope_exists() if _needs_scope else True
        _phase1 = _needs_scope and not _scope_exists

        if _phase1:
            parts.append(
                "\nPHASE 1 — RESEARCH & SOLUTION DESIGN:\n"
                "You are in the research phase. Gather information, then "
                "reason about the solution.\n\n"
                "1. Call `create-task-plan` with research tasks for your "
                "workers. Only research tasks — no document writing.\n"
                "2. After workers complete, call `read-task-result` to "
                "read the FULL findings from each worker.\n"
                "3. REASON about the solution: based on ALL findings, "
                "decide what specific changes are needed, where, and why. "
                "Cross-reference the findings across all your workers to "
                "form a coherent design.\n"
                "4. Call `create-scope` with:\n"
                "   - requirements and constraints from the research\n"
                "   - solution_approach: YOUR DESIGN — each component "
                "change with rationale citing specific findings. This is "
                "the core of the document. Be specific: name files, "
                "services, pipelines, and explain the reasoning.\n"
                "   - open_questions: anything research couldn't resolve\n\n"
                "The solution_approach you write here becomes the "
                "authoritative design for the final document. The "
                "synthesizer will structure it into the template — it "
                "will NOT reason about the solution itself.\n\n"
                "Do NOT create diagrams or write documents. "
                "Phase 2 tools will become available after you create the scope."
            )
        else:
            names = ", ".join(f"`{t.name}`" for t in planning_tools)
            _scope_context = ""
            if _needs_scope and _scope_exists:
                _scope_context = _read_scope_for_prompt()

            _has_synth = isinstance(synthesis_config, SynthesisConfig) and bool(
                synthesis_config.model
            )

            if _has_synth:
                parts.append(
                    "\nPHASE 2 — TARGETED RESEARCH:\n"
                    "Scope is defined. Your job is to add follow-up research "
                    "tasks that address every requirement in the scope.\n\n"
                    f"{_scope_context}"
                    "Call `update-task-plan` to add targeted follow-up tasks "
                    "for your workers. Use `read-task-result` to review "
                    "completed findings and identify gaps.\n\n"
                    "Do NOT write the document yourself. A synthesizer will "
                    "automatically generate the document from all research "
                    "findings after your tasks complete. Your job is ONLY "
                    "to ensure thorough, complete research coverage."
                )
            else:
                parts.append(
                    "\nPHASE 2 — EXECUTION:\n"
                    "Scope is defined. Complete every requirement in the scope.\n\n"
                    f"{_scope_context}"
                    "Call `update-task-plan` to add targeted follow-up tasks. "
                    "Use `read-task-result` to read full worker results. "
                    "Call `read-scope` to review the scope contract. "
                    "The governance layer validates output against the scope."
                )
    elif delegation_tools:
        names = ", ".join(f"`{t.name}`" for t in delegation_tools)
        parts.append(
            f"DELEGATION (MANDATORY for root agents): You MUST delegate by calling "
            f"one of: {names}. Do NOT answer questions directly — always delegate."
        )

    if skill_tools:
        names = ", ".join(f"`{t.name}`" for t in skill_tools)
        parts.append(f"Skills available: {names}")

    schema_block = _structured_output_instruction(effective_schema, bool(tools))
    if schema_block:
        parts.append(schema_block)

    return "\n".join(parts)


def _read_scope_for_prompt() -> str:
    """Read scope.json and format it for injection into Phase 2 prompt."""
    scope_path = run_state_dir() / "scope.json"
    if not scope_path.exists():
        return ""
    try:
        data = _json.loads(scope_path.read_text(encoding="utf-8"))
        reqs = data.get("requirements", [])
        constraints = data.get("constraints", [])
        parts = ["SCOPE CONTRACT:\n"]
        if reqs:
            parts.append("Requirements:")
            for r in reqs:
                parts.append(f"  - {r}")
        if constraints:
            parts.append("Constraints:")
            for c in constraints:
                parts.append(f"  - {c}")
        parts.append("")
        return "\n".join(parts) + "\n"
    except (OSError, ValueError):
        return ""


def _build_checkpoint_spec(
    *,
    phase: str,
    plan_status: str,
    required_actions: list[dict[str, str]],
    scope_status: str = "not_created",
    original_request: str = "",
) -> str:
    """Build a JSON checkpoint instruction for the coordinator.

    Replaces prose checkpoint prompts with structured action specs.
    The coordinator receives machine-parseable instructions instead of
    English paragraphs — same principle as output_schema for workers.
    """
    spec: dict[str, Any] = {
        "checkpoint": {
            "phase": phase,
            "plan_status": plan_status,
            "scope_status": scope_status,
            "required_actions": required_actions,
        },
        "original_request": original_request,
    }
    return _json.dumps(spec, indent=2)


def _build_prompt_messages(  # noqa: PLR0912, PLR0915
    agent: ResolvedAgent,
    state: SwarmState,
    planning_config: Any = None,
) -> list[Message]:
    """Build the message list for an agent's model call.

    For v2 (task plan): builds context from task plan status.
    For v1 (delegation): builds from child agent_results.
    """
    from ._state import PlanningConfig  # noqa: PLC0415

    _planning = planning_config or PlanningConfig()
    messages: list[Message] = []
    agent_results = state.get("agent_results", {})

    # ---- v2: task plan context ----------------------------------------
    agent_result = agent_results.get(agent.id, "")
    _is_task_plan_state = is_task_plan_status(agent_result)
    if _is_task_plan_state:
        from swarmkit_runtime.langgraph_compiler._task_executor import (  # noqa: PLC0415
            get_plan_from_state,
        )

        plan = get_plan_from_state(state)
        if plan is None:
            from swarmkit_runtime.langgraph_compiler._task_plan import (  # noqa: PLC0415
                TaskPlan,
            )

            _disk_path = _find_tasks_json()
            if _disk_path:
                plan = TaskPlan.load(_disk_path)

        if plan:
            status = plan.render_status()
            _has_self_task = any(t.agent == "self" for t in plan.tasks)
            _is_phase1_done = plan.all_done() and not _has_self_task
            _needs_scope = _planning.two_phase or _is_phase1_done
            _scope_exists = _check_scope_exists()

            _input = state.get("input", "")
            _scope_str = "exists" if _scope_exists else "not_created"

            if plan.all_done() and _needs_scope and not _scope_exists:
                spec = _build_checkpoint_spec(
                    phase="research_complete",
                    plan_status="all_done",
                    scope_status=_scope_str,
                    original_request=_input,
                    required_actions=[
                        {"tool": "read-task-result", "reason": "read full findings"},
                        {"tool": "create-scope", "reason": "define requirements and constraints"},
                        {
                            "tool": "update-task-plan",
                            "reason": "add Phase 2 tasks or write final response",
                        },
                    ],
                )
                messages.append(
                    Message(role="user", content=f"{status}\n\n{spec}"),
                )
            elif plan.all_done() and _planning.scope_required and not _scope_exists:
                spec = _build_checkpoint_spec(
                    phase="scope_required",
                    plan_status="all_done",
                    scope_status=_scope_str,
                    original_request=_input,
                    required_actions=[
                        {"tool": "create-scope", "reason": "scope required before synthesis"},
                        {"tool": "write_response", "reason": "synthesize final answer"},
                    ],
                )
                messages.append(
                    Message(role="user", content=f"{status}\n\n{spec}"),
                )
            elif plan.all_done():
                actions: list[dict[str, str]] = [
                    {"tool": "read-task-result", "reason": "access full task details if needed"},
                    {"tool": "write_response", "reason": "synthesize final answer"},
                ]
                if _scope_exists:
                    actions.insert(
                        0,
                        {"tool": "read-scope", "reason": "verify response satisfies scope"},
                    )
                spec = _build_checkpoint_spec(
                    phase="synthesis",
                    plan_status="all_done",
                    scope_status=_scope_str,
                    original_request=_input,
                    required_actions=actions,
                )
                messages.append(
                    Message(role="user", content=f"{status}\n\n{spec}"),
                )
            else:
                spec = _build_checkpoint_spec(
                    phase="in_progress",
                    plan_status="tasks_remaining",
                    scope_status=_scope_str,
                    original_request=_input,
                    required_actions=[
                        {"tool": "update-task-plan", "reason": "add, remove, or modify tasks"},
                        {"tool": "read-task-result", "reason": "read completed task details"},
                        {"tool": "wait", "reason": "pending tasks execute automatically"},
                    ],
                )
                messages.append(
                    Message(role="user", content=f"{status}\n\n{spec}"),
                )
            return messages

    child_results = {
        cid: agent_results[cid]
        for cid in [c.id for c in agent.children]
        if cid in agent_results
        and isinstance(agent_results[cid], str)
        and not is_delegated(agent_results[cid])
    }

    all_children_ids = {c.id for c in agent.children}
    all_done = child_results and set(child_results.keys()) == all_children_ids

    if all_done:
        results_text = "\n\n".join(f"[{cid}]:\n{result}" for cid, result in child_results.items())
        messages.append(
            Message(
                role="user",
                content=(
                    f"Original request: {state.get('input', '')}\n\n"
                    f"Your workers have produced the following results:\n\n{results_text}\n\n"
                    f"Present the workers' output directly to the user as the final response. "
                    f"Do not add commentary about the workers or the delegation process — "
                    f"just deliver the result as if you produced it yourself. "
                    f"Do NOT re-delegate to the same worker — their response is final."
                ),
            )
        )
    elif child_results:
        results_text = "\n\n".join(f"[{cid}]:\n{result}" for cid, result in child_results.items())
        done_names = ", ".join(child_results.keys())
        remaining = all_children_ids - set(child_results.keys())
        remaining_names = ", ".join(remaining) if remaining else "none"
        messages.append(
            Message(
                role="user",
                content=(
                    f"Original request: {state.get('input', '')}\n\n"
                    f"Workers already completed ({done_names}):\n\n{results_text}\n\n"
                    f"Workers not yet called: {remaining_names}\n\n"
                    f"Continue with your workflow. Delegate to workers that "
                    f"have NOT been called yet. Do NOT re-delegate to "
                    f"{done_names} with the same task — only call them again "
                    f"if you have a NEW, DIFFERENT question based on what "
                    f"you learned from other workers."
                ),
            )
        )
    else:
        # Build compacted conversation context. Keep last N turns full,
        # summarise older turns to one line each. Only Q+A pairs — strip
        # internal delegations, tool calls, and raw tool outputs.
        _keep_recent = int(os.environ.get("SWARMKIT_HISTORY_TURNS", "3"))
        turns: list[tuple[str, str]] = []
        current_q = ""
        for msg in state.get("messages", []):
            if isinstance(msg, HumanMessage):
                current_q = str(msg.content)
            elif isinstance(msg, AIMessage) and msg.content:
                content = str(msg.content)
                if not is_delegated(content) and current_q:
                    turns.append((current_q, content))
                    current_q = ""

        if turns:
            older = turns[:-_keep_recent] if len(turns) > _keep_recent else []
            recent = turns[-_keep_recent:]

            if older:
                summary_lines = ["Previous conversation context:"]
                for q, a in older:
                    q_short = q[:80] + "..." if len(q) > 80 else q
                    a_short = a[:120] + "..." if len(a) > 120 else a
                    summary_lines.append(f"- Q: {q_short} → A: {a_short}")
                messages.append(
                    Message(role="user", content="\n".join(summary_lines)),
                )
                messages.append(
                    Message(
                        role="assistant",
                        content="Understood, I have the context from previous turns.",
                    ),
                )

            for q, a in recent:
                messages.append(Message(role="user", content=q))
                messages.append(Message(role="assistant", content=a))
        else:
            task = state.get("input", "")
            last_human = None
            for msg in reversed(state.get("messages", [])):
                if isinstance(msg, HumanMessage):
                    last_human = msg.content
                    break
            messages.append(Message(role="user", content=str(last_human or task)))

    _apply_attachments(agent, state, messages)
    return messages


def _apply_attachments(
    agent: ResolvedAgent,
    state: SwarmState,
    messages: list[Message],
) -> None:
    """Put the caller's attachments into the ENTRY agent's first user message, and nowhere else.

    ``design/details/images-on-both-executors.md``. The scope is the whole point. M8 shipped this
    as state broadcast to every node, which handed images to text-only supervisors and errored
    there; narrowing it to leaf agents (`c408804a`) was a patch on the wrong axis, and the lot was
    reverted. An attachment is an argument to *one* invocation — the run the caller started — so it
    reaches the agent that receives the caller's input and no one downstream. An agent that wants a
    file it was not handed asks for one through a skill, which is governed and audited like any
    other capability.

    A type no message block can carry raises here rather than being dropped, naming the type: an
    agent answering confidently about a document it never received is the failure this whole design
    exists to prevent, and silence is the one outcome that must not be possible.
    """
    attachments = state.get("attachments") or []
    if not attachments or agent.role != "root":
        return

    first_user = next((m for m in messages if m.role == "user"), None)
    if first_user is None:
        return

    blocks: list[ContentBlock] = [ContentBlock(type="text", text=_as_text(first_user.content))]
    for att in attachments:
        if att.media_type not in RENDERABLE_MEDIA_TYPES:
            raise AttachmentError(
                f"attachment {att.name!r} is {att.media_type}, which cannot yet be put in a "
                f"message. Only images are carried today; documents and audio are sequenced "
                f"behind preprocessing (design/details/images-on-both-executors.md)."
            )
        blocks.append(
            ContentBlock(
                type="image",
                image_data=att.b64,
                image_media_type=att.media_type,
            )
        )

    messages[messages.index(first_user)] = Message(role="user", content=blocks)


def _as_text(content: str | Sequence[ContentBlock]) -> str:
    """The text of a message however it is currently carried.

    Called on a message this module built moments ago, so in practice always a plain string — but
    typed defensively because ``Message.content`` is a union and a silent empty prompt beside an
    image would be a hard failure to spot.
    """
    if isinstance(content, str):
        return content
    return "".join(b.text or "" for b in content if b.type == "text")


def _build_tools(  # noqa: PLR0912, PLR0915
    agent: ResolvedAgent,
    mcp_manager: Any = None,
    planning_config: Any = None,
    synthesis_config: Any = None,
) -> list[ToolSpec]:
    """Map an agent's executable skills + children to ToolSpec objects.

    When ``two_phase`` or ``scope_required`` is set and scope doesn't
    exist yet, only Phase 1 tools are returned (research + scope
    creation). Skill tools (write-notes, create-diagram, etc.) and
    ``update-task-plan`` are withheld until scope exists.

    When ``synthesis_config`` is set, skill tools are NEVER given to
    the leader agent — the synthesizer handles all document generation.
    The leader only gets task planning and scope tools.
    """
    from ._dag import _has_dag_deps  # noqa: PLC0415
    from ._state import PlanningConfig, SynthesisConfig  # noqa: PLC0415

    _config = planning_config or PlanningConfig()
    _is_single_agent = not agent.children
    _needs_scope = _config.scope_required or _config.two_phase
    _scope_exists = _check_scope_exists() if _needs_scope else True
    _phase1 = _needs_scope and not _scope_exists and not _is_single_agent
    _has_synthesizer = isinstance(synthesis_config, SynthesisConfig) and synthesis_config.model

    tools: list[ToolSpec] = []

    if not _phase1 and (not _has_synthesizer or _is_single_agent):
        _executable_types = {"llm_prompt", "mcp_tool", "command", "agent"}
        _emitted: set[str] = set()
        for skill in agent.skills:
            impl = skill.raw.implementation
            impl_type = impl.get("type") if isinstance(impl, dict) else getattr(impl, "type", None)
            if impl_type in _executable_types and skill.id not in _emitted:
                # A skill reachable twice — via a `pack:` grant and by name, or via both an
                # archetype default and `skills_additional` — must still produce ONE tool.
                # Providers reject duplicate tool names outright, so this is a hard error rather
                # than cosmetic duplication.
                _emitted.add(skill.id)
                desc = getattr(skill, "description", "") or skill.id
                input_schema: dict[str, Any] = {}
                if impl_type == "mcp_tool" and mcp_manager is not None:
                    server_id = (
                        impl.get("server")
                        if isinstance(impl, dict)
                        else getattr(impl, "server", "")
                    )
                    tool_name = (
                        impl.get("tool") if isinstance(impl, dict) else getattr(impl, "tool", "")
                    )
                    # A pinned argument is the skill's, not the model's: don't ask for it.
                    input_schema = schema_without_pinned(
                        mcp_manager.get_tool_input_schema(server_id, tool_name) or {},
                        pinned_arguments(skill),
                    )
                elif impl_type in ("command", "llm_prompt"):
                    # The synthetic skill carries one required string per argv placeholder, so the
                    # model learns the arguments from the tool schema rather than by failing a call.
                    raw_inputs = getattr(skill.raw, "inputs", None)
                    if isinstance(raw_inputs, dict):
                        input_schema = raw_inputs
                    elif raw_inputs is not None and hasattr(raw_inputs, "model_dump"):
                        input_schema = raw_inputs.model_dump(exclude_none=True)
                    if impl_type == "llm_prompt" and not input_schema:
                        # An llm_prompt skill advertised NO parameters, so every model called it
                        # with `{}`: `summarize {}` answered "no text was provided" and
                        # `governed-memory {}` proposed nothing, eight turns running. The prompt
                        # needs the text it works on; say so in the schema.
                        input_schema = _LLM_PROMPT_INPUT_SCHEMA
                elif impl_type == "agent":
                    from swarmkit_runtime.agent_skill._tool import (  # noqa: PLC0415
                        agent_tool_schema,
                    )

                    input_schema = agent_tool_schema(impl)
                tools.append(ToolSpec(name=skill.id, description=desc, input_schema=input_schema))

    _use_task_plan = len(agent.children) >= 2 and not _has_dag_deps(agent)
    if _use_task_plan:
        from swarmkit_runtime.langgraph_compiler._task_plan import (  # noqa: PLC0415
            build_create_scope_tool,
            build_create_task_plan_tool,
            build_read_scope_tool,
            build_read_task_result_tool,
            build_update_scope_tool,
            build_update_task_plan_tool,
        )

        tools.append(build_create_task_plan_tool(agent))
        if not _phase1:
            tools.append(build_update_task_plan_tool())
        tools.append(build_read_task_result_tool())
        tools.append(build_create_scope_tool())
        if not _phase1:
            tools.append(build_update_scope_tool())
        tools.append(build_read_scope_tool())
    else:
        for child in agent.children:
            tools.append(
                ToolSpec(
                    name=f"delegate_to_{child.id}",
                    description=f"Delegate a task to {child.id} (role={child.role})",
                    input_schema={
                        "type": "object",
                        "properties": {
                            "task": {
                                "type": "string",
                                "description": "The task to delegate",
                            }
                        },
                        "required": ["task"],
                    },
                )
            )

    # Offer the recall tool only when a reversible (lossy) compressor is active for this
    # run — otherwise it's a misleading tool nothing produces refs for.
    from swarmkit_runtime.compression import get_active_policy  # noqa: PLC0415

    _policy = get_active_policy()
    if _policy is not None and _policy.any_reversible:
        tools.append(
            ToolSpec(
                name="context_retrieve",
                description=(
                    "Recall the full original content that was elided from a compressed "
                    "tool result. Pass the ref from the '…elided…' marker. Returns a "
                    "window; page with offset/limit for large content."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "ref": {
                            "type": "string",
                            "description": "The ref string from the elision marker.",
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Start character offset into the original (default 0).",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Max characters to return (default 4000).",
                        },
                    },
                    "required": ["ref"],
                },
            )
        )

    return tools
