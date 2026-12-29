"""Local deterministic text. No socket, caller-controlled scenario or provider client."""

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
