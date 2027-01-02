import asyncio
import json
import random
import sys
from collections.abc import AsyncIterator
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from app import breaker
from app.db.queries import Row
from app.main import app
from app.providers import simulator
from app.providers.adapters import Completion
from app.routing import ordered
from tests.test_gateway import BODY, CHAT, issue, setup

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "strategy,first",
    [("priority", "a"), ("cost", "b"), ("latency", "b"), ("availability", "b"), ("weighted", "b")],
)
async def test_strategy(strategy: str, first: str) -> None:
    a: Row = dict(id="a", tier=0, rank=1, cost=5, latency=80, probe=True, weight=1)
    b = a | dict(id="b", rank=2, cost=2, latency=25, probe=False, weight=1000)
    later = b | dict(id="c", tier=1, rank=0, cost=0, latency=1)
    result = ordered(strategy, [a, b, later], random.Random(17))
    assert result[0]["id"] == first and result[2] == later
    assert len({m["id"] for m in result}) == 3
    assert ordered("latency", [b | {"latency": 0}, a | {"latency": 0}])[0]["id"] == "a"


@pytest.mark.integration
async def test_shared_breaker(client: httpx.AsyncClient) -> None:
    cache = app.state.cache
    m: Row = dict(org_id=uuid4(), provider_id=uuid4(), id=uuid4())
    key = breaker.health_key(m)

    # Run the second contender in another interpreter and independent app lifespan.
    async def peer() -> bytes | None:
        worker = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "tests.test_routing",
            str(m["org_id"]),
            str(m["provider_id"]),
            str(m["id"]),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        assert worker.stdout and worker.stdin
        assert await worker.stdout.readline() == b"ready\n"
        await cache.hset(key, "until", 1)
        worker.stdin.write(b"go\n")
        local = await breaker.acquire(cache, m, 5000)
        remote = (await worker.stdout.readline()).strip()
        assert await worker.wait() == 0
        assert bool(local) != bool(remote)
        return local or remote

    async with cache.client() as other:
        old = await breaker.acquire(cache, m, 1000)
        assert old
        for _ in range(5):
            token = await breaker.acquire(other, m, 1000)
            assert token
            await breaker.report(other, m, token, "failure", 0)
        assert not await breaker.snapshot(cache, m)
        assert not await breaker.acquire(cache, m, 1000)
        await breaker.report(cache, m, old, "success", 1)
        assert not await breaker.snapshot(other, m)
        for result in ("failure", "success"):
            assert not await breaker.snapshot(other, m)
            lease = await peer()
            assert lease
            await breaker.report(other, m, lease, result, 80)
            assert await breaker.snapshot(cache, m) == (result == "success")
        assert m["latency"] == 80 and not m["probe"]
        await cache.hset(key, "until", 1)
        stale = await breaker.acquire(other, m, 5000)
        await cache.hset(key, "until", 1)
        fresh = await breaker.acquire(cache, m, 5000)
        assert stale and fresh and stale != fresh
        await breaker.report(other, m, stale, "success", 10)
        assert not await breaker.acquire(cache, m, 5000)
        await breaker.report(cache, m, fresh, "success", 40)
        assert await breaker.snapshot(other, m) and m["latency"] == 70


async def fixture(c: httpx.AsyncClient) -> tuple[Row, str, Row, Row]:
    auth, _, project, _, _ = await setup(c)
    _, headers = await issue(c, auth, project, {})
    models = (await c.get(project + "/models", headers=auth)).json()["items"]
    models.sort(key=lambda m: m["public_id"] != "demo/text")
    config: Row = dict(
        alias="support",
        strategy="priority",
        candidates=[
            dict(project_model_id=m["project_model_id"], tier=i, rank=1)
            for i, m in enumerate(models)
        ],
    )
    return auth, project, headers, config


async def history(response: httpx.Response) -> list[Row]:
    async with app.state.engine.begin() as db:
        rows = await db.execute(
            text("""SELECT a.*,r.policy_id FROM provider_attempts a
            JOIN gateway_requests r ON a.request_id=r.id WHERE r.id=:rid ORDER BY a.ordinal"""),
            {"rid": response.headers["x-request-id"]},
        )
        return [dict(row) for row in rows.mappings()]


