"""Shared simulator health. Only admission leases a probe, never ranking."""

from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from redis.exceptions import RedisError

from app.db.queries import Row

SCRIPT = """
local k = KEYS[1]
local op, token, result = ARGV[1], ARGV[2], ARGV[3]
local t = redis.call('TIME')
local now = tonumber(t[1])*1000 + math.floor(tonumber(t[2])/1000)
local state = redis.call('HMGET', k, 'epoch', 'until', 'failures', 'ms', 'sample', 'failed_at')
local epoch = state[1] or ''
local gate = tonumber(state[2]) or 0
local failures = tonumber(state[3]) or 0
local latency = tonumber(state[4]) or 0
if now - (tonumber(state[5]) or 0) > 300000 then latency = 0 end
if op == 'peek' then
    return {gate > now and -1 or (gate > 0 and 1 or 0), latency,
        now - (tonumber(state[6]) or 0) < 30000 and 1 or 0}
end
if op == 'admit' then
    if gate > now then return false end
    if gate > 0 or epoch == '' then
        epoch = token
        redis.call('HSET', k, 'epoch', epoch)
        if gate > 0 then redis.call('HSET', k, 'until', now + tonumber(ARGV[4])) end
    end
    redis.call('EXPIRE', k, 1800)
    return epoch
end
if epoch ~= token or (gate > 0 and gate <= now) then return 0 end
if result == 'success' then
    redis.call('HDEL', k, 'failed_at')
    local sample = tonumber(ARGV[4])
    if latency > 0 then sample = math.floor((latency*3 + sample)/4) end
    redis.call('HSET', k, 'failures', 0, 'until', 0, 'ms', sample, 'sample', now)
    if gate > 0 then redis.call('HSET', k, 'epoch', ARGV[5]) end
elseif result == 'failure' or result == 'penalty' then
    redis.call('HSET', k, 'failed_at', now)
    if result == 'penalty' then
        if gate > 0 then redis.call('HSET', k, 'until', now, 'epoch', ARGV[5]) end
        return 1
    end
    failures = failures + 1
    redis.call('HSET', k, 'failures', failures)
    if gate > 0 or failures >= 5 then
        redis.call('HSET', k, 'until', now + 30000, 'epoch', ARGV[5])
    end
elseif gate > 0 then
    redis.call('HSET', k, 'until', now, 'epoch', ARGV[5])
end
return 1
"""

RETRY = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], 60) end
return n <= 30 and 1 or 0
"""


async def evaluate(cache: Any, script: str, key: str, *args: object) -> Any:
    try:
        return await cache.eval(script, 1, key, *args)
    except (RedisError, OSError, TimeoutError):
        raise HTTPException(503) from None


def health_key(model: Row) -> str:
    return f"health:{model['org_id']}:{model['provider_id']}:{model['id']}"


async def snapshot(cache: Any, model: Row) -> bool:
    state, ms, penalized = await evaluate(cache, SCRIPT, health_key(model), "peek")
    model.update(probe=state == 1, latency=ms, penalized=bool(penalized))
    return bool(state >= 0)


async def acquire(cache: Any, model: Row, lease_ms: int) -> bytes | None:
    token: bytes | None = await evaluate(
        cache, SCRIPT, health_key(model), "admit", uuid4().hex, "", lease_ms
    )
    return token


async def report(cache: Any, model: Row, token: bytes, result: str, ms: int) -> None:
    await evaluate(cache, SCRIPT, health_key(model), "report", token, result, ms, uuid4().hex)


async def retry_allowed(cache: Any, model: Row) -> bool:
    return bool(await evaluate(cache, RETRY, f"retry:{model['org_id']}:{model['provider_id']}"))
