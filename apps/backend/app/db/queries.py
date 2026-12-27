from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

type Row = dict[str, Any]


async def one(db: AsyncConnection, sql: str, **values: Any) -> Row:
    result = await db.execute(text(sql), values)
    return dict(result.mappings().one_or_none() or {})


async def run(db: AsyncConnection, sql: str, **values: Any) -> None:
    await db.execute(text(sql), values)
