import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from fastapi import APIRouter, Request, Response
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

router = APIRouter(prefix="/health")
Check = Callable[[], Awaitable[bool]]


@dataclass(frozen=True)
class Probes:
    database: Check
    redis: Check
    timeout: float

    async def check(self, probe: Check) -> bool:
        try:
            async with asyncio.timeout(self.timeout):
                return await probe()
        except (TimeoutError, OSError, SQLAlchemyError, RedisError):
            return False

    async def ready(self, *, access_only: bool) -> bool:
        if access_only:
            return await self.check(self.database)
        return all(await asyncio.gather(self.check(self.database), self.check(self.redis)))


def readiness(response: Response, ready: bool) -> dict[str, str]:
    response.status_code = 200 if ready else 503
    return {"status": "ready" if ready else "unavailable"}


@router.get("/live")
async def live() -> dict[str, Literal["alive"]]:
    return {"status": "alive"}


@router.get("/ready")
async def ready(request: Request, response: Response) -> dict[str, str]:
    probes: Probes = request.app.state.probes
    return readiness(response, await probes.ready(access_only=False))


@router.get("/ready/access")
async def access(request: Request, response: Response) -> dict[str, str]:
    probes: Probes = request.app.state.probes
    return readiness(response, await probes.ready(access_only=True))
