"""Project route revisions and tier-local selection for the simulator."""

import random
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, model_validator

from app.api.catalog import GRANTED, PROJECT, Timer
from app.api.tenants import audit, project, scoped
from app.auth.security import Input, page
from app.db.queries import Row, one

router = APIRouter(prefix="/api/v1")
ROUTES = PROJECT + "/routes"
type Position = Annotated[int, Field(strict=True, ge=0, le=10000)]


class Candidate(Input):
    project_model_id: UUID
    tier: Position
    rank: Position
    weight: int = Field(default=1, strict=True, ge=1, le=10000)


class Policy(Input):
    alias: str = Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")
    strategy: Literal["priority", "cost", "latency", "availability", "weighted"]
    candidates: list[Candidate] = Field(min_length=1, max_length=16)
    max_attempts: int = Field(default=3, strict=True, ge=1, le=3)
    same_candidate_retries: int = Field(default=1, strict=True, ge=0, le=1)
    json_attempt_timeout_ms: Timer = 60000
    first_token_timeout_ms: Timer = 30000
    idle_timeout_ms: Timer = 30000
    max_total_timeout_ms: Timer = 600000

    @model_validator(mode="after")
    def unique(self) -> "Policy":
        if len({c.project_model_id for c in self.candidates}) != len(self.candidates):
            raise ValueError
        return self


@router.post(ROUTES, status_code=201)
async def publish(r: Request, org_id: UUID, project_id: UUID, body: Policy) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        for c in body.candidates:
            if not await one(
                db,
                f"SELECT pm.id {GRANTED} AND pm.id=:mid AND p.kind='simulator'",
                oid=org_id,
                pid=project_id,
                mid=c.project_model_id,
            ):
                raise HTTPException(404)
        row = await one(
            db,
            """INSERT INTO routing_policies(org_id,project_id,alias,revision,policy)
            SELECT :oid,:pid,:alias,coalesce(max(revision),0)+1,CAST(:body AS jsonb)
            FROM routing_policies WHERE org_id=:oid AND project_id=:pid AND alias=:alias
            RETURNING id,revision,policy,created_at""",
            oid=org_id,
            pid=project_id,
            alias=body.alias,
            body=body.model_dump_json(),
        )
        await audit(r, db, org_id, uid, "route.published", row["id"], changed=["policy"])
        return row


@router.get(ROUTES)
async def policies(r: Request, org_id: UUID, project_id: UUID) -> Row:
    async with scoped(r, org_id, "read") as (db, uid, _):
        await project(db, org_id, project_id)
        return await page(
            r,
            db,
            f"routes:{org_id}:{project_id}:{uid}",
            """SELECT id,revision,policy,created_at FROM routing_policies
            WHERE org_id=:oid AND project_id=:pid""",
            oid=org_id,
            pid=project_id,
        )


def ordered(strategy: str, models: list[Row], draw: random.Random | None = None) -> list[Row]:
    """Weighted permutation uses independent exponential clocks."""
    rng = draw or random.SystemRandom()

    def score(m: Row) -> tuple[int, float, int, str]:
        value = 0.0
        if strategy == "cost":
            value = m["cost"]
        elif strategy == "availability":
            value = float(m["probe"])
        elif strategy == "latency":
            value = float("inf") if m.get("penalized") else m["latency"]
        elif strategy == "weighted":
            value = rng.expovariate(m["weight"])
        return m["tier"], value, m["rank"], str(m["id"])

    return sorted(models, key=score)
