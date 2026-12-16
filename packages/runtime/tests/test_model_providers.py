"""Tests for ModelProvider types, MockModelProvider, registry, and provider
adapters (M2.5).

See ``design/details/model-provider-abstraction.md``.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest
from swarmkit_runtime.model_providers import (
    AnthropicModelProvider,
    CompletionRequest,
    CompletionResponse,
    ContentBlock,
    GoogleModelProvider,
    Message,
    MockModelProvider,
    OllamaModelProvider,
    OpenAIModelProvider,
    ProviderRegistry,
    Usage,
    image_block,
)
from swarmkit_runtime.model_providers._anthropic import _to_anthropic_messages
from swarmkit_runtime.model_providers._google import _to_google_config
from swarmkit_runtime.model_providers._ollama import _build_messages, _to_ollama_payload
from swarmkit_runtime.model_providers._openai import (
    _build_openai_messages,
    _to_openai_kwargs,
)

# ---- types --------------------------------------------------------------


def test_completion_request_is_frozen() -> None:
    req = CompletionRequest(
        model="test",
        messages=(Message(role="user", content="hi"),),
    )
    with pytest.raises(AttributeError):
        req.model = "other"  # type: ignore[misc,unused-ignore]


def test_completion_response_is_frozen() -> None:
    resp = CompletionResponse(
        content=(ContentBlock(type="text", text="hi"),),
        stop_reason="end_turn",
        usage=Usage(input_tokens=1, output_tokens=1),
    )
    with pytest.raises(AttributeError):
        resp.stop_reason = "error"  # type: ignore[misc,unused-ignore]


# ---- MockModelProvider ---------------------------------------------------


@pytest.mark.asyncio
async def test_mock_returns_default_response() -> None:
    mock = MockModelProvider()
    req = CompletionRequest(
        model="test-model",
        messages=(Message(role="user", content="hello"),),
    )
    resp = await mock.complete(req)
    assert resp.stop_reason == "end_turn"
    assert resp.content[0].text == "mock response"


@pytest.mark.asyncio
async def test_mock_returns_keyed_response() -> None:
    custom = CompletionResponse(
        content=(ContentBlock(type="text", text="custom reply"),),
        stop_reason="end_turn",
        usage=Usage(),
    )
    mock = MockModelProvider(responses={("model-a", "hi"): custom})
    req = CompletionRequest(
        model="model-a",
        messages=(Message(role="user", content="hi"),),
    )
    resp = await mock.complete(req)
    assert resp.content[0].text == "custom reply"


@pytest.mark.asyncio
async def test_mock_records_calls() -> None:
    mock = MockModelProvider()
    req = CompletionRequest(
        model="m",
        messages=(Message(role="user", content="x"),),
    )
    await mock.complete(req)
    await mock.complete(req)
    assert len(mock.calls) == 2


@pytest.mark.asyncio
async def test_mock_stream_yields_blocks() -> None:
    mock = MockModelProvider()
    req = CompletionRequest(
        model="m",
        messages=(Message(role="user", content="x"),),
    )
    blocks = [b async for b in mock.stream(req)]
    assert len(blocks) == 1
    assert blocks[0].text == "mock response"


def test_mock_supports_any_model() -> None:
    assert MockModelProvider().supports("anything") is True


def test_mock_tokenize_returns_word_count() -> None:
    assert MockModelProvider().tokenize("hello world", "m") == 2


# ---- ProviderRegistry ---------------------------------------------------


def test_registry_register_and_resolve() -> None:
    reg = ProviderRegistry()
    mock = MockModelProvider()
    reg.register(mock)
    assert reg.resolve("mock", "any-model") is mock


def test_registry_duplicate_id_raises() -> None:
    reg = ProviderRegistry()
    reg.register(MockModelProvider())
    with pytest.raises(ValueError, match="Duplicate"):
        reg.register(MockModelProvider())


def test_registry_resolve_missing_raises() -> None:
    reg = ProviderRegistry()
    with pytest.raises(LookupError, match="not registered"):
        reg.resolve("nonexistent", "model")


def test_registry_resolve_unsupported_model_raises() -> None:
    reg = ProviderRegistry()
    reg.register(AnthropicModelProvider(api_key="dummy"))
    with pytest.raises(LookupError, match="does not support"):
        reg.resolve("anthropic", "gpt-4o")


def test_registry_provider_ids() -> None:
    reg = ProviderRegistry()
    reg.register(MockModelProvider())
    reg.register(AnthropicModelProvider(api_key="dummy"))
    reg.register(GoogleModelProvider(api_key="dummy"))
    assert reg.provider_ids == ["anthropic", "google", "mock"]


# ---- AnthropicModelProvider (unit-level) ---------------------------------


def test_anthropic_supports_claude_models() -> None:
    provider = AnthropicModelProvider(api_key="dummy")
    assert provider.supports("claude-sonnet-4-6") is True
    assert provider.supports("claude-opus-4-7") is True
    assert provider.supports("gpt-4o") is False
    assert provider.supports("gemini-2.5-flash") is False


# ---- GoogleModelProvider (unit-level) ------------------------------------


def test_google_supports_gemini_models() -> None:
    provider = GoogleModelProvider(api_key="dummy")
    assert provider.supports("gemini-2.5-flash") is True
    assert provider.supports("gemini-2.5-pro") is True
    assert provider.supports("claude-sonnet-4-6") is False
    assert provider.supports("gpt-4o") is False


# ---- OpenAIModelProvider (unit-level) ------------------------------------


def test_openai_supports_gpt_and_o_models() -> None:
    provider = OpenAIModelProvider(api_key="dummy")
    assert provider.supports("gpt-4o") is True
    assert provider.supports("gpt-4o-mini") is True
    assert provider.supports("o1-preview") is True
    assert provider.supports("o3-mini") is True
    assert provider.supports("claude-sonnet-4-6") is False
    assert provider.supports("gemini-2.5-flash") is False


# ---- OllamaModelProvider (unit-level) ------------------------------------


def test_ollama_supports_any_model() -> None:
    provider = OllamaModelProvider()
    assert provider.supports("llama3.1") is True
    assert provider.supports("mistral") is True
    assert provider.supports("any-local-model") is True


def test_registry_all_five_providers() -> None:
    reg = ProviderRegistry()
    reg.register(MockModelProvider())
    reg.register(AnthropicModelProvider(api_key="dummy"))
    reg.register(GoogleModelProvider(api_key="dummy"))
    reg.register(OpenAIModelProvider(api_key="dummy"))
    reg.register(OllamaModelProvider())
    assert reg.provider_ids == ["anthropic", "google", "mock", "ollama", "openai"]
    assert len(reg) == 5


# ---- integration tests (gated on API keys) ------------------------------


@pytest.mark.integration
@pytest.mark.asyncio
async def test_anthropic_live_completion() -> None:
    provider = AnthropicModelProvider()
    resp = await provider.complete(
        CompletionRequest(
            model="claude-sonnet-4-6",
            messages=(Message(role="user", content="Say 'ready' and nothing else."),),
            max_tokens=16,
        )
    )
    assert resp.stop_reason in ("end_turn", "max_tokens")
    assert any(b.text for b in resp.content)
    assert resp.usage.input_tokens > 0
    assert resp.usage.output_tokens > 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_google_live_completion() -> None:
    provider = GoogleModelProvider()
    resp = await provider.complete(
        CompletionRequest(
            model="gemini-2.5-flash",
            messages=(Message(role="user", content="Say 'ready' and nothing else."),),
            max_tokens=16,
        )
    )
    assert resp.stop_reason in ("end_turn", "max_tokens")
    assert any(b.text for b in resp.content)
    assert resp.usage.input_tokens > 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_openai_live_completion() -> None:
    provider = OpenAIModelProvider()
    resp = await provider.complete(
        CompletionRequest(
            model="gpt-4o-mini",
            messages=(Message(role="user", content="Say 'ready' and nothing else."),),
            max_tokens=16,
        )
    )
    assert resp.stop_reason in ("end_turn", "max_tokens")
    assert any(b.text for b in resp.content)
    assert resp.usage.input_tokens > 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ollama_live_completion() -> None:
    provider = OllamaModelProvider()
    resp = await provider.complete(
        CompletionRequest(
            model="llama3.2",
            messages=(Message(role="user", content="Say 'ready' and nothing else."),),
            max_tokens=16,
        )
    )
    assert resp.stop_reason in ("end_turn", "max_tokens")
    assert any(b.text for b in resp.content)


# ---- cross-provider: different models per agent (design §10.2) ----------


@pytest.mark.asyncio
async def test_registry_resolves_different_providers_per_agent() -> None:
    """Proves the topology can assign different models to different agents.
    The registry resolves each to the correct provider instance.
    """
    reg = ProviderRegistry()
    mock_anthropic = MockModelProvider(
        default_response=CompletionResponse(
            content=(ContentBlock(type="text", text="claude says hi"),),
            stop_reason="end_turn",
            usage=Usage(),
        )
    )
    mock_anthropic.provider_id = "anthropic"

    mock_google = MockModelProvider(
        default_response=CompletionResponse(
            content=(ContentBlock(type="text", text="gemini says hi"),),
            stop_reason="end_turn",
            usage=Usage(),
        )
    )
    mock_google.provider_id = "google"

    reg.register(mock_anthropic)
    reg.register(mock_google)

    # Root agent uses anthropic
    root_provider = reg.resolve("anthropic", "claude-opus-4-7")
    root_resp = await root_provider.complete(
        CompletionRequest(
            model="claude-opus-4-7",
            messages=(Message(role="user", content="hi"),),
        )
    )
    assert root_resp.content[0].text == "claude says hi"

    # Worker uses google
    worker_provider = reg.resolve("google", "gemini-2.5-flash")
    worker_resp = await worker_provider.complete(
        CompletionRequest(
            model="gemini-2.5-flash",
            messages=(Message(role="user", content="hi"),),
        )
    )
    assert worker_resp.content[0].text == "gemini says hi"


# ---- multimodal / image support -------------------------------------------


def test_content_block_image_fields() -> None:
    block = ContentBlock(
        type="image",
        image_data="iVBORw0KGgoAAAA...",
        image_media_type="image/png",
    )
    assert block.type == "image"
    assert block.image_data == "iVBORw0KGgoAAAA..."
    assert block.image_media_type == "image/png"


def test_image_block_from_file(tmp_path: Path) -> None:
    img = tmp_path / "test.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n fake png data")
    block = image_block(str(img))
    assert block.type == "image"
    assert block.image_media_type == "image/png"
    assert block.image_data is not None
    assert len(block.image_data) > 0


def test_image_block_jpeg(tmp_path: Path) -> None:
    img = tmp_path / "photo.jpg"
    img.write_bytes(b"\xff\xd8\xff fake jpeg")
    block = image_block(str(img))
    assert block.image_media_type == "image/jpeg"


def test_image_block_file_not_found() -> None:
    with pytest.raises(FileNotFoundError):
        image_block("/tmp/nonexistent_image_12345.png")


def test_image_block_unsupported_format(tmp_path: Path) -> None:
    f = tmp_path / "doc.pdf"
    f.write_bytes(b"%PDF-1.4")
    with pytest.raises(ValueError, match="Unsupported image format"):
        image_block(str(f))


def test_message_with_image_content() -> None:
    """Messages can mix text and image content blocks."""
    msg = Message(
        role="user",
        content=[
            ContentBlock(type="text", text="What's in this diagram?"),
            ContentBlock(
                type="image",
                image_data="base64data",
                image_media_type="image/png",
            ),
        ],
    )
    assert not isinstance(msg.content, str)
    assert len(msg.content) == 2
    assert msg.content[0].type == "text"
    assert msg.content[1].type == "image"


def test_anthropic_image_translation() -> None:
    """Anthropic adapter translates image blocks to Anthropic's format."""
    request = CompletionRequest(
        model="claude-sonnet-4-6",
        messages=[
            Message(
                role="user",
                content=[
                    ContentBlock(type="text", text="Describe this"),
                    ContentBlock(
                        type="image",
                        image_data="aW1hZ2VkYXRh",
                        image_media_type="image/png",
                    ),
                ],
            ),
        ],
    )
    messages = _to_anthropic_messages(request)
    assert len(messages) == 1
    blocks = messages[0]["content"]
    assert blocks[0] == {"type": "text", "text": "Describe this"}
    assert blocks[1]["type"] == "image"
    assert blocks[1]["source"]["type"] == "base64"
    assert blocks[1]["source"]["media_type"] == "image/png"
    assert blocks[1]["source"]["data"] == "aW1hZ2VkYXRh"


