"""Run migrations with the deployment's separate migration credentials."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from app.core.settings import Settings
from app.db.connection import open_engine


def migrate(connection: Connection) -> None:
    context.configure(connection=connection)
    with context.begin_transaction():
        context.run_migrations()


async def run() -> None:
    engine = open_engine(Settings.load())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


asyncio.run(run())
