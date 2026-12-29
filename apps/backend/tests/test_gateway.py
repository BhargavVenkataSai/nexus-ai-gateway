import asyncio
import hmac
import json
import logging
import os
import secrets
from uuid import UUID, uuid4

import pytest
from cryptography.exceptions import InvalidTag
from httpx import AsyncClient
from sqlalchemy.exc import IntegrityError

from app.api.inference import timeout_ms
from app.db.queries import Row, one, run
from app.main import app
from app.providers import simulator
from tests.identity import account, bearer, organization, settings

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
MATCH = {"If-Match": '"1"'}
CONFIG = {"kind": "simulator", "label": "Fixture", "slug": "demo", "enabled": True}
KEY = {"label": "Example", "scopes": ["models:read", "chat:write"]}
CHAT = "/v1/chat/completions"
LIST = "/v1/models"
BODY = {"model": "demo/text", "messages": [{"role": "user", "content": "private-input"}]}


async def setup(c: AsyncClient) -> tuple[dict[str, str], str, str, str, list[str]]:
    owner = await account(c)
    auth = bearer(owner)
    org = await organization(c, owner)
    config = await c.post(org + "/providers", headers=auth, json=CONFIG)
    assert config.status_code == 201
    provider = org + "/providers/" + config.json()["id"]
    rows = (await c.post(provider + "/discover", headers=auth, json={})).json()["items"]
    assert len(rows) == 2 and not any(m["enabled"] for m in rows)
    ids = [str(m["id"]) for m in rows]
    a, b = [
        org
        + "/projects/"
        + (await c.post(org + "/projects", headers=auth, json=settings())).json()["id"]
        for _ in range(2)
    ]
    assert (await c.put(a + "/models", headers=auth, json={"model_ids": ids})).status_code == 404
    for mid in ids:
        res = await c.patch(org + "/models/" + mid, headers=auth | MATCH, json={"enabled": True})
        assert res.status_code == 200
    for project, grants in ((a, ids), (b, ids[1:])):
        res = await c.put(project + "/models", headers=auth, json={"model_ids": grants})
        assert res.status_code == 200
    return auth, org, a, b, ids


async def issue(
    c: AsyncClient, auth: dict[str, str], project: str, options: Row
) -> tuple[Row, dict[str, str]]:
    created = await c.post(project + "/keys", headers=auth, json=KEY | options)
    assert created.status_code == 201 and created.headers["cache-control"] == "no-store"
    row = created.json()
    return row, {"Authorization": "Bearer " + row["secret"]}


