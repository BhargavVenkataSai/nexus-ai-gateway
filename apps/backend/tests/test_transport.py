import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator
from uuid import uuid4

import jwt
import pytest
from httpx import AsyncClient, Response
from starlette.types import Message

from app.breaker import health_key
from app.db.queries import Row, one
from app.gateway import Gateway
from app.main import app
from app.providers import simulator
from app.providers.adapters import Completion, ProtocolError
from app.providers.frames import Finish, deltas
from app.providers.simulator import frame
from tests.identity import account, bearer
from tests.test_gateway import BODY, CHAT, issue, setup

STREAM = BODY | {"stream": True, "stream_options": {"include_usage": True}}
TOKEN = frame({"text": "Hello"})
DONE = b"data: [DONE]\n\n"
END = frame({"finish": "stop", "prompt": 5, "output": 1})
BEAT = b":alive\n\n"
pytestmark = pytest.mark.anyio


async def decode(raw: bytes, cap: int = 1) -> list[str | Finish]:
    async def split() -> AsyncIterator[bytes]:
        for octet in raw:
            yield bytes([octet])

    return [part async for part in deltas(split(), cap)]


async def test_fragmented_utf8_and_terminal_only() -> None:
    raw = BEAT + frame({"role": "assistant"}) + frame({"text": "雪"}) + END + DONE
    assert await decode(raw.replace(b"\n", b"\r\n")) == [
        "雪",
        Finish(finish="stop", prompt=5, output=1),
    ]
    assert await decode(frame({"finish": "length", "prompt": 1, "output": 0}) + DONE) == [
        Finish(finish="length", prompt=1, output=0)
    ]


@pytest.mark.parametrize(
    "raw",
    [
        b"data: \xff\n\n",
        b"data: {",
        b"data: []\n\n",
        b"data: invalid\n\n",
        b'data: {"text":"a","text":"b"}\n\n',
        b"data: " + b"x" * 16385,
        DONE,
        TOKEN + END,
        TOKEN + TOKEN + END + DONE,
        TOKEN + END + TOKEN + DONE,
        frame({"text": ""}) + END + DONE,
        TOKEN + frame({"finish": "bad", "prompt": 1, "output": 1}) + DONE,
        END + DONE,
        frame({"role": "assistant"}) * 2 + TOKEN + END + DONE,
    ],
    ids=[
        "utf8",
        "truncated",
        "array",
        "json",
        "duplicate",
        "oversize",
        "early-done",
        "missing-done",
        "over-cap",
        "late-token",
        "empty",
        "finish",
        "usage",
        "role",
    ],
)
async def test_malformed_stream(raw: bytes) -> None:
    with pytest.raises(ProtocolError):
        await decode(raw)


async def test_capacity_limits() -> None:
    pool = Gateway()
    async with pool:
        a, b, c = uuid4(), uuid4(), uuid4()
        pool.capacity = 2
        pool.per_provider = 1
        from fastapi import HTTPException

        with pool.slot(a):
            with pytest.raises(HTTPException) as provider:
                with pool.slot(a):
                    pytest.fail("provider oversubscribed")
            assert provider.value.status_code == 503
            with pool.slot(b), pytest.raises(HTTPException) as process, pool.slot(c):
                pytest.fail("process oversubscribed")
            assert process.value.status_code == 503
            with pool.slot(c):
                assert pool.active.total() == 2
        assert not pool.active and not pool.client.is_closed
    assert pool.client.is_closed


async def attempt(response: Response) -> Row:
    async with app.state.engine.begin() as db:
        return await one(
            db, "SELECT * FROM provider_attempts WHERE id=:id", id=response.headers["x-request-id"]
        )


