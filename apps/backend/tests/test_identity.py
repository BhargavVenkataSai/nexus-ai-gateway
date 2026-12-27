import asyncio
import secrets
import time
from collections.abc import AsyncIterator
from uuid import uuid4

import jwt
import pytest
from httpx import ASGITransport, AsyncClient, Response

from app.api.tenants import permitted
from app.auth.security import COOKIE
from app.db.queries import one, run
from app.main import app, lifespan


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with lifespan(app):
        origin = app.state.security.origin
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url=origin + "/api/v1/",
            headers={"Origin": origin, "X-Nexus-CSRF": "1", "X-Nexus-Client-IP": uuid4().hex},
        ) as http:
            yield http


def address() -> str:
    return uuid4().hex + "@example.org"


def link(email: str, purpose: str) -> str:
    path = app.state.security.inbox.file(email, purpose)
    return str(path.read_text()).split("=", 1)[1]


def bearer(response: Response) -> dict[str, str]:
    assert response.status_code == 200, response.status_code
    return {"Authorization": "Bearer " + response.json()["access_token"]}


async def account(c: AsyncClient) -> Response:
    email = address()
    creds = {"email": email, "password": secrets.token_urlsafe(24)}
    assert (await c.post("auth/register", json=creds | {"name": "Alice"})).status_code == 202
    assert (await c.post("auth/verify", json={"token": link(email, "verify")})).status_code == 204
    result = await c.post("auth/login", json=creds)
    assert result.status_code == 200
    return result


@pytest.mark.parametrize(
    ("role", "rights"),
    [
        ("owner", [1, 1, 1, 1, 1, 1, 1]),
        ("administrator", [1, 1, 0, 0, 0, 1, 1]),
        ("developer", [1, 0, 0, 0, 0, 0, 0]),
        ("viewer", [1, 0, 0, 0, 0, 0, 0]),
        ("unknown", [0] * 7),
    ],
)
def test_permissions(role: str, rights: list[int]) -> None:
    assert [permitted(role, a) for a in ("read", "manage", "settings")] + [
        permitted(role, "member", target)
        for target in ("owner", "administrator", "developer", "viewer")
    ] == rights
    assert not permitted(role, "future")


@pytest.mark.integration
@pytest.mark.anyio
async def test_authentication(client: AsyncClient, caplog: pytest.LogCaptureFixture) -> None:
    c = client
    email = address()
    creds = {"email": email, "password": secrets.token_urlsafe(24)}
    data = creds | {"name": "Test"}
    assert (await c.post("auth/refresh", json={"override": 1})).status_code == 422
    assert (await c.post("auth/refresh", json={})).status_code == 401
    for headers in ({"Origin": "https://invalid.example"}, {"X-Nexus-CSRF": ""}):
        assert (await c.post("auth/register", json=data, headers=headers)).status_code == 403
    invalid = await c.post("auth/register", json=data | {"role": "owner"})
    assert invalid.status_code == 422 and creds["password"] not in invalid.text
    assert (await c.post("auth/register", data=data)).status_code == 415
    assert (await c.post("auth/register", json=data)).status_code == 202
    assert (await c.post("auth/login", json=creds)).status_code == 401
    verify = {"token": link(email, "verify")}
    assert (await c.post("auth/verify", json=verify)).status_code == 204
    assert (await c.post("auth/verify", json=verify)).status_code == 400
    login = await c.post("auth/login", json=creds)
    for attr in (COOKIE, "HttpOnly", "Secure", "SameSite=strict", "Path=/"):
        assert attr in login.headers["set-cookie"]
    assert "Domain" not in login.headers["set-cookie"]
    assert login.json()["expires_in"] == 600
    assert (await c.get("me")).status_code == 401
    auth = bearer(login)
    assert (await c.get("me", headers=auth)).json()["email"] == email
    assert (await c.post("auth/logout", json={}, headers={"X-Nexus-CSRF": ""})).status_code == 403
    key = app.state.security.key
    claims = jwt.decode(
        login.json()["access_token"], key, algorithms=["HS256"], audience="nexus-console"
    )
    for wrong in (
        {"purpose": "refresh"},
        {"iss": "wrong"},
        {"aud": "wrong"},
        {"exp": int(time.time()) - 1, "iat": int(time.time()) - 601},
    ):
        bad = jwt.encode(claims | wrong, key, algorithm="HS256")
        assert (await c.get("me", headers={"Authorization": "Bearer " + bad})).status_code == 401
    real = await c.post("auth/password/forgot", json={"email": email})
    unknown = await c.post("auth/password/forgot", json={"email": address()})
    assert real.status_code == unknown.status_code == 202 and real.json() == unknown.json()
    change = {"password": secrets.token_urlsafe(24), "token": link(email, "reset")}
    async with app.state.engine.begin() as db:
        await run(db, "UPDATE action_tokens SET expires_at=now() WHERE email_canonical=:e", e=email)
    assert (await c.post("auth/password/reset", json=change)).status_code == 400
    await c.post("auth/password/forgot", json={"email": email})
    change["token"] = link(email, "reset")
    assert (await c.post("auth/password/reset", json=change)).status_code == 204
    assert (await c.post("auth/password/reset", json=change)).status_code == 400
    assert (await c.get("me", headers=auth)).status_code == 401
    assert (await c.post("auth/login", json=creds)).status_code == 401
    creds["password"] = change["password"]
    assert (await c.post("auth/login", json=creds)).status_code == 200
    assert all(v not in caplog.text for v in (change["password"], change["token"], email))


