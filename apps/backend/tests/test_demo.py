"""Local-only API rehearsal. Only this test process injects the first 503."""

from decimal import Decimal

import httpx
import pytest

from app.db.queries import one
from app.main import app
from app.providers import simulator
from tests.test_gateway import BODY, CHAT, CONFIG, issue, setup


@pytest.mark.integration
@pytest.mark.anyio
async def test_phase6_demo(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client
    auth, org, p, _, ids = await setup(c)
    second = await c.post(
        org + "/providers", headers=auth, json=CONFIG | {"slug": "spare", "label": "Spare"}
    )
    assert second.status_code == 201
    path = org + "/providers/" + second.json()["id"]
    catalog = await c.post(path + "/discover", headers=auth, json={})
    mid = catalog.json()["items"][0]["id"]
    enabled = await c.patch(
        org + "/models/" + mid, headers=auth | {"If-Match": '"1"'}, json={"enabled": True}
    )
    assert enabled.status_code == 200
    assert (
        await c.put(p + "/models", headers=auth, json={"model_ids": [ids[0], mid]})
    ).status_code == 200
    items = (await c.get(p + "/models", headers=auth)).json()["items"]
    items.sort(key=lambda m: m["public_id"] != "demo/text")
    for model in items:
        price = await c.post(
            org + "/models/" + model["id"] + "/prices",
            headers=auth,
            json={"input_rate": "1", "output_rate": "2", "source": "simulator"},
        )
        assert price.status_code == 201
    plan = {
        "alias": "demo",
        "strategy": "priority",
        "same_candidate_retries": 0,
        "max_attempts": 2,
        "candidates": [
            {"project_model_id": m["project_model_id"], "tier": tier, "rank": 1}
            for tier, m in enumerate(items)
        ],
    }
    assert (await c.post(p + "/routes", headers=auth, json=plan)).status_code == 201
    target = p.split("/")[-1]
    limits = [
        dict(scope="project", target=target, dimension=d, capacity=n, per_minute=1)
        for d, n in (("rpm", 1), ("tpm", 100))
    ]
    assert (await c.put(p + "/limits", headers=auth, json={"rules": limits})).status_code == 200
    _, key = await issue(c, auth, p, {})
    queries = 0
    original = simulator.handle

    async def fixture(request: httpx.Request) -> httpx.Response:
        nonlocal queries
        queries += 1
        if queries == 1:
            return httpx.Response(503)
        return await original(request)

    body = BODY | {
        "model": "route/demo",
        "max_tokens": 2,
        "messages": [{"role": "user", "content": "abcdefgh"}],
    }
    url = c.base_url.join(CHAT)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(fixture), base_url="https://simulator.invalid"
    ) as http:
        monkeypatch.setattr(app.state.gateway, "client", http)
        reply = await c.post(url, json=body, headers=key)
        assert reply.status_code == 200, reply.text
        body_out = reply.json()
        assert body_out["model"] == "spare/text" and body_out["gateway"]["fallback"]
        detail = await c.get(org + "/requests/" + body_out["id"], headers=auth)
        proofs = detail.json()["attempts"]
        assert detail.json()["final_reason"] == "completed"
        assert [item["upstream_status"] for item in proofs] == [503, 200]
        assert [item["failure_category"] for item in proofs] == ["upstream", None]
        assert proofs[1]["selection_reason"] == "fallback"
        assert [item["outcome"] for item in proofs] == ["failed", "success"]
        assert [item["desired"] for item in proofs] == [0, 14]
        assert [Decimal(str(item["usd"])) for item in proofs] == [0, Decimal("0.000016")]
        assert all(i["applied"] == 1 and i["closed_at"] for i in proofs)
        assert (await c.post(url, json=body, headers=key)).status_code == 429
        assert (
            await c.put(p + "/budget", json={"monthly_usd": "0.000016"}, headers=auth)
        ).status_code == 200
        assert (await c.post(url, json=body, headers=key)).status_code == 403
        assert queries == 2 and not app.state.gateway.active
    async with app.state.engine.begin() as db:
        row = await one(
            db,
            """SELECT count(distinct r.id) logical,count(a.id) attempts,
            sum(u.usd_delta) spent FROM gateway_requests r
            JOIN provider_attempts a ON r.id=a.request_id JOIN usage_events u ON u.attempt_id=a.id
            WHERE r.id=:rid""",
            rid=body_out["id"],
        )
        assert row["logical"] == 1 and row["attempts"] == 2 and row["spent"] == Decimal("0.000016")
    for prefix in (org, p):
        value = (await c.get(prefix + "/budget", headers=auth)).json()
        assert Decimal(str(value["spent"])) == Decimal("0.000016") and not Decimal(
            str(value["held"])
        )
    print(
        "SIMULATOR DEMO two providers 503 -> 200, 1 request, 2 attempts, usage 12+2, "
        "USD 0.000016, held 0, 429 then 403, no extra dispatch"
    )
