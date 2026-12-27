import asyncio
from collections.abc import Awaitable

import pytest
from httpx import AsyncClient, Response

from app.auth.security import COOKIE
from app.db.queries import one, run
from app.main import app
from tests.identity import account, bearer, credentials, join, organization

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


async def race(
    lock: str, key: str, left: Awaitable[Response], right: Awaitable[Response]
) -> list[Response]:
    # Hold the serialization row until both requests queue behind this transaction.
    # The second waiter can queue behind the first rather than directly behind us.
    async with app.state.engine.begin() as db:
        assert await one(db, lock, id=key)
        requests = asyncio.gather(left, right)
        try:
            async with asyncio.timeout(5):
                while True:
                    waiting = await one(
                        db,
                        """
                        WITH RECURSIVE blocked(pid) AS (
                            SELECT pg_backend_pid()
                            UNION
                            SELECT l.pid FROM pg_locks l JOIN blocked b
                            ON b.pid=ANY(pg_blocking_pids(l.pid)) WHERE NOT l.granted
                        ) SELECT count(*)-1 AS n FROM blocked""",
                    )
                    if waiting["n"] == 2:
                        break
                    await asyncio.sleep(0.01)
        except BaseException:
            requests.cancel()
            await asyncio.gather(requests, return_exceptions=True)
            raise
    return list(await asyncio.wait_for(requests, timeout=10))


@pytest.mark.parametrize("methods", [("DELETE", "DELETE"), ("PATCH", "PATCH"), ("DELETE", "PATCH")])
async def test_last_active_owner(client: AsyncClient, methods: tuple[str, str]) -> None:
    c = client
    first, second, disabled = [await account(c) for _ in range(3)]
    org = await organization(c, first)
    oid = org.split("/")[1]
    for other in (second, disabled):
        await join(c, org, first, other, "owner")
    async with app.state.engine.begin() as db:
        await run(
            db, "UPDATE users SET disabled_at=now() WHERE id=:id", id=disabled.json()["user"]["id"]
        )

    async def leave(login: Response, method: str) -> Response:
        path = org + "/members/" + login.json()["user"]["id"]
        if method == "DELETE":
            return await c.delete(path, headers=bearer(login))
        return await c.patch(
            path, headers=bearer(login) | {"If-Match": '"1"'}, json={"role": "viewer"}
        )

    results = await race(
        "SELECT id FROM organizations WHERE id=:id FOR UPDATE",
        oid,
        leave(first, methods[0]),
        leave(second, methods[1]),
    )
    codes = [r.status_code for r in results]
    assert codes.count(409) == 1
    survivor = codes.index(409)
    assert codes[1 - survivor] == (204 if methods[1 - survivor] == "DELETE" else 200)
    async with app.state.engine.begin() as db:
        active = await one(
            db,
            """SELECT count(*) AS n, min(user_id::text) AS uid
            FROM organization_memberships m JOIN users u ON u.id=m.user_id
            WHERE org_id=:oid AND role='owner'
            AND disabled_at IS NULL AND verified_at IS NOT NULL""",
            oid=oid,
        )
        events = await one(
            db,
            """SELECT count(*) AS n FROM audit_events
            WHERE org_id=:oid AND action IN ('member.removed','member.changed')""",
            oid=oid,
        )
    assert active == {"n": 1, "uid": (first, second)[survivor].json()["user"]["id"]}
    assert events["n"] == 1
    print(methods, codes, "active", active["n"], "changes", events["n"])


@pytest.mark.parametrize("concurrent", [True, False], ids=["same-cookie", "ancestor-replay"])
async def test_family_replay(client: AsyncClient, concurrent: bool) -> None:
    c = client
    creds = credentials()
    login = await account(c, creds)
    sid = (await c.get("me/sessions", headers=bearer(login))).json()["items"][0]["id"]
    independent = await c.post("auth/login", json=creds)

    async def exchange(source: Response) -> Response:
        return await c.post(
            "auth/refresh", headers={"Cookie": COOKIE + "=" + source.cookies[COOKIE]}, json={}
        )

    if concurrent:
        responses = await race(
            "SELECT id FROM users WHERE id=:id FOR UPDATE",
            login.json()["user"]["id"],
            exchange(login),
            exchange(login),
        )
        assert sorted(r.status_code for r in responses) == [200, 401]
        winner = next(r for r in responses if r.status_code == 200)
    else:
        child = await exchange(login)
        winner = await exchange(child)
        responses = [child, winner, await exchange(login)]
        assert [r.status_code for r in responses] == [200, 200, 401]
    assert winner.cookies[COOKIE] != login.cookies[COOKIE]
    # Inspect committed state before another request can cause any additional revocation.
    async with app.state.engine.begin() as db:
        state = await one(
            db,
            """SELECT s.revoked_at IS NOT NULL AS revoked,
            count(*) FILTER (WHERE t.consumed_at IS NULL AND t.revoked_at IS NULL) AS live,
            count(*) AS tokens,
            (SELECT count(*) FROM session_events WHERE family_id=:sid AND event='reuse') AS reuses
            FROM user_sessions s JOIN refresh_tokens t ON t.family_id=s.id
            WHERE s.id=:sid GROUP BY s.id""",
            sid=sid,
        )
    assert state == {"revoked": True, "live": 0, "tokens": 2 if concurrent else 3, "reuses": 1}
    outcomes = [
        (await c.get("me", headers=bearer(winner))).status_code,
        (await exchange(winner)).status_code,
        (await exchange(independent)).status_code,
    ]
    assert outcomes == [401, 401, 200]
    print([r.status_code for r in responses], state, "winner JWT/cookie, other cookie", outcomes)