@pytest.mark.integration
async def test_safe_401_reasons(client: AsyncClient, caplog: pytest.LogCaptureFixture) -> None:
    c = client
    login = await account(c)
    auth = bearer(login)
    raw = login.json()["access_token"]
    secret = app.state.security.key
    claims = jwt.decode(raw, secret, algorithms=["HS256"], audience="nexus-console")
    caplog.set_level(logging.INFO, logger="uvicorn.error")

    async def denied(token: str, reason: str) -> None:
        caplog.clear()
        res = await c.get(
            "me/sessions",
            headers={"Authorization": "Bearer " + token, "X-Request-ID": "sensitive-marker"},
        )
        assert res.status_code == 401 and res.json()["error"]["code"] == "unauthorized"
        entries = [
            json.loads(rec.getMessage()) for rec in caplog.records if rec.name == "uvicorn.error"
        ]
        assert len(entries) == 1
        entry = entries[0]
        assert set(entry) == {"event", "operation", "request_id", "elapsed_ms", "status", "reason"}
        assert entry["request_id"] == res.headers["x-request-id"]
        assert entry["status"] == 401 and entry["reason"] == reason
        for value in [token, raw, claims["sub"], claims["sid"], claims["jti"], "sensitive-marker"]:
            assert value not in caplog.text and value not in res.text
        assert "reason" not in res.text

    for shift, reason in [(-1200, "expired"), (1200, "not_yet_valid")]:
        now = int(time.time()) + shift
        token = jwt.encode(
            claims | {"iat": now, "exp": now + 600, "marker": "sensitive-marker"},
            secret,
            algorithm="HS256",
        )
        await denied(token, reason)
    await denied("sensitive-marker", "invalid")
    assert (await c.delete("me/sessions/" + claims["sid"], headers=auth)).status_code == 204
    await denied(raw, "revoked_session")


@pytest.mark.integration
async def test_stream_contract(client: AsyncClient) -> None:
    c = client
    auth, _, project, _, _ = await setup(c)
    _, headers = await issue(c, auth, project, {})
    for include in [True, False, None]:
        body: Row = BODY | {"stream": True, "max_tokens": 2}
        if include is not None:
            body["stream_options"] = {"include_usage": include}
        res = await c.post(c.base_url.join(CHAT), json=body, headers=headers)
        assert res.status_code == 200 and res.headers["content-type"].startswith(
            "text/event-stream"
        )
        assert res.content.endswith(DONE) and res.content.count(DONE) == 1
        events = [json.loads(line[6:]) for line in res.content[: -len(DONE)].split(b"\n\n") if line]
        assert all(e["id"] == res.headers["x-request-id"] for e in events)
        if include:
            summary = events.pop()
            assert summary["choices"] == [] and summary["usage"]["completion_tokens"] == 2
            assert all("usage" in e and e["usage"] is None for e in events)
        else:
            assert all("usage" not in e for e in events)
        assert len(events) == 3 and events[-1]["choices"][0]["finish_reason"] == "length"
        row = await attempt(res)
        assert row["streaming"] and row["timeout_ms"] == 30000
        assert row["output_tokens"] == 2 and row["outcome"] == "success"


