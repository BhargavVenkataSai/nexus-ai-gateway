"""Single pinned dispatch with bounded capacity and downstream backpressure."""

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from types import TracebackType
from typing import Self
from uuid import UUID

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from starlette.types import Receive, Scope, Send

from app.db.queries import Row, run
from app.providers import simulator
from app.providers.adapters import ProtocolError
from app.providers.frames import Complete, Finish, deltas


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
    limit: int
    payload: Row


def frame(data: Row) -> bytes:
    return b"data: " + json.dumps(data).encode() + b"\n\n"


class Dispatch(Response):
    """Own the response until the last write or disconnect, including pre-header waits."""

    def __init__(self, r: Request, admit: Callable[[ExitStack], Awaitable[Plan]]):
        super().__init__()
        self.r = r
        self.gateway: Gateway = r.app.state.gateway
        self.admit = admit
        self.deadline: float = r.state.start + self.gateway.total
        self.committed = False
        self.outcome = "failed"
        self.usage: Row = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with ExitStack() as slots:
            plan = await self.admit(slots)
            self.r.state.admission_timer.reschedule(None)
            start = time.monotonic()
            try:
                task = asyncio.create_task(self.execute(plan, send, start))
                watcher = asyncio.create_task(self.watch(receive, task))
                try:
                    await task
                finally:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)
            except asyncio.CancelledError:
                self.outcome = "cancelled"
                if (current := asyncio.current_task()) and current.cancelling():
                    raise
            except OSError:
                self.outcome = "cancelled"
            finally:
                await asyncio.shield(self.finalize(plan, start))

    async def watch(self, receive: Receive, task: asyncio.Task[None]) -> None:
        while (await receive())["type"] != "http.disconnect":
            pass
        task.cancel()

    async def finalize(self, p: Plan, start: float) -> None:
        async with asyncio.timeout(5), self.r.app.state.engine.begin() as db:
            await run(
                db,
                """UPDATE provider_attempts SET outcome=:status,duration_ms=:elapsed,
                input_tokens=:prompt,output_tokens=:output
                WHERE id=:rid AND org_id=:oid AND project_id=:pid AND outcome='started'""",
                **p.key,
                rid=p.rid,
                status=self.outcome,
                elapsed=int((time.monotonic() - start) * 1000),
                prompt=self.usage.get("prompt_tokens"),
                output=self.usage.get("completion_tokens"),
            )

    async def write(self, send: Send, body: bytes, last: bool = False) -> None:
        if not self.committed:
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
                    if response.status_code != 200:
                        raise ProtocolError
                    await self.deliver(p, response, timer, send, end)
            self.outcome = "success"
            return
        except (TimeoutError, httpx.TimeoutException):
            self.outcome = "timeout"
            status, code = 504, "attempt_timeout"
        except (ProtocolError, ValidationError, httpx.HTTPError):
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
            "attempts": 1,
            "fallback": False,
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
            end = min(self.deadline, now + self.gateway.idle)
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
                    await self.write(
                        send, frame(base | {"choices": [], "usage": self.usage, "gateway": gateway})
                    )
                await self.write(send, b"data: [DONE]\n\n", True)
                return
        raise ProtocolError


def usage(prompt: int, output: int) -> Row:
    return {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output}
