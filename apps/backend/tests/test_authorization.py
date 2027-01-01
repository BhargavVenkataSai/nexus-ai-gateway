"""HTTP policy checks. Expectations are independent of tenants.permitted."""

import re
from collections import defaultdict
from uuid import uuid4

import pytest
from httpx import AsyncClient

from app.db.queries import one, run
from app.main import app
from tests.identity import account, address, bearer, join, link, organization, settings

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
ROLES = ("owner", "administrator", "developer", "viewer")
MATCH = {"If-Match": '"1"'}


@pytest.mark.parametrize("role", [*ROLES, "outsider", "anonymous"])
async def test_protected_actions(client: AsyncClient, role: str) -> None:
    c = client
    creator, actor, target = [await account(c) for _ in range(3)]
    org = await organization(c, creator)
    if role in ROLES:
        await join(c, org, creator, actor, role)
    owner = bearer(creator)
    auth = {} if role == "anonymous" else bearer(actor)
    observed: dict[str, list[int]] = defaultdict(list)
    exercised = set()

    async def check(
        action: str, method: str, path: str, expected: int, body: object = None
    ) -> None:
        result = await c.request(method, path, headers=auth | MATCH, json=body)
        if role == "anonymous":
            expected = 401
        elif role == "outsider" and path.startswith(org):
            expected = 404
        assert result.status_code == expected, (role, action, method, expected, result.status_code)
        exercised.add((method, re.sub(r"[0-9a-f-]{36}", "{}", path)))
        observed[action].append(result.status_code)

    await check("account", "GET", "me", 200)
    await check("account", "GET", "me/sessions", 200)
    await check("account", "GET", "organizations", 200)
    await check("account", "POST", "organizations", 201, settings())
    other = await organization(c, creator)
    email = actor.json()["user"]["email"]
    pending = await c.post(
        other + "/invitations", headers=owner, json={"email": email, "role": "viewer"}
    )
    assert pending.status_code == 201
    await check("account", "POST", "invitations/accept", 201, {"token": link(email, "invite")})
    recipient = target.json()["user"]["email"]
    wrong = await c.post(
        other + "/invitations", headers=owner, json={"email": recipient, "role": "viewer"}
    )
    assert wrong.status_code == 201
    await check("foreign", "POST", "invitations/accept", 404, {"token": link(recipient, "invite")})
    theirs = (await c.get("me/sessions", headers=owner)).json()["items"][0]
    await check("foreign", "DELETE", "me/sessions/" + theirs["id"], 404)

    manager = role in ("owner", "administrator")
    await check("org", "GET", org, 200)
    await check("org", "PATCH", org, 200 if role == "owner" else 403, settings())
    for path in ("/members", "/invitations", "/audit"):
        await check("directory", "GET", org + path, 200 if manager else 403)

    projects = org + "/projects"
    created = await c.post(projects, json=settings(), headers=owner)
    assert created.status_code == 201
    project = projects + "/" + created.json()["id"]
    providers = org + "/providers"
    provider = {"label": "Fixture", "slug": "fixture", "kind": "simulator", "enabled": True}
    seed_provider = await c.post(providers, headers=owner, json=provider)
    config = providers + "/" + seed_provider.json()["id"]
    discovery = await c.post(config + "/discover", headers=owner, json={})
    model = org + "/models/" + discovery.json()["items"][0]["id"]
    key_data = {"label": "Demo", "scopes": ["models:read"]}
    keys = project + "/keys"
    seeded = await c.post(keys, headers=owner, json=key_data)
    key = keys + "/" + seeded.json()["id"]
    await check("catalog", "GET", org + "/models", 200)
    await check("catalog", "GET", project + "/models", 200)
    await check("catalog", "GET", project + "/routes", 200)
    route = {
        "alias": "help",
        "strategy": "priority",
        "candidates": [{"project_model_id": str(uuid4()), "tier": 0, "rank": 1}],
    }
    await check("gateway", "POST", project + "/routes", 404 if manager else 403, route)
    for prefix in (org, project):
        await check("usage", "GET", prefix + "/budget", 200)
        await check(
            "usage", "PUT", prefix + "/budget", 200 if manager else 403, {"monthly_usd": None}
        )
        await check("usage", "GET", prefix + "/limits", 200 if manager else 403)
        await check("usage", "PUT", prefix + "/limits", 200 if manager else 403, {"rules": []})
    await check(
        "usage",
        "POST",
        model + "/prices",
        201 if manager else 403,
        {"source": "simulator", "input_rate": "1", "output_rate": "2"},
    )
    await check("usage", "GET", org + "/requests/" + str(uuid4()), 404)
    writes: list[tuple[str, str, int, object]] = [
        ("GET", providers, 200, None),
        ("POST", providers, 201, provider | {"label": "Second", "slug": "second"}),
        ("PATCH", config, 200, {"label": "Renamed"}),
        ("POST", config + "/test", 200, {}),
        ("POST", config + "/discover", 200, {}),
        ("PATCH", model, 200, {"enabled": True}),
        ("PUT", project + "/models", 200, {"model_ids": []}),
        ("GET", keys, 200, None),
        ("POST", keys, 201, key_data),
        ("PATCH", key, 200, {"label": "Renamed"}),
        ("DELETE", key, 204, None),
        ("DELETE", config, 204, None),
    ]
    for method, endpoint, success, payload in writes:
        await check("gateway", method, endpoint, success if manager else 403, payload)
    await check("projects", "GET", projects, 200)
    await check("projects", "GET", project, 200)
    await check("projects", "POST", projects, 201 if manager else 403, settings())
    await check("projects", "PATCH", project, 200 if manager else 403, settings())
    await check("projects", "DELETE", project, 204 if manager else 403)

    allowed = {"owner": ROLES, "administrator": ("developer", "viewer")}.get(role, ())
    invites = org + "/invitations"
    uid = target.json()["user"]["id"]
    oid = org.split("/")[1]
    member = org + "/members/" + uid
    for current in ROLES:
        can_manage = current in allowed
        await check(
            "invite",
            "POST",
            invites,
            201 if can_manage else 403,
            {"email": address(), "role": current},
        )
        seed = await c.post(invites, headers=owner, json={"email": address(), "role": current})
        assert seed.status_code == 201
        invitation_id = seed.json()["id"]
        await check("cancel", "DELETE", invites + "/" + invitation_id, 204 if can_manage else 403)
        async with app.state.engine.begin() as db:
            row = await one(
                db, "SELECT state FROM organization_invitations WHERE id=:id", id=invitation_id
            )
            assert row["state"] == ("revoked" if can_manage else "pending")

        # Restore the same independent starting state for every current/requested pair.
        for requested in (*ROLES, None):
            async with app.state.engine.begin() as db:
                await run(
                    db,
                    """INSERT INTO organization_memberships(org_id,user_id,role)
                    VALUES (:oid,:uid,:role) ON CONFLICT (org_id,user_id)
                    DO UPDATE SET role=excluded.role,version=1""",
                    oid=oid,
                    uid=uid,
                    role=current,
                )
            if requested is None:
                await check("remove", "DELETE", member, 204 if can_manage else 403)
                changed = can_manage
            else:
                changed = can_manage and requested in allowed
                await check(
                    "patch/" + current,
                    "PATCH",
                    member,
                    200 if changed else 403,
                    {"role": requested},
                )
            async with app.state.engine.begin() as db:
                row = await one(
                    db,
                    """SELECT role,version FROM organization_memberships
                    WHERE org_id=:oid AND user_id=:uid""",
                    oid=oid,
                    uid=uid,
                )
                if changed and requested is None:
                    assert not row
                else:
                    assert row == {
                        "role": requested if changed else current,
                        "version": 2 if changed else 1,
                    }

    sessions = (await c.get("me/sessions", headers=bearer(actor))).json()["items"]
    await check("account", "DELETE", "me/sessions/" + sessions[0]["id"], 204)
    # Fail on a new management route until the matrix exercises it for every caller.
    protected = {
        (method.upper(), re.sub(r"\{[^}]+\}", "{}", path.removeprefix("/api/v1/")))
        for path, methods in app.openapi()["paths"].items()
        if path.startswith("/api/v1/") and not path.startswith("/api/v1/auth/")
        for method in methods
    }
    assert exercised == protected
    print(
        role,
        len(exercised),
        "actions",
        " ".join(f"{k}={','.join(map(str, v))}" for k, v in observed.items()),
    )


