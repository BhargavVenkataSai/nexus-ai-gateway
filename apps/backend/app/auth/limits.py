import asyncio

from fastapi import HTTPException, Request
from redis.exceptions import RedisError

from app.auth.security import security
from app.db.queries import one, run


def address(r: Request) -> str:
    return r.headers.get("X-Nexus-Client-IP", "unknown")


def limited(limit: int, seconds: int) -> HTTPException:
    return HTTPException(
        429,
        headers={
            "Retry-After": str(seconds),
            "X-RateLimit-Limit": str(limit),
            "X-RateLimit-Remaining": "0",
            "X-RateLimit-Reset": str(seconds),
        },
    )


# Phase 2 uses fixed minute windows. TTL is set atomically with the first increment.
WINDOW = """
local n = redis.call('INCR',KEYS[1])
if n == 1 then redis.call('EXPIRE',KEYS[1],60) end
return {n,math.max(1,redis.call('TTL',KEYS[1]))}
"""


async def throttle(r: Request, action: str, subject: str) -> None:
    for scope, value, limit in (("ip", address(r), 60), ("subject", subject, 10)):
        key = security(r).digest(action + ":" + scope, value)
        try:
            async with asyncio.timeout(2):
                count, wait = await r.app.state.cache.eval(WINDOW, 1, "auth:" + key)
        except (RedisError, OSError):
            raise HTTPException(503) from None
        if count > limit:
            raise limited(limit, wait)


async def counter(r: Request, scope: str, value: str, limit: int) -> None:
    async with r.app.state.engine.begin() as db:
        await run(
            db,
            """DELETE FROM refresh_rate_limits WHERE ctid IN
            (SELECT ctid FROM refresh_rate_limits WHERE window_start < now()-interval '2 minutes'
            LIMIT 100 FOR UPDATE SKIP LOCKED)""",
        )
        result = await one(
            db,
            """INSERT INTO refresh_rate_limits VALUES
            (:scope,:key,date_trunc('minute',now()),1)
            ON CONFLICT(scope,subject_digest,window_start) DO UPDATE
            SET attempts=refresh_rate_limits.attempts+1
            RETURNING attempts,60-floor(extract(second FROM now())) AS wait""",
            scope=scope,
            key=security(r).digest(scope, value),
        )
    if result["attempts"] > limit:
        raise limited(limit, int(result["wait"]))


async def refresh_limit(r: Request, digest: str) -> None:
    await counter(r, "ip", address(r), 120)
    async with r.app.state.engine.connect() as db:
        family = await one(db, "SELECT family_id FROM refresh_tokens WHERE digest=:d", d=digest)
    if family:
        await counter(r, "family", str(family["family_id"]), 20)
