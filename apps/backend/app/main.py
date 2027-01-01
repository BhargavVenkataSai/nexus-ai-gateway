import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app import routing
from app.api import accounts, catalog, inference, keys, metering, tenants
from app.api.health import Probes, router
from app.auth.security import Security, Unauthorized, security
from app.core.settings import Settings
from app.db.connection import expected_revision, open_engine
from app.decisions import Decision
from app.gateway import Gateway

logger = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = Settings.load()
    revision = expected_revision()
    engine = open_engine(settings)
    cache = Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value(),
        socket_connect_timeout=settings.probe_timeout,
        socket_timeout=settings.probe_timeout,
        max_connections=8,
        retry=Retry(NoBackoff(), 0),
    )

    async def database_ready() -> bool:
        async with engine.connect() as connection:
            rows = await connection.scalars(text("SELECT version_num FROM alembic_version"))
            return list(rows) == [revision]

    async def cache_ready() -> bool:
        return bool(await cache.ping())

    app.state.probes = Probes(database_ready, cache_ready, settings.probe_timeout)
    app.state.engine = engine
    app.state.cache = cache
    app.state.security = Security()
    try:
        async with Gateway() as gateway:
            app.state.gateway = gateway
            yield
    finally:
        try:
            await cache.aclose()
        finally:
            await engine.dispose()


app = FastAPI(
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)


def failure(r: Request, status: int, headers: dict[str, str] | None = None) -> JSONResponse:
    codes = {
        400: "invalid_challenge",
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        412: "stale_version",
        415: "unsupported_media",
        422: "invalid_request",
        428: "version_required",
        429: "rate_limited",
        503: "unavailable",
        502: "provider_failure",
        504: "attempt_timeout",
    }
    code = getattr(r.state, "denial_code", None) if status == 403 else None
    code = code or codes.get(status, "request_failed")
    return JSONResponse(
        {
            "error": {
                "code": code,
                "type": "rate_limit_error" if status == 429 else "request_error",
                "message": code.replace("_", " ").capitalize() + ".",
                "request_id": r.state.request_id,
            }
        },
        status_code=status,
        headers=headers,
    )


@app.exception_handler(RequestValidationError)
async def validation(r: Request, error: RequestValidationError) -> Response:
    return failure(r, 422)


@app.exception_handler(HTTPException)
async def rejected(r: Request, error: HTTPException) -> Response:
    if isinstance(error, Unauthorized):
        r.state.auth_reason = error.reason
    if error.status_code == 403 and error.detail == "budget_exceeded":
        r.state.denial_code = "budget_exceeded"
    return failure(r, error.status_code, dict(error.headers or {}))


async def dispatch(r: Request) -> Response | None:
    if r.url.path.startswith(("/api/v1/", "/v1/")) and r.method in ("POST", "PATCH", "PUT"):
        if r.url.path.startswith("/api/v1/auth/") and (
            r.headers.getlist("origin") != [security(r).origin]
            or r.headers.getlist("x-nexus-csrf") != ["1"]
        ):
            return failure(r, 403)
        media = r.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media != "application/json" or "content-encoding" in r.headers:
            return failure(r, 415)
    return None


async def save_decision(r: Request, status: int) -> None:
    decision: Decision = r.state.decision
    # Validation may reject a body before the endpoint has authenticated the caller.
    if not decision.key and status in (415, 422):
        try:
            async with r.app.state.engine.begin() as db:
                decision.key = await inference.identify(r, db)
        except HTTPException:
            return
    await decision.record(r.app.state.engine, r.state.request_id, status)


class RequestContext:
    """Pass ASGI receive and send through directly, including disconnects."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        r = Request(scope, receive)
        rid = r.state.request_id = str(uuid4())
        start = r.state.start = monotonic()
        chat = scope["path"] == "/v1/chat/completions" and r.method == "POST"
        if chat:
            r.state.decision = Decision()
        status = 0

        async def forward(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = rid
                if chat and status >= 400:
                    headers["x-should-retry"] = "false"
                headers["Cache-Control"] = "no-store"
                headers["X-Content-Type-Options"] = "nosniff"
            await send(message)

        response: Response | None = None
        try:
            response = await dispatch(r)
            if response is None:
                seconds = r.app.state.gateway.total if chat else None
                async with asyncio.timeout(seconds) as timer:
                    r.state.admission_timer = timer
                    await self.app(scope, receive, forward)
        except IntegrityError:
            response = failure(r, 409)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            response = failure(r, 504 if chat and isinstance(exc, TimeoutError) else 503)
            if scope["path"] == "/api/v1/auth/logout" and r.method == "POST":
                accounts.clear(response)
        except Exception as error:
            logger.error(
                json.dumps(
                    {
                        "event": "unexpected_error",
                        "request_id": rid,
                        "exception_class": type(error).__name__,
                    }
                )
            )
            response = JSONResponse({"status": "error"}, status_code=500)
        finally:
            if chat:
                code = status or (response.status_code if response is not None else 499)
                try:
                    await asyncio.shield(save_decision(r, code))
                except (SQLAlchemyError, TimeoutError, OSError) as exc:
                    logger.error(
                        json.dumps(
                            {
                                "event": "decision_write_failed",
                                "request_id": rid,
                                "exception_class": type(exc).__name__,
                            }
                        )
                    )
        if response is not None and not status:
            await response(scope, receive, forward)
        record: dict[str, object] = {
            "event": "http_request",
            "request_id": rid,
            "operation": getattr(scope.get("route"), "name", "unknown"),
            "status": status or 499,
            "elapsed_ms": round((monotonic() - start) * 1000, 2),
        }
        if status == 401:
            record["reason"] = getattr(r.state, "auth_reason", "invalid")
        logger.info(json.dumps(record))


app.add_middleware(RequestContext)
app.include_router(router)
app.include_router(accounts.router)
app.include_router(tenants.router)
app.include_router(catalog.router)
app.include_router(keys.router)
app.include_router(routing.router)
app.include_router(metering.router)
app.include_router(inference.router)