@pytest.mark.anyio
@pytest.mark.integration
async def test_sessions_and_replay(client: AsyncClient) -> None:
    c = client
    email = address()
    creds = {"email": email, "password": secrets.token_urlsafe(24)}
    await c.post("auth/register", json=creds | {"name": "Test"})
    await c.post("auth/verify", json={"token": link(email, "verify")})
    first = await c.post("auth/login", json=creds)
    second = await c.post("auth/login", json=creds)
    me = bearer(second)
    path = "me/sessions"
    result = (await c.get(path + "?limit=1", headers=me)).json()
    current = result["items"][0]
    assert set(current) == {"id", "created_at", "last_refreshed_at", "expires_at", "is_current"}
    assert current["is_current"]
    url = path + "?cursor=" + result["next_cursor"]
    other = (await c.get(url, headers=me)).json()["items"][0]
    assert not other["is_current"]
    foreign = bearer(await account(c))
    assert (await c.get(url, headers=foreign)).status_code == 422
    assert (await c.delete(path + "/" + other["id"], headers=foreign)).status_code == 404
    assert (await c.delete(path + "/" + other["id"], headers=me)).status_code == 204
    assert (await c.get("me", headers=bearer(first))).status_code == 401

    async def refresh(cookie: str) -> Response:
        return await c.post("auth/refresh", json={}, headers={"Cookie": COOKIE + "=" + cookie})

    assert (await refresh(first.cookies[COOKIE])).status_code == 401
    rotated = await refresh(second.cookies[COOKIE])
    assert rotated.cookies[COOKIE] != second.cookies[COOKIE]
    rows = (await c.get(path, headers=bearer(rotated))).json()["items"]
    assert len(rows) == 1 and rows[0]["id"] == current["id"]
    assert rows[0]["expires_at"] == current["expires_at"] and rows[0]["last_refreshed_at"]
    results = await asyncio.gather(*(refresh(rotated.cookies[COOKIE]) for _ in range(2)))
    assert sorted(r.status_code for r in results) == [200, 401]
    winner = next(r for r in results if r.status_code == 200)
    assert (await refresh(winner.cookies[COOKIE])).status_code == 401
    assert (await c.get("me", headers=bearer(winner))).status_code == 401
    async with app.state.engine.begin() as db:
        assert await one(
            db,
            """SELECT id FROM session_events
            WHERE family_id=:sid AND event='reuse'""",
            sid=current["id"],
        )
    active = (await c.get(path, headers=foreign)).json()["items"][0]
    revoked = await c.delete(path + "/" + active["id"], headers=foreign)
    assert revoked.status_code == 204 and "Max-Age=0" in revoked.headers["set-cookie"]


@pytest.mark.integration
@pytest.mark.anyio
async def test_limits_and_disabled(client: AsyncClient) -> None:
    c = client
    user = await account(c)
    uid = user.json()["user"]["id"]
    async with app.state.engine.begin() as db:
        await run(db, "UPDATE users SET disabled_at=now() WHERE id=:id", id=uid)
    assert (await c.get("me", headers=bearer(user))).status_code == 401
    assert (await c.post("auth/refresh", json={})).status_code == 401
    async with app.state.engine.begin() as db:
        await run(db, "UPDATE users SET disabled_at=NULL WHERE id=:id", id=uid)
        await run(db, "UPDATE user_sessions SET expires_at=now() WHERE user_id=:id", id=uid)
    assert (await c.get("me", headers=bearer(user))).status_code == 401
    assert (await c.post("auth/refresh", json={})).status_code == 401
    async with app.state.engine.begin() as db:
        # Cover a wall-clock minute transition without depending on test speed.
        family = await one(db, "SELECT id FROM user_sessions WHERE user_id=:id", id=uid)
        await run(
            db,
            """INSERT INTO refresh_rate_limits
            SELECT 'family',:key,date_trunc('minute',now())+i*interval '1 minute',20
            FROM generate_series(0,1) AS i ON CONFLICT(scope,subject_digest,window_start)
            DO UPDATE SET attempts=20""",
            key=app.state.security.digest("family", str(family["id"])),
        )
    throttled = await c.post("auth/refresh", json={})
    assert throttled.status_code == 429 and int(throttled.headers["retry-after"]) > 0
    email = address()
    for _ in range(10):
        assert (await c.post("auth/password/forgot", json={"email": email})).status_code == 202
    assert (await c.post("auth/password/forgot", json={"email": email})).status_code == 429