def test_openai_image_translation() -> None:
    """OpenAI adapter translates image blocks to data URL format."""
    request = CompletionRequest(
        model="gpt-4o",
        messages=[
            Message(
                role="user",
                content=[
                    ContentBlock(type="text", text="What is this?"),
                    ContentBlock(
                        type="image",
                        image_data="aW1hZ2VkYXRh",
                        image_media_type="image/jpeg",
                    ),
                ],
            ),
        ],
    )
    messages = _build_openai_messages(request)
    assert len(messages) == 1
    parts = messages[0]["content"]
    assert parts[0] == {"type": "text", "text": "What is this?"}
    assert parts[1]["type"] == "image_url"
    assert "data:image/jpeg;base64,aW1hZ2VkYXRh" in parts[1]["image_url"]["url"]


# ---- schema-constrained response_format ----------------------------------
#
# A worker with an output_schema produces a json_schema response_format
# (see _build_completion_request). Each provider must translate that into its
# native schema-constrained decoding control rather than a generic "valid JSON"
# flag, so small local models are held to the schema shape.

_OUTPUT_SCHEMA = {
    "type": "object",
    "required": ["answer"],
    "properties": {"answer": {"type": "string"}},
    "additionalProperties": False,
}

_JSON_SCHEMA_RF = {
    "type": "json_schema",
    "json_schema": {"name": "agent_output", "schema": _OUTPUT_SCHEMA},
}


