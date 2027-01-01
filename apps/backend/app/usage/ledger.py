"""Short PostgreSQL transactions. A hold and its postings always use the original UTC month."""

import json
from datetime import date
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal, localcontext
from typing import Any

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.db.queries import Row, one, run
from app.usage import quotas

MONTH = "date_trunc('month', now() AT TIME ZONE 'UTC')::date"
PRICE = """ JOIN LATERAL (SELECT id AS price_id,input_rate,output_rate
    FROM model_prices WHERE org_id=m.org_id AND model_id=m.id AND effective_at<=now()
    ORDER BY effective_at DESC LIMIT 1) price ON true """


def cost(price: Row, prompt: int, output: int, hold: bool = False) -> Decimal:
    with localcontext() as context:
        context.prec = 50
        exact: Decimal = (prompt * price["input_rate"] + output * price["output_rate"]) / Decimal(
            1000000
        )
        return exact.quantize(
            Decimal("0.000000000001"), rounding=ROUND_CEILING if hold else ROUND_HALF_EVEN
        )


async def account(db: AsyncConnection, oid: object, pid: object) -> Row:
    return await one(
        db,
        """SELECT * FROM budgets WHERE org_id=:oid
        AND project_id IS NOT DISTINCT FROM :pid FOR UPDATE""",
        oid=oid,
        pid=pid,
    )


async def warn(db: AsyncConnection, bid: object, period: date) -> None:
    await run(
        db,
        """UPDATE budget_periods p SET warned=true FROM budgets b
        WHERE p.budget_id=b.id AND b.id=:bid AND p.month=:month AND NOT p.warned
        AND b.monthly_usd IS NOT NULL AND p.spent+p.held>=b.monthly_usd*b.warning_fraction""",
        bid=bid,
        month=period,
    )


async def reserve(
    db: AsyncConnection,
    key: Row,
    m: Row,
    aid: str,
    rid: str,
    prompt: int,
    cap: int,
    lease: int,
    first: bool,
) -> list[Row]:
    binding = dict(oid=key["oid"], pid=key["pid"], aid=aid, rid=rid, mid=m["id"])
    await one(db, "SELECT id FROM gateway_requests WHERE id=:rid FOR UPDATE", rid=rid)
    price = await one(
        db,
        f"""SELECT price.*, {MONTH} AS month FROM models m {PRICE}
        WHERE m.id=:mid AND m.org_id=:oid""",
        **binding,
    )
    if not price:
        raise HTTPException(503)
    amount = cost(price, prompt, cap, True)
    await run(
        db,
        """INSERT INTO metered_attempts
        (attempt_id,request_id,org_id,model_id,price_id,period,estimated_input,lease_until)
        VALUES(:aid,:rid,:oid,:mid,:price,:month,:prompt,
        clock_timestamp()+make_interval(secs=>:lease))""",
        **binding,
        price=price["price_id"],
        month=price["month"],
        prompt=prompt,
        lease=lease,
    )
    for target in (None, key["pid"]):
        budget = await account(db, key["oid"], target)
        params = dict(bid=budget["id"], month=price["month"], amount=amount)
        await run(
            db,
            """INSERT INTO budget_periods(budget_id,month)
                        VALUES(:bid,:month) ON CONFLICT DO NOTHING""",
            **params,
        )
        period = await one(
            db,
            """UPDATE budget_periods SET held=held+:amount
                    WHERE budget_id=:bid AND month=:month RETURNING spent+held AS exposure""",
            **params,
        )
        if (
            budget["mode"] == "hard"
            and budget["monthly_usd"] is not None
            and (period["exposure"] > budget["monthly_usd"])
        ):
            raise HTTPException(403, "budget_exceeded")
        await run(
            db,
            """INSERT INTO budget_reservations(attempt_id,budget_id,month,amount)
            VALUES(:aid,:bid,:month,:amount)""",
            aid=aid,
            **params,
        )
        await warn(db, budget["id"], price["month"])
    rules = await quotas.policies(db, key, m, first)
    tokens = [b for b in rules if b["dimension"] == "tpm"]
    await run(
        db,
        """INSERT INTO token_settlements(attempt_id,buckets,reserved,desired)
        VALUES(:aid,CAST(:b AS jsonb),CAST(:tokens AS integer),CAST(:tokens AS bigint))""",
        aid=aid,
        b=json.dumps(tokens, default=str),
        tokens=prompt + cap,
    )
    return rules