@pytest.mark.integration
async def test_stream_deadlines_and_protocol(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    auth, org, project, _, ids = await setup(c)
    _, headers = await issue(c, auth, project, {})
    pool = app.state.gateway
    path = org + "/models/" + ids[0]
    patched = await c.patch(
        path,
        headers=auth | {"If-Match": '"2"'},
        json={"json_attempt_timeout_ms": 1, "first_token_timeout_ms": 75},
    )
    assert patched.status_code == 200
    closed: list[str] = []

    async def source(_: Completion) -> AsyncGenerator[bytes, None]:
        try:
            yield frame({"role": "assistant"})
            if scenario == "pre":
                yield b"data: invalid\n\n"
                return
            if scenario != "first":
                yield TOKEN
            if scenario == "post":
                yield b"data: invalid\n\n"
                return
            if scenario == "truncated":
                yield END
                return
            for _i in range(100):
                await asyncio.sleep(0.01)
                yield TOKEN if scenario == "total" else BEAT
        finally:
            closed.append(scenario)

    monkeypatch.setattr(simulator, "events", source)
    for scenario, status in [
        ("first", 504),
        ("pre", 502),
        ("post", 200),
        ("truncated", 200),
        ("idle", 200),
        ("total", 200),
    ]:
        if scenario == "total":
            # The preceding five failures deliberately open this model's circuit.
            async with app.state.engine.begin() as db:
                record = await one(
                    db, "SELECT org_id,provider_id,id FROM models WHERE id=:mid", mid=ids[0]
                )
            await app.state.cache.delete(health_key(record))
        pool.idle = 0.08 if scenario == "idle" else 1.0
        pool.total = 0.3 if scenario == "total" else 3.0
        res = await c.post(c.base_url.join(CHAT), headers=headers, json=STREAM)
        row = await attempt(res)
        assert row["timeout_ms"] == 75
        assert res.status_code == status
        assert row["outcome"] == ("timeout" if scenario in {"first", "idle", "total"} else "failed")
        assert DONE not in res.content and '"usage"' not in res.text.replace('"usage": null', "")
        assert not pool.active and closed.pop() == scenario
        if status == 200:
            last = json.loads(res.text.strip().split("\n\n")[-1][6:])
            assert last["error"]["request_id"] == res.headers["x-request-id"]
            assert last["error"]["code"] == (
                "attempt_timeout" if row["outcome"] == "timeout" else "provider_failure"
            )
            if scenario == "total":
                assert res.text.count("Hello") > 2
        else:
            assert res.headers["x-should-retry"] == "false" and "Hello" not in res.text
        print(scenario, status, row["outcome"], flush=True)


@pytest.mark.integration
async def test_disconnect_and_capacity_recovery(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    auth, _, project, _, _ = await setup(c)
    key, headers = await issue(c, auth, project, {})
    gateway = app.state.gateway
    gateway.per_provider = 1
    closed = asyncio.Event()
    ready = asyncio.Event()
    disconnect = asyncio.Event()
    original = simulator.events

    async def stall(_: Completion) -> AsyncGenerator[bytes, None]:
        try:
            if mode in ("content", "blocked"):
                yield TOKEN
            ready.set()
            await asyncio.Event().wait()
        finally:
            closed.set()

    async def receive() -> Message:
        if not sent:
            sent.append(True)
            return {"type": "http.request", "body": json.dumps(STREAM).encode()}
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        writes.append(message)
        if mode == "blocked" and message["type"] == "http.response.body":
            ready.set()
            await asyncio.Event().wait()

    scope: Row = {
        "type": "http",
        "method": "POST",
        "path": CHAT,
        "scheme": "https",
        "query_string": b"",
        "headers": [
            (b"authorization", headers["Authorization"].encode()),
            (b"content-type", b"application/json"),
        ],
    }
    for count, mode in enumerate(("before", "content", "blocked"), 1):
        sent: list[bool] = []
        writes: list[Message] = []
        ready.clear()
        disconnect.clear()
        closed.clear()
        monkeypatch.setattr(simulator, "events", stall)
        async with asyncio.timeout(6):
            task = asyncio.create_task(app(scope.copy(), receive, send))
            await ready.wait()
            assert gateway.active.total() == 1
            assert len(writes) == (0 if mode == "before" else 2)
            busy = await c.post(c.base_url.join(CHAT), json=BODY, headers=headers)
            assert busy.status_code == 503 and busy.headers["retry-after"] == "1"
            assert busy.headers["x-should-retry"] == "false" and not await attempt(busy)
            disconnect.set()
            await task
        assert closed.is_set() and not gateway.active
        assert not any(DONE in msg.get("body", b"") for msg in writes)
        async with app.state.engine.begin() as db:
            counts = await one(
                db,
                """SELECT count(*) FILTER (WHERE outcome='started') AS live,
                count(*) FILTER (WHERE outcome='cancelled') AS cancelled
                FROM provider_attempts WHERE key_id=:kid""",
                kid=key["id"],
            )
        assert counts == {"live": 0, "cancelled": count}
        monkeypatch.setattr(simulator, "events", original)
        recovered = await c.post(c.base_url.join(CHAT), json=BODY, headers=headers)
        assert recovered.status_code == 200 and (await attempt(recovered))["outcome"] == "success"
        print(
            "disconnect",
            mode,
            "busy",
            busy.status_code,
            counts,
            "recovered",
            recovered.status_code,
        )


@pytest.mark.integration
async def test_long_stream(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    # Exercise real elapsed time beyond the default JSON budget.
    c = client
    auth, _, project, _, _ = await setup(c)
    _, headers = await issue(c, auth, project, {})

    async def long_response(_: Completion) -> AsyncGenerator[bytes, None]:
        for i in range(13):
            if i:
                await asyncio.sleep(5.1)
            yield TOKEN
        yield frame({"finish": "stop", "prompt": 5, "output": 13})
        yield DONE

    monkeypatch.setattr(simulator, "events", long_response)
    res = await c.post(c.base_url.join(CHAT), headers=headers, json=STREAM)
    row = await attempt(res)
    assert res.content.endswith(DONE) and res.text.count("Hello") == 13
    assert row["outcome"] == "success" and row["duration_ms"] > 60000
    assert row["output_tokens"] == 13 and not app.state.gateway.active
    print("13 deltas over", row["duration_ms"], "ms", flush=True)
