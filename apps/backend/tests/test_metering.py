"""Isolated admission races, durable accounting and worker crash windows."""

import asyncio
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.db.queries import Row, one, run
from app.main import app
from app.providers import simulator
from app.usage import ledger, quotas, recover
from tests.test_gateway import BODY, CHAT, issue, setup

pytestmark = pytest.mark.anyio


def rule(target: str, dimension: str, capacity: int, rate: int = 1) -> Row:
    return dict(
        scope="project",
        target=target,
        dimension=dimension,
        capacity=capacity,
        per_minute=rate,
        generation=str(uuid4()),
    )


async def test_decimal_rounding() -> None:
    rates: Row = {"input_rate": Decimal("1"), "output_rate": Decimal("2")}
    assert ledger.cost(rates, 12, 2) == Decimal("0.000016")
    assert ledger.cost(rates, 0, 0) == 0


@pytest.mark.integration
async def test_atomic_admission(client: httpx.AsyncClient) -> None:
    cache = app.state.cache
    org = str(uuid4())
    rpm = rule(str(uuid4()), "rpm", 10, 60)
    tpm = rule(str(uuid4()), "tpm", 100, 1)
    # The clock substitution is confined to this test module.
    script = quotas.ADMIT.replace(quotas.CLOCK, "local now=100000")
    assert script != quotas.ADMIT

    async def admit() -> int:
        async with cache.client() as peer:
            return int((await quotas.script(peer, script, org, uuid4(), [rpm, tpm], 5, 0))[0])

    async def group() -> list[int]:
        gate = asyncio.Semaphore(4)

        async def contender() -> int:
            async with gate:
                return await admit()

        return await asyncio.gather(*(contender() for _ in range(50)))

    # Two independent pools each have their own connection limits.
    results = await group()
    assert results.count(1) == 10 and results.count(0) == 40
    assert await cache.hget(quotas.bucket(org, tpm), "balance") == b"3000000"
    for stamp, expected in ((99500, 0), (100500, 0), (101000, 1), (101000, 0)):
        decision = await quotas.script(
            cache,
            quotas.ADMIT.replace(quotas.CLOCK, f"local now={stamp}"),
            org,
            uuid4(),
            [rpm, tpm],
            5,
            0,
        )
        assert decision[0] == expected
    assert await cache.pttl(quotas.bucket(org, rpm)) > 0
    assert (await quotas.script(cache, script, org, uuid4(), [rpm, tpm], 101, 0))[0] == -1
    print("Two-bucket race: 10 of 50 admitted, one more after 1000 ms, no partial debit")


@pytest.mark.integration
async def test_token_receipt(client: httpx.AsyncClient) -> None:
    cache = app.state.cache
    org = str(uuid4())
    aid = uuid4()
    t = rule(str(uuid4()), "tpm", 100)
    k = quotas.bucket(org, t)

    async def use(lua: str, target: int, revision: int, at: int = 10) -> int:
        answer = await quotas.script(
            cache, lua.replace(quotas.CLOCK, f"local now={at}"), org, aid, [t], target, revision
        )
        return int(answer[0] if isinstance(answer, list) else answer)

    assert await use(quotas.ADMIT, 100, 0) == 1
    assert await use(quotas.APPLY, 35, 1) == 1
    assert await use(quotas.APPLY, 35, 1) == 0
    assert await cache.hget(k, "balance") == b"3900000"
    assert await use(quotas.APPLY, 120, 3) == 1
    assert await use(quotas.APPLY, 0, 2) == 0
    assert await cache.hget(k, "balance") == b"-1200000"
    assert await use(quotas.APPLY, 0, 4, 10000000) == 1
    assert await cache.hget(k, "balance") == b"6000000"
    await cache.hset(k, "version", "replacement")
    assert await use(quotas.APPLY, 5, 5) == -1
    await cache.delete(f"receipt:{{{org}}}:{aid}")
    assert await use(quotas.APPLY, 7, 6) == -1
    assert await cache.hget(k, "balance") == b"6000000"


