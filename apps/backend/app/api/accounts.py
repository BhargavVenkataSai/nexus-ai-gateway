import asyncio
from datetime import UTC, datetime
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, SecretStr, StringConstraints
from sqlalchemy.ext.asyncio import AsyncConnection

from app.auth.limits import refresh_limit, throttle
from app.auth.security import (
    ACCESS_SECONDS,
    COOKIE,
    Address,
    Input,
    Unauthorized,
    actor,
    page,
    security,
)
from app.db.queries import Row, one, run

router = APIRouter(prefix="/api/v1")
type Password = Annotated[SecretStr, Field(min_length=12, max_length=128)]
type Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class Login(Address):
    password: Password


class Registration(Login):
    name: Name


class Challenge(Input):
    token: SecretStr = Field(min_length=32, max_length=128)


class PasswordChallenge(Challenge):
    password: Password


def clear(response: Response) -> None:
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="strict")


async def deliver(r: Request, body: Address) -> None:
    sec = security(r)
    email = body.canonical
    registration = isinstance(body, Registration)
    purpose = "verify" if registration else "reset"
    await throttle(r, "register" if registration else "forgot", email)
    password_hash = name = None
    if isinstance(body, Registration):
        password_hash = await sec.password_hash(body.password.get_secret_value())
        name = body.name
    raw = token_urlsafe(32)
    async with r.app.state.engine.begin() as db:
        if registration:
            await run(
                db,
                """INSERT INTO users(email_canonical,name,password_hash)
                VALUES(:email,:name,:pwd) ON CONFLICT DO NOTHING""",
                email=email,
                name=name,
                pwd=password_hash,
            )
        user = await one(
            db,
            """SELECT id,verified_at FROM users WHERE email_canonical=:email
            AND disabled_at IS NULL FOR UPDATE""",
            email=email,
        )
        if not user or (user["verified_at"] is None) != registration:
            return
        await run(
            db,
            """INSERT INTO action_tokens(user_id,email_canonical,purpose,digest,
            expires_at,pending_hash,pending_name)
            VALUES(:uid,:email,:purpose,:d,now()+interval '30 minutes',:pwd,:name)""",
            uid=user["id"],
            email=email,
            purpose=purpose,
            d=sec.digest(purpose, raw),
            pwd=password_hash,
            name=name,
        )
    await asyncio.to_thread(sec.inbox.deliver, email, purpose, raw)


@router.post("/auth/register", status_code=202)
async def register(r: Request, body: Registration) -> Row:
    await deliver(r, body)
    return {"status": "accepted"}


@router.post("/auth/password/forgot", status_code=202)
async def forgot(r: Request, body: Address) -> Row:
    await deliver(r, body)
    return {"status": "accepted"}


async def redeem(r: Request, body: PasswordChallenge, purpose: Literal["verify", "reset"]) -> None:
    sec = security(r)
    digest = sec.digest(purpose, body.token.get_secret_value())
    await throttle(r, purpose, digest)
    password = body.password.get_secret_value()
    # Keep Argon2 work outside the transaction. Recheck the exact hash under lock below.
    if purpose == "verify":
        async with r.app.state.engine.connect() as db:
            pending = await one(
                db,
                """SELECT pending_hash FROM action_tokens WHERE digest=:d AND purpose='verify'
                AND used_at IS NULL AND expires_at>clock_timestamp()""",
                d=digest,
            )
        pwd = pending.get("pending_hash")
        if not await sec.matches(password, pwd or sec.dummy) or not pwd:
            raise HTTPException(400)
    else:
        pwd = await sec.password_hash(password)
    async with r.app.state.engine.begin() as db:
        user = await one(
            db,
            """SELECT u.id,u.verified_at
            FROM users u JOIN action_tokens t ON t.user_id=u.id
            WHERE u.email_canonical=t.email_canonical AND u.disabled_at IS NULL
            AND t.digest=:d AND t.purpose=:p FOR UPDATE OF u""",
            d=digest,
            p=purpose,
        )
        if not user or (user["verified_at"] is None) != (purpose == "verify"):
            raise HTTPException(400)
        uid = user["id"]
        token = await one(
            db,
            """SELECT pending_hash,pending_name FROM action_tokens
            WHERE digest=:d AND user_id=:uid AND purpose=:purpose
            AND used_at IS NULL AND expires_at>clock_timestamp() FOR UPDATE""",
            d=digest,
            uid=uid,
            purpose=purpose,
        )
        if not token or (purpose == "verify" and token["pending_hash"] != pwd):
            raise HTTPException(400)
        await run(
            db,
            """UPDATE action_tokens SET used_at=now(),pending_hash=NULL,pending_name=NULL
            WHERE user_id=:uid AND used_at IS NULL""",
            uid=uid,
        )
        if purpose == "reset":
            await run(
                db,
                """UPDATE users SET password_hash=:pwd, session_version=session_version+1
                WHERE id=:uid""",
                uid=uid,
                pwd=pwd,
            )
            await run(
                db,
                """WITH closed AS (UPDATE user_sessions SET revoked_at=now()
                WHERE user_id=:uid AND revoked_at IS NULL RETURNING id)
                INSERT INTO session_events(family_id,event,request_id)
                SELECT id,'password_reset',:rid FROM closed""",
                uid=uid,
                rid=r.state.request_id,
            )
        else:
            await run(
                db,
                """UPDATE users SET verified_at=now(),password_hash=:pwd,name=:name
                WHERE id=:uid""",
                uid=uid,
                pwd=pwd,
                name=token["pending_name"],
            )


