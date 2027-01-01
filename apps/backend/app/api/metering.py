"""Scoped simulator controls. No request or credential bodies in usage projections."""

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.catalog import MODELS, PROJECT
from app.api.tenants import ORG, audit, project, scoped
from app.auth.security import Input
from app.db.queries import Row, one, run
from app.usage import ledger

router = APIRouter(prefix="/api/v1")
type Rate = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=6)]
type Units = Annotated[int, Field(strict=True, ge=1, le=10000000)]


class Price(Input):
    input_rate: Rate
    output_rate: Rate
    source: Literal["simulator"]


class Budget(Input):
    monthly_usd: Decimal | None = Field(ge=0, max_digits=30, decimal_places=12)
    mode: Literal["hard", "soft"] = "hard"
    warning_fraction: Decimal = Field(default=Decimal("0.8"), gt=0, le=1, decimal_places=5)


class Rule(Input):
    scope: Literal["organization", "project", "key", "provider", "model"]
    target: UUID
    dimension: Literal["rpm", "tpm"]
    capacity: Units
    per_minute: Units


class Limits(Input):
    rules: list[Rule] = Field(max_length=100)

    @model_validator(mode="after")
    def unique(self) -> "Limits":
        if len({(item.scope, item.target, item.dimension) for item in self.rules}) != len(
            self.rules
        ):
            raise ValueError
        return self


@router.post(MODELS + "/{model_id}/prices", status_code=201)
async def price(r: Request, org_id: UUID, model_id: UUID, body: Price) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        row = await one(
            db,
            """INSERT INTO model_prices(org_id,model_id,input_rate,output_rate)
            SELECT m.org_id,m.id,:input_rate,:output_rate FROM models m
            JOIN provider_configurations p ON p.org_id=m.org_id AND p.id=m.provider_id
            WHERE m.id=:mid AND m.org_id=:oid AND p.kind='simulator'
            RETURNING id,model_id,input_rate,output_rate,effective_at""",
            oid=org_id,
            mid=model_id,
            input_rate=body.input_rate,
            output_rate=body.output_rate,
        )
        if not row:
            raise HTTPException(404)
        await audit(
            r, db, org_id, uid, "price.published", row["id"], changed=["input_rate", "output_rate"]
        )
        return row | {"simulated": True}


@router.get(ORG + "/budget")
@router.get(PROJECT + "/budget")
async def read_budget(r: Request, org_id: UUID, project_id: UUID | None = None) -> Row:
    return await balance(r, org_id, project_id, None)


@router.put(ORG + "/budget")
@router.put(PROJECT + "/budget")
async def set_budget(r: Request, org_id: UUID, body: Budget, project_id: UUID | None = None) -> Row:
    return await balance(r, org_id, project_id, body)


async def balance(r: Request, oid: UUID, pid: UUID | None, body: Budget | None) -> Row:
    async with scoped(r, oid, "manage" if body else "read") as (db, uid, _):
        if r.query_params:
            raise HTTPException(422)
        if pid:
            await project(db, oid, pid)
        if body:
            budget = await ledger.account(db, oid, pid)
            await run(
                db,
                """UPDATE budgets SET monthly_usd=:monthly_usd,mode=:mode,
                warning_fraction=:warning_fraction WHERE id=:bid""",
                bid=budget["id"],
                **body.model_dump(),
            )
            month = (await one(db, f"SELECT {ledger.MONTH} AS month"))["month"]
            await ledger.warn(db, budget["id"], month)
            await audit(
                r, db, oid, uid, "budget.changed", budget["id"], changed=list(body.model_dump())
            )
        return await one(
            db,
            f"""SELECT b.id,b.project_id,b.monthly_usd,b.mode,b.warning_fraction,
            {ledger.MONTH} AS month,coalesce(p.spent,0) AS spent,coalesce(p.held,0) AS held,
            coalesce(p.warned,false) AS warned,true AS simulated
            FROM budgets b LEFT JOIN budget_periods p ON b.id=p.budget_id AND p.month={ledger.MONTH}
            WHERE b.org_id=:oid AND b.project_id IS NOT DISTINCT FROM :pid""",
            oid=oid,
            pid=pid,
        )


@router.get(ORG + "/limits")
@router.get(PROJECT + "/limits")
async def read_limits(r: Request, org_id: UUID, project_id: UUID | None = None) -> Row:
    return await limits(r, org_id, project_id, None)


@router.put(ORG + "/limits")
@router.put(PROJECT + "/limits")
async def set_limits(r: Request, org_id: UUID, body: Limits, project_id: UUID | None = None) -> Row:
    return await limits(r, org_id, project_id, body)