@pytest.mark.integration
async def test_caps_and_limits(client: httpx.AsyncClient) -> None:
    c = client
    auth, org, p, other, ids = await setup(c)
    key, headers = await issue(c, auth, p, {})
    target = p.split("/")[-1]
    path = c.base_url.join(CHAT)
    cap = {"monthly_usd": "0"}
    assert (await c.put(p + "/budget", json=cap, headers=auth)).status_code == 200
    denied = await c.post(path, json=BODY, headers=headers)
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "budget_exceeded"
    assert not app.state.gateway.active
    assert Decimal((await c.get(org + "/budget", headers=auth)).json()["held"]) == 0
    soft = await c.put(p + "/budget", json=cap | {"mode": "soft"}, headers=auth)
    assert soft.status_code == 200
    rates = {"source": "simulator", "input_rate": "1", "output_rate": "2"}
    res = await c.post(org + "/models/" + ids[0] + "/prices", headers=auth, json=rates)
    assert res.status_code == 201
    rpm = rule(target, "rpm", 1)
    tpm = rule(target, "tpm", 100)
    for r in (rpm, tpm):
        r.pop("generation")
    config = {"rules": [rpm, tpm]}
    assert (await c.put(other + "/limits", headers=auth, json=config)).status_code == 404
    assert (await c.put(p + "/limits", headers=auth, json=config)).status_code == 200
    oversized = await c.post(path, json=BODY, headers=headers)
    assert oversized.status_code == 422
    result = await c.post(path, json=BODY | {"max_tokens": 7}, headers=headers)
    assert result.status_code == 200, result.text
    blocked = await c.post(path, json=BODY | {"max_tokens": 7}, headers=headers)
    assert blocked.status_code == 429, blocked.text
    assert blocked.headers["x-should-retry"] == "false" and int(blocked.headers["retry-after"]) > 0
    assert blocked.headers["x-ratelimit-limit"] == "1"
    for rejection, reason in [
        (denied, "budget_exceeded"),
        (oversized, "quota_capacity"),
        (blocked, "rate_limited"),
    ]:
        rid = rejection.headers["x-request-id"]
        detail = await c.get(org + "/requests/" + rid, headers=auth)
        assert detail.status_code == 200
        data = detail.json()
        assert data["final_status"] == "rejected" and data["final_reason"] == reason
        assert data["skipped_candidates"][0]["reason"] == reason
        assert data["attempts"] == [] and not data["pending"] and Decimal(data["cost_usd"]) == 0
        async with app.state.engine.connect() as db:
            count = await one(
                db,
                """SELECT count(*) AS plans,
                count(dispatch_id) AS sent,count(*) FILTER(WHERE settled_at IS NULL) AS open,
                count(*) FILTER(WHERE needs_review) AS missing
                FROM metered_attempts JOIN token_settlements USING(attempt_id)
                WHERE request_id=:rid""",
                rid=rid,
            )
            assert count == {"plans": int(rejection != denied), "sent": 0, "open": 0, "missing": 0}
        print("Zero attempts", rejection.status_code, reason, "cost", data["cost_usd"])
    info = await c.get(org + "/requests/" + result.json()["id"], headers=auth)
    assert info.status_code == 200, info.text
    attempt = info.json()["attempts"][0]
    assert info.json()["final_status"] == "success"
    assert attempt["selection_reason"] == "pinned" and attempt["upstream_status"] == 200
    assert attempt["revision"] == attempt["applied"] == 1 and attempt["closed_at"]
    assert attempt["reserved"] - attempt["desired"] == 3
    assert "private-input" not in info.text and key["secret"] not in info.text
    for scope in (org, p):
        b = (await c.get(scope + "/budget", headers=auth)).json()
        assert Decimal(str(b["held"])) == 0 and Decimal(str(b["spent"])) == Decimal(
            str(attempt["usd"])
        )
        assert b["warned"] == (scope == p)


@pytest.mark.integration
@pytest.mark.parametrize("parent", [False, True])
async def test_concurrent_holds(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, parent: bool
) -> None:
    c = client
    auth, org, p, q, ids = await setup(c)
    _, a = await issue(c, auth, p, {})
    _, b = await issue(c, auth, q if parent else p, {})
    path = org if parent else p
    price = {"input_rate": 0, "output_rate": 1000, "source": "simulator"}
    for model in ids:
        assert (
            await c.post(org + "/models/" + model + "/prices", headers=auth, json=price)
        ).status_code == 201
    assert (
        await c.put(path + "/budget", headers=auth, json={"monthly_usd": "0.01"})
    ).status_code == 200
    started = asyncio.Event()
    release = asyncio.Event()
    original = simulator.generate_completion

    async def blocked(**kwargs: Any) -> Any:
        started.set()
        await release.wait()
        return await original(**kwargs)

    monkeypatch.setattr(simulator, "generate_completion", blocked)
    body = BODY | {"max_tokens": 7}
    url = c.base_url.join(CHAT)
    pending = asyncio.create_task(c.post(url, headers=a, json=body))
    try:
        async with asyncio.timeout(6):
            await started.wait()
            denied = await c.post(
                url, headers=b, json=body | {"model": "demo/compact"} if parent else body
            )
            assert denied.status_code == 403
            for scope in (org, p):
                snapshot = (await c.get(scope + "/budget", headers=auth)).json()
                assert Decimal(str(snapshot["held"])) == Decimal("0.007")
    finally:
        release.set()
        result = await pending
    assert result.status_code == 200 and not app.state.gateway.active
    for scope in (org, p):
        actual = (await c.get(scope + "/budget", headers=auth)).json()
        assert (
            Decimal(str(actual["spent"])) == Decimal("0.004") and Decimal(str(actual["held"])) == 0
        )
    print("Budget race", parent, "one hold 0.007, one 403, spent 0.004, held 0")


