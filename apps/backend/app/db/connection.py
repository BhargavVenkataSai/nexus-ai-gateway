from pathlib import Path

from alembic.script import ScriptDirectory
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.settings import Settings


def database_url(settings: Settings) -> URL:
    return URL.create(
        "postgresql+asyncpg",
        username=settings.postgres_user,
        password=settings.postgres_password.get_secret_value(),
        host=settings.postgres_host,
        port=settings.postgres_port,
        database="nexus",
    )


def open_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        database_url(settings),
        pool_size=4,
        max_overflow=2,
        pool_pre_ping=True,
        connect_args={"timeout": 3},
        hide_parameters=True,
    )


def expected_revision() -> str:
    directory = Path(__file__).resolve().parents[2] / "migrations"
    head = ScriptDirectory(str(directory)).get_current_head()
    if not head:
        raise RuntimeError("Missing migration head")
    return head
