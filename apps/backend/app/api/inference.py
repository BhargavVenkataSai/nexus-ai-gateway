"""Pinned, non-streaming simulator API. No vendor transport is available."""

import asyncio
import time
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, StrictBool, model_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.catalog import GRANTED, check_envelope
from app.auth.security import Input, security
from app.db.queries import Row, one, run
from app.providers import simulator
from app.providers.adapters import ProtocolError

router = APIRouter(prefix="/v1")
type Cap = Annotated[int, Field(strict=True, gt=0, le=2048)]


class Message(Input):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=8192)


class Chat(Input):
    model: str = Field(min_length=1, max_length=160)
    messages: list[Message] = Field(min_length=1, max_length=64)
    max_tokens: Cap | None = None
    max_completion_tokens: Cap | None = None
    stream: StrictBool = False
    temperature: float | None = Field(default=None, strict=True, ge=0, le=2, allow_inf_nan=False)
    top_p: float | None = Field(default=None, strict=True, gt=0, le=1, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_chat(self) -> "Chat":
        if self.stream or {"max_tokens", "max_completion_tokens"} <= self.model_fields_set:
            raise ValueError
        if any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError
        turns = self.messages[1:] if self.messages[0].role == "system" else self.messages
        if not len(turns) % 2 or any(
            turn.role != ("user" if i % 2 == 0 else "assistant") for i, turn in enumerate(turns)
        ):
            raise ValueError
        return self


async def authorize(r: Request, db: AsyncConnection, scope: str) -> Row:
    if r.query_params:
        raise HTTPException(422)
    headers = r.headers.getlist("authorization")
    if len(headers) != 1:
        raise HTTPException(401)
    scheme, _, secret = headers[0].partition(" ")
    if scheme.lower() != "bearer" or not secret.startswith("nx_") or len(secret) != 59:
        raise HTTPException(401)
    key = await one(
        db,
        """SELECT k.id AS kid,k.org_id AS oid,k.project_id AS pid,
        k.scopes,k.restricted FROM gateway_api_keys k JOIN projects pr
        ON (pr.org_id,pr.id)=(k.org_id,k.project_id) JOIN organizations o ON o.id=k.org_id
        WHERE k.digest=:digest AND pr.status='active' AND o.status='active'
        AND k.revoked_at IS NULL AND (k.expires_at IS NULL OR k.expires_at>clock_timestamp())
        FOR UPDATE OF k""",
        digest=security(r).gateway_digest(secret),
    )
    if not key:
        raise HTTPException(401)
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
            text(f"""SELECT m.public_id AS id,
            floor(extract(epoch FROM m.created_at))::bigint AS created,
            m.output_limit,m.context_limit {VISIBLE} ORDER BY m.public_id"""),
            key,
        )
        return {
            "object": "list",
            "data": [
                dict(row)
                | {
                    "object": "model",
                    "owned_by": "simulator",
                    "capabilities": {"stream": False, "text": True},
                }
                for row in rows.mappings()
            ],
        }


def timeout_ms(override: int | None, elapsed: float) -> int:
    return min(override or 60000, 600000 - int(elapsed * 1000))


@router.post("/chat/completions")
async def chat(r: Request, body: Chat) -> Row:
    cap = body.max_completion_tokens or body.max_tokens or 512
    messages = [m.model_dump() for m in body.messages]
    options = body.model_dump(include={"temperature", "top_p"}, exclude_none=True)
    rid = r.state.request_id
    async with r.app.state.engine.begin() as db:
        key = await authorize(r, db, "chat:write")
        model = await one(
            db,
            f"""SELECT m.id,m.upstream_name,m.output_limit,m.context_limit,
            m.json_attempt_timeout_ms,p.id AS provider_id,p.envelope {VISIBLE}
            AND m.public_id=:target""",
            **key,
            target=body.model,
        )
        if not model:
            raise HTTPException(404)
        if (
            cap > model["output_limit"]
            or simulator.input_size(messages) + cap > model["context_limit"]
        ):
            raise HTTPException(422)
        if not await r.app.state.probes.check(r.app.state.probes.redis):
            raise HTTPException(503)
        check_envelope(r, key["oid"], model["provider_id"], model["envelope"])
        limit = timeout_ms(model["json_attempt_timeout_ms"], time.monotonic() - r.state.start)
        if limit <= 0:
            raise HTTPException(504)
        await run(
            db,
            """INSERT INTO provider_attempts
            (id,org_id,project_id,key_id,model_id,output_cap,timeout_ms,outcome)
            VALUES(:rid,:oid,:pid,:kid,:mid,:cap,:ms,'started')""",
            **key,
            rid=rid,
            mid=model["id"],
            cap=cap,
            ms=limit,
        )
    start = time.monotonic()
    outcome = "failed"
    prompt = output = None
    try:
        async with asyncio.timeout(limit / 1000):
            result = await simulator.generate_completion(
                model["upstream_name"], messages, cap, options
            )
            if (
                result.output_tokens is None
                or result.output_tokens > cap
                or result.input_tokens is None
            ):
                raise ProtocolError
            if (time.monotonic() - start) * 1000 >= limit:
                raise TimeoutError
            prompt, output = result.input_tokens, result.output_tokens
            outcome = "success"
    except TimeoutError:
        outcome = "timeout"
        raise HTTPException(504) from None
    except ProtocolError:
        raise HTTPException(502) from None
    finally:
        elapsed = int((time.monotonic() - start) * 1000)
        async with r.app.state.engine.begin() as db:
            await run(
                db,
                """UPDATE provider_attempts SET outcome=:status,duration_ms=:elapsed,
                input_tokens=:prompt,output_tokens=:output
                WHERE id=:rid AND org_id=:oid AND project_id=:pid""",
                **key,
                rid=rid,
                status=outcome,
                elapsed=elapsed,
                prompt=prompt,
                output=output,
            )
    return {
        "id": rid,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": body.model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": result.content},
                "finish_reason": result.finish,
            }
        ],
        "usage": {
            "prompt_tokens": prompt,
            "completion_tokens": output,
            "total_tokens": prompt + output,
        },
        "gateway": {
            "simulated": True,
            "attempts": 1,
            "fallback": False,
            "output_cap": cap,
            "usage_source": "simulated",
        },
    }