def _req(response_format: dict[str, Any] | None) -> CompletionRequest:
    return CompletionRequest(
        model="m",
        messages=(Message(role="user", content="hi"),),
        response_format=response_format,
    )


def test_ollama_json_schema_sets_format_to_schema() -> None:
    payload = _to_ollama_payload(_req(_JSON_SCHEMA_RF))
    # Ollama constrains decoding when ``format`` is the schema object itself.
    assert payload["format"] == _OUTPUT_SCHEMA


def test_ollama_json_object_stays_json_mode() -> None:
    payload = _to_ollama_payload(_req({"type": "json_object"}))
    assert payload["format"] == "json"


def test_ollama_no_response_format_omits_format() -> None:
    payload = _to_ollama_payload(_req(None))
    assert "format" not in payload


def test_openai_passes_json_schema_through() -> None:
    kwargs = _to_openai_kwargs(_req(_JSON_SCHEMA_RF))
    # OpenAI / OpenRouter consume the json_schema response_format natively.
    assert kwargs["response_format"] == _JSON_SCHEMA_RF


def test_openai_drops_ollama_only_options() -> None:
    # Options authored for Ollama (num_ctx, num_gpu, keep_alive, top_k, ...) must NOT
    # reach the OpenAI SDK's create() — it rejects unknown kwargs, which broke routing
    # when an Ollama-tuned topology was pointed at OpenRouter (num_ctx 8192).
    req = CompletionRequest(
        model="moonshotai/kimi-k2.6",
        messages=(Message(role="user", content="hi"),),
        options={
            "num_ctx": 8192,
            "num_gpu": 0,
            "keep_alive": -1,
            "top_k": 40,
            "top_p": 0.9,  # genuine OpenAI param — must survive
            "seed": 7,  # genuine OpenAI param — must survive
        },
    )
    kwargs = _to_openai_kwargs(req)
    for dropped in ("num_ctx", "num_gpu", "keep_alive", "top_k"):
        assert dropped not in kwargs, f"{dropped} leaked into the OpenAI call"
    assert kwargs["top_p"] == 0.9
    assert kwargs["seed"] == 7


