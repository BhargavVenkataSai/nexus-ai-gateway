from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app, lifespan


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with lifespan(app):
        origin = app.state.security.origin
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url=origin + "/api/v1/",
            headers={"Origin": origin, "X-Nexus-CSRF": "1", "X-Nexus-Client-IP": uuid4().hex},
        ) as http:
            yield http
