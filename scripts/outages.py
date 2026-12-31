"""Use real HTTPS and disposable accounts. Keep every credential in memory."""

import base64
import hmac
import json
import secrets
import time
from http.cookies import SimpleCookie
from urllib.error import HTTPError
from urllib.request import Request
from uuid import uuid4

COOKIE = "__Host-nexus-refresh"


def expired_copy(token, test_secret):
    # Sign a fixture with a real ten-minute lifetime already in the past.
    header, payload, _ = token.split(".")
    claims = json.loads(base64.urlsafe_b64decode(payload + "=="))
    now = int(time.time())
    claims.update(iat=now - 601, exp=now - 1)

    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

    unsigned = header + "." + encode(json.dumps(claims).encode())
    signature = hmac.digest(bytes.fromhex(test_secret), unsigned.encode(), "sha256")
    return unsigned + "." + encode(signature)


class Browser:
    def __init__(self, client, origin):
        self.client, self.origin = client, origin
        self.cookie = self.token = ""
        self.creds = {
            "email": uuid4().hex + "@example.org",
            "password": secrets.token_urlsafe(24),
        }

    def call(self, method, path, expected, data=None, headers=None):
        fields = {
            "Origin": self.origin,
            "Content-Type": "application/json",
            "X-Nexus-CSRF": "1",
            "Cookie": COOKIE + "=" + self.cookie,
        }
        if self.token:
            fields["Authorization"] = "Bearer " + self.token
        req = Request(
            self.origin + "/api/v1/" + path,
            method=method,
            headers=fields | (headers or {}),
            data=json.dumps(data or {}).encode()
            if method in ("POST", "PUT", "PATCH")
            else None,
        )
        try:
            response = self.client.open(req, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            if response.status != expected:
                raise RuntimeError(
                    f"{method} {path} returned {response.status}, expected {expected}"
                )
            route = "/".join(
                ":id" if len(part) == 36 else part for part in path.split("/")
            )
            print(method, route, response.status, flush=True)
            if response.headers.get("Set-Cookie"):
                self.cookie = SimpleCookie(response.headers["Set-Cookie"])[COOKIE].value
            body = json.loads(response.read() or b"{}")
            if "access_token" in body:
                self.token = body["access_token"]
            return body

    def link(self, compose, purpose):
        url = compose(
            "exec",
            "-T",
            "backend",
            "python",
            "-m",
            "app.auth.inbox",
            self.creds["email"],
            purpose,
            capture=True,
        )
        assert url.startswith(self.origin + "/#" + purpose + "=")
        return {"token": url.split("=", 1)[1]}

    def account(self, compose):
        self.call("POST", "auth/register", 202, self.creds | {"name": "Test"})
        proof = self.link(compose, "verify") | {"password": self.creds["password"]}
        self.call("POST", "auth/verify", 204, proof)
        return self.call("POST", "auth/login", 200, self.creds)["user"]["id"]


def exercise(client, origin, compose, expect, test_secret, sdk_checks):
    owner, member = Browser(client, origin), Browser(client, origin)
    owner.account(compose)
    member_id = member.account(compose)
    org = (
        "organizations/"
        + owner.call(
            "POST", "organizations", 201, {"name": "Check", "slug": "outage-check"}
        )["id"]
    )
    project = (
        org
        + "/projects/"
        + owner.call(
            "POST", org + "/projects", 201, {"name": "Simulator", "slug": "simulator"}
        )["id"]
    )
    provider = (
        org
        + "/providers/"
        + owner.call(
            "POST",
            org + "/providers",
            201,
            {"kind": "simulator", "slug": "sdk", "label": "Simulator", "enabled": True},
        )["id"]
    )
    models = owner.call("POST", provider + "/discover", 200)["items"]
    for model in models:
        owner.call(
            "PATCH",
            org + "/models/" + model["id"],
            200,
            {"enabled": True},
            {"If-Match": '"1"'},
        )
    owner.call(
        "PUT", project + "/models", 200, {"model_ids": [m["id"] for m in models]}
    )
    keys = project + "/keys"
    key = owner.call(
        "POST",
        keys,
        201,
        {
            "label": "SDK",
            "scopes": ["models:read", "chat:write"],
            "model_ids": [models[0]["id"]],
        },
    )
    sdk_checks(key["secret"])
    metadata = owner.call("GET", keys, 200)["items"][0]
    assert metadata["attempts"] == 14 and "secret" not in metadata
    expected = "13|1|0"
    for _ in range(10):
        counts = compose(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            "nexus_migrate",
            "-d",
            "nexus",
            "-Atc",
            "SELECT count(*) FILTER (WHERE outcome='success'), "
            "count(*) FILTER (WHERE outcome='cancelled' AND streaming), "
            "count(*) FILTER (WHERE outcome='started') FROM provider_attempts a "
            "JOIN gateway_api_keys k ON a.key_id=k.id WHERE k.label='SDK'",
            capture=True,
        )
        if counts == expected:
            break
        time.sleep(0.2)
    assert counts == expected, counts
    print("SDK attempts: 13 success, 1 disconnected, 0 started", flush=True)

    def denied(expected):
        request = Request(
            origin + "/v1/chat/completions",
            headers={
                "Authorization": "Bearer " + key["secret"],
                "Content-Type": "application/json",
            },
            data=json.dumps(
                {"model": "sdk/text", "messages": [{"role": "user", "content": "test"}]}
            ).encode(),
        )
        try:
            with client.open(request, timeout=10):
                raise AssertionError("Unexpected simulator dispatch")
        except HTTPError as exc:
            with exc:
                assert exc.code == expected and exc.headers["x-should-retry"] == "false"

    invite = org + "/invitations"
    owner.call(
        "POST", invite, 201, {"role": "developer", "email": member.creds["email"]}
    )
    member.call("POST", "invitations/accept", 201, member.link(compose, "invite"))
    target = {"role": "viewer", "email": "next@example.org"}
    pending = owner.call("POST", invite, 201, target)["id"]
    sessions = "me/sessions"
    old_id = owner.call("GET", sessions, 200)["items"][0]["id"]
    old = Browser(client, origin)
    old.cookie, old.token = owner.cookie, owner.token
    owner.call("POST", "auth/login", 200, owner.creds)
    member.call("POST", "auth/password/forgot", 202, {"email": member.creds["email"]})
    reset = member.link(compose, "reset") | {"password": secrets.token_urlsafe(24)}
    previous = owner.cookie
    owner.token = expired_copy(owner.token, test_secret)

    compose("stop", "redis")
    expect(200, 503)
    owner.call("GET", sessions, 401)
    owner.call("POST", "auth/refresh", 403, headers={"Origin": "https://example.org"})
    owner.call("POST", "auth/refresh", 403, headers={"X-Nexus-CSRF": ""})
    owner.call("POST", "auth/refresh", 200)
    assert owner.cookie and previous != owner.cookie
    print("Expired access rejected, PostgreSQL refresh rotated the cookie", flush=True)
    denied(503)
    sdk_checks(key["secret"], True)
    owner.call("DELETE", keys + "/" + key["id"], 204)
    denied(401)
    print("Redis down: chat 503, key revocation 204, revoked key 401", flush=True)
    assert len(owner.call("GET", sessions, 200)["items"]) == 2
    owner.call("POST", "auth/login", 503, owner.creds)
    owner.call("POST", "auth/register", 503, owner.creds | {"name": "Test"})
    owner.call("POST", "auth/password/forgot", 503, {"email": owner.creds["email"]})
    member.call("POST", "auth/password/reset", 503, reset)
    owner.call("POST", invite, 503, target)
    owner.call("DELETE", sessions + "/" + old_id, 204)
    old.call("GET", sessions, 401)
    old.call("POST", "auth/refresh", 401)
    assert len(owner.call("GET", sessions, 200)["items"]) == 1
    owner.call("DELETE", invite + "/" + pending, 204)
    assert owner.call("GET", invite, 200)["items"][0]["state"] == "revoked"
    owner.call("DELETE", org + "/members/" + member_id, 204)
    member.call("GET", org, 404)
    before_logout = member.cookie
    member.call("POST", "auth/logout", 204)
    assert not member.cookie
    member.call("GET", sessions, 401)
    member.call(
        "POST", "auth/refresh", 401, headers={"Cookie": COOKIE + "=" + before_logout}
    )
    compose("start", "redis")
    expect(200, 200)
    denied(401)
    assert len(owner.call("GET", sessions, 200)["items"]) == 1
    assert owner.call("GET", invite, 200)["items"][0]["state"] == "revoked"
    member.call("GET", org, 401)
    member.call("POST", "auth/login", 200, member.creds)
    member.call("GET", org, 404)
    member.call("POST", "auth/password/reset", 204, reset)
    member.call("GET", sessions, 401)
    print(
        "Redis outage passed: expired JWT, rotation, revocations, logout, admission denial",
        flush=True,
    )

    compose("stop", "postgres")
    expect(503, 503)
    assert "access_token" not in owner.call("POST", "auth/refresh", 503)
    owner.call("POST", "auth/logout", 503)
    assert not owner.cookie
    compose("start", "postgres")
    expect(200, 200)
    owner.call("GET", sessions, 200)
    print(
        "PostgreSQL outage passed: no issuance, logout 503, cookie cleared", flush=True
    )