async def validate_target(db: AsyncConnection, oid: UUID, pid: UUID | None, item: Rule) -> None:
    if pid:
        if item.scope == "project" and item.target == pid:
            return
        if item.scope == "key" and await one(
            db,
            """SELECT id FROM gateway_api_keys
            WHERE org_id=:oid AND project_id=:pid AND id=:target AND revoked_at IS NULL""",
            oid=oid,
            pid=pid,
            target=item.target,
        ):
            return
    else:
        if item.scope == "organization" and item.target == oid:
            return
        tables = {"model": "models", "provider": "provider_configurations"}
        if item.scope in tables and await one(
            db,
            f"SELECT id FROM {tables[item.scope]} WHERE org_id=:oid AND id=:target",
            oid=oid,
            target=item.target,
        ):
            return
    raise HTTPException(404)


async def limits(r: Request, oid: UUID, pid: UUID | None, body: Limits | None) -> Row:
    async with scoped(r, oid, "manage") as (db, uid, _):
        if r.query_params:
            raise HTTPException(422)
        if pid:
            await project(db, oid, pid)
        if body:
            for item in body.rules:
                await validate_target(db, oid, pid, item)
                await run(
                    db,
                    """INSERT INTO rate_limit_policies
                    (org_id,scope,target,dimension,capacity,per_minute)
                    VALUES(:oid,:scope,:target,:dimension,:capacity,:per_minute)
                    ON CONFLICT(org_id,scope,target,dimension) DO UPDATE SET
                    capacity=excluded.capacity,per_minute=excluded.per_minute,
                    generation=gen_random_uuid()
                    WHERE (rate_limit_policies.capacity,rate_limit_policies.per_minute)
                    IS DISTINCT FROM (excluded.capacity,excluded.per_minute)""",
                    oid=oid,
                    **item.model_dump(),
                )
            await audit(r, db, oid, uid, "limits.changed", pid or oid, changed=["rules"])
        clause = (
            """(scope='project' AND target=:pid OR scope='key' AND target IN
          (SELECT id FROM gateway_api_keys WHERE org_id=:oid AND project_id=:pid))"""
            if pid
            else ("scope IN ('organization','provider','model')")
        )
        rows = await db.execute(
            text(f"""SELECT scope,target,dimension,capacity,per_minute,generation
            FROM rate_limit_policies WHERE org_id=:oid AND {clause}
            ORDER BY scope,target,dimension"""),
            {"oid": oid, "pid": pid},
        )
        return {"items": [dict(m) for m in rows.mappings()]}


@router.get(ORG + "/requests/{request_id}")
async def detail(r: Request, org_id: UUID, request_id: UUID) -> Row:
    async with scoped(r, org_id, "read") as (db, _, __):
        request = await one(
            db,
            """SELECT id,project_id,policy_id,streaming,created_at,
            final_status,final_reason,skipped_candidates
            FROM gateway_requests WHERE org_id=:oid AND id=:rid""",
            oid=org_id,
            rid=request_id,
        )
        if not request:
            raise HTTPException(404)
        rows = await db.execute(
            text("""SELECT a.id,a.ordinal,a.model_id,a.outcome,a.duration_ms,
            a.selection_reason,a.failure_category,a.upstream_status,
            a.input_tokens,a.output_tokens,a.timeout_ms,m.price_id,m.period,m.dispatched,
            m.review,h.amount,h.closed_at,t.reserved,t.desired,t.revision,t.applied,t.needs_review,
            e.source,e.usd FROM provider_attempts a
            LEFT JOIN metered_attempts m ON m.attempt_id=a.id
            LEFT JOIN budget_reservations h ON h.attempt_id=a.id AND h.budget_id IN
              (SELECT id FROM budgets WHERE org_id=:oid AND project_id=a.project_id)
            LEFT JOIN token_settlements t ON t.attempt_id=a.id
            LEFT JOIN LATERAL (SELECT sum(usd_delta) usd,
                (array_agg(source ORDER BY revision DESC))[1] AS source
                FROM usage_events WHERE attempt_id=a.id) e ON true
            WHERE a.org_id=:oid AND a.request_id=:rid ORDER BY a.ordinal"""),
            {"oid": org_id, "rid": request_id},
        )
        attempts = [dict(m) for m in rows.mappings()]
        return request | {
            "simulated": True,
            "attempts": attempts,
            "cost_usd": format(sum((i["usd"] or Decimal(0)) for i in attempts), ".12f"),
            "pending": any(i["amount"] is not None and not i["closed_at"] for i in attempts),
            "fallback": len({i["model_id"] for i in attempts}) > 1,
        }