def test_openai_extra_is_never_filtered() -> None:
    # Runtime ``extra`` is authoritative passthrough (e.g. base_url, OpenRouter
    # headers) — even an Ollama-looking key there is intentional and kept.
    req = CompletionRequest(
        model="m",
        messages=(Message(role="user", content="hi"),),
        extra={"num_ctx": 4096},
    )
    assert _to_openai_kwargs(req)["num_ctx"] == 4096


def test_openai_tool_call_args_are_json_not_str() -> None:
    # Outbound: a replayed assistant tool call must serialize arguments as JSON, not
    # str() (which emits single-quoted, invalid JSON that breaks the OpenAI tool loop).
    import json as _json  # noqa: PLC0415
    from types import SimpleNamespace  # noqa: PLC0415

    from swarmkit_runtime.model_providers._openai import (  # noqa: PLC0415
        _from_openai_response,
        _parse_tool_args,
    )

    req = CompletionRequest(
        model="gpt-4o",
        messages=(
            Message(
                role="assistant",
                content=(
                    ContentBlock(
                        type="tool_use",
                        tool_use_id="call_1",
                        tool_name="search",
                        tool_input={"q": "hi", "n": 3},
                    ),
                ),
            ),
        ),
    )
    msgs = _build_openai_messages(req)
    args = msgs[0]["tool_calls"][0]["function"]["arguments"]
    assert _json.loads(args) == {"q": "hi", "n": 3}  # valid JSON round-trips

    # Inbound: the SDK returns arguments as a JSON *string*; tool_input must be a dict.
    assert _parse_tool_args('{"a": 1}') == {"a": 1}
    assert _parse_tool_args("not json") == {}  # malformed → empty dict, not a crash
    raw = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id="call_2",
                            function=SimpleNamespace(name="search", arguments='{"q": "x"}'),
                        )
                    ],
                ),
                finish_reason="tool_calls",
            )
        ],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
    )
    resp = _from_openai_response(raw)
    assert resp.content[0].tool_input == {"q": "x"}  # parsed to dict, not left a string


