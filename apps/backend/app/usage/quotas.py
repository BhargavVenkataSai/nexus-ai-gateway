"""Redis admission and generation-fenced absolute token reconciliation."""

import json
from typing import Any

from fastapi import HTTPException
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.db.queries import Row

# One unit is 60000 ticks. A rate of N per minute adds exactly N ticks per ms.
CLOCK = """
local stamp = redis.call('TIME')
local now = stamp[1]*1000 + math.floor(stamp[2]/1000)
"""

BUCKETS = """
local function read(i)
    local spec = cjson.decode(ARGV[i+2])
    local old = redis.call('HMGET', KEYS[i], 'balance', 'stamp', 'version')
    local cap = spec.capacity*60000
    local stamp = math.max(now, tonumber(old[2]) or now)
    local ticks = tonumber(old[1]) or cap
    local elapsed = stamp - (tonumber(old[2]) or stamp)
    local gain = math.min(elapsed, math.ceil((cap-ticks)/spec.per_minute))*spec.per_minute
    return {cap=cap, balance=math.min(cap,ticks+gain), rate=spec.per_minute,
        stamp=stamp, version=old[3], generation=spec.generation, dim=spec.dimension}
end
local function save(i,b)
    redis.call('HSET', KEYS[i], 'balance', b.balance, 'stamp', b.stamp, 'version', b.generation)
    redis.call('PEXPIRE', KEYS[i], 86400000+math.ceil((b.cap-b.balance)/b.rate))
end
"""

ADMIT = (
    CLOCK
    + BUCKETS
    + """
local units = tonumber(ARGV[1])
local receipt = KEYS[1]
if redis.call('EXISTS',receipt)==1 then return {-2} end
local longest = 0
local result = {1}
local group = {}
for i=2,#KEYS do
    local b=read(i)
    local charge = (b.dim=='rpm' and 1 or units)*60000
    if charge>b.cap then return {-1} end
    if charge>b.balance then
        local wait=math.ceil((charge-b.balance)/b.rate)
        if wait>longest then
            longest=wait
            result={0,b.cap/60000,math.max(0,math.floor(b.balance/60000)),
                math.ceil(wait/1000),math.ceil((b.cap-b.balance)/b.rate/1000)}
        end
    end
    b.balance=b.balance-charge
    group[i]=b
end
if longest>0 then return result end
for i=2,#KEYS do
    save(i,group[i])
    if group[i].dim=='tpm' then
        redis.call('HSET', receipt, KEYS[i], group[i].generation)
    end
end
redis.call('HSET',receipt,'revision',0,'charged',units)
redis.call('EXPIRE',receipt,86400)
return result
"""
)

APPLY = (
    CLOCK
    + BUCKETS
    + """
local receipt=KEYS[1]
local target, revision=tonumber(ARGV[1]),tonumber(ARGV[2])
local seen=redis.call('HGET',receipt,'revision')
if not seen then return -1 end
if tonumber(seen)>=revision then return 0 end
local delta=(tonumber(redis.call('HGET',receipt,'charged'))-target)*60000
local group={}
for i=2,#KEYS do
    local b=read(i)
    if b.version~=b.generation or redis.call('HGET',receipt,KEYS[i])~=b.generation then
        return -1
    end
    b.balance=math.min(b.cap,b.balance+delta)
    group[i]=b
end
for i=2,#KEYS do save(i,group[i]) end
redis.call('HSET',receipt,'charged',target,'revision',revision)
return 1
"""
)


async def policies(db: AsyncConnection, key: Row, model: Row, first: bool) -> list[Row]:
    rows = await db.execute(
        text("""SELECT scope,target,dimension,capacity,per_minute,generation
        FROM rate_limit_policies WHERE org_id=:oid AND
        (dimension='tpm' OR :first OR scope IN ('provider','model')) AND
        ((scope='organization' AND target=:oid) OR (scope='project' AND target=:pid)
        OR (scope='key' AND target=:kid) OR (scope='provider' AND target=:provider)
        OR (scope='model' AND target=:model)) ORDER BY scope,target,dimension"""),
        key | {"first": first, "provider": model["provider_id"], "model": model["id"]},
    )
    return [dict(row) for row in rows.mappings()]


def bucket(org: object, item: Row) -> str:
    return (
        f"quota:{{{org}}}:{item['scope']}:{item['target']}:{item['dimension']}:{item['generation']}"
    )


async def script(
    cache: Any, lua: str, org: object, aid: object, items: list[Row], units: int, revision: int
) -> Any:
    keys = [f"receipt:{{{org}}}:{aid}", *(bucket(org, item) for item in items)]
    specs = [json.dumps(item, default=str) for item in items]
    try:
        return await cache.eval(lua, len(keys), *keys, units, revision, "", *specs)
    except (RedisError, OSError, TimeoutError):
        raise HTTPException(503) from None


async def debit(cache: Any, org: object, aid: object, items: list[Row], units: int) -> None:
    if not items:
        return
    result = await script(cache, ADMIT, org, aid, items, units, 0)
    if result[0] == -1:
        raise HTTPException(422)
    if result[0] == -2:
        raise HTTPException(503)
    if not result[0]:
        _, cap, remaining, wait, reset = result
        raise HTTPException(
            429,
            headers={
                "Retry-After": str(wait),
                "X-RateLimit-Limit": str(cap),
                "X-RateLimit-Remaining": str(remaining),
                "X-RateLimit-Reset": str(reset),
            },
        )
