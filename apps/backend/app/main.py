import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from starlette.middleware.base import RequestResponseEndpoint

from app.api.health import Probes, router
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
    )

    async def database_ready() -> bool:
        async with engine.connect() as connection:
            rows = await connection.scalars(text("SELECT version_num FROM alembic_version"))
            return list(rows) == [revision]

    async def cache_ready() -> bool:
        return bool(await cache.ping())

    app.state.probes = Probes(database_ready, cache_ready, settings.probe_timeout)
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


@app.middleware("http")
async def request_context(request: Request, call_next: RequestResponseEndpoint) -> Response:
    request_id = str(uuid4())
    start = monotonic()
    try:
        response = await call_next(request)
    except Exception:
        # Never propagate driver errors or request data into public responses or logs.
        response = JSONResponse({"status": "error"}, status_code=500)
    response.headers["X-Request-ID"] = request_id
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