def _fake_raw(*, cost: object = None) -> object:
    from types import SimpleNamespace  # noqa: PLC0415

    usage = SimpleNamespace(prompt_tokens=120, completion_tokens=45)
    if cost is not None:
        usage.cost = cost
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content="hi", tool_calls=None),
                finish_reason="stop",
            )
        ],
        usage=usage,
    )


def test_openai_response_captures_provider_cost() -> None:
    # OpenRouter returns per-call cost on `usage.cost`; capture it into Usage.cost_usd.
    from swarmkit_runtime.model_providers._openai import _from_openai_response  # noqa: PLC0415

    resp = _from_openai_response(_fake_raw(cost=0.0123))
    assert resp.usage.input_tokens == 120 and resp.usage.output_tokens == 45
    assert resp.usage.cost_usd == 0.0123


def test_openai_response_cost_defaults_to_zero_when_absent() -> None:
    # Providers reporting only tokens (no `usage.cost`) -> cost_usd 0.0 (price table fills it).
    from swarmkit_runtime.model_providers._openai import _from_openai_response  # noqa: PLC0415

    resp = _from_openai_response(_fake_raw(cost=None))
    assert resp.usage.cost_usd == 0.0


@pytest.mark.asyncio
async def test_openrouter_requests_cost_but_base_openai_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only OpenRouter asks for cost (the base OpenAI API rejects the passthrough flag). It is
    # declared in providers/openrouter.yaml as ``extra_body``, not gated on an id in the family.
    from swarmkit_runtime.model_providers import (  # noqa: PLC0415
        build_provider,
        load_provider_specs,
        resolve_chain,
    )
    from swarmkit_runtime.model_providers._openai import OpenAIModelProvider  # noqa: PLC0415

    seen: dict[str, dict[str, object]] = {}

    async def _capture(provider: object, label: str) -> None:
        async def fake_create(**kwargs: object) -> object:
            seen[label] = kwargs
            return _fake_raw(cost=0.02)

        provider._client.chat.completions.create = fake_create  # type: ignore[attr-defined]
        await provider.complete(CompletionRequest(model="m", messages=()))  # type: ignore[attr-defined]

    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    specs = load_provider_specs()
    await _capture(build_provider(resolve_chain("openrouter", specs)), "openrouter")
    await _capture(OpenAIModelProvider(api_key="k"), "openai")

    assert seen["openrouter"]["extra_body"] == {"usage": {"include": True}}
    assert "extra_body" not in seen["openai"]


def test_apply_options_drops_non_native_but_keeps_extra() -> None:
    # The single source of truth every non-Ollama adapter uses. Ollama-only knobs are
    # dropped from options; genuine cross-vendor params survive; extra is never filtered.
    from swarmkit_runtime.model_providers._types import apply_options  # noqa: PLC0415

    kwargs = apply_options(
        {"model": "m"},
        {"num_ctx": 8192, "keep_alive": -1, "mirostat": 2, "top_p": 0.9, "seed": 7},
        {"num_ctx": 4096},  # extra: authoritative, kept even though it looks Ollama-only
    )
    for dropped in ("keep_alive", "mirostat"):
        assert dropped not in kwargs
    assert kwargs["top_p"] == 0.9
    assert kwargs["seed"] == 7
    assert kwargs["num_ctx"] == 4096  # from extra, not dropped


def test_google_does_not_double_send_system_prompt() -> None:
    # The system prompt goes through the native system_instruction only — not also as a
    # fabricated user/model turn in contents (which would send it twice).
    from swarmkit_runtime.model_providers._google import _to_google_contents  # noqa: PLC0415

    req = CompletionRequest(
        model="gemini-2.5-flash",
        system="You are terse.",
        messages=(Message(role="user", content="hi"),),
    )
    contents = _to_google_contents(req)
    joined = " ".join(p.text or "" for c in contents for p in (c.parts or []))
    assert "You are terse." not in joined  # not duplicated into contents
    assert _to_google_config(req).system_instruction == "You are terse."


