"""Local deterministic text. No socket, caller-controlled scenario or provider client."""

import asyncio
import json
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import asdict

import httpx

from app.db.queries import Row
from app.providers.adapters import Completion

MODELS = ("text", "compact")


async def generate_completion(
    model: str, messages: list[dict[str, str]], cap: int, options: dict[str, float]
) -> Completion:
    if model not in MODELS:
        raise ValueError
    tokens = ["Simulated", "reply", "from", model]
    return Completion(
        " ".join(tokens[:cap]),
        "length" if cap < len(tokens) else "stop",
        input_size(messages),
        min(cap, len(tokens)),
    )


def input_size(messages: list[dict[str, str]]) -> int:
    return sum(len(m["content"].encode()) + 4 for m in messages)


def frame(value: Row) -> bytes:
    return b"data: " + json.dumps(value, ensure_ascii=False).encode() + b"\n\n"


async def events(result: Completion) -> AsyncGenerator[bytes, None]:
    yield frame({"role": "assistant"})
    for i, word in enumerate(result.content.split()):
        # Make partial delivery observable over the loopback proxy.
        await asyncio.sleep(0.1)
        yield frame({"text": (" " if i else "") + word})
    yield frame(
        {"finish": result.finish, "prompt": result.input_tokens, "output": result.output_tokens}
    )
    yield b"data: [DONE]\n\n"


class LocalStream(httpx.AsyncByteStream):
    def __init__(self, result: Completion):
        self.source = events(result)

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for data in self.source:
            yield data

    async def aclose(self) -> None:
        await self.source.aclose()


async def handle(request: httpx.Request) -> httpx.Response:
    result = await generate_completion(**json.loads(request.content))
    if request.url.path == "/stream":
        return httpx.Response(
            200, stream=LocalStream(result), headers={"Content-Type": "text/event-stream"}
        )
    return httpx.Response(200, json=asdict(result))
