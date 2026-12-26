import asyncio
import logging
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api.health import Probes
from app.core.settings import Settings
from app.db.connection import expected_revision
from app.main import app, lifespan


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def client_for_app() -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


@pytest.mark.anyio
async def test_live_is_independent_and_does_not_echo_input(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    async with client_for_app() as client:
        first = await client.get("/health/live?marker=hidden", headers={"X-Request-ID": "forged"})
        second = await client.get("/health/live")
    assert first.json() == {"status": "alive"}
    assert UUID(first.headers["x-request-id"]) != UUID(second.headers["x-request-id"])
    assert first.headers["cache-control"] == "no-store"
    assert "hidden" not in caplog.text
    assert first.headers["x-request-id"] in caplog.text


@pytest.mark.parametrize(("database", "redis"), [(True, True), (True, False), (False, True)])
@pytest.mark.anyio
async def test_readiness(database: bool, redis: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = AsyncMock(return_value=redis)
    probes = Probes(AsyncMock(return_value=database), cache, 0.2)
    monkeypatch.setattr(app.state, "probes", probes, raising=False)
    async with client_for_app() as client:
        access = await client.get("/health/ready/access")
        assert access.status_code == (200 if database else 503)
        cache.assert_not_awaited()
        general = await client.get("/health/ready")
    assert general.status_code == (200 if database and redis else 503)
    cache.assert_awaited_once()


@pytest.mark.anyio
async def test_failure_is_sanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    probes = Probes(
        AsyncMock(return_value=True),
        AsyncMock(side_effect=RedisConnectionError("secret-host")),
        0.1,
    )
    monkeypatch.setattr(app.state, "probes", probes, raising=False)
    async with client_for_app() as client:
        response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_slow_store_times_out() -> None:
    async def slow() -> bool:
        await asyncio.sleep(5)
        return True

    check = Probes(slow, slow, 0.01)
    assert asyncio.run(check.ready(access_only=False)) is False


def test_reject_invalid_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_PASSWORD", "too-short")
    with pytest.raises(RuntimeError, match="postgres_password") as error:
        Settings.load()
    assert "too-short" not in str(error.value)


def test_migration_head() -> None:
    assert expected_revision()


@pytest.mark.integration
@pytest.mark.anyio
async def test_lifespan_with_stores() -> None:
    async with lifespan(app), client_for_app() as client:
        for path in ("/health/ready/access", "/health/ready"):
            response = await client.get(path)
            assert response.status_code == 200
            assert response.json() == {"status": "ready"}
