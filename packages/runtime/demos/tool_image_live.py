"""Demo: an image a tool returns reaches the model, which reads it (#1146, #1147).

A live check against a real provider, so it needs a key (or a local Ollama) and costs a fraction
of a cent. Two calls, as the runtime's tool loop makes them:

1. The model is asked for a confirmation code and given a ``screenshot`` tool; it should call it.
2. The tool's reply and the screenshot (``fixtures/confirmation-screen.png``, which reads
   ``Code: VIOLET-7193``) go back the way the tool loop sends them; the model should answer with
   the code, which it can only know from the image.

The provider is resolved from the bundled YAML exactly as a workspace resolves it, so this runs
the same message builder a swarm does.

Run::

    just demo-tool-image                                   # openrouter, moonshotai/kimi-k3
    just demo-tool-image ollama qwen3-vl:4b                # any provider id and model
"""

from __future__ import annotations

import asyncio
import base64
import sys
import time
from pathlib import Path

from swarmkit_runtime.model_providers import CompletionRequest, ContentBlock, Message
from swarmkit_runtime.model_providers._declarative import (
    build_provider,
    load_provider_specs,
    resolve_all,
)
from swarmkit_runtime.model_providers._types import ToolSpec

SCREEN = Path(__file__).parent / "fixtures" / "confirmation-screen.png"
CODE = "VIOLET-7193"


def _text(blocks: tuple[ContentBlock, ...] | list[ContentBlock]) -> str:
    return " ".join(b.text or "" for b in blocks if b.type == "text").strip()


async def main(provider_id: str, model: str) -> int:
    provider = build_provider(resolve_all(load_provider_specs())[provider_id])
    tool = ToolSpec(
        name="screenshot",
        description="Capture the screen. Returns an image of it.",
        input_schema={"type": "object", "properties": {}},
    )
    ask = Message(
        role="user",
        content="Take a screenshot, then tell me the confirmation code shown on screen. "
        "Reply with the code only.",
    )
    print(f"provider={provider_id} model={model}")

    started = time.time()
    first = await provider.complete(
        CompletionRequest(model=model, messages=(ask,), tools=(tool,), max_tokens=2000)
    )
    calls = [b for b in first.content if b.type == "tool_use"]
    print(f"1. tool calls: {[c.tool_name for c in calls]} ({time.time() - started:.1f}s)")
    if not calls:
        print(f"   FAIL: no tool call; the model said {_text(first.content)!r}")
        return 1

    image = base64.standard_b64encode(SCREEN.read_bytes()).decode("ascii")
    answer = (
        *(
            ContentBlock(type="tool_result", tool_use_id=c.tool_use_id, tool_result="Captured.")
            for c in calls
        ),
        ContentBlock(type="image", image_data=image, image_media_type="image/png"),
    )
    started = time.time()
    second = await provider.complete(
        CompletionRequest(
            model=model,
            messages=(
                ask,
                Message(role="assistant", content=tuple(first.content)),
                Message(role="user", content=answer),
            ),
            tools=(tool,),
            max_tokens=2000,
        )
    )
    said = _text(second.content)
    ok = CODE in said
    print(f"2. answer: {said!r} ({time.time() - started:.1f}s)")
    print(
        f"{'PASS' if ok else 'FAIL'}: the model {'read' if ok else 'did not read'} the screenshot"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    args = sys.argv[1:]
    sys.exit(
        asyncio.run(
            main(
                args[0] if args else "openrouter",
                args[1] if len(args) > 1 else "moonshotai/kimi-k3",
            )
        )
    )