@pytest.mark.integration
async def test_route_attempts(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client
    auth, project, headers, config = await fixture(c)
    pool = app.state.gateway
    pool.capacity = pool.per_provider = 1
    calls: list[str] = []
    original = simulator.handle

    async def scripted(req: httpx.Request) -> httpx.Response:
        assert pool.active.total() == 1
        model = json.loads(req.content)["model"]
        calls.append(model)
        if model == "text" or fail_all:
            return httpx.Response(status)
        return await original(req)

    async def released() -> None:
        assert not pool.active

    monkeypatch.setattr("app.gateway.Dispatch.backoff", lambda self: released())
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(scripted), base_url="https://simulator.invalid"
    ) as transport:
        monkeypatch.setattr(pool, "client", transport)
        path = project + "/routes"
        for bad in (
            {"max_attempts": 4},
            {"same_candidate_retries": 2},
            {"candidates": config["candidates"] * 2},
        ):
            assert (await c.post(path, headers=auth, json=config | bad)).status_code == 422
        published = await c.post(path, headers=auth, json=config)
        assert published.status_code == 201, published.text
        assert published.json()["revision"] == 1
        listing = await c.get(c.base_url.join("/v1/models"), headers=headers)
        assert "route/support" in {m["id"] for m in listing.json()["data"]}
        assert (await c.get(path, headers=auth)).json()["items"][0]["id"] == published.json()["id"]
        for scenario in [(503, False, 200), (503, True, 502), (403, False, 502)]:
            status, fail_all, expected = scenario
            calls.clear()
            res = await c.post(
                c.base_url.join(CHAT), json=BODY | {"model": "route/support"}, headers=headers
            )
            assert res.status_code == expected, res.text
            rows = await history(res)
            request = await decision(res)
            assert request["final_status"] == ("success" if expected == 200 else "failed")
            assert request["final_reason"] == (
                "completed" if expected == 200 else "credentials" if status == 403 else "upstream"
            )
            assert [a["selection_reason"] for a in rows] == ["priority", "retry", "fallback"][
                : len(rows)
            ]
            assert [a["upstream_status"] for a in rows] == (
                [503, 503, 200] if expected == 200 else [status] * len(rows)
            )
            assert rows[0]["failure_category"] == ("credentials" if status == 403 else "upstream")
            assert not pool.active
            assert calls == (["text", "text", "compact"] if status == 503 else ["text"])
            assert [a["ordinal"] for a in rows] == list(range(1, len(calls) + 1))
            assert all(str(a["policy_id"]) == published.json()["id"] for a in rows)
            assert all(a["outcome"] == "failed" for a in rows[:-1])
            if expected == 200:
                assert rows[-1]["outcome"] == "success"
                assert res.json()["gateway"]["attempts"] == 3 and res.json()["gateway"]["fallback"]
            else:
                assert rows[-1]["outcome"] == "failed" and res.headers["x-should-retry"] == "false"
        calls.clear()
        status = 503
        pinned = await c.post(c.base_url.join(CHAT), json=BODY, headers=headers)
        assert pinned.status_code == 502 and calls == ["text"] and not pool.active