def test_google_config_survives_ollama_options() -> None:
    # Regression for the incomplete num_ctx fix: an Ollama-tuned topology repointed at
    # Gemini must not crash GenerateContentConfig's validation on num_ctx/keep_alive.
    req = CompletionRequest(
        model="gemini-2.5-flash",
        messages=(Message(role="user", content="hi"),),
        options={"num_ctx": 8192, "keep_alive": -1, "top_p": 0.8},
    )
    config = _to_google_config(req)  # must not raise
    assert config.top_p == 0.8


def test_google_json_schema_sets_response_schema() -> None:
    config = _to_google_config(_req(_JSON_SCHEMA_RF))
    assert config.response_mime_type == "application/json"
    assert config.response_schema == _OUTPUT_SCHEMA


def test_google_json_object_no_response_schema() -> None:
    config = _to_google_config(_req({"type": "json_object"}))
    assert config.response_mime_type == "application/json"
    assert config.response_schema is None


# ---- generic per-model options passthrough -------------------------------
#
# A model config's ``options`` block carries provider-native runtime params
# from the artifact YAML. Each provider folds them into its native call — for
# Ollama into the ``options`` object, for the others as top-level params —
# applied after the first-class fields so a same-named option overrides them.


def _opts_req(options: dict[str, Any], **kw: Any) -> CompletionRequest:
    return CompletionRequest(
        model="m",
        messages=(Message(role="user", content="hi"),),
        options=options,
        **kw,
    )


def test_ollama_options_fold_into_options_object() -> None:
    payload = _to_ollama_payload(
        _opts_req({"num_ctx": 8192, "repeat_penalty": 1.15}, temperature=0.0)
    )
    assert payload["options"]["num_ctx"] == 8192
    assert payload["options"]["repeat_penalty"] == 1.15
    # first-class temperature still present alongside the options
    assert payload["options"]["temperature"] == 0.0


def test_ollama_options_override_first_class() -> None:
    # An option with the same name as a first-class field wins.
    payload = _to_ollama_payload(_opts_req({"temperature": 0.9}, temperature=0.0))
    assert payload["options"]["temperature"] == 0.9


def test_ollama_no_options_omits_them() -> None:
    payload = _to_ollama_payload(
        CompletionRequest(model="m", messages=(Message(role="user", content="hi"),))
    )
    assert "options" not in payload


def test_openai_options_become_top_level_kwargs() -> None:
    kwargs = _to_openai_kwargs(_opts_req({"top_p": 0.9, "frequency_penalty": 0.2}))
    assert kwargs["top_p"] == 0.9
    assert kwargs["frequency_penalty"] == 0.2


def test_google_options_become_config_fields() -> None:
    config = _to_google_config(_opts_req({"top_p": 0.8, "top_k": 40}))
    assert config.top_p == 0.8
    assert config.top_k == 40


def test_ollama_think_lands_at_payload_root_not_in_options() -> None:
    # ``think`` is a top-level field of Ollama's /api/chat payload, not a member of its ``options``
    # object. Nested, it is silently ignored — the agent reasons anyway and burns its token budget
    # doing it, while the author sees a setting the schema accepted and every other provider dropped
    # for being Ollama-specific.
    payload = _to_ollama_payload(_opts_req({"think": False}))
    assert payload["think"] is False
    assert "think" not in payload.get("options", {})


def test_ollama_keep_alive_lands_at_payload_root() -> None:
    payload = _to_ollama_payload(_opts_req({"keep_alive": "30m"}))
    assert payload["keep_alive"] == "30m"
    assert "keep_alive" not in payload.get("options", {})


def test_ollama_hoisting_leaves_the_other_options_alone() -> None:
    payload = _to_ollama_payload(_opts_req({"think": False, "num_ctx": 8192, "top_k": 20}))
    assert payload["think"] is False
    assert payload["options"] == {"num_ctx": 8192, "top_k": 20}


def test_ollama_hoisting_the_only_option_omits_the_options_object() -> None:
    # Popping the last key must not leave an empty ``options`` behind.
    payload = _to_ollama_payload(_opts_req({"think": False}))
    assert "options" not in payload


def test_ollama_explicit_think_overrides_the_gemma_default() -> None:
    # The default exists because Gemma's thinking breaks Ollama's tool-call parser, which makes it a
    # good default and a bad law: an author who wants reasoning from a Gemma agent must be able to
    # say so.
    payload = _to_ollama_payload(
        CompletionRequest(
            model="gemma4:e2b",
            messages=(Message(role="user", content="hi"),),
            options={"think": True},
        )
    )
    assert payload["think"] is True