async def test_one_time_key_and_project_boundary(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    c = client
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    auth, org, a, b, ids = await setup(c)
    key, h = await issue(c, auth, a, {"model_ids": ids[:1]})
    secret = key["secret"]
    path = a + "/keys/" + key["id"]
    async with app.state.engine.begin() as db:
        stored = await one(db, "SELECT * FROM gateway_api_keys WHERE id=:id", id=key["id"])
        expected = hmac.digest(
            bytes.fromhex(os.environ["GATEWAY_KEY_SECRET"]), secret.encode(), "sha256"
        )
        assert stored["digest"] == expected and secret not in str(stored)
        assert stored["display_prefix"] == secret.split(".")[0]
    listing = await c.get(a + "/keys", headers=auth)
    edited = await c.patch(path, headers=auth | MATCH, json={"label": "Updated"})
    assert edited.status_code == 200 and edited.json()["label"] == "Updated"
    for result in (listing, edited, await c.get(org + "/audit", headers=auth)):
        assert secret not in result.text and "digest" not in result.text
        assert "secret" not in result.text
    assert (await c.get(a + "/keys", headers=h)).status_code == 401
    assert (await c.get(c.base_url.join(LIST), headers=auth)).status_code == 401
    assert (
        await c.get(c.base_url.join(LIST), headers={"Authorization": h["Authorization"] + "x"})
    ).status_code == 401
    assert (await c.get(b + "/keys", headers=auth)).json()["items"] == []
    wrong = b + "/keys/" + key["id"]
    assert (await c.delete(wrong, headers=auth)).status_code == 404
    assert (await c.patch(wrong, headers=auth | MATCH, json={"label": "Wrong"})).status_code == 404
    denied = await c.post(b + "/keys", headers=auth, json=KEY | {"model_ids": ids[:1]})
    assert denied.status_code == 404
    assert (await c.get(b + "/keys", headers=auth)).json()["items"] == []
    with pytest.raises(IntegrityError):
        async with app.state.engine.begin() as db:
            await run(
                db,
                """INSERT INTO key_models VALUES (:org,:project,:key,:model)""",
                org=org.split("/")[-1],
                project=b.split("/")[-1],
                key=key["id"],
                model=ids[1],
            )
    _, sibling = await issue(c, auth, b, {})
    assert [m["id"] for m in (await c.get(c.base_url.join(LIST), headers=h)).json()["data"]] == [
        "demo/text"
    ]
    assert [
        m["id"] for m in (await c.get(c.base_url.join(LIST), headers=sibling)).json()["data"]
    ] == ["demo/compact"]
    assert (await c.post(c.base_url.join(CHAT), headers=sibling, json=BODY)).status_code == 404
    assert (
        await c.post(c.base_url.join(CHAT), headers=h, json=BODY | {"model": "demo/compact"})
    ).status_code == 404
    assert (await c.post(c.base_url.join(CHAT), headers=h, json=BODY)).status_code == 200
    assert (await c.delete(path, headers=auth)).status_code == 204
    assert (await c.get(c.base_url.join(LIST), headers=h)).status_code == 401
    assert (await c.post(c.base_url.join(CHAT), headers=h, json=BODY)).status_code == 401
    assert secret not in caplog.text and "private-input" not in caplog.text
    assert (await c.delete(b, headers=auth)).status_code == 204
    assert (await c.get(c.base_url.join(LIST), headers=sibling)).status_code == 401


async def test_expiry_scopes_and_grant_removal(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    c = client
    auth, org, a, _, ids = await setup(c)
    key, h = await issue(
        c, auth, a, {"scopes": ["models:read"], "expires_at": "2099-01-01T00:00:00Z"}
    )
    assert (await c.post(c.base_url.join(CHAT), headers=h, json=BODY)).status_code == 403
    assert (await c.get(c.base_url.join(LIST), headers=h)).status_code == 200
    async with app.state.engine.begin() as db:
        await run(db, "UPDATE gateway_api_keys SET expires_at=now() WHERE id=:id", id=key["id"])
    assert (await c.get(c.base_url.join(LIST), headers=h)).status_code == 401
    assert (await c.post(c.base_url.join(CHAT), headers=h, json=BODY)).status_code == 401
    reasons = [
        json.loads(rec.getMessage())["reason"]
        for rec in caplog.records
        if rec.name == "uvicorn.error" and json.loads(rec.getMessage()).get("status") == 401
    ]
    assert reasons == ["expired", "expired"] and key["secret"] not in caplog.text
    assert (await c.get(a + "/keys", headers=auth)).json()["items"][0]["status"] == "expired"
    _, write = await issue(c, auth, a, {"scopes": ["chat:write"]})
    assert (await c.get(c.base_url.join(LIST), headers=write)).status_code == 403
    assert (await c.post(c.base_url.join(CHAT), headers=write, json=BODY)).status_code == 200
    assert (await c.put(a + "/models", headers=auth, json={"model_ids": []})).status_code == 200
    assert (await c.post(c.base_url.join(CHAT), headers=write, json=BODY)).status_code == 404
    other = await organization(c, await account(c))
    assert (await c.get(other + "/models", headers=auth)).status_code == 404
    assert (await c.put(a + "/models", headers=auth, json={"model_ids": ids})).status_code == 200
    provider = (await c.get(org + "/providers", headers=auth)).json()["items"][0]
    assert (await c.delete(org + "/providers/" + provider["id"], headers=auth)).status_code == 204
    assert (await c.post(c.base_url.join(CHAT), headers=write, json=BODY)).status_code == 404


async def test_encrypted_credentials_and_no_urls(
    client: AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    c = client
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    user = await account(c)
    auth = bearer(user)
    org = await organization(c, user)
    oid = UUID(org.split("/")[-1])
    url = org + "/providers"
    secret = secrets.token_urlsafe(32)
    body = CONFIG | {"credential": secret}
    override = await c.post(url, headers=auth, params={"url": "https://invalid.example"}, json=body)
    assert override.status_code == 422 and secret not in override.text
    for bad in (
        {"kind": "openai"},
        {"base_url": "https://invalid.example"},
        {"url": "http://localhost"},
    ):
        result = await c.post(url, headers=auth, json=body | bad)
        assert result.status_code == 422 and secret not in result.text
    created = await c.post(url, headers=auth, json=body)
    assert created.status_code == 201 and created.json()["has_credential"]
    pid = UUID(created.json()["id"])
    path = url + "/" + str(pid)
    async with app.state.engine.begin() as db:
        row = await one(db, "SELECT * FROM provider_configurations WHERE id=:pid", pid=pid)
        blob = row["envelope"]
        assert secret.encode() not in blob and secret not in str(row)
        assert app.state.security.unseal(oid, pid, blob) == secret.encode()
        for org_id, config in ((uuid4(), pid), (oid, uuid4())):
            with pytest.raises(InvalidTag):
                app.state.security.unseal(org_id, config, blob)
    bad_url = {"endpoint": "https://invalid.example"}
    assert (await c.patch(path, headers=auth | MATCH, json=bad_url)).status_code == 422
    for suffix in ("/test", "/discover"):
        assert (await c.post(path + suffix, headers=auth, json=bad_url)).status_code == 422
    patch = await c.patch(path, headers=auth | MATCH, json={"credential": secret})
    assert patch.status_code == 200
    for response in (
        created,
        patch,
        await c.get(url, headers=auth),
        await c.post(path + "/test", headers=auth, json={}),
        await c.post(path + "/discover", headers=auth, json={}),
        await c.get(org + "/audit", headers=auth),
    ):
        assert (
            response.is_success and secret not in response.text and "envelope" not in response.text
        )
        assert secret not in str(response.headers)
    async with app.state.engine.begin() as db:
        updated = await one(
            db, "SELECT envelope FROM provider_configurations WHERE id=:pid", pid=pid
        )
        assert updated["envelope"] != blob
        await run(
            db,
            "UPDATE provider_configurations SET envelope=:bad WHERE id=:pid",
            bad=blob[:-1] + bytes([blob[-1] ^ 1]),
            pid=pid,
        )
    failed = await c.post(path + "/test", headers=auth, json={})
    assert failed.status_code == 503 and secret not in failed.text and secret not in caplog.text


async def test_pinned_json_attempt(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client
    auth, org, a, _, ids = await setup(c)
    _, h = await issue(c, auth, a, {})
    for bad in (
        {"stream_options": {"include_usage": True}},
        {"stream": True, "stream_options": {"include_usage": 1}},
        {"stream": True, "stream_options": {"include_obfuscation": False}},
        {"stream": True, "stream_options": None},
        {"stream": True, "first_token_timeout_ms": 1},
        {"max_tokens": True},
        {"max_completion_tokens": None},
        {"top_p": 0},
        {"temperature": 3},
        {"messages": [{"role": "assistant", "content": "x"}]},
        {"base_url": "https://invalid.example"},
        {"json_attempt_timeout_ms": 1},
        {"max_tokens": 1, "max_completion_tokens": 1},
        {"messages": [{"role": "user", "content": "x" * 8192}]},
    ):
        error = await c.post(c.base_url.join(CHAT), json=BODY | bad, headers=h)
        assert error.status_code == 422 and error.headers["x-should-retry"] == "false"
    result = await c.post(c.base_url.join(CHAT), headers=h, json=BODY)
    assert result.json()["id"] == result.headers["x-request-id"]
    async with app.state.engine.begin() as db:
        row = await one(db, "SELECT * FROM provider_attempts WHERE id=:id", id=result.json()["id"])
        assert (
            row["timeout_ms"] == 60000 and row["output_cap"] == 512 and row["outcome"] == "success"
        )
        assert "private-input" not in str(row) and "Simulated reply" not in str(row)
    path = org + "/models/" + ids[0]
    tag = auth | {"If-Match": '"2"'}
    assert (
        await c.patch(path, headers=tag, json={"json_attempt_timeout_ms": 0})
    ).status_code == 422
    patched = await c.patch(
        path, headers=tag, json={"json_attempt_timeout_ms": 10, "first_token_timeout_ms": 77}
    )
    assert patched.status_code == 200
    assert timeout_ms(120000, 510) == 90000
    calls = []

    async def delayed(**kwargs: object) -> None:
        calls.append(kwargs["model"])
        await asyncio.sleep(1)

    monkeypatch.setattr(simulator, "generate_completion", delayed)
    expired = await c.post(c.base_url.join(CHAT), headers=h, json=BODY | {"max_tokens": 7})
    assert expired.status_code == 504 and expired.headers["x-should-retry"] == "false"
    assert calls == ["text"]
    async with app.state.engine.begin() as db:
        row = await one(
            db, "SELECT * FROM provider_attempts WHERE id=:id", id=expired.headers["x-request-id"]
        )
        assert row["timeout_ms"] == 10 and row["output_cap"] == 7 and row["outcome"] == "timeout"
    cleared = await c.patch(
        path, headers=auth | {"If-Match": '"3"'}, json={"json_attempt_timeout_ms": None}
    )
    assert cleared.json()["json_attempt_timeout_ms"] is None
    assert cleared.json()["first_token_timeout_ms"] == 77