@router.post("/auth/verify", status_code=204)
async def verify(r: Request, body: PasswordChallenge) -> None:
    await redeem(r, body, "verify")


@router.post("/auth/password/reset", status_code=204)
async def reset(r: Request, body: PasswordChallenge, response: Response) -> None:
    await redeem(r, body, "reset")
    clear(response)


async def event(db: AsyncConnection, r: Request, sid: UUID, action: str) -> None:
    await run(
        db,
        """INSERT INTO session_events(family_id,event,request_id)
        VALUES(:sid,:action,:rid)""",
        sid=sid,
        action=action,
        rid=r.state.request_id,
    )


async def revoke(db: AsyncConnection, r: Request, sid: UUID, reason: str) -> None:
    await run(db, "UPDATE user_sessions SET revoked_at=now() WHERE id=:sid", sid=sid)
    await run(
        db,
        """UPDATE refresh_tokens SET revoked_at=now() WHERE family_id=:sid
        AND consumed_at IS NULL""",
        sid=sid,
    )
    await event(db, r, sid, reason)


async def successor(
    db: AsyncConnection, r: Request, family: Row, previous: UUID | None = None
) -> str:
    raw = token_urlsafe(32)
    await run(
        db,
        """INSERT INTO refresh_tokens(family_id,digest,expires_at,predecessor_id)
        VALUES(:sid,:d,:expiry,:previous)""",
        sid=family["id"],
        expiry=family["expires_at"],
        d=security(r).digest("refresh", raw),
        previous=previous,
    )
    await event(db, r, family["id"], "rotate" if previous else "login")
    return raw


def issue(r: Request, response: Response, user: Row, family: Row, raw: str) -> Row:
    remaining = int((family["expires_at"] - datetime.now(UTC)).total_seconds())
    response.set_cookie(
        COOKIE, raw, secure=True, httponly=True, samesite="strict", max_age=remaining
    )
    return {
        "access_token": security(r).access(user, family["id"]),
        "expires_in": ACCESS_SECONDS,
        "user": {key: user[key] for key in ("id", "name", "email")},
    }


@router.post("/auth/login")
async def login(r: Request, body: Login, response: Response) -> Row:
    sec = security(r)
    await throttle(r, "login", body.canonical)
    async with r.app.state.engine.connect() as db:
        lookup = await one(
            db, "SELECT password_hash FROM users WHERE email_canonical=:email", email=body.canonical
        )
    stored = lookup.get("password_hash", sec.dummy)
    if not await sec.matches(body.password.get_secret_value(), stored):
        raise HTTPException(401)
    async with r.app.state.engine.begin() as db:
        user = await one(
            db,
            """SELECT id,name,email_canonical AS email,session_version FROM users
            WHERE email_canonical=:email AND password_hash=:pwd AND verified_at IS NOT NULL
            AND disabled_at IS NULL FOR UPDATE""",
            email=body.canonical,
            pwd=stored,
        )
        if not user:
            raise HTTPException(401)
        family = await one(
            db,
            """INSERT INTO user_sessions(user_id,session_version,expires_at)
            VALUES(:uid,:ver,now()+interval '14 days') RETURNING id,expires_at""",
            uid=user["id"],
            ver=user["session_version"],
        )
        raw = await successor(db, r, family)
    return issue(r, response, user, family, raw)


