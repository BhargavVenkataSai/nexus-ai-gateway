"""Pure codecs for synthetic fixtures. No network client, endpoint or credentials."""

from dataclasses import dataclass
from typing import Literal

from app.db.queries import Row

type Kind = Literal["openai", "gemini", "groq", "ollama"]


class ProtocolError(ValueError):
    """Safe error with no original payload."""


@dataclass(frozen=True)
class Completion:
    content: str
    finish: str
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class Adapter:
    kind: Kind

    def encode(
        self, model: str, messages: list[dict[str, str]], cap: int, options: dict[str, float]
    ) -> Row:
        if set(options) - {"temperature", "top_p"}:
            raise ProtocolError
        request: Row = {"model": model, "messages": messages, "stream": False}
        if self.kind == "ollama":
            return request | {"options": {"num_predict": cap, **options}}
        field = "max_tokens" if self.kind == "gemini" else "max_completion_tokens"
        return request | {field: cap, **options}

    def decode(self, data: Row) -> Completion:
        try:
            if self.kind == "ollama":
                if data["done"] is not True:
                    raise ProtocolError
                message = data["message"]
                finish = data["done_reason"]
                prompt, output = data.get("prompt_eval_count"), data.get("eval_count")
            else:
                choices = data["choices"]
                if not isinstance(choices, list) or len(choices) != 1:
                    raise ProtocolError
                message = choices[0]["message"]
                finish = choices[0]["finish_reason"]
                usage = data.get("usage") or {}
                prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
                if self.kind == "gemini" and finish == "SAFETY":
                    finish = "content_filter"
            if finish not in ("stop", "length", "content_filter") or message["role"] != "assistant":
                raise ProtocolError
            content = message.get("content")
            if finish == "content_filter":
                content = ""
            if not isinstance(content, str) or (prompt is None) != (output is None):
                raise ProtocolError
            if any(n is not None and (type(n) is not int or n < 0) for n in (prompt, output)):
                raise ProtocolError
            return Completion(content, finish, prompt, output)
        except (KeyError, TypeError, AttributeError, IndexError):
            raise ProtocolError from None

    def normalize_error(self, status: int) -> str:
        if status in (401, 403):
            return "provider_credentials"
        if status == 429:
            return "provider_throttled"
        return "provider_unavailable" if status >= 500 else "provider_protocol"


OPENAI = Adapter("openai")
GEMINI = Adapter("gemini")
GROQ = Adapter("groq")
OLLAMA = Adapter("ollama")
