import asyncio
import hmac
import os
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, EmailStr, SecretStr
from sqlalchemy.ext.asyncio import AsyncConnection

from app.auth.inbox import LocalInbox
from app.db.queries import Row, one

COOKIE = "__Host-nexus-refresh"
ISSUER = "nexus"
AUDIENCE = "nexus-console"
ACCESS_SECONDS = 600


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Address(Input):
    email: EmailStr

    @property
    def canonical(self) -> str:
        return self.email.lower()


class Unauthorized(HTTPException):
    def __init__(
        self, reason: Literal["expired", "not_yet_valid", "revoked_session", "invalid"]
    ) -> None:
        self.reason = reason
        super().__init__(401)


class Security:
    def __init__(self) -> None:
        self.origin = f"https://localhost:{int(os.environ['NEXUS_PORT'])}"
        self.inbox = LocalInbox(self.origin)
        self.key = bytes.fromhex(os.environ["JWT_SECRET"])
        self.pepper = bytes.fromhex(os.environ["IDENTITY_SECRET"])
        self.gateway_key = bytes.fromhex(os.environ["GATEWAY_KEY_SECRET"])
        encryption = bytes.fromhex(os.environ["PROVIDER_ENCRYPTION_KEY"])
        keys = {self.key, self.pepper, self.gateway_key, encryption}
        if len(keys) != 4 or any(len(k) != 32 for k in keys):
            raise RuntimeError("Independent 256-bit secrets required")
        self.cipher = AESGCM(encryption)
        self.hasher = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1)
        self.workers = asyncio.Semaphore(2)
        self.dummy = self.hasher.hash(os.urandom(32))

    async def password_hash(self, password: str) -> str:
        async with self.workers:
            return await asyncio.to_thread(self.hasher.hash, password)

    async def matches(self, password: str, stored: str) -> bool:
        async with self.workers:
            try:
                return await asyncio.to_thread(self.hasher.verify, stored, password)
            except VerifyMismatchError:
                return False

    def digest(self, purpose: str, value: str) -> str:
        return hmac.digest(self.pepper, f"{purpose}:{value}".encode(), "sha256").hex()

    def gateway_digest(self, value: str) -> bytes:
        return hmac.digest(self.gateway_key, value.encode(), "sha256")

    def seal(self, oid: UUID, pid: UUID, credential: SecretStr) -> bytes:
        nonce = os.urandom(12)
        aad = b"provider:v1" + oid.bytes + pid.bytes
        return nonce + self.cipher.encrypt(nonce, credential.get_secret_value().encode(), aad)

    def unseal(self, oid: UUID, pid: UUID, envelope: bytes) -> bytes:
        aad = b"provider:v1" + oid.bytes + pid.bytes
        return self.cipher.decrypt(envelope[:12], envelope[12:], aad)

    def access(self, user: Row, sid: UUID) -> str:
        now = datetime.now(UTC)
        return jwt.encode(
            dict(
                sub=str(user["id"]),
                sid=str(sid),
                ver=user["session_version"],
                purpose="access",
                jti=str(uuid4()),
                iss=ISSUER,
                aud=AUDIENCE,
                iat=now,
                exp=now + timedelta(seconds=ACCESS_SECONDS),
            ),
            self.key,
            algorithm="HS256",
        )

    def claims(self, authorization: str) -> Row:
        scheme, _, token = authorization.partition(" ")
        try:
            if scheme.lower() != "bearer":
                raise ValueError
            data = jwt.decode(
                token,
                self.key,
                algorithms=["HS256"],
                issuer=ISSUER,
                audience=AUDIENCE,
                options={
                    "require": ["sub", "sid", "ver", "iat", "exp", "jti", "purpose"],
                    "strict_aud": True,
                },
            )
            if data["purpose"] != "access" or data["exp"] - data["iat"] != ACCESS_SECONDS:
                raise ValueError
            return dict(uid=UUID(data["sub"]), sid=UUID(data["sid"]), ver=int(data["ver"]))
        except jwt.ExpiredSignatureError:
            raise Unauthorized("expired") from None
        except jwt.ImmatureSignatureError:
            raise Unauthorized("not_yet_valid") from None
        except (jwt.InvalidTokenError, ValueError, TypeError, AttributeError):
            raise Unauthorized("invalid") from None


def security(r: Request) -> Security:
    sec: Security = r.app.state.security
    return sec


async def actor(r: Request, db: AsyncConnection, exclusive: bool = False) -> Row:
    claims = security(r).claims(r.headers.get("authorization", ""))
    user = await one(
        db,
        """SELECT id,name,email_canonical AS email FROM users
        WHERE id=:uid AND verified_at IS NOT NULL AND disabled_at IS NULL
        AND session_version=:ver """
        + ("FOR UPDATE" if exclusive else "FOR SHARE"),
        **claims,
    )
    family = await one(
        db,
        """SELECT revoked_at, expires_at<=clock_timestamp() AS expired FROM user_sessions
        WHERE user_id=:uid AND id=:sid AND session_version=:ver FOR SHARE""",
        **claims,
    )
    if family and family["revoked_at"] is not None:
        raise Unauthorized("revoked_session")
    if family and family["expired"]:
        raise Unauthorized("expired")
    if not user or not family:
        raise Unauthorized("invalid")
    return user | {"sid": claims["sid"]}


async def page(
    r: Request, db: AsyncConnection, scope: str, query: str, sort: str = "created_at", **params: Any
) -> Row:
    # Only static server query fragments enter the SQL. Bind every client value.
    cursor = r.query_params.get("cursor")
    key = security(r).digest("cursor", scope)
    try:
        limit = int(r.query_params.get("limit", "25"))
        if not 1 <= limit <= 100 or set(r.query_params) - {"limit", "cursor"}:
            raise ValueError
        after = ""
        if cursor is not None:
            data = jwt.decode(cursor, key, algorithms=["HS256"])
            params.update(ts=datetime.fromisoformat(data["ts"]), last=UUID(data["last"]))
            after = f"WHERE ({sort},id)<(:ts,:last)"
    except (ValueError, jwt.InvalidTokenError, KeyError):
        raise HTTPException(422) from None
    from sqlalchemy import text

    result = await db.execute(
        text(f"""SELECT * FROM ({query}) items {after}
        ORDER BY {sort} DESC,id DESC LIMIT :take"""),
        params | {"take": limit + 1},
    )
    rows = [dict(item) for item in result.mappings()]
    following = None
    if len(rows) > limit:
        rows.pop()
        last = rows[-1]
        following = jwt.encode(
            {"ts": last[sort].isoformat(), "last": str(last["id"])}, key, algorithm="HS256"
        )
    return dict(items=rows, next_cursor=following)