def cookie(r: Request) -> str:
    return security(r).digest("refresh", r.cookies.get(COOKIE, ""))


@router.post("/auth/refresh")
async def refresh(r: Request, response: Response, body: Input) -> Row:
    digest = cookie(r)
    await refresh_limit(r, digest)
    async with r.app.state.engine.begin() as db:
        user = await one(
            db,
            """SELECT u.id,u.name,u.email_canonical AS email,u.session_version,
            s.id AS sid FROM users u JOIN user_sessions s ON u.id=s.user_id
            JOIN refresh_tokens t ON t.family_id=s.id WHERE t.digest=:d
            AND u.disabled_at IS NULL AND u.verified_at IS NOT NULL FOR UPDATE OF u""",
            d=digest,
        )
        if not user:
            raise HTTPException(401)
        sid = user["sid"]
        family = await one(
            db,
            """SELECT id,expires_at,revoked_at,expires_at<=clock_timestamp() AS expired
            FROM user_sessions WHERE id=:sid AND session_version=:ver
            FOR UPDATE""",
            sid=sid,
            ver=user["session_version"],
        )
        token = await one(
            db,
            """SELECT id,consumed_at FROM refresh_tokens WHERE family_id=:sid
            AND digest=:d AND revoked_at IS NULL AND expires_at>clock_timestamp()
            FOR UPDATE""",
            sid=sid,
            d=digest,
        )
        if family and family["revoked_at"] is not None:
            raise Unauthorized("revoked_session")
        if family and family["expired"]:
            raise Unauthorized("expired")
        if not family or not token:
            raise HTTPException(401)
        if token["consumed_at"]:
            await revoke(db, r, sid, "reuse")
        else:
            await run(
                db, "UPDATE refresh_tokens SET consumed_at=now() WHERE id=:id", id=token["id"]
            )
            await run(db, "UPDATE user_sessions SET last_refreshed_at=now() WHERE id=:sid", sid=sid)
            raw = await successor(db, r, family, token["id"])
    # Raising inside the transaction would roll back replay invalidation.
    if token["consumed_at"]:
        raise Unauthorized("revoked_session")
    return issue(r, response, user, family, raw)


@router.post("/auth/logout", status_code=204)
async def logout(r: Request, response: Response, body: Input) -> None:
    async with r.app.state.engine.begin() as db:
        family = await one(
            db,
            """SELECT s.id FROM user_sessions s JOIN refresh_tokens t
            ON s.id=t.family_id WHERE t.digest=:d AND s.revoked_at IS NULL
            FOR UPDATE OF s""",
            d=cookie(r),
        )
        if family:
            await revoke(db, r, family["id"], "logout")
    clear(response)


@router.get("/me")
async def profile(r: Request) -> Row:
    async with r.app.state.engine.begin() as db:
        user = await actor(r, db)
        del user["sid"]
        return user


@router.get("/me/sessions")
async def sessions(r: Request) -> Row:
    async with r.app.state.engine.begin() as db:
        user = await actor(r, db)
        return await page(
            r,
            db,
            f"sessions:{user['id']}",
            """SELECT id,created_at,
            last_refreshed_at,expires_at,id=:sid AS is_current FROM user_sessions
            WHERE user_id=:uid AND revoked_at IS NULL AND expires_at>now()""",
            uid=user["id"],
            sid=user["sid"],
        )


@router.delete("/me/sessions/{session_id}", status_code=204)
async def remove_session(r: Request, session_id: UUID, response: Response) -> None:
    async with r.app.state.engine.begin() as db:
        user = await actor(r, db, exclusive=True)
        if not await one(
            db,
            """SELECT id FROM user_sessions WHERE user_id=:uid
            AND id=:id AND revoked_at IS NULL AND expires_at>now() FOR UPDATE""",
            uid=user["id"],
            id=session_id,
        ):
            raise HTTPException(404)
        await revoke(db, r, session_id, "revoked")
    if user["sid"] == session_id:
        clear(response)
