"""Skill execution for the compiler's agentic tool-use loop.

Supports ``llm_prompt``, ``mcp_tool``, ``command``, ``agent`` and ``composed`` skills.
See ``design/details/decision-skills.md``, ``design/details/mcp-client.md``,
``design/details/command-packs.md`` and ``design/details/a2a-interop.md``.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from swarmkit_runtime import prerequisites
from swarmkit_runtime._run_scope import current_run_id
from swarmkit_runtime.commands._config import CommandPackConfig
from swarmkit_runtime.commands._governed import check_command_permission
from swarmkit_runtime.commands._runner import CommandExecutionError, run_command
from swarmkit_runtime.credentials import NotConnected
from swarmkit_runtime.credentials._service import has_token
from swarmkit_runtime.desktops._audit import record_desktop_action
from swarmkit_runtime.governance import GovernanceProvider
from swarmkit_runtime.mcp._approvals import (
    AddRequest,
    ConnectRequest,
    InboxToolApprovals,
    ToolCallRequest,
    ask_to_add,
    ask_to_connect,
)
from swarmkit_runtime.mcp._client import CONNECTIONS_ADD, DESKTOP_TYPE_SECRET, MCPClientManager
from swarmkit_runtime.mcp._governed import check_mcp_permission
from swarmkit_runtime.model_providers import (
    CompletionRequest,
    ContentBlock,
    Message,
)
from swarmkit_runtime.model_providers._registry import ModelProviderProtocol
from swarmkit_runtime.prerequisites import Requires
from swarmkit_runtime.review import FileReviewQueue
from swarmkit_runtime.skills import ResolvedSkill, impl_get
from swarmkit_runtime.skills._pinned import pinned_arguments, with_pinned

if TYPE_CHECKING:
    from collections.abc import Mapping

SkillResult = str | tuple[str, list[ContentBlock]]

#: How a refused call is marked in the text the agent receives. One constant, read by
#: :func:`is_refusal`, so the producer and the audit log's reader cannot drift — a denial recorded
#: as `policy_decision="allow"` would make a working gate indistinguishable from one never reached.
DENIED_MARK = "] DENIED: "

#: Output cap for an `llm_prompt` skill call that declares none (see `_execute_llm_prompt`).
_DEFAULT_PROMPT_SKILL_MAX_TOKENS = 4096


def is_refusal(result: str) -> bool:
    """Whether a skill result is a governance/prerequisite refusal rather than an answer."""
    return result.startswith("[skill:") and DENIED_MARK in result.split("\n", 1)[0]


async def execute_skill(  # noqa: PLR0911
    skill: ResolvedSkill,
    *,
    input_text: str,
    model_provider: ModelProviderProtocol,
    model_name: str,
    mcp_manager: MCPClientManager | None = None,
    command_packs: Mapping[str, CommandPackConfig] | None = None,
    governance: GovernanceProvider | None = None,
    agent_id: str = "",
    requires: Requires | None = None,
    workspace_root: str = "",
) -> SkillResult:
    """Execute a skill and return the result.

    Returns either a plain string or a ``(text, image_blocks)`` tuple
    when the MCP tool response includes image content.

    ``requires`` is the agent's prerequisite map (skill-prerequisites.md); it reaches the same
    permission seam the harness gateway uses, so an ordering rule holds on both executors.
    """
    impl = skill.raw.implementation
    impl_type = impl_get(impl, "type")

    if impl_type == "llm_prompt":
        text = await _execute_llm_prompt(
            skill,
            input_text=input_text,
            model_provider=model_provider,
            model_name=model_name,
        )
        if str(getattr(skill.raw, "category", "")) != "persistence":
            return text
        return await _persist_through_governed_memory(text, agent_id=agent_id)

    if impl_type == "mcp_tool":
        return await _execute_mcp_tool(
            skill,
            input_text=input_text,
            mcp_manager=mcp_manager,
            governance=governance,
            agent_id=agent_id,
            requires=requires,
        )

    if impl_type == "command":
        return await _execute_command(
            skill,
            input_text=input_text,
            command_packs=command_packs,
            governance=governance,
            agent_id=agent_id,
            requires=requires,
            workspace_root=workspace_root,
        )

    if impl_type == "agent":
        from swarmkit_runtime.agent_skill._executor import execute_agent_skill  # noqa: PLC0415

        return await execute_agent_skill(
            skill,
            input_text=input_text,
            governance=governance,
            agent_id=agent_id,
            requires=requires,
        )

    if impl_type == "composed":
        return await _execute_composed(
            skill,
            input_text=input_text,
            model_provider=model_provider,
            model_name=model_name,
            mcp_manager=mcp_manager,
        )

    return f"[skill:{skill.id}] Unknown implementation type: {impl_type}"


def _input_as_shown(input_text: str) -> dict[str, Any]:
    """What a person approving a `strict` call sees: the JSON the agent sent, else its text."""
    try:
        parsed = json.loads(input_text)
    except (json.JSONDecodeError, TypeError):
        return {"input": input_text}
    return parsed if isinstance(parsed, dict) else {"input": input_text}


async def _execute_command(
    skill: ResolvedSkill,
    *,
    input_text: str,
    command_packs: Mapping[str, CommandPackConfig] | None,
    governance: GovernanceProvider | None = None,
    agent_id: str = "",
    requires: Requires | None = None,
    workspace_root: str = "",
) -> SkillResult:
    """Execute a ``command`` skill by running a command from a workspace pack.

    Governed through :func:`check_command_permission`, which is the command-side sibling of
    ``check_mcp_permission`` — the tier comes from the pack, the authorization from this skill's
    ``iam.required_scopes``.
    """
    impl = skill.raw.implementation
    pack_id = str(impl_get(impl, "pack"))
    command_id = str(impl_get(impl, "command"))

    packs = command_packs or {}
    pack = packs.get(pack_id)
    spec = pack.commands.get(command_id) if pack is not None else None

    iam = getattr(skill.raw, "iam", None)
    scopes: frozenset[str] = frozenset()
    if iam and isinstance(iam, dict):
        scopes = frozenset(iam.get("required_scopes", []))
    elif iam is not None:
        scopes = frozenset(getattr(iam, "required_scopes", None) or [])

    allowed, reason = await check_command_permission(
        pack,
        spec,
        governance,
        agent_id=agent_id,
        pack_id=pack_id,
        command_id=command_id,
        scopes=scopes,
        skill_id=skill.id,
        requires=requires,
        arguments=_input_as_shown(input_text),
        approvals=(
            InboxToolApprovals(FileReviewQueue(Path(workspace_root))) if workspace_root else None
        ),
    )
    if not allowed:
        return f"[skill:{skill.id}{DENIED_MARK}{reason}"

    assert pack is not None and spec is not None

    try:
        arguments = json.loads(input_text) if input_text.strip().startswith("{") else {}
    except (json.JSONDecodeError, TypeError):
        arguments = {}
    # A single unnamed input fills a single placeholder; anything more must be named, because
    # guessing which of several arguments a bare string meant is how the wrong file gets edited.
    if not arguments and len(spec.placeholders) == 1:
        arguments = {next(iter(spec.placeholders)): input_text.strip()}

    # The runtime treats structured skill input as argv placeholder values (works for
    # simple string params) OR as JSON on stdin (works for nested payloads like
    # write-file's `files` map). Argv wins when a placeholder matches; stdin captures
    # the rest. If a command's argv doesn't name a placeholder for a given field, the
    # LLM-supplied JSON blob is piped verbatim so the script can parse it. Skills whose
    # argv consumes every input get an empty stdin and ignore it. #1045 follow-up.
    stdin_payload: str | None = None
    if arguments and not spec.placeholders:
        stdin_payload = input_text if input_text.strip().startswith("{") else json.dumps(arguments)
    try:
        result = await run_command(
            pack,
            spec,
            arguments=arguments,
            workspace_root=workspace_root,
            stdin=stdin_payload,
        )
    except CommandExecutionError as exc:
        return f"[skill:{skill.id}] {exc}"

    if spec.parse == "json":
        return json.dumps(result.parsed)
    if spec.parse == "lines":
        return "\n".join(result.parsed)
    return result.stdout


async def _persist_through_governed_memory(text: str, *, agent_id: str) -> str:
    """A `persistence` skill's candidates go through the governed write path when it is CALLED.

    The `governed-memory` skill is offered to the agent as a tool; calling it produced the
    ``{"memories": [...]}`` JSON as a tool result — which nothing read. The only writer was the
    post_output hook over the agent's final prose, so a tutor that called the tool and then
    answered "Got it, noted" wrote nothing, and said it had. Now the call itself writes, and the
    tool result tells the agent what happened to each candidate (new / reinforce / contradict …).
    """
    from swarmkit_runtime.governed_memory._hook import governed_memory_post_output  # noqa: PLC0415

    from ._run_context import current_governed_memory  # noqa: PLC0415

    store = current_governed_memory()
    if store is None:
        return text
    summary = await governed_memory_post_output(agent_id=agent_id, agent_output=text, store=store)
    if not summary["written"]:
        return text
    ops = ", ".join(f"{n} {op}" for op, n in sorted(summary["by_op"].items()))
    return f"{text}\n\n[governed memory] {summary['written']} candidate(s) written: {ops}"


async def _execute_llm_prompt(
    skill: ResolvedSkill,
    *,
    input_text: str,
    model_provider: ModelProviderProtocol,
    model_name: str,
) -> str:
    """Execute an ``llm_prompt`` skill by calling the model with its prompt."""
    impl = skill.raw.implementation
    prompt = impl_get(impl, "prompt")

    model_config = impl_get(impl, "model", None)
    # A skill's `implementation.model` may name the model and cap its output. The cap has a
    # default: with none, some OpenAI-compatible upstreams take "unspecified" as "the whole
    # context window" and refuse the request (`Requested token count exceeds the model's maximum
    # context length … 131072 tokens for the completion`) — which turned a funnel's judge into a
    # 400 on a routine verdict. 4,096 tokens is more than any verdict or summary needs; a skill
    # that wants more says so.
    max_tokens = _DEFAULT_PROMPT_SKILL_MAX_TOKENS
    if model_config and isinstance(model_config, dict):
        model_name = model_config.get("name", model_name)
        max_tokens = int(model_config.get("max_tokens", max_tokens))

    system_prompt = str(prompt) if prompt else f"You are executing the skill: {skill.id}"

    response = await model_provider.complete(
        CompletionRequest(
            model=model_name,
            messages=(Message(role="user", content=input_text),),
            system=system_prompt,
            max_tokens=max_tokens,
        )
    )

    parts = [b.text for b in response.content if b.type == "text" and b.text]
    return "\n".join(parts) or "(no response)"


_LIFECYCLE = frozenset(
    {"desktop_approval", "desktop_end_run", "desktop_rejected", "desktop_secret_allowed"}
)


def _is_desktop_call(mcp_manager: Any, server_id: str, tool_name: str) -> bool:
    """A call to a `swarmkit desktop-server` tool, which is audited as a desktop action."""
    check = getattr(mcp_manager, "is_desktop_server", None)
    return (
        callable(check)
        and check(server_id) is True  # a stand-in manager (a mock) is not a desktop server
        and tool_name.startswith("desktop_")
        and tool_name not in _LIFECYCLE
    )


async def _execute_mcp_tool(  # noqa: PLR0911, PLR0912, PLR0915
    skill: ResolvedSkill,
    *,
    input_text: str,
    mcp_manager: MCPClientManager | None,
    governance: GovernanceProvider | None = None,
    agent_id: str = "",
    requires: Requires | None = None,
) -> SkillResult:
    """Execute an ``mcp_tool`` skill by calling the MCP server.

    If a ``GovernanceProvider`` is supplied, ``evaluate_action`` is called
    before the MCP tool invocation. The action string follows the
    ``mcp:call:<server>:<tool>`` convention from the design note
    (``design/details/mcp-client.md``).
    """
    impl = skill.raw.implementation
    server_id = str(impl_get(impl, "server"))
    tool_name = str(impl_get(impl, "tool"))

    iam = getattr(skill.raw, "iam", None)
    scopes: frozenset[str] = frozenset()
    if iam and isinstance(iam, dict):
        scopes = frozenset(iam.get("required_scopes", []))
    try:
        is_json = input_text.strip().startswith("{")
        arguments: dict[str, Any] = json.loads(input_text) if is_json else {"input": input_text}
    except (json.JSONDecodeError, TypeError):
        arguments = {"input": input_text}
    # The skill's pinned arguments win over the model's (desktop-stacks.md §2), and everything
    # downstream (policy, approval, audit, the call) sees the merged set.
    arguments = with_pinned(arguments, pinned_arguments(impl))
    # Asking to add a provider never reaches the server: a person approves it on a card, which is
    # the gate, so it comes before the tier check (the connections server is `readonly`).
    is_connections = getattr(mcp_manager, "is_connections_server", None)
    if (
        tool_name == CONNECTIONS_ADD
        and callable(is_connections)
        and is_connections(server_id) is True
    ):
        assert mcp_manager is not None
        return await _ask_to_add_provider(
            mcp_manager,
            governance,
            skill_id=skill.id,
            agent_id=agent_id,
            server_id=server_id,
            arguments=arguments,
        )
    # An account nobody has connected is asked for first: until then the server's tools are
    # unknown, and the permission check below would judge them blind (connect-in-chat.md §1).
    probe = getattr(mcp_manager, "missing_connection", None)
    missing = await probe(server_id) if inspect.iscoroutinefunction(probe) else None
    if isinstance(missing, NotConnected):
        assert mcp_manager is not None
        refused = await _connect_then_learn(
            mcp_manager,
            governance,
            missing,
            skill_id=skill.id,
            agent_id=agent_id,
            server_id=server_id,
            tool_name=tool_name,
            arguments=arguments,
        )
        if refused:
            return refused
    secret_name = ""
    if tool_name == DESKTOP_TYPE_SECRET and _is_desktop_call(mcp_manager, server_id, tool_name):
        assert mcp_manager is not None
        refused = await _ready_to_type_secret(
            mcp_manager, governance, skill_id=skill.id, agent_id=agent_id,
            server_id=server_id, arguments=arguments,
        )  # fmt: skip
        if refused:
            return refused
        secret_name = str(arguments.get("credential") or "")
    allowed, reason = await check_mcp_permission(
        mcp_manager,
        governance,
        agent_id=agent_id,
        server_id=server_id,
        tool_name=tool_name,
        scopes=scopes,
        skill_id=skill.id,
        requires=requires,
        arguments=arguments,
    )
    desktop = _is_desktop_call(mcp_manager, server_id, tool_name)
    if not allowed:
        if desktop:
            await record_desktop_action(
                governance,
                agent_id=agent_id,
                skill_id=skill.id,
                server_id=server_id,
                tool_name=tool_name,
                arguments=arguments,
                outcome="denied",
                reason=reason,
            )
        return f"[skill:{skill.id}{DENIED_MARK}{reason}"

    if mcp_manager is None:
        return (
            f"[skill:{skill.id}] cannot call MCP tool '{tool_name}' on server "
            f"'{server_id}': workspace declares no mcp_servers. "
            f"Add an entry under `mcp_servers:` in workspace.yaml."
        )

    import os as _os  # noqa: PLC0415

    if _os.environ.get("SWARMKIT_VERBOSE"):
        import sys as _sys  # noqa: PLC0415

        print(f"  [mcp args: {arguments}]", file=_sys.stderr)

    # Sanitise path arguments — models often send absolute paths that the
    # filesystem MCP server rejects.  Try to convert to a relative path
    # within the server's cwd; fall back to "." only as a last resort.
    import os as _os  # noqa: PLC0415

    server_cwd = mcp_manager.get_server_cwd(server_id) if mcp_manager else None

    for path_key in ("path", "directory", "root", "rootPath"):
        if path_key in arguments and isinstance(arguments[path_key], str):
            path_val = arguments[path_key]
            is_absolute = path_val.startswith("/") or path_val.startswith("\\")
            if is_absolute and server_cwd and path_val.startswith(server_cwd):
                suffix = path_val[len(server_cwd) :]
                relative = suffix.lstrip("/") or "."
                arguments[path_key] = relative
                if _os.environ.get("SWARMKIT_VERBOSE"):
                    import sys as _sys  # noqa: PLC0415

                    print(
                        f"  [path sanitised: {path_val} → {relative}]",
                        file=_sys.stderr,
                    )

    # Check tool result cache before making the call.
    # Skip cache for side-effect tools (downloads, writes, creates, etc.)
    _nocache_signals = (
        "download",
        "write",
        "create",
        "delete",
        "update",
        "send",
        "upload",
        "add",
        "remove",
        # Changes whenever someone signs in, including while a run is parked (connect-in-chat.md).
        "connections_list",
    )
    tool_lower = tool_name.lower()
    # A desktop's state is the screen: the same screenshot or click twice is two different calls
    # (#1262), and each is audited as an action.
    cacheable = not desktop and not any(sig in tool_lower for sig in _nocache_signals)

    if cacheable:
        cached = mcp_manager.get_cached_result(server_id, tool_name, arguments)
        if cached is not None:
            mcp_manager._cache_hits += 1
            # A cache hit satisfies the prerequisite: the criterion is whether the content reached
            # this agent's context, and it did. Gating on a live round-trip would make the rule
            # depend on cache state, which no reader of the topology can see.
            prerequisites.note_satisfied(
                run_id=current_run_id(), agent_id=agent_id, skill_id=skill.id
            )
            if _os.environ.get("SWARMKIT_VERBOSE"):
                import sys as _sys  # noqa: PLC0415

                print(f"  [cache hit: {tool_name}]", file=_sys.stderr)
            return cached

    mcp_manager._cache_misses += 1

    import asyncio as _asyncio  # noqa: PLC0415

    _timeout = int(_os.environ.get("SWARMKIT_MCP_TIMEOUT", "180"))
    _max_retries = int(_os.environ.get("SWARMKIT_MCP_RETRIES", "2"))

    async def _call() -> Any:
        assert mcp_manager is not None
        if not secret_name:
            return await mcp_manager.call_tool(server_id, tool_name, arguments)
        # Resolved at the call, after the approval, for whoever is asking; never kept.
        value = await mcp_manager.resolve_secret(secret_name)
        return await mcp_manager.call_tool(server_id, tool_name, arguments, secret=value)

    tool_response = None
    for _attempt in range(_max_retries + 1):
        try:
            tool_response = await _asyncio.wait_for(_call(), timeout=_timeout)
            break
        except TimeoutError:
            if _os.environ.get("SWARMKIT_VERBOSE"):
                import sys as _sys  # noqa: PLC0415

                print(
                    f"  [timeout: {tool_name} attempt {_attempt + 1}/{_max_retries + 1}]",
                    file=_sys.stderr,
                )
            if _attempt == _max_retries:
                total = _max_retries + 1
                return f"[skill:{skill.id}] MCP call timed out after {_timeout}s x {total} attempts"
        except LookupError as exc:
            return f"[skill:{skill.id}] {exc}"
        except NotConnected as lost:
            # Connected when the call was checked, gone by the time it was made (a token removed
            # mid-run): ask again, then make the call once more. Nothing new is allowed by this:
            # the call already passed its permission check.
            refused = await _connect_then_learn(
                mcp_manager,
                governance,
                lost,
                skill_id=skill.id,
                agent_id=agent_id,
                server_id=server_id,
                tool_name=tool_name,
                arguments=arguments,
            )
            if refused:
                return refused
            try:
                tool_response = await _asyncio.wait_for(_call(), timeout=_timeout)
            except NotConnected as still:
                return f"[skill:{skill.id}] MCP call failed: {still}"
            except Exception as exc:
                return f"[skill:{skill.id}] MCP call failed after connecting: {exc}"
            break
        except Exception as exc:
            if _attempt == _max_retries:
                return f"[skill:{skill.id}] MCP call failed: {exc}"
            if _os.environ.get("SWARMKIT_VERBOSE"):
                import sys as _sys  # noqa: PLC0415

                print(
                    f"  [retry: {tool_name} attempt {_attempt + 1} failed: {exc}]",
                    file=_sys.stderr,
                )

    if tool_response is None:
        return f"[skill:{skill.id}] MCP call failed after {_max_retries + 1} attempts"

    result = tool_response.data
    metadata = tool_response.metadata

    # Reached only by a call that returned without raising. A server that flagged its own result as
    # an error taught the agent nothing, so it unlocks nothing — the same rule the gateway applies.
    if not getattr(result, "isError", False):
        prerequisites.note_satisfied(run_id=current_run_id(), agent_id=agent_id, skill_id=skill.id)

    text_parts: list[str] = []
    image_blocks: list[ContentBlock] = []
    if result.content:
        for block in result.content:
            text = getattr(block, "text", None)
            if text:
                text_parts.append(text)
            if getattr(block, "type", None) == "image":
                image_blocks.append(
                    ContentBlock(
                        type="image",
                        image_data=getattr(block, "data", None),
                        image_media_type=getattr(block, "mimeType", None),
                    )
                )

    if desktop:
        await record_desktop_action(
            governance,
            agent_id=agent_id,
            skill_id=skill.id,
            server_id=server_id,
            tool_name=tool_name,
            arguments=arguments,
            outcome="error" if getattr(result, "isError", False) else "ok",
            images=[(b.image_data or "", b.image_media_type or "") for b in image_blocks],
            result_text=text_parts[0] if text_parts else "",
            workspace_root=getattr(mcp_manager, "_workspace_root", None),
            run_id=current_run_id() or "",
        )

    # Text content is primary: FastMCP and most servers serialise the result
    # (including structured output) into a text block, so this carries the
    # meaningful payload. Only when a server returns structured output with no
    # text fallback — permitted by the MCP spec — do we surface
    # ``structuredContent`` directly, so such tools no longer read as empty.
    text_output = "\n".join(text_parts)
    if text_output:
        output = text_output
    else:
        structured = getattr(result, "structuredContent", None)
        if structured:
            import json as _json  # noqa: PLC0415

            output = _json.dumps(structured, indent=2)
        elif result.content:
            output = str(result.content)
        else:
            output = "(no response from MCP)"

    provenance = f"\n[source: {metadata.source} | {metadata.duration_ms}ms]"
    if output and output != "(no response from MCP)":
        output = output + provenance

    if (
        cacheable
        and output
        and len(output) > 20
        and not output.startswith("[skill:")
        and not output.startswith("Error")
        and not output.startswith("MCP error")
        and output != "(no response from MCP)"
    ):
        mcp_manager.cache_result(server_id, tool_name, arguments, output)

    if image_blocks:
        return output, image_blocks
    return output


async def _execute_composed(
    skill: ResolvedSkill,
    *,
    input_text: str,
    model_provider: ModelProviderProtocol,
    model_name: str,
    mcp_manager: MCPClientManager | None = None,
) -> str:
    """Execute a composed skill via panel aggregation."""
    from ._panel import execute_panel  # noqa: PLC0415

    constituent_skills = list(skill.resolved_composes)
    if not constituent_skills:
        return f"[skill:{skill.id}] No constituent skills resolved."

    return await execute_panel(
        skill,
        constituent_skills,
        input_text=input_text,
        model_provider=model_provider,
        model_name=model_name,
    )


async def _ask_to_connect(
    mcp_manager: MCPClientManager,
    governance: GovernanceProvider | None,
    missing: NotConnected,
    *,
    agent_id: str,
    skill_id: str,
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> tuple[bool, str]:
    """Ask a person to connect the account a call needs; ``(connected, reason)``."""
    service: Any = getattr(mcp_manager, "_credential_service", None)
    label = missing.credential
    hint = ""
    if service is not None:
        try:
            entry = service.entry(missing.credential)
            label = str(entry.get("label") or label)
            hint = str((entry.get("config") or {}).get("hint") or "")
        except Exception:  # an undeclared credential can't be connected anyway; keep the name
            label = missing.credential

    def connected_now() -> bool:
        store = getattr(service, "token_store", None)
        return store is not None and has_token(store, missing.credential, missing.owner)

    request = ConnectRequest(
        call=ToolCallRequest(
            agent_id=agent_id,
            server_id=server_id,
            tool_name=tool_name,
            provider="mcp",
            skill_id=skill_id,
            arguments=arguments,
        ),
        credential=missing.credential,
        owner=missing.owner,
        endpoint=missing.endpoint,
        label=label,
        via=missing.via,
        hint=hint,
    )
    return await ask_to_connect(
        None, governance, request, connected_now=connected_now, unavailable=str(missing)
    )


async def _ask_to_add_provider(
    mcp_manager: MCPClientManager,
    governance: GovernanceProvider | None,
    *,
    skill_id: str,
    agent_id: str,
    server_id: str,
    arguments: dict[str, Any],
) -> str:
    """An agent asks to add a provider (connect-in-chat.md §4). Only a bundle the workspace lists
    in `connections.addable` and the catalogue holds can be asked for; what the card shows comes
    from the catalogue. Returns what the agent reads."""
    bundle_id = str(arguments.get("bundle") or arguments.get("input") or "").strip()
    refused = f"[skill:{skill_id}{DENIED_MARK}"
    if bundle_id not in mcp_manager.addable:
        offered = ", ".join(mcp_manager.addable) or "none"
        return f"{refused}{bundle_id!r} can't be added here; this workspace offers: {offered}."
    from swarmkit_runtime.skills._registry import (  # noqa: PLC0415
        SkillRegistryError,
        load_catalogue,
    )

    try:
        bundle = load_catalogue().bundles.get(bundle_id)
    except (SkillRegistryError, OSError) as exc:
        return f"{refused}the skill catalogue didn't load, so {bundle_id!r} can't be added: {exc}"
    if bundle is None or not bundle.server:
        return f"{refused}{bundle_id!r} isn't in the skill catalogue."
    server = bundle.server
    block = bundle.raw.get("credential") if isinstance(bundle.raw.get("credential"), dict) else {}
    added_server = str(server.get("id") or "")

    def added_now() -> bool:
        return added_server in getattr(mcp_manager, "_configs", {})

    request = AddRequest(
        call=ToolCallRequest(
            agent_id=agent_id,
            server_id=server_id,
            tool_name=CONNECTIONS_ADD,
            provider="mcp",
            skill_id=skill_id,
            arguments=arguments,
        ),
        bundle=bundle_id,
        label=str((block or {}).get("label") or bundle.name),
        server_id=added_server,
        endpoint=str(server.get("endpoint") or " ".join(map(str, server.get("command") or []))),
        permission=str(server.get("permission") or ""),
        skills=bundle.skill_ids,
    )
    added, reason = await ask_to_add(
        None,
        governance,
        request,
        added_now=added_now,
        unavailable="adding a provider needs a chat or the review inbox to approve it",
    )
    return reason if added else f"{refused}{reason}"


async def _ready_to_type_secret(
    mcp_manager: MCPClientManager,
    governance: GovernanceProvider | None,
    *,
    skill_id: str,
    agent_id: str,
    server_id: str,
    arguments: dict[str, Any],
) -> str:
    """Before ``desktop_type_secret`` is approved: the profile must allow the credential, and a
    person is asked to enter it if it isn't stored yet (connect-in-chat.md §4, 6c). Returns the
    refusal the agent sees, or "" to go on to the approval."""
    credential = str(arguments.get("credential") or "")
    desktop_id = str(arguments.get("desktop_id") or "")
    refusal = await mcp_manager.desktop_secret_refusal(server_id, desktop_id, credential)
    if refusal:
        await record_desktop_action(
            governance, agent_id=agent_id, skill_id=skill_id, server_id=server_id,
            tool_name=DESKTOP_TYPE_SECRET, arguments=arguments, outcome="denied", reason=refusal,
        )  # fmt: skip
        return f"[skill:{skill_id}{DENIED_MARK}{refusal}"
    missing = await mcp_manager.missing_secret(credential)
    if isinstance(missing, NotConnected):
        return await _connect_then_learn(
            mcp_manager, governance, missing, skill_id=skill_id, agent_id=agent_id,
            server_id=server_id, tool_name=DESKTOP_TYPE_SECRET, arguments=arguments,
        )  # fmt: skip
    return ""


async def _connect_then_learn(
    mcp_manager: MCPClientManager,
    governance: GovernanceProvider | None,
    missing: NotConnected,
    *,
    skill_id: str,
    agent_id: str,
    server_id: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> str:
    """Ask a person to connect; once connected, learn the server's tools. Returns the refusal the
    agent sees, or "" to go on with the call."""
    connected, reason = await _ask_to_connect(
        mcp_manager,
        governance,
        missing,
        agent_id=agent_id,
        skill_id=skill_id,
        server_id=server_id,
        tool_name=tool_name,
        arguments=arguments,
    )
    if not connected:
        return f"[skill:{skill_id}{DENIED_MARK}{reason}"
    # The server couldn't list its tools before it was connected: learn them now, so the
    # permission check sees their real effects and the model their parameters from the next turn.
    learn = getattr(mcp_manager, "learn_tools", None)
    if inspect.iscoroutinefunction(learn):
        await learn(server_id)
    return ""