async def test_tenant_and_project_boundaries(client: AsyncClient) -> None:
    c = client
    alice, bob = await account(c), await account(c)
    a, b = bearer(alice), bearer(bob)
    org, foreign = await organization(c, alice), await organization(c, bob)
    projects = org + "/projects"
    remote = foreign + "/projects"
    x, y, z = [
        (await c.post(path, headers=auth, json=settings())).json()
        for path, auth in ((projects, a), (projects, a), (remote, b))
    ]
    assert (await c.get("organizations", headers=a)).json()["items"] == [
        (await c.get(org, headers=a)).json()
    ]
    assert (await c.get(remote, headers=a)).status_code == 404
    assert (await c.post(remote, headers=a, json=settings())).status_code == 404
    assert (await c.patch(foreign, headers=a | MATCH, json=settings())).status_code == 404
    # Repeat with a legitimate membership in both organizations.
    await join(c, foreign, bob, alice, "viewer")
    assert (await c.get(remote, headers=a)).json()["items"] == [z]
    assert (
        await c.patch(remote + "/" + z["id"], headers=a | MATCH, json=settings())
    ).status_code == 403
    assert (await c.delete(remote + "/" + z["id"], headers=a)).status_code == 403
    assert (await c.get(projects, headers=a)).json()["items"] == [y, x]

    # Valid IDs in B must not select B's invitation or membership through A.
    issued = await c.post(
        foreign + "/invitations", headers=b, json={"email": address(), "role": "viewer"}
    )
    assert issued.status_code == 201
    invite_id = issued.json()["id"]
    member = org + "/members/" + bob.json()["user"]["id"]
    assert (await c.patch(member, headers=a | MATCH, json={"role": "viewer"})).status_code == 404
    assert (await c.delete(member, headers=a)).status_code == 404
    assert (await c.delete(org + "/invitations/" + invite_id, headers=a)).status_code == 404
    assert (await c.get(org + "/invitations", headers=a)).json()["items"] == []
    members = (await c.get(org + "/members", headers=a)).json()["items"]
    assert [m["id"] for m in members] == [alice.json()["user"]["id"]]
    invites = (await c.get(foreign + "/invitations", headers=b)).json()["items"]
    assert invites[0]["id"] == invite_id and invites[0]["state"] == "pending"
    assert (await c.get(foreign, headers=b)).json()["role"] == "owner"

    statuses = []
    for parent, auth, wrong in ((projects, a, z), (remote, b, x)):
        path = parent + "/" + wrong["id"]
        for result in (
            await c.get(path, headers=auth),
            await c.patch(path, headers=auth | MATCH, json=settings()),
            await c.delete(path, headers=auth),
        ):
            statuses.append(result.status_code)
            assert result.status_code == 404
            assert result.json()["error"]["code"] == "not_found"
            assert wrong["slug"] not in result.text

    first, sibling = projects + "/" + x["id"], projects + "/" + y["id"]
    assert (await c.get(first, headers=a)).json() == x
    for field, value in (("project_id", y["id"]), ("org_id", foreign.split("/")[1])):
        injected = settings() | {field: value}
        assert (await c.patch(first, headers=a | MATCH, json=injected)).status_code == 422
        assert (await c.post(projects, headers=a, json=injected)).status_code == 422
        assert (await c.get(projects, headers=a, params={field: value})).status_code == 422
    update = settings()
    edited = await c.patch(first, headers=a | MATCH, json=update)
    assert edited.status_code == 200 and edited.json() == x | update | {"version": 2}
    assert (await c.get(sibling, headers=a)).json() == y
    assert (await c.delete(first, headers=a)).status_code == 204
    assert (await c.get(first, headers=a)).status_code == 404
    local_rows = (await c.get(projects, headers=a)).json()["items"]
    remote_rows = (await c.get(remote, headers=b)).json()["items"]
    assert local_rows == [y] and remote_rows == [z]
    events = (await c.get(org + "/audit", headers=a)).json()["items"]
    assert [e["target_id"] for e in events] == [
        x["id"],
        x["id"],
        y["id"],
        x["id"],
        org.split("/")[1],
    ]
    print(
        "wrong-parent GET/PATCH/DELETE",
        statuses,
        "remaining local/foreign",
        len(local_rows),
        len(remote_rows),
    )