def test_ollama_gemma_still_defaults_to_no_thinking() -> None:
    payload = _to_ollama_payload(
        CompletionRequest(model="gemma4:e2b", messages=(Message(role="user", content="hi"),))
    )
    assert payload["think"] is False


def test_ollama_think_is_untouched_for_other_families() -> None:
    # Nothing is assumed about a model that was not configured — only Gemma gets a default.
    payload = _to_ollama_payload(
        CompletionRequest(model="qwen3.5:2b", messages=(Message(role="user", content="hi"),))
    )
    assert "think" not in payload


def test_openai_compatible_requests_always_carry_a_completion_cap() -> None:
    """A request with no `max_tokens` used to go out without one, and some OpenAI-compatible
    upstreams take that as "the whole context window" and refuse it with a 400 — the synthesis
    step of a five-agent review died that way after every worker had finished."""
    from swarmkit_runtime.model_providers import CompletionRequest, Message  # noqa: PLC0415
    from swarmkit_runtime.model_providers._openai import _to_openai_kwargs  # noqa: PLC0415

    bare = CompletionRequest(model="m", messages=(Message(role="user", content="hi"),))
    assert _to_openai_kwargs(bare)["max_tokens"] == 4096
    capped = CompletionRequest(
        model="m", messages=(Message(role="user", content="hi"),), max_tokens=200
    )
    assert _to_openai_kwargs(capped)["max_tokens"] == 200


# ---- mock latency knob (load-and-scale.md) -----------------------------------------------------


@pytest.mark.asyncio
async def test_mock_latency_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SWARMKIT_MOCK_LATENCY_MS", raising=False)
    req = CompletionRequest(model="mock", messages=[Message(role="user", content="hi")])
    t = time.perf_counter()
    await MockModelProvider().complete(req)
    assert (time.perf_counter() - t) < 0.05, "no latency unless SWARMKIT_MOCK_LATENCY_MS is set"


@pytest.mark.asyncio
async def test_mock_latency_sleeps_per_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWARMKIT_MOCK_LATENCY_MS", "120")
    monkeypatch.delenv("SWARMKIT_MOCK_LATENCY_JITTER_MS", raising=False)
    req = CompletionRequest(model="mock", messages=[Message(role="user", content="hi")])
    t = time.perf_counter()
    await MockModelProvider().complete(req)
    elapsed_ms = (time.perf_counter() - t) * 1000
    assert 110 <= elapsed_ms < 400, elapsed_ms


@pytest.mark.asyncio
async def test_mock_latency_jitter_stays_within_bounds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWARMKIT_MOCK_LATENCY_MS", "100")
    monkeypatch.setenv("SWARMKIT_MOCK_LATENCY_JITTER_MS", "40")
    req = CompletionRequest(model="mock", messages=[Message(role="user", content="hi")])
    provider = MockModelProvider()
    for _ in range(8):
        t = time.perf_counter()
        await provider.complete(req)
        ms = (time.perf_counter() - t) * 1000
        assert 55 <= ms < 500, ms  # base 100 +/- 40, generous upper bound for a loaded CI box


# ---- a tool's images on OpenAI-compatible providers (#1146) -------------


def _tool_turn(
    *results: tuple[str, str], images: int = 1, text: str | None = None
) -> CompletionRequest:
    """The tool loop's shape: an assistant turn calling tools, then a user turn holding each
    result, then any images the tools returned (``_tool_loop.py``)."""
    calls = tuple(
        ContentBlock(type="tool_use", tool_use_id=cid, tool_name="screenshot", tool_input={})
        for cid, _ in results
    )
    answer: list[ContentBlock] = [
        ContentBlock(type="tool_result", tool_use_id=cid, tool_result=out) for cid, out in results
    ]
    if text:
        answer.append(ContentBlock(type="text", text=text))
    answer += [
        ContentBlock(type="image", image_data="iVBORw0KGgo=", image_media_type="image/png")
    ] * images
    return CompletionRequest(
        model="gpt-x",
        messages=(
            Message(role="user", content="take a screenshot"),
            Message(role="assistant", content=calls),
            Message(role="user", content=tuple(answer)),
        ),
    )


