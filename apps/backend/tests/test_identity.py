import asyncio
import secrets
import time
from uuid import uuid4

import jwt
import pytest
from httpx import AsyncClient, Response

from app.api.tenants import permitted
from app.auth.security import COOKIE
from app.db.queries import one, run
from app.main import app
from tests.identity import account, address, bearer, credentials, join, link, organization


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
async def test_auth_headers(client: AsyncClient) -> None:
    c = client
    creds = credentials()
    login = await account(c, creds)
    challenge = {"token": secrets.token_urlsafe(32)}
    paths = {
        "register": creds | {"name": "Test"},
        "verify": challenge | {"password": creds["password"]},
        "login": creds,
        "refresh": {},
        "logout": {},
        "password/forgot": {"email": creds["email"]},
        "password/reset": challenge | {"password": creds["password"]},
    }
    for path, body in paths.items():
        statuses = []
        for name, bad in (("Origin", "https://invalid.example"), ("X-Nexus-CSRF", "0")):
            for case in ("absent", "wrong", "duplicate"):
                req = c.build_request("POST", "auth/" + path, json=body)
                if case == "absent":
                    del req.headers[name]
                elif case == "wrong":
                    req.headers[name] = bad
                else:
                    req.headers = type(req.headers)(
                        [*req.headers.items(), (name, req.headers[name])]
                    )
                result = await c.send(req)
                assert result.status_code == 403 and "set-cookie" not in result.headers
                statuses.append(result.status_code)
        print(path, "Origin/CSRF", statuses)
    assert (await c.get("me", headers=bearer(login))).status_code == 200
    assert (await c.post("auth/refresh", json={})).status_code == 200
    assert (await c.post("auth/logout", json={})).status_code == 204


@pytest.mark.integration
@pytest.mark.anyio
@pytest.mark.parametrize("owner_first", [True, False], ids=["re-registration", "unsolicited"])
async def test_verification_binds_registration(client: AsyncClient, owner_first: bool) -> None:
    c = client
    owner = credentials()
    email = owner["email"]
    stranger = {"email": email, "password": secrets.token_urlsafe(24)}

    async def register(creds: dict[str, str], name: str) -> str:
        result = await c.post("auth/register", json=creds | {"name": name})
        assert result.status_code == 202 and result.json() == {"status": "accepted"}
        return link(email, "verify")

    if owner_first:
        original = await register(owner, "Mailbox owner")
    unsolicited = await register(stranger, "Stranger")
    # The mailbox owner opens the other person's link. Neither the link alone
    # nor the owner's password can authorize the stranger's registration.
    missing = await c.post("auth/verify", json={"token": unsolicited})
    assert missing.status_code == 422 and unsolicited not in missing.text
    mismatch = await c.post(
        "auth/verify", json={"token": unsolicited, "password": owner["password"]}
    )
    assert mismatch.status_code == 400 and mismatch.json()["error"]["code"] == "invalid_challenge"
    assert (await c.post("auth/login", json=stranger)).status_code == 401
    if not owner_first:
        original = await register(owner, "Mailbox owner")
    assert original != unsolicited
    proof = {"token": original, "password": owner["password"]}
    wrong = await c.post("auth/verify", json=proof | {"password": stranger["password"]})
    assert wrong.status_code == 400
    async with app.state.engine.begin() as db:
        state = await one(
            db,
            """SELECT count(*) AS pending FROM action_tokens t
            JOIN users u ON u.id=t.user_id WHERE t.email_canonical=:e
            AND u.verified_at IS NULL AND t.used_at IS NULL AND t.pending_hash IS NOT NULL""",
            e=email,
        )
    assert state["pending"] == 2
    verified = await c.post("auth/verify", json=proof)
    assert verified.status_code == 204
    stale = await c.post(
        "auth/verify", json={"token": unsolicited, "password": stranger["password"]}
    )
    assert stale.status_code == 400
    rejected = await c.post("auth/login", json=stranger)
    assert rejected.status_code == 401
    signed_in = await c.post("auth/login", json=owner)
    assert signed_in.status_code == 200 and signed_in.json()["user"]["name"] == "Mailbox owner"
    print(
        "missing/mismatches/retry/stale, stranger/owner login",
        [r.status_code for r in (missing, mismatch, wrong, verified, stale, rejected, signed_in)],
    )


