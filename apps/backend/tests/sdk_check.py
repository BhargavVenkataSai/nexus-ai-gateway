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
    with OpenAI(
        api_key=fixture["secret"],
        base_url="https://localhost:8443/v1",
        max_retries=0,
        http_client=transport,
    ) as client:
        assert [model.id for model in client.models.list().data] == ["sdk/text"]

        def complete(**kwargs: Any) -> Any:
            return client.chat.completions.create(
                model="sdk/text", messages=[{"role": "user", "content": "Fixture"}], **kwargs
            )

        for options, cap in (({"max_tokens": 1}, 1), ({"max_completion_tokens": 2}, 2), ({}, 512)):
            result = complete(**options)
            assert result.model == "sdk/text" and result.object == "chat.completion"
            assert result.gateway["simulated"] and result.gateway["output_cap"] == cap
            assert result.choices[0].message.content == " ".join(
                "Simulated reply from text".split()[:cap]
            )
            assert result.usage.completion_tokens == min(cap, 4)
            assert result.choices[0].finish_reason == ("length" if cap < 4 else "stop")
        for bad in (
            {"max_tokens": 1, "max_completion_tokens": 1},
            {"max_tokens": 0},
            {"max_completion_tokens": -1},
            {"n": 2},
        ):
            try:
                complete(**bad)
            except APIStatusError as exc:
                assert exc.status_code == 422 and exc.response.headers["x-should-retry"] == "false"
            else:
                raise AssertionError("Unsupported request succeeded")
    print("OpenAI Python SDK passed: models, JSON, caps 1/2/512, four 422s")


if __name__ == "__main__":
    main()