@pytest.mark.integration
@pytest.mark.parametrize("stage", ["reserved", "dispatched", "posting"])
async def test_crash_recovery(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    c = client
    auth, org, project, _, ids = await setup(c)
    _, headers = await issue(c, auth, project, {})
    engine = app.state.engine
    cache = app.state.cache
    limits = rule(project.split("/")[-1], "tpm", 200)
    limits.pop("generation")
    assert (
        await c.put(project + "/limits", headers=auth, json={"rules": [limits]})
    ).status_code == 200

    async def interrupted(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("test crash")

    async def skip(*args: Any, **kwargs: Any) -> None:
        return None

    with monkeypatch.context() as patch:
        if stage == "dispatched":
            patch.setattr(ledger, "MONTH", "DATE '2023-12-01'")
        if stage == "reserved":
            patch.setattr(ledger, "intent", interrupted)
            patch.setattr(ledger, "release_unsent", skip)
        elif stage == "dispatched":
            patch.setattr(ledger, "post", interrupted)
        else:
            patch.setattr(ledger, "reconcile", skip)
        res = await c.post(c.base_url.join(CHAT), json=BODY | {"max_tokens": 7}, headers=headers)
    aid = res.headers["x-request-id"]
    assert not app.state.gateway.active
    assert res.status_code == (500 if stage == "reserved" else 200)
    async with engine.begin() as db:
        m = await ledger.lock_attempt(db, aid)
        assert m["dispatched"] == (stage != "reserved")
        assert bool(m["settled_at"]) == (stage == "posting")
        await run(
            db,
            """UPDATE metered_attempts SET lease_until=now()-interval '1 second'
                         WHERE attempt_id=:aid""",
            aid=aid,
        )
    if stage == "posting":
        async with engine.begin() as db:
            data = await one(db, "SELECT * FROM token_settlements WHERE attempt_id=:aid", aid=aid)
            assert data["applied"] == 0 and data["revision"] == 1
            assert (
                await quotas.script(
                    cache, quotas.APPLY, m["org_id"], aid, data["buckets"], data["desired"], 1
                )
                == 1
            )
    await asyncio.gather(recover.scan(engine, cache), recover.scan(engine, cache))
    await recover.scan(engine, cache)
    async with engine.begin() as db:
        before = await ledger.totals(db, aid)
        row = await ledger.lock_attempt(db, aid)
        assert row["settled_at"] and before["revision"] == 1
        t = await one(db, "SELECT * FROM token_settlements WHERE attempt_id=:aid", aid=aid)
        assert t["applied"] == 1 and not t["needs_review"]
        if stage == "dispatched":
            assert before["source"] == "estimated" and before["output"] == 7
            assert str(m["period"]) == "2023-12-01"
        elif stage == "posting":
            assert before["source"] == "reported" and before["output"] == 4
        else:
            assert before["source"] == "unsent" and before["usd"] == 0
    if stage == "dispatched":
        await c.post(
            org + "/models/" + ids[0] + "/prices",
            headers=auth,
            json={"source": "simulator", "input_rate": "50", "output_rate": "80"},
        )

        async def promote() -> None:
            async with engine.begin() as db:
                attempt = await ledger.lock_attempt(db, aid)
                await ledger.post(db, attempt, "reported", 12, 2, "late")

        await asyncio.gather(promote(), promote())
        async with engine.begin() as db:
            updated = await ledger.totals(db, aid)
            assert updated["revision"] == 2 and updated["usd"] == Decimal("0.000016")
            attempt = await ledger.lock_attempt(db, aid)
            assert attempt["outcome"] == "cancelled"
            await ledger.post(db, attempt, "reported", 20, 2, "conflict")
            with pytest.raises(HTTPException) as stale:
                await ledger.post(
                    db,
                    attempt,
                    "manual",
                    12,
                    1,
                    "fix",
                    actor="operator",
                    evidence="case1",
                    expected=1,
                )
            assert stale.value.status_code == 409
        await recover.scan(engine, cache)
    for scope in (org, project):
        snapshot = (await c.get(scope + "/budget", headers=auth)).json()
        assert Decimal(str(snapshot["held"])) == 0
        if stage == "dispatched":
            assert Decimal(str(snapshot["spent"])) == 0
            async with engine.connect() as db:
                original = await one(
                    db,
                    """SELECT p.spent,p.held FROM budget_periods p
                    JOIN budgets b ON p.budget_id=b.id WHERE b.org_id=:oid
                    AND b.project_id IS NOT DISTINCT FROM :pid AND p.month=DATE '2023-12-01'""",
                    oid=m["org_id"],
                    pid=None if scope == org else m["project_id"],
                )
                assert original["spent"] == Decimal("0.000016") and original["held"] == 0
    print("Restart", stage, "original source", before["source"], "both scopes released")