@pytest.mark.integration
async def test_stream_boundary(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client
    auth, project, headers, config = await fixture(c)
    pool = app.state.gateway
    original = simulator.events
    seen: list[str] = []

    async def events(result: Completion) -> AsyncIterator[bytes]:
        seen.append(result.content)
        if len(seen) > 1:
            async for chunk in original(result):
                yield chunk
            return
        yield simulator.frame({"role": "assistant"})
        if after:
            yield simulator.frame({"text": "First"})
        yield b"data: invalid\n\n"

    monkeypatch.setattr(simulator, "events", events)
    for version, after in enumerate((False, True), 1):
        seen.clear()
        res = await c.post(
            project + "/routes", headers=auth, json=config | {"same_candidate_retries": 0}
        )
        assert res.status_code == 201 and res.json()["revision"] == version
        response = await c.post(
            c.base_url.join(CHAT),
            headers=headers,
            json=BODY | {"model": "route/support", "stream": True},
        )
        assert response.status_code == 200 and not pool.active
        assert len(seen) == len(await history(response)) == (1 if after else 2)
        if after:
            assert (await decision(response))["final_status"] == "failed"
            assert (await history(response))[0]["failure_category"] == "protocol"
            assert "First" in response.text and "stream_error" in response.text
            assert "[DONE]" not in response.text
        else:
            assert "compact" in response.text and "[DONE]" in response.text


async def worker_main() -> None:
    from app.main import lifespan

    async with lifespan(app):
        model: Row = dict(zip(("org_id", "provider_id", "id"), sys.argv[1:], strict=True))
        print("ready", flush=True)
        assert sys.stdin.readline().strip() == "go"
        token = await breaker.acquire(app.state.cache, model, 5000)
        print(token.decode() if token else "", flush=True)


if __name__ == "__main__":
    asyncio.run(worker_main())


@pytest.mark.integration
async def test_route_visibility_and_timers(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    auth, project, headers, config = await fixture(c)
    grants = (await c.get(project + "/models", headers=auth)).json()["items"]
    ids = {m["public_id"]: m["id"] for m in grants}
    for rank, candidate in enumerate(config["candidates"], 1):
        candidate["tier"] = 0
        candidate["rank"] = rank
    path = project + "/routes"
    target = BODY | {"model": "route/support"}
    for strategy in ("priority", "cost", "latency", "availability", "weighted"):
        published = await c.post(path, headers=auth, json=config | {"strategy": strategy})
        assert published.status_code == 201
        res = await c.post(c.base_url.join(CHAT), headers=headers, json=target)
        assert res.status_code == 200, res.text
        assert res.json()["model"] in ids
        if strategy == "cost":
            assert res.json()["model"] == "demo/compact"
        assert not app.state.gateway.active
    _, restricted = await issue(c, auth, project, {"model_ids": [ids["demo/compact"]]})
    body = config | {
        "json_attempt_timeout_ms": 1200,
        "first_token_timeout_ms": 1300,
        "same_candidate_retries": 0,
    }
    assert (await c.post(path, headers=auth, json=body)).status_code == 201
    limited = await c.post(c.base_url.join(CHAT), headers=restricted, json=target)
    assert limited.json()["model"] == "demo/compact"
    assert len(await history(limited)) == 1
    org = project.split("/projects/")[0]
    patched = await c.patch(
        org + "/models/" + ids["demo/text"],
        headers=auth | {"If-Match": '"2"'},
        json={"json_attempt_timeout_ms": 15, "first_token_timeout_ms": 20},
    )
    assert patched.status_code == 200
    original = simulator.handle

    async def delayed(req: httpx.Request) -> httpx.Response:
        if json.loads(req.content)["model"] == "text":
            await asyncio.sleep(1)
        return await original(req)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(delayed), base_url="https://simulator.invalid"
    ) as local:
        monkeypatch.setattr(app.state.gateway, "client", local)
        for stream, limits in [(False, [15, 1200]), (True, [20, 1300])]:
            reply = await c.post(
                c.base_url.join(CHAT), headers=headers, json=target | {"stream": stream}
            )
            rows = await history(reply)
            assert reply.status_code == 200 and not app.state.gateway.active
            assert [a["timeout_ms"] for a in rows] == limits
            assert [a["outcome"] for a in rows] == ["timeout", "success"]
        assert (
            await c.post(
                path,
                headers=auth,
                json=body | {"max_total_timeout_ms": 100, "same_candidate_retries": 1},
            )
        ).status_code == 201

        async def over_budget() -> None:
            assert not app.state.gateway.active
            await asyncio.sleep(0.12)

        monkeypatch.setattr("app.gateway.Dispatch.backoff", lambda self: over_budget())
        expired = await c.post(c.base_url.join(CHAT), headers=headers, json=target)
        assert expired.status_code == 504 and len(await history(expired)) == 1
        assert not app.state.gateway.active


async def decision(res: httpx.Response) -> Row:
    async with app.state.engine.begin() as db:
        row = await db.execute(
            text("SELECT * FROM gateway_requests WHERE id=:rid"),
            {"rid": res.headers["x-request-id"]},
        )
        return dict(row.mappings().one())


@pytest.mark.integration
async def test_zero_attempts(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client
    auth, project, h, config = await fixture(c)
    assert (await c.post(project + "/routes", headers=auth, json=config)).status_code == 201
    monkeypatch.setattr(app.state.gateway, "capacity", 0)
    cases: list[tuple[Row, int, str]] = [
        ({"model": "route/missing"}, 404, "not_visible"),
        ({"max_tokens": -1}, 422, "invalid_request"),
        ({"model": "route/support"}, 503, "capacity"),
    ]
    for changes, status, reason in cases:
        reply = await c.post(c.base_url.join(CHAT), headers=h, json=BODY | changes)
        assert reply.status_code == status and not await history(reply)
        row = await decision(reply)
        assert (row["final_status"], row["final_reason"]) == ("rejected", reason)
        assert "private-input" not in str(row) and h["Authorization"] not in str(row)
        if status == 503:
            assert row["policy_id"]
            assert row["skipped_candidates"] == [
                {"project_model_id": m["project_model_id"], "reason": "capacity"}
                for m in config["candidates"]
            ]


@pytest.mark.integration
async def test_latency_exploration(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = client
    auth, project, h, config = await fixture(c)
    config.update(strategy="latency", same_candidate_retries=0)
    config["candidates"][1].update(tier=0, rank=2)
    assert (await c.post(project + "/routes", headers=auth, json=config)).status_code == 201
    url = c.base_url.join(CHAT)
    assert (await c.post(url, headers=h, json=BODY)).status_code == 200
    calls = []

    async def provider(req: httpx.Request) -> httpx.Response:
        name = json.loads(req.content)["model"]
        calls.append(name)
        if name == "compact":
            return httpx.Response(503, text="private vendor marker")
        return await simulator.handle(req)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(provider), base_url="https://simulator.invalid"
    ) as local:
        monkeypatch.setattr(app.state.gateway, "client", local)
        target = BODY | {"model": "route/support"}
        first = await c.post(url, headers=h, json=target)
        second = await c.post(url, headers=h, json=target)
        assert first.status_code == second.status_code == 200
        assert calls == ["compact", "text", "text"]
        attempts = await history(first)
        assert [a["selection_reason"] for a in attempts] == ["latency_unsampled", "fallback"]
        assert (
            attempts[0]["upstream_status"] == 503 and attempts[0]["failure_category"] == "upstream"
        )
        assert attempts[1]["failure_category"] is None
        assert "private vendor marker" not in str(attempts)
        assert (await history(second))[0]["selection_reason"] == "latency"
        assert (await decision(second))["skipped_candidates"][0]["reason"] == "not_needed"
        print("Latency exploration", calls)