async def lock_attempt(db: AsyncConnection, aid: object) -> Row:
    parent = await one(
        db,
        """SELECT r.* FROM gateway_requests r JOIN metered_attempts m
        ON r.id=m.request_id WHERE m.attempt_id=:aid FOR UPDATE OF r""",
        aid=aid,
    )
    if not parent:
        raise HTTPException(404)
    return await one(
        db,
        """SELECT m.*,a.output_cap,r.project_id,a.outcome,
        m.lease_until<=clock_timestamp() AS expired,p.input_rate,p.output_rate
        FROM metered_attempts m JOIN gateway_requests r ON r.id=m.request_id
        LEFT JOIN provider_attempts a ON a.id=m.dispatch_id
        JOIN model_prices p ON p.id=m.price_id WHERE m.attempt_id=:aid FOR UPDATE OF m""",
        aid=aid,
    )


async def totals(db: AsyncConnection, aid: object) -> Row:
    return await one(
        db,
        """SELECT coalesce(sum(input_delta),0)::bigint AS prompt,
        coalesce(sum(output_delta),0)::bigint AS output,coalesce(sum(usd_delta),0) AS usd,
        coalesce(max(revision),0) AS revision,
        (array_agg(source ORDER BY revision DESC))[1] AS source
        FROM usage_events WHERE attempt_id=:aid""",
        aid=aid,
    )


async def post(
    db: AsyncConnection,
    m: Row,
    source: str,
    prompt: int,
    output: int,
    event: str,
    *,
    outcome: str = "cancelled",
    elapsed: int | None = None,
    actor: str = "gateway",
    reason: str = "completion",
    evidence: str | None = None,
    expected: int | None = None,
    preview: bool = False,
) -> Row:
    """Caller holds the parent and attempt locks. Use absolute counts, never refund deltas."""
    aid = m["attempt_id"]
    if min(prompt, output) < 0 or max(prompt, output) > 100000000:
        raise HTTPException(422)
    prior = await totals(db, aid)
    duplicate = await one(
        db,
        """SELECT e.*,
        (SELECT sum(input_delta) FROM usage_events WHERE attempt_id=:aid
        AND revision<=e.revision) AS prompt,
        (SELECT sum(output_delta) FROM usage_events WHERE attempt_id=:aid
        AND revision<=e.revision) AS output
        FROM usage_events e WHERE e.attempt_id=:aid AND event_key=:event""",
        aid=aid,
        event=event,
    )
    if duplicate:
        if (
            duplicate["prompt"],
            duplicate["output"],
            duplicate["source"],
            duplicate["actor"],
            duplicate["reason"],
            duplicate["evidence"],
        ) != (prompt, output, source, actor, reason, evidence):
            raise HTTPException(409)
        return duplicate | {
            "new_input": prompt,
            "new_output": output,
            "previous_input": prompt - duplicate["input_delta"],
            "previous_output": output - duplicate["output_delta"],
        }
    if source == "manual":
        if not evidence or not reason or actor in ("gateway", "worker"):
            raise HTTPException(403)
        if expected != prior["revision"] or not expected:
            raise HTTPException(409)
    elif prior["revision"]:
        if source != "reported" or prior["source"] in ("manual", "unsent"):
            return prior
        if prior["source"] == "reported":
            if (prior["prompt"], prior["output"]) != (prompt, output):
                await run(
                    db, "UPDATE metered_attempts SET review=true WHERE attempt_id=:aid", aid=aid
                )
            return prior
    delta = cost(m, prompt, output) - prior["usd"]
    rev = prior["revision"] + 1
    values = dict(
        aid=aid,
        rev=rev,
        event=event,
        source=source,
        actor=actor,
        reason=reason,
        evidence=evidence,
        di=prompt - prior["prompt"],
        do=output - prior["output"],
        usd=delta,
    )
    if preview:
        return values | {
            "new_input": prompt,
            "new_output": output,
            "period": m["period"],
            "previous_input": prior["prompt"],
            "previous_output": prior["output"],
        }
    await run(
        db,
        """INSERT INTO usage_events(attempt_id,revision,event_key,source,actor,reason,
        evidence,input_delta,output_delta,usd_delta)
        VALUES(:aid,:rev,:event,:source,:actor,:reason,:evidence,:di,:do,:usd)""",
        **values,
    )
    for target in (None, m["project_id"]):
        b = await account(db, m["org_id"], target)
        row = await one(
            db,
            """UPDATE budget_periods p SET spent=spent+:delta,
            held=held-CASE WHEN h.closed_at IS NULL THEN h.amount ELSE 0 END
            FROM budget_reservations h WHERE p.month=h.month AND h.attempt_id=:aid
            AND p.budget_id=h.budget_id AND h.budget_id=:bid AND h.month=:month
            RETURNING p.spent""",
            aid=aid,
            delta=delta,
            bid=b["id"],
            month=m["period"],
        )
        if not row:
            raise RuntimeError("Missing original hold")
        await warn(db, b["id"], m["period"])
    if source == "manual":
        await run(db, "UPDATE metered_attempts SET review=false WHERE attempt_id=:aid", aid=aid)
    if rev == 1:
        await run(
            db,
            """UPDATE budget_reservations SET closed_at=now()
                WHERE attempt_id=:aid AND closed_at IS NULL""",
            aid=aid,
        )
        await run(db, "UPDATE metered_attempts SET settled_at=now() WHERE attempt_id=:aid", aid=aid)
    await run(
        db,
        """UPDATE provider_attempts SET outcome=CASE WHEN outcome='started'
        THEN :outcome ELSE outcome END,duration_ms=coalesce(duration_ms,:elapsed),
        input_tokens=:prompt,output_tokens=:output WHERE id=:aid""",
        aid=aid,
        outcome=outcome,
        elapsed=elapsed,
        prompt=prompt,
        output=output,
    )
    await run(
        db,
        """UPDATE token_settlements SET revision=:rev,desired=:target,updated_at=now(),
        applied=CASE WHEN buckets='[]' THEN CAST(:rev AS int) ELSE applied END
        WHERE attempt_id=:aid""",
        aid=aid,
        rev=rev,
        target=prompt + output,
    )
    return values | {
        "period": m["period"],
        "previous_input": prior["prompt"],
        "previous_output": prior["output"],
        "new_input": prompt,
        "new_output": output,
    }


