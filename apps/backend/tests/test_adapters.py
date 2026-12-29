"""Synthetic offline fixtures. No vendor endpoints or credentials."""

import pytest

from app.db.queries import Row
from app.providers.adapters import GEMINI, GROQ, OLLAMA, OPENAI, Adapter, Completion, ProtocolError

TURNS = [{"role": "system", "content": "Brief"}, {"role": "user", "content": "Hello"}]
ANSWER = {"role": "assistant", "content": "Hi"}


def compatible(adapter: Adapter, field: str, finish: str) -> None:
    assert adapter.encode("fixture", TURNS, 12, {"temperature": 0.4}) == {
        "messages": TURNS,
        "model": "fixture",
        "stream": False,
        field: 12,
        "temperature": 0.4,
    }
    response: Row = {
        "choices": [{"index": 0, "message": ANSWER, "finish_reason": finish}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
    }
    assert adapter.decode(response) == Completion("Hi", finish, 10, 2)
    response.pop("usage")
    assert adapter.decode(response) == Completion("Hi", finish, None, None)
    response["choices"][0]["finish_reason"] = "unexpected"
    with pytest.raises(ProtocolError):
        adapter.decode(response)


def test_openai_fixture() -> None:
    compatible(OPENAI, "max_completion_tokens", "stop")
    filtered = {"choices": [{"message": ANSWER, "finish_reason": "content_filter"}]}
    assert OPENAI.decode(filtered).content == ""


def test_gemini_fixture() -> None:
    compatible(GEMINI, "max_tokens", "stop")
    blocked = {
        "choices": [{"message": {"role": "assistant", "content": None}, "finish_reason": "SAFETY"}]
    }
    assert GEMINI.decode(blocked) == Completion("", "content_filter", None, None)


def test_groq_fixture() -> None:
    compatible(GROQ, "max_completion_tokens", "length")
    with pytest.raises(ProtocolError):
        GROQ.encode("fixture", TURNS, 12, {"logprobs": 1})


def test_ollama_fixture() -> None:
    assert OLLAMA.encode("local", TURNS, 4, {"top_p": 0.8}) == {
        "model": "local",
        "messages": TURNS,
        "stream": False,
        "options": {"num_predict": 4, "top_p": 0.8},
    }
    response = {
        "message": ANSWER,
        "done": True,
        "done_reason": "stop",
        "prompt_eval_count": 9,
        "eval_count": 1,
    }
    assert OLLAMA.decode(response) == Completion("Hi", "stop", 9, 1)
    with pytest.raises(ProtocolError):
        OLLAMA.decode(response | {"done": False})


@pytest.mark.parametrize("adapter", [OPENAI, GEMINI, GROQ, OLLAMA], ids=lambda a: a.kind)
def test_adapter_errors(adapter: Adapter) -> None:
    assert adapter.normalize_error(401) == "provider_credentials"
    assert adapter.normalize_error(429) == "provider_throttled"
    assert adapter.normalize_error(503) == "provider_unavailable"
    with pytest.raises(ProtocolError):
        adapter.decode({"error": "synthetic failure"})
