"""Simulator dispatch with bounded capacity and downstream backpressure."""

import asyncio
import json
import logging
import random
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send

from app import breaker
from app.db.queries import Row, run
from app.decisions import Decision
from app.providers import simulator
from app.providers.adapters import ProtocolError
from app.providers.frames import Complete, Finish, deltas
from app.routing import Policy
from app.usage import ledger, quotas


class ProviderStatus(Exception):
    pass


class Gateway:
    def __init__(self) -> None:
        self.client = httpx.AsyncClient(
            transport=httpx.MockTransport(simulator.handle),
            base_url="https://simulator.invalid",
            trust_env=False,
            follow_redirects=False,
        )
        self.active: Counter[UUID] = Counter()
        self.capacity = 8
        self.per_provider = 4
        self.idle = 30.0
        self.total = 600.0

    async def __aenter__(self) -> Self:
        await self.client.__aenter__()
        return self

    async def __aexit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self.client.aclose()

    @contextmanager
    def slot(self, provider: UUID) -> Iterator[None]:
        # Single event loop. No await between checking and reserving either limit.
        if self.active.total() >= self.capacity or self.active[provider] >= self.per_provider:
            raise HTTPException(503, headers={"Retry-After": "1"})
        self.active[provider] += 1
        try:
            yield
        finally:
            self.active[provider] -= 1
            if not self.active[provider]:
                del self.active[provider]


@dataclass
class Plan:
    rid: str
    key: Row
    model: str
    stream: bool
    include_usage: bool
    candidates: list[Row]
    policy_id: UUID | None
    policy: Policy | None
    payload: Row
    limit: int = 0
    attempts: int = 0
    fallback: bool = False


def frame(data: Row) -> bytes:
    return b"data: " + json.dumps(data).encode() + b"\n\n"


