"""Standalone SDK check run inside the disposable proxy network namespace."""

import json
import ssl
import sys
from typing import Any

import httpx2
from openai import APIStatusError, OpenAI


def main() -> None:
    fixture = json.load(sys.stdin)
    context = ssl.create_default_context(cadata=fixture["ca"])
    transport = httpx2.Client(verify=context, trust_env=False, follow_redirects=False, timeout=10)
    calls = 0

    def count(request: httpx2.Request) -> None:
        nonlocal calls
        calls += 1

    transport.event_hooks["request"].append(count)
    with OpenAI(
        api_key=fixture["secret"],
        base_url="https://localhost:8443/v1",
        max_retries=2 if fixture["outage"] else 0,
        http_client=transport,
    ) as client:

        def complete(**kwargs: Any) -> Any:
            return client.chat.completions.create(
                model="sdk/text", messages=[{"role": "user", "content": "Fixture"}], **kwargs
            )

        if fixture["outage"]:
            try:
                complete()
            except APIStatusError as exc:
                assert exc.status_code == 503 and exc.response.headers["x-should-retry"] == "false"
                assert calls == 1
                print("Python SDK 503 with two retries enabled: one POST")
                return
            raise AssertionError("Expected Redis outage")

        assert [model.id for model in client.models.list().data] == ["sdk/text"]
        for options, cap in (({"max_tokens": 1}, 1), ({"max_completion_tokens": 2}, 2), ({}, 512)):
            result = complete(**options)
            assert result.model == "sdk/text" and result.object == "chat.completion"
            assert result.gateway["simulated"] and result.gateway["output_cap"] == cap
            assert result.choices[0].message.content == " ".join(
                "Simulated reply from text".split()[:cap]
            )
            assert result.usage.completion_tokens == min(cap, 4)
            assert result.choices[0].finish_reason == ("length" if cap < 4 else "stop")
        cases: list[tuple[dict[str, Any], int]] = [
            ({"max_tokens": 1, "stream_options": {"include_usage": True}}, 1),
            ({"max_completion_tokens": 2, "stream_options": {"include_usage": False}}, 2),
            ({}, 4),
        ]
        for stream_args, n in cases:
            with complete(stream=True, **stream_args) as stream:
                chunks = list(stream)
            assert len({(c.id, c.created, c.model) for c in chunks}) == 1
            assert all(
                c.object == "chat.completion.chunk" and c.model == "sdk/text" for c in chunks
            )
            if n == 1:
                summary = chunks.pop()
                assert summary.choices == [] and summary.usage.completion_tokens == n
                assert summary.gateway["simulated"] and summary.gateway["output_cap"] == 1
                assert all("usage" in c.model_fields_set and c.usage is None for c in chunks)
            else:
                assert all("usage" not in c.model_fields_set for c in chunks)
            assert len(chunks) == n + 1
            assert chunks[0].choices[0].delta.role == "assistant"
            assert chunks[-1].choices[0].finish_reason == ("length" if n < 4 else "stop")
            assert "".join(c.choices[0].delta.content or "" for c in chunks) == " ".join(
                "Simulated reply from text".split()[:n]
            )
        # A real socket close after one frame must reach the gateway through Caddy.
        with complete(stream=True) as partial:
            assert next(partial).choices[0].delta.content == "Simulated"
        with transport.stream(
            "POST",
            "https://localhost:8443/v1/chat/completions",
            headers={"Authorization": "Bearer " + fixture["secret"]},
            json={
                "model": "sdk/text",
                "messages": [{"role": "user", "content": "Fixture"}],
                "stream": True,
                "stream_options": {"include_usage": True},
            },
        ) as wire:
            assert wire.headers["content-type"].startswith("text/event-stream")
            body = wire.read()
            assert body.endswith(b"data: [DONE]\n\n") and body.count(b"[DONE]") == 1
        for bad in (
            {"max_tokens": 1, "max_completion_tokens": 1},
            {"max_tokens": 0},
            {"max_completion_tokens": -1},
            {"n": 2},
            {"stream_options": {"include_usage": True}},
            {"stream": True, "stream_options": {"include_obfuscation": True}},
        ):
            try:
                complete(**bad)
            except APIStatusError as exc:
                assert exc.status_code == 422 and exc.response.headers["x-should-retry"] == "false"
            else:
                raise AssertionError("Unsupported request succeeded")
    print("OpenAI Python SDK passed: models, JSON, SSE, usage true/false/omitted, six 422s")


if __name__ == "__main__":
    main()