@pytest.mark.integration
@pytest.mark.anyio
async def test_tenant_isolation(client: AsyncClient) -> None:
    c = client
    alice, bob, dev = [await account(c) for _ in range(3)]
    a, b, d = map(bearer, (alice, bob, dev))

    def settings() -> dict[str, str]:
        return {"name": "Demo", "slug": uuid4().hex}

    async def create(auth: dict[str, str]) -> str:
        result = await c.post("organizations", json=settings(), headers=auth)
        assert result.status_code == 201
        return "organizations/" + str(result.json()["id"])

    org, foreign = await create(a), await create(b)

    async def invite(auth: dict[str, str], target: Response, role: str, path: str = org) -> str:
        email = target.json()["user"]["email"]
        result = await c.post(
            path + "/invitations", headers=auth, json={"email": email, "role": role}
        )
        assert result.status_code == 201 and "digest" not in result.text
        return link(email, "invite")

    async def accept(auth: dict[str, str], token: str) -> int:
        return (await c.post("invitations/accept", headers=auth, json={"token": token})).status_code

    assert (await c.get(org, headers=b)).status_code == 404
    assert (await c.get(org + "/audit", headers=b)).status_code == 404
    assert (
        await c.post(org + "/projects", headers=a, json=settings() | {"org_id": foreign})
    ).status_code == 422
    viewer = await invite(b, alice, "viewer", foreign)
    assert await accept(d, viewer) == 404
    assert await accept(a, viewer) == 201
    assert await accept(a, viewer) == 404
    assert (await c.get(foreign + "/members", headers=a)).status_code == 403
    assert (await c.post(foreign + "/projects", headers=a, json=settings())).status_code == 403
    assert (await c.get(foreign + "/projects", headers=a)).status_code == 200
    assert (await c.patch(org, headers=a, json=settings())).status_code == 428
    match = {"If-Match": '"1"'}
    assert (await c.patch(org, headers=a | match, json=settings())).status_code == 200
    assert (await c.patch(org, headers=a | match, json=settings())).status_code == 412
    path = org + "/projects"
    for _ in range(2):
        assert (await c.post(path, headers=a, json=settings())).status_code == 201
    page = (await c.get(path + "?limit=1", headers=a)).json()
    pid = page["items"][0]["id"]
    cursor = foreign + "/projects?cursor=" + page["next_cursor"]
    assert (await c.get(cursor, headers=a)).status_code == 422
    assert (await c.delete(foreign + "/projects/" + pid, headers=b)).status_code == 404
    assert (await c.patch(path + "/" + pid, json=settings(), headers=a | match)).status_code == 200
    assert (await c.delete(path + "/" + pid, headers=a)).status_code == 204
    assert (await c.get(path + "/" + pid, headers=a)).status_code == 404
    assert await accept(b, await invite(a, bob, "administrator")) == 201
    owner = org + "/members/" + alice.json()["user"]["id"]
    admin = org + "/members/" + bob.json()["user"]["id"]
    assert (await c.delete(owner, headers=b)).status_code == 403
    assert (await c.delete(owner, headers=a)).status_code == 409
    assert (await c.patch(admin, headers=b | match, json={"role": "owner"})).status_code == 403
    stale = await invite(b, dev, "developer")
    assert (await c.patch(admin, headers=a | match, json={"role": "developer"})).status_code == 200
    assert await accept(d, stale) == 403
    assert (await c.get(org + "/audit", headers=b)).status_code == 403
    assert (await c.get(org + "/projects", headers=b)).status_code == 200
    assert (
        await c.patch(admin, headers=a | {"If-Match": '"2"'}, json={"role": "owner"})
    ).status_code == 200
    results = await asyncio.gather(c.delete(owner, headers=a), c.delete(admin, headers=b))
    assert sorted(r.status_code for r in results) == [204, 409]
    remaining = b if results[0].status_code == 204 else a
    assert len((await c.get(org + "/members", headers=remaining)).json()["items"]) == 1
    assert (await c.get(org + "/audit", headers=remaining)).json()["items"][0][
        "action"
    ] == "member.removed"
