import asyncio
import json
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
@pytest.mark.parametrize(
    ("store", "error", "expected"),
    [
        ("database", OSError, 503),
        ("redis", RedisConnectionError, 503),
        ("database", RuntimeError, 500),
    ],
)
async def test_health_disclosure(
    store: str,
    error: type[Exception],
    expected: int,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    markers = ("audit.invalid", "99.88.77", "postgresql://audit.invalid/db", "raw-driver-error")
    db, cache = AsyncMock(return_value=True), AsyncMock(return_value=True)
    failing = db if store == "database" else cache
    failing.side_effect = error(" ".join(markers))
    probes = Probes(db, cache, 0.1)
    monkeypatch.setattr(app.state, "probes", probes, raising=False)
    async with client_for_app() as client:
        for path, code in (
            ("/health/live", 200),
            ("/health/ready/access", expected if store == "database" else 200),
            ("/health/ready", expected),
        ):
            response = await client.get(path, headers={"Host": "audit.invalid"})
            assert response.status_code == code
            status = {
                200: "alive" if path.endswith("/live") else "ready",
                503: "unavailable",
                500: "error",
            }[code]
            assert response.json() == {"status": status}
            assert not {"server", "via", "location", "x-powered-by"}.intersection(response.headers)
            for marker in markers:
                assert marker not in str(response.headers)
                assert marker not in caplog.text


@pytest.mark.anyio
async def test_unexpected_error_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="uvicorn.error")
    failing = AsyncMock(side_effect=RuntimeError("private-exception-message"))
    monkeypatch.setattr("app.main.dispatch", failing)
    async with client_for_app() as client:
        response = await client.post(
            "/private-path?key=private-query",
            headers={"Authorization": "private-header", "X-Request-ID": "private-id"},
            json={"password": "private-body"},
        )
    assert response.status_code == 500 and response.json() == {"status": "error"}
    request_id = response.headers["x-request-id"]
    assert UUID(request_id).version == 4
    records = [record for record in caplog.records if record.name == "uvicorn.error"]
    errors = [record for record in records if record.levelno == logging.ERROR]
    assert len(errors) == 1 and errors[0].exc_info is None and errors[0].stack_info is None
    assert json.loads(errors[0].getMessage()) == {
        "event": "unexpected_error",
        "request_id": request_id,
        "exception_class": "RuntimeError",
    }
    assert all("private-" not in record.getMessage() for record in records)
    assert "private-" not in str(response.headers)


@pytest.mark.anyio
async def test_health_paths_do_not_redirect_or_reflect_host() -> None:
    async with client_for_app() as client:
        for path in ("/health/live/", "/health/ready/", "/health/ready/access/"):
            response = await client.get(path, headers={"Host": "audit.invalid"})
            assert response.status_code == 404
            assert "location" not in response.headers
            assert "audit.invalid" not in response.text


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