class Dispatch(Response):
    """Own the response until the last write or disconnect, including pre-header waits."""

    def __init__(
        self,
        r: Request,
        admit: Callable[[], Awaitable[Plan]],
        refresh: Callable[[UUID], Awaitable[Row]],
    ):
        super().__init__()
        self.r = r
        self.decision: Decision = r.state.decision
        self.gateway: Gateway = r.app.state.gateway
        self.admit = admit
        self.refresh = refresh
        self.idle = self.gateway.idle
        self.first_ms = 0
        self.deadline: float = r.state.start + self.gateway.total
        self.committed = False
        self.outcome = "failed"
        self.usage: Row = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        task = asyncio.create_task(self.route(send))
        watcher = asyncio.create_task(self.watch(receive, task))
        try:
            await task
        except asyncio.CancelledError:
            if (current := asyncio.current_task()) and current.cancelling():
                raise
        except OSError:
            return
        finally:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)

    async def route(self, send: Send) -> None:
        p = await self.admit()
        self.r.state.admission_timer.reschedule(None)
        budget = 1
        retries = 0
        if p.policy:
            budget = p.policy.max_attempts
            retries = p.policy.same_candidate_retries
            self.idle = min(self.idle, p.policy.idle_timeout_ms / 1000)
            self.deadline = min(
                self.deadline, self.r.state.start + p.policy.max_total_timeout_ms / 1000
            )
        error = HTTPException(503, headers={"Retry-After": "1"})
        d = self.decision
        for model in p.candidates:
            grant = model["grant_id"]
            for repeat in range(retries + 1):
                if p.attempts >= budget:
                    d.stop = "attempt_limit"
                    raise error
                if repeat:
                    if not await breaker.retry_allowed(self.r.app.state.cache, model):
                        d.skip(grant, "retry_limit")
                        break
                    await self.backoff()
                try:
                    async with asyncio.timeout(self.deadline - time.monotonic()):
                        current = await self.refresh(model["id"])
                except TimeoutError:
                    d.stop = d.reason = "deadline"
                    raise HTTPException(504) from None
                if not current or not self.compatible(p, current):
                    d.skip(grant, "not_visible" if not current else "context_limit")
                    break
                if (
                    self.gateway.active.total() >= self.gateway.capacity
                    or self.gateway.active[current["provider_id"]] >= self.gateway.per_provider
                ):
                    d.skip(grant, "capacity")
                    break
                with self.gateway.slot(current["provider_id"]):
                    token = await breaker.acquire(
                        self.r.app.state.cache,
                        current,
                        max(1, int((self.deadline - time.monotonic()) * 1000) + 5000),
                    )
                    if not token:
                        d.skip(grant, "circuit_open")
                        break
                    try:
                        selection: str = p.policy.strategy if p.policy else "pinned"
                        if selection == "latency" and not model["latency"]:
                            selection = "latency_unsampled"
                        if repeat:
                            selection = "retry"
                        elif p.attempts:
                            selection = "fallback"
                        await self.begin(p, current, selection)
                        d.remaining.discard(grant)
                        d.attempts = p.attempts
                    except BaseException as exc:
                        if isinstance(exc, HTTPException):
                            d.reason = {
                                403: "budget_exceeded",
                                422: "quota_capacity",
                                429: "rate_limited",
                                504: "deadline",
                            }.get(exc.status_code, "admission_failed")
                            d.outcome = "failed" if p.attempts else "rejected"
                            d.stop = "admission_stopped"
                            d.skip(grant, d.reason)
                        await breaker.report(self.r.app.state.cache, current, token, "neutral", 0)
                        raise
                    error_or_none = await self.attempt(p, current, token, send)
                if error_or_none is None:
                    if self.outcome != "success":
                        d.stop = "terminal_failure"
                    return
                error = error_or_none
                if not self.transient or self.committed:
                    d.stop = "terminal_failure"
                    raise error
        if not p.attempts and d.skipped:
            d.reason = d.skipped[-1]["reason"]
        raise error

    def compatible(self, p: Plan, model: Row) -> bool:
        cap = p.payload["cap"]
        return bool(
            cap <= model["output_limit"]
            and simulator.input_size(p.payload["messages"]) + cap <= model["context_limit"]
        )

    async def backoff(self) -> None:
        delay = random.uniform(0, 0.2)
        if time.monotonic() + delay >= self.deadline:
            raise HTTPException(504)
        await asyncio.sleep(delay)

    async def begin(self, p: Plan, m: Row, selection: str) -> None:
        field = "first_token_timeout_ms" if p.stream else "json_attempt_timeout_ms"
        default = 30000 if p.stream else 60000
        limit = m[field] or (getattr(p.policy, field) if p.policy else default)
        n = p.attempts + 1
        self.attempt_id = p.rid if n == 1 else str(uuid4())
        async with self.r.app.state.engine.begin() as db:
            if n == 1:
                await run(
                    db,
                    """INSERT INTO gateway_requests
                    (id,org_id,project_id,key_id,policy_id,streaming)
                    VALUES(:rid,:oid,:pid,:kid,:policy,:stream)""",
                    **p.key,
                    rid=p.rid,
                    policy=p.policy_id,
                    stream=p.stream,
                )
                self.initial = m["id"]
            p.limit = min(limit, int((self.deadline - time.monotonic()) * 1000))
            if p.limit <= 0:
                raise HTTPException(504)
            prompt = simulator.input_size(p.payload["messages"])
            rules = await ledger.reserve(
                db,
                p.key,
                m,
                self.attempt_id,
                p.rid,
                prompt,
                p.payload["cap"],
                max(1, int(self.deadline - time.monotonic())) + 30,
                n == 1,
            )
        try:
            await quotas.debit(
                self.r.app.state.cache,
                p.key["oid"],
                self.attempt_id,
                rules,
                prompt + p.payload["cap"],
            )
            async with self.r.app.state.engine.begin() as db:
                # Only an admitted dispatch gets an ordinal. Commit it with intent.
                await run(
                    db,
                    """INSERT INTO provider_attempts
                    (id,request_id,ordinal,org_id,project_id,key_id,model_id,
                    output_cap,timeout_ms,outcome,streaming,selection_reason)
                    VALUES(:aid,:rid,:n,:oid,:pid,:kid,:mid,:cap,:ms,'started',:stream,:selection)""",
                    **p.key,
                    aid=self.attempt_id,
                    selection=selection,
                    rid=p.rid,
                    n=n,
                    mid=m["id"],
                    cap=p.payload["cap"],
                    ms=p.limit,
                    stream=p.stream,
                )
                await ledger.intent(db, self.attempt_id)
        except BaseException as exc:
            # Re-read intent under the same lock even when commit acknowledgement was lost.
            await asyncio.shield(
                ledger.release_unsent(
                    self.r.app.state.engine,
                    self.r.app.state.cache,
                    self.attempt_id,
                    denied=isinstance(exc, HTTPException) and exc.status_code in (422, 429),
                )
            )
            raise
        p.attempts = n
        p.fallback = m["id"] != self.initial
        p.model = m["public_id"]
        p.payload["model"] = m["upstream_name"]

    async def attempt(self, p: Plan, m: Row, token: bytes, send: Send) -> HTTPException | None:
        self.zero_usage = False
        self.outcome = "failed"
        self.upstream_status: int | None = None
        self.category: str | None = None
        self.usage = {}
        self.transient = False
        self.first_ms = 0
        self.started = time.monotonic()
        try:
            await self.execute(p, send, self.started)
        except HTTPException as exc:
            return exc
        except (asyncio.CancelledError, OSError):
            self.category = self.outcome = "cancelled"
            raise
        finally:
            cleanup = asyncio.create_task(self.finish(p, m, token))
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
        return None

    async def finish(self, p: Plan, m: Row, token: bytes) -> None:
        self.decision.outcome = self.outcome
        self.decision.reason = self.category or "completed"
        await self.finalize(p, self.started)
        result = "neutral"
        if self.outcome == "success":
            result = "success"
        elif self.outcome != "cancelled" and self.transient:
            result = "failure"
        elif self.outcome == "failed":
            result = "penalty"
        try:
            await breaker.report(self.r.app.state.cache, m, token, result, self.first_ms)
        except HTTPException:
            if not self.committed:
                raise

    async def watch(self, receive: Receive, task: asyncio.Task[None]) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass
        task.cancel()

    async def finalize(self, p: Plan, start: float) -> None:
        engine = self.r.app.state.engine
        async with asyncio.timeout(5), engine.begin() as db:
            row = await ledger.lock_attempt(db, self.attempt_id)
            await run(
                db,
                """UPDATE provider_attempts
                SET failure_category=:category,upstream_status=:upstream
                WHERE id=:aid AND org_id=:oid AND project_id=:pid""",
                **p.key,
                aid=self.attempt_id,
                category=self.category,
                upstream=self.upstream_status,
            )
            elapsed = int((time.monotonic() - start) * 1000)
            if self.usage or self.zero_usage:
                await ledger.post(
                    db,
                    row,
                    "reported",
                    self.usage.get("prompt_tokens", 0),
                    self.usage.get("completion_tokens", 0),
                    "completion",
                    outcome=self.outcome,
                    elapsed=elapsed,
                )
            else:
                # A disconnect or timeout does not prove zero consumption.
                await run(
                    db,
                    """UPDATE provider_attempts SET outcome=:outcome,duration_ms=:elapsed
                    WHERE id=:aid AND outcome='started'""",
                    outcome=self.outcome,
                    elapsed=elapsed,
                    aid=self.attempt_id,
                )
        if self.usage or self.zero_usage:
            await ledger.reconcile(engine, self.r.app.state.cache, self.attempt_id)

    async def write(self, send: Send, body: bytes, last: bool = False) -> None:
        if not self.committed:
            self.first_ms = max(1, int((time.monotonic() - self.started) * 1000))
            self.committed = True
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"text/event-stream; charset=utf-8"),
                        (b"x-accel-buffering", b"no"),
                    ],
                }
            )
        await send({"type": "http.response.body", "body": body, "more_body": not last})

    async def execute(self, p: Plan, send: Send, start: float) -> None:
        end = min(self.deadline, start + p.limit / 1000)
        try:
            if time.monotonic() >= end:
                raise TimeoutError
            async with asyncio.timeout(end - time.monotonic()) as timer:
                async with self.gateway.client.stream(
                    "POST", "/stream" if p.stream else "/json", json=p.payload
                ) as response:
                    self.upstream_status = response.status_code
                    if response.status_code != 200:
                        self.zero_usage = True
                        self.transient = response.status_code in (429, 500, 502, 503, 504)
                        raise ProviderStatus
                    await self.deliver(p, response, timer, send, end)
            self.outcome = "success"
            return
        except (TimeoutError, httpx.TimeoutException):
            self.category = self.outcome = "timeout"
            self.transient = True
            status, code = 504, "attempt_timeout"
        except (ProtocolError, ValidationError, httpx.TransportError) as failure:
            self.category = "transport" if isinstance(failure, httpx.TransportError) else "protocol"
            self.transient = True
            status, code = 502, "provider_failure"
        except (ProviderStatus, httpx.HTTPError):
            self.category = {401: "credentials", 403: "credentials", 429: "throttled"}.get(
                self.upstream_status or 0, "upstream"
            )
            status, code = 502, "provider_failure"
        except OSError:
            raise
        except Exception as exc:
            logging.getLogger("uvicorn.error").error(
                json.dumps(
                    {
                        "event": "unexpected_error",
                        "request_id": p.rid,
                        "exception_class": type(exc).__name__,
                    }
                )
            )
            self.category = "internal"
            self.transient = False
            status, code = 500, "internal_error"
        if not self.committed:
            raise HTTPException(status)
        try:
            async with asyncio.timeout(1):
                await self.write(
                    send,
                    frame(
                        {
                            "error": {
                                "code": code,
                                "type": "stream_error",
                                "message": "Stream interrupted.",
                                "request_id": p.rid,
                            }
                        }
                    ),
                    True,
                )
        except (OSError, TimeoutError):
            pass

    async def estimate(self, p: Plan) -> Row:
        async with self.r.app.state.engine.connect() as db:
            return await ledger.summary(db, p.rid, self.attempt_id, self.usage)

    async def deliver(
        self, p: Plan, response: httpx.Response, timer: asyncio.Timeout, send: Send, end: float
    ) -> None:
        base: Row = {
            "id": p.rid,
            "model": p.model,
            "created": int(time.time()),
            "object": "chat.completion.chunk" if p.stream else "chat.completion",
        }
        cap = p.payload["cap"]
        gateway = {
            "simulated": True,
            "attempts": p.attempts,
            "fallback": p.fallback,
            "output_cap": cap,
            "usage_source": "simulated",
        }
        if not p.stream:
            raw = bytearray()
            async for piece in response.aiter_bytes():
                if len(raw) + len(piece) > 65536:
                    raise ProtocolError
                raw.extend(piece)
            result = Complete.model_validate_json(raw)
            if result.output_tokens > cap:
                raise ProtocolError
            if time.monotonic() >= end:
                raise TimeoutError
            self.usage = usage(result.input_tokens, result.output_tokens)
            gateway.update(await self.estimate(p))
            reply = JSONResponse(
                base
                | {
                    "gateway": gateway,
                    "usage": self.usage,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": result.content},
                            "finish_reason": result.finish,
                        }
                    ],
                }
            )
            self.first_ms = max(1, int((time.monotonic() - self.started) * 1000))
            self.committed = True
            await reply(self.r.scope, self.r.receive, send)
            return
        if response.headers.get("content-type") != "text/event-stream":
            raise ProtocolError
        first = True
        async for part in deltas(response.aiter_bytes(), cap):
            now = time.monotonic()
            if now >= end:
                raise TimeoutError
            end = min(self.deadline, now + self.idle)
            timer.reschedule(asyncio.get_running_loop().time() + end - now)
            delta: Row = {"role": "assistant"} if first else {}
            first = False
            if isinstance(part, str):
                delta["content"] = part
            choice = {
                "index": 0,
                "delta": delta,
                "finish_reason": part.finish if isinstance(part, Finish) else None,
            }
            chunk = base | {"choices": [choice]}
            if p.include_usage:
                chunk["usage"] = None
            await self.write(send, frame(chunk))
            if isinstance(part, Finish):
                self.usage = usage(part.prompt, part.output)
                if p.include_usage:
                    gateway.update(await self.estimate(p))
                    await self.write(
                        send, frame(base | {"choices": [], "usage": self.usage, "gateway": gateway})
                    )
                await self.write(send, b"data: [DONE]\n\n", True)
                return
        raise ProtocolError


def usage(prompt: int, output: int) -> Row:
    return {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output}
