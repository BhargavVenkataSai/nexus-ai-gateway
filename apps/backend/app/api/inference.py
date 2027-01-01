"""Routed simulator API. No vendor transport is available."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import Field, StrictBool, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app import breaker
from app.api.catalog import GRANTED, check_envelope
from app.auth.security import Input, Unauthorized, security
from app.db.queries import Row, one, run
from app.decisions import Decision
from app.gateway import Dispatch, Plan
from app.providers import simulator
from app.routing import Policy, ordered
from app.usage import ledger

router = APIRouter(prefix="/v1")
type Cap = Annotated[int, Field(strict=True, gt=0, le=2048)]


class Message(Input):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=8192)


class StreamOptions(Input):
    include_usage: StrictBool = False


class Chat(Input):
    model: str = Field(min_length=1, max_length=160)
    messages: list[Message] = Field(min_length=1, max_length=64)
    max_tokens: Cap | None = None
    max_completion_tokens: Cap | None = None
    stream: StrictBool = False
    stream_options: StreamOptions | None = None
    temperature: float | None = Field(default=None, strict=True, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(default=None, strict=True, gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_chat(self) -> "Chat":
        if (not self.stream and self.stream_options is not None) or {
            "max_tokens",
            "max_completion_tokens",
        } <= self.model_fields_set:
            raise ValueError
        if any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError
        turns = self.messages[1:] if self.messages[0].role == "system" else self.messages
        if not len(turns) % 2 or any(
            turn.role != ("user" if i % 2 == 0 else "assistant") for i, turn in enumerate(turns)
        ):
            raise ValueError
        return self


async def identify(r: Request, db: AsyncConnection) -> Row:
    headers = r.headers.getlist("authorization")
    if len(headers) != 1:
        raise HTTPException(401)
    scheme, _, secret = headers[0].partition(" ")
    if scheme.lower() != "bearer" or not secret.startswith("nx_") or len(secret) != 59:
        raise HTTPException(401)
    key = await one(
        db,
        """SELECT k.id AS kid,k.org_id AS oid,k.project_id AS pid,
        k.expires_at<=clock_timestamp() AS expired,k.scopes,k.restricted
        FROM gateway_api_keys k JOIN projects pr
        ON (pr.org_id,pr.id)=(k.org_id,k.project_id) JOIN organizations o ON o.id=k.org_id
        WHERE k.digest=:digest AND pr.status='active' AND o.status='active'
        AND k.revoked_at IS NULL
        FOR UPDATE OF k""",
        digest=security(r).gateway_digest(secret),
    )
    if not key:
        raise HTTPException(401)
    if key.pop("expired"):
        raise Unauthorized("expired")
    return key


async def authorize(r: Request, db: AsyncConnection, scope: str) -> Row:
    key = await identify(r, db)
    if scope == "chat:write":
        r.state.decision.key = key
    if r.query_params:
        raise HTTPException(422)
    if scope not in key.pop("scopes"):
        raise HTTPException(403)
    await run(
        db,
        """UPDATE gateway_api_keys SET last_used_at=greatest(last_used_at,clock_timestamp())
        WHERE id=:kid AND org_id=:oid AND project_id=:pid""",
        **key,
    )
    return key


VISIBLE = (
    GRANTED
    + """ AND p.kind='simulator' AND (NOT :restricted OR EXISTS(
    SELECT 1 FROM key_models km WHERE km.org_id=:oid AND km.project_id=:pid
    AND km.key_id=:kid AND km.model_id=m.id))"""
)


@router.get("/models")
async def models(r: Request) -> Row:
    async with r.app.state.engine.begin() as db:
        key = await authorize(r, db, "models:read")
        rows = await db.execute(
            text(f"""WITH visible AS (
            SELECT pm.id AS grant_id,m.public_id AS id,
            floor(extract(epoch FROM m.created_at))::bigint AS created,
            m.output_limit,m.context_limit {VISIBLE}
            ), latest AS (
            SELECT DISTINCT ON (alias) alias,policy,created_at FROM routing_policies
            WHERE org_id=:oid AND project_id=:pid ORDER BY alias,revision DESC)
            SELECT id,created,output_limit,context_limit FROM visible
            UNION ALL
            SELECT 'route/'||l.alias,floor(extract(epoch FROM l.created_at))::bigint,
                min(v.output_limit),min(v.context_limit)
            FROM latest l CROSS JOIN LATERAL jsonb_array_elements(l.policy->'candidates') c
            JOIN visible v ON v.grant_id=CAST(c->>'project_model_id' AS uuid)
            GROUP BY l.alias,l.created_at ORDER BY id"""),
            key,
        )
        return {
            "object": "list",
            "data": [
                dict(row)
                | {
                    "object": "model",
                    "owned_by": "simulator",
                    "capabilities": {"stream": True, "text": True},
                }
                for row in rows.mappings()
            ],
        }


def timeout_ms(
    override: int | None, elapsed: float, total: float = 600, default: int = 60000
) -> int:
    return min(override or default, int(total * 1000) - int(elapsed * 1000))


@router.post("/chat/completions")
async def chat(r: Request, body: Chat) -> Response:
    r.state.decision.streaming = body.stream
    return Dispatch(r, lambda: admit(r, body), lambda mid: refresh(r, mid))


SELECT_MODEL = """SELECT m.id,m.public_id,m.upstream_name,m.output_limit,m.context_limit,
    m.json_attempt_timeout_ms,m.first_token_timeout_ms,p.id AS provider_id,p.envelope,
    m.org_id,pm.id AS grant_id,price.input_rate,price.output_rate """ + VISIBLE.replace(
    " JOIN project_models", ledger.PRICE + " JOIN project_models"
)


async def refresh(r: Request, mid: UUID) -> Row:
    async with r.app.state.engine.begin() as db:
        key = await authorize(r, db, "chat:write")
        model = await one(db, SELECT_MODEL + " AND m.id=:mid", **key, mid=mid)
        if model:
            check_envelope(r, key["oid"], model["provider_id"], model["envelope"])
        return model


async def admit(r: Request, body: Chat) -> Plan:
    cap = body.max_completion_tokens or body.max_tokens or 512
    messages = [m.model_dump() for m in body.messages]
    options = body.model_dump(include={"temperature", "top_p"}, exclude_none=True)
    size = simulator.input_size(messages)
    decision: Decision = r.state.decision
    policy = None
    policy_id = None
    async with r.app.state.engine.begin() as db:
        key = await authorize(r, db, "chat:write")
        if body.model.startswith("route/"):
            revision = await one(
                db,
                """SELECT id,policy FROM routing_policies
                WHERE org_id=:oid AND project_id=:pid AND alias=:alias
                ORDER BY revision DESC LIMIT 1""",
                **key,
                alias=body.model[6:],
            )
            if not revision:
                raise HTTPException(404)
            policy = Policy.model_validate(revision["policy"])
            policy_id = decision.policy_id = revision["id"]
            candidates = {c.project_model_id: c.model_dump() for c in policy.candidates}
            rows = await db.execute(
                text(SELECT_MODEL + " AND pm.id=ANY(CAST(:ids AS uuid[]))"),
                key | {"ids": list(candidates)},
            )
            models = [dict(row) | candidates[row["grant_id"]] for row in rows.mappings()]
            for missing in candidates.keys() - {m["grant_id"] for m in models}:
                decision.skip(missing, "not_visible")
        else:
            exact = await one(
                db, SELECT_MODEL + " AND m.public_id=:target", **key, target=body.model
            )
            models = [exact] if exact else []
    if not models:
        raise HTTPException(404)
    compatible = [
        m for m in models if cap <= m["output_limit"] and size + cap <= m["context_limit"]
    ]
    for m in models:
        if m not in compatible:
            decision.skip(m["grant_id"], "context_limit")
    if not compatible:
        decision.reason = "context_limit"
        raise HTTPException(422)
    eligible = []
    for m in compatible:
        if await breaker.snapshot(r.app.state.cache, m):
            m["cost"] = ledger.cost(m, size, cap, True)
            eligible.append(m)
            decision.remaining.add(m["grant_id"])
        else:
            decision.skip(m["grant_id"], "circuit_open")
    if not eligible:
        decision.reason = "circuit_open"
    if policy:
        eligible = ordered(policy.strategy, eligible)
    return Plan(
        r.state.request_id,
        key,
        body.model,
        body.stream,
        bool(body.stream_options and body.stream_options.include_usage),
        eligible,
        policy_id,
        policy,
        dict(messages=messages, cap=cap, options=options),
    )