async def reconcile(engine: AsyncEngine, cache: Any, aid: object) -> bool:
    async with engine.connect() as db:
        row = await one(
            db,
            """SELECT t.*,m.org_id FROM token_settlements t
            JOIN metered_attempts m USING(attempt_id)
            WHERE attempt_id=:aid AND applied<revision AND NOT needs_review""",
            aid=aid,
        )
    if not row:
        return True
    try:
        result = await quotas.script(
            cache, quotas.APPLY, row["org_id"], aid, row["buckets"], row["desired"], row["revision"]
        )
    except HTTPException:
        return False
    async with engine.begin() as db:
        await run(
            db,
            """UPDATE token_settlements SET
            applied=CASE WHEN :missing THEN applied ELSE greatest(applied,:rev) END,
            needs_review=:missing WHERE attempt_id=:aid AND applied<:rev""",
            aid=aid,
            rev=row["revision"],
            missing=result == -1,
        )
    return True


async def intent(db: AsyncConnection, aid: object) -> None:
    row = await lock_attempt(db, aid)
    if row["expired"] or row["settled_at"] or row["dispatched"]:
        raise HTTPException(409)
    await run(db, "UPDATE metered_attempts SET dispatched=true WHERE attempt_id=:aid", aid=aid)


async def summary(db: AsyncConnection, rid: object, aid: object, usage: Row) -> Row:
    row = await one(
        db,
        """SELECT p.input_rate,p.output_rate,
        EXISTS(SELECT FROM metered_attempts WHERE request_id=:rid AND attempt_id<>:aid
            AND settled_at IS NULL) AS pending,
        (SELECT coalesce(sum(usd_delta),0) FROM usage_events e JOIN metered_attempts t
            USING(attempt_id) WHERE t.request_id=:rid AND t.attempt_id<>:aid) AS previous
        FROM metered_attempts a JOIN model_prices p ON p.id=a.price_id WHERE a.attempt_id=:aid""",
        rid=rid,
        aid=aid,
    )
    amount = cost(row, usage["prompt_tokens"], usage["completion_tokens"]) + row["previous"]
    return {"estimated_cost_usd": format(amount, ".12f"), "pending": row["pending"]}


async def release_unsent(
    engine: AsyncEngine, cache: Any, aid: object, *, denied: bool = False
) -> None:
    async with engine.begin() as db:
        m = await lock_attempt(db, aid)
        if m["dispatched"] or m["settled_at"]:
            return
        if denied:
            # Lua returned a definite denial before creating any receipt.
            await run(
                db, "UPDATE token_settlements SET buckets='[]' WHERE attempt_id=:aid", aid=aid
            )
        await post(db, m, "unsent", 0, 0, "aborted", outcome="failed", reason="admission")
    await reconcile(engine, cache, aid)