def _shape(msgs: list[dict[str, Any]]) -> list[str]:
    def one(m: dict[str, Any]) -> str:
        if m.get("tool_calls"):
            return f"{m['role']}:calls"
        if m["role"] == "tool":
            return f"tool:{m['tool_call_id']}"
        c = m["content"]
        return f"{m['role']}:" + ("text" if isinstance(c, str) else "+".join(p["type"] for p in c))

    return [one(m) for m in msgs]


def test_tool_replies_follow_the_call_and_the_image_comes_after() -> None:
    # Chat Completions requires the tool messages answering an assistant's tool_calls to follow
    # it directly; an image can't ride in a tool message, so it follows them as a user message.
    msgs = _build_openai_messages(_tool_turn(("c1", "captured")))
    assert _shape(msgs) == ["user:text", "assistant:calls", "tool:c1", "user:image_url"]
    assert msgs[2]["content"] == "captured"
    assert msgs[3]["content"][0]["image_url"]["url"] == "data:image/png;base64,iVBORw0KGgo="


def test_several_tool_replies_all_come_before_the_images() -> None:
    msgs = _build_openai_messages(_tool_turn(("c1", "a"), ("c2", "b"), images=2, text="note"))
    assert _shape(msgs) == [
        "user:text",
        "assistant:calls",
        "tool:c1",
        "tool:c2",
        "user:text+image_url+image_url",
    ]


def test_tool_replies_without_images_are_unchanged() -> None:
    msgs = _build_openai_messages(_tool_turn(("c1", "a"), ("c2", "b"), images=0))
    assert _shape(msgs) == ["user:text", "assistant:calls", "tool:c1", "tool:c2"]


# ---- the Ollama tool loop keeps its calls and results (#1147) -----------


def _ollama_tool_turn(ids: tuple[str, ...], *, images: int = 0) -> CompletionRequest:
    """The tool loop's shape: the model's tool calls, then each result, then any images."""
    calls = tuple(
        ContentBlock(type="tool_use", tool_use_id=cid, tool_name=f"tool_{i}", tool_input={"n": i})
        for i, cid in enumerate(ids)
    )
    answer = (
        tuple(
            ContentBlock(type="tool_result", tool_use_id=cid, tool_result=f"result {i}")
            for i, cid in enumerate(ids)
        )
        + (ContentBlock(type="image", image_data="iVBORw0KGgo=", image_media_type="image/png"),)
        * images
    )
    return CompletionRequest(
        model="qwen3",
        messages=(
            Message(role="user", content="go"),
            Message(role="assistant", content=(ContentBlock(type="text", text="Calling."), *calls)),
            Message(role="user", content=answer),
        ),
    )


def test_ollama_keeps_the_models_tool_calls() -> None:
    msgs = _build_messages(_ollama_tool_turn(("c1", "c2")), remap_tool_role=False)
    assert msgs[1] == {
        "role": "assistant",
        "content": "Calling.",
        "tool_calls": [
            {"function": {"name": "tool_0", "arguments": {"n": 0}}},
            {"function": {"name": "tool_1", "arguments": {"n": 1}}},
        ],
    }


def test_ollama_sends_each_result_as_a_tool_message_named_for_its_call() -> None:
    msgs = _build_messages(_ollama_tool_turn(("c1", "c2")), remap_tool_role=False)
    assert msgs[2:] == [
        {"role": "tool", "content": "result 0", "tool_name": "tool_0"},
        {"role": "tool", "content": "result 1", "tool_name": "tool_1"},
    ]


def test_ollama_names_results_by_position_when_calls_have_no_ids() -> None:
    # Ollama often returns tool calls without an id (_from_ollama_response defaults it to "").
    msgs = _build_messages(_ollama_tool_turn(("", "")), remap_tool_role=False)
    assert [m["tool_name"] for m in msgs[2:]] == ["tool_0", "tool_1"]


def test_ollama_gemma_gets_tool_responses_and_images_follow_the_results() -> None:
    msgs = _build_messages(_ollama_tool_turn(("c1",), images=1), remap_tool_role=True)
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool_responses", "user"]
    assert msgs[3] == {"role": "user", "content": "", "images": ["iVBORw0KGgo="]}


def test_ollama_plain_text_and_image_messages_are_unchanged() -> None:
    req = CompletionRequest(
        model="qwen3",
        messages=(
            Message(
                role="user",
                content=(
                    ContentBlock(type="text", text="What is this?"),
                    ContentBlock(type="image", image_data="AAA=", image_media_type="image/png"),
                ),
            ),
        ),
    )
    assert _build_messages(req, remap_tool_role=False) == [
        {"role": "user", "content": "What is this?", "images": ["AAA="]}
    ]