@pytest.mark.integration
@pytest.mark.anyio
async def test_verification_throttle(client: AsyncClient) -> None:
    creds = credentials()
    assert (await client.post("auth/register", json=creds | {"name": "Owner"})).status_code == 202
    proof = {"token": link(creds["email"], "verify"), "password": creds["password"]}
    for _ in range(10):
        wrong = await client.post(
            "auth/verify", json=proof | {"password": secrets.token_urlsafe(24)}
        )
        assert wrong.status_code == 400
    limited = await client.post("auth/verify", json=proof)
    assert limited.status_code == 429 and int(limited.headers["retry-after"]) > 0
    assert (await client.post("auth/login", json=creds)).status_code == 401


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
    expired = {"token": link(email, "verify"), "password": creds["password"]}
    async with app.state.engine.begin() as db:
        await run(db, "UPDATE action_tokens SET expires_at=now() WHERE email_canonical=:e", e=email)
    rejected = await c.post("auth/verify", json=expired)
    assert rejected.status_code == 400
    assert (await c.post("auth/login", json=creds)).status_code == 401
    assert (await c.post("auth/register", json=data)).status_code == 202
    verify = {"token": link(email, "verify"), "password": creds["password"]}
    verification = [rejected.status_code] + [
        (await c.post("auth/verify", json=verify)).status_code for _ in range(2)
    ]
    assert verification == [400, 204, 400]
    print("verification expired/fresh/reused", verification)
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
    rejected = await c.post("auth/password/reset", json=change)
    assert rejected.status_code == 400
    assert (await c.get("me", headers=auth)).status_code == 200
    assert (await c.post("auth/password/forgot", json={"email": email})).status_code == 202
    change["token"] = link(email, "reset")
    resets = [rejected.status_code] + [
        (await c.post("auth/password/reset", json=payload)).status_code
        for payload in (change, change | {"password": creds["password"]})
    ]
    assert resets == [400, 204, 400]
    print("reset expired/fresh/reused", resets)
    assert (await c.get("me", headers=auth)).status_code == 401
    assert (await c.post("auth/login", json=creds)).status_code == 401
    creds["password"] = change["password"]
    assert (await c.post("auth/login", json=creds)).status_code == 200
    assert all(v not in caplog.text for v in (change["password"], change["token"], email))


@pytest.mark.anyio
@pytest.mark.integration
async def test_personal_sessions(client: AsyncClient) -> None:
    c = client
    creds, theirs = credentials(), credentials()
    first = await account(c, creds)
    second = await c.post("auth/login", json=creds)
    owner = await account(c, theirs)
    another = await c.post("auth/login", json=theirs)
    await join(c, await organization(c, owner), owner, first, "viewer")
    me = bearer(second)
    path = "me/sessions"
    assert (await c.get(path)).status_code == 401
    fields = {"id", "created_at", "last_refreshed_at", "expires_at", "is_current"}

    def sid(login: Response) -> str:
        claims = app.state.security.claims(bearer(login)["Authorization"])
        return str(claims["sid"])

    for current_login, earlier in ((second, first), (another, owner)):
        result = (await c.get(path, headers=bearer(current_login))).json()
        assert result["next_cursor"] is None
        items = result["items"]
        assert all(set(item) == fields for item in items)
        flags = [(item["id"], item["is_current"]) for item in items]
        assert flags == [(sid(current_login), True), (sid(earlier), False)]
        print("own sessions", len(items), "current", [flag for _, flag in flags])
    result = (await c.get(path + "?limit=1", headers=me)).json()
    current = result["items"][0]
    assert current["id"] == sid(second) and current["is_current"]
    url = path + "?cursor=" + result["next_cursor"]
    other = (await c.get(url, headers=me)).json()["items"][0]
    assert other["id"] == sid(first) and not other["is_current"]
    foreign = bearer(another)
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
    async with app.state.engine.begin() as db:
        await run(db, "UPDATE user_sessions SET expires_at=now() WHERE id=:id", id=sid(owner))
    remaining = (await c.get(path, headers=foreign)).json()["items"]
    assert [row["id"] for row in remaining] == [sid(another)]
    active = remaining[0]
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
async def test_invitation_expiry_and_reuse(client: AsyncClient) -> None:
    c = client
    owner, guest = await account(c), await account(c)
    org = await organization(c, owner)
    user = guest.json()["user"]
    body = {"role": "viewer", "email": user["email"]}

    async def issue() -> dict[str, str]:
        result = await c.post(org + "/invitations", headers=bearer(owner), json=body)
        assert result.status_code == 201
        return {"token": link(user["email"], "invite")}

    async def accept(token: dict[str, str]) -> int:
        return (await c.post("invitations/accept", headers=bearer(guest), json=token)).status_code

    expired = await issue()
    async with app.state.engine.begin() as db:
        await run(
            db,
            """UPDATE organization_invitations SET expires_at=now()
            WHERE email_canonical=:e""",
            e=user["email"],
        )
    codes = [await accept(expired)]
    assert (await c.get(org, headers=bearer(guest))).status_code == 404
    fresh = await issue()
    codes.append(await accept(fresh))
    path = org + "/members/" + user["id"]
    assert (await c.delete(path, headers=bearer(owner))).status_code == 204
    codes.append(await accept(fresh))
    assert codes == [404, 201, 404]
    assert (await c.get(org, headers=bearer(guest))).status_code == 404
    print("invitation expired/fresh/reused", codes)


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
