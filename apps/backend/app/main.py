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
from starlette.exceptions import HTTPException
from starlette.middleware.base import RequestResponseEndpoint

from app.api import accounts, catalog, inference, keys, tenants
from app.api.health import Probes, router
from app.auth.security import Security, security
from app.core.settings import Settings
from app.db.connection import expected_revision, open_engine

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
    code = codes.get(status, "request_failed")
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
    return failure(r, error.status_code, dict(error.headers or {}))


async def dispatch(r: Request, call_next: RequestResponseEndpoint) -> Response:
    if r.url.path.startswith(("/api/v1/", "/v1/")) and r.method in ("POST", "PATCH", "PUT"):
        if r.url.path.startswith("/api/v1/auth/") and (
            r.headers.getlist("origin") != [security(r).origin]
            or r.headers.getlist("x-nexus-csrf") != ["1"]
        ):
            return failure(r, 403)
        media = r.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media != "application/json" or "content-encoding" in r.headers:
            return failure(r, 415)
    return await call_next(r)


@app.middleware("http")
async def request_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request_id = str(uuid4())
    request.state.request_id = request_id
    start = monotonic()
    request.state.start = start
    try:
        response = await dispatch(request, call_next)
    except IntegrityError:
        response = failure(request, 409)
    except (SQLAlchemyError, OSError, TimeoutError):
        response = failure(request, 503)
        if request.url.path == "/api/v1/auth/logout" and request.method == "POST":
            accounts.clear(response)
    except Exception as error:
        # Exception text and tracebacks may include credentials or driver parameters.
        logger.error(
            json.dumps(
                {
                    "event": "unexpected_error",
                    "request_id": request_id,
                    "exception_class": type(error).__name__,
                }
            )
        )
        response = JSONResponse({"status": "error"}, status_code=500)
    response.headers["X-Request-ID"] = request_id
    if request.url.path == "/v1/chat/completions" and response.status_code >= 400:
        response.headers["x-should-retry"] = "false"
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    logger.info(
        json.dumps(
            {
                "event": "http_request",
                "request_id": request_id,
                "operation": getattr(request.scope.get("route"), "name", "unknown"),
                "status": response.status_code,
                "elapsed_ms": round((monotonic() - start) * 1000, 2),
            }
        )
    )
    return response


app.include_router(router)
app.include_router(accounts.router)
app.include_router(tenants.router)
app.include_router(catalog.router)
app.include_router(keys.router)
app.include_router(inference.router)
