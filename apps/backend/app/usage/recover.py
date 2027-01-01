"""Recover expired simulator work and replay durable token targets in bounded batches."""

import argparse
import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.settings import Settings
from app.db.connection import open_engine
from app.db.queries import one
from app.usage import ledger

HEARTBEAT = Path("/tmp/settlement-heartbeat")


async def scan(engine: AsyncEngine, cache: Any, batch: int = 50) -> int:
    count = 0
    for _ in range(batch):
        async with engine.begin() as db:
            item = await one(
                db,
                """SELECT m.attempt_id FROM metered_attempts m
              JOIN gateway_requests r ON r.id=m.request_id
              WHERE settled_at IS NULL AND lease_until<=clock_timestamp()
              ORDER BY lease_until LIMIT 1 FOR UPDATE OF r SKIP LOCKED""",
            )
            if not item:
                break
            m = await ledger.lock_attempt(db, item["attempt_id"])
            if m["settled_at"] or not m["expired"]:
                continue
            if m["dispatched"]:
                await ledger.post(
                    db,
                    m,
                    "estimated",
                    m["estimated_input"],
                    m["output_cap"],
                    "recovery",
                    actor="worker",
                    reason="expired_dispatch",
                )
            else:
                await ledger.post(
                    db, m, "unsent", 0, 0, "recovery", actor="worker", reason="expired_plan"
                )
            count += 1
    async with engine.connect() as db:
        ids = list(
            await db.scalars(
                text("""SELECT attempt_id FROM token_settlements
            WHERE revision>applied AND NOT needs_review ORDER BY updated_at LIMIT :batch"""),
                {"batch": batch},
            )
        )
    for aid in ids:
        if not await ledger.reconcile(engine, cache, aid):
            raise RuntimeError("Token delivery pending")
    return count


async def serve(interval: int | None) -> None:
    settings = Settings.load()
    engine = open_engine(settings)
    async with Redis(
        host=settings.redis_host,
        port=settings.redis_port,
        password=settings.redis_password.get_secret_value(),
        socket_timeout=settings.probe_timeout,
        socket_connect_timeout=settings.probe_timeout,
        retry=Retry(NoBackoff(), 0),
    ) as cache:
        try:
            while True:
                try:
                    count = await scan(engine, cache)
                    await asyncio.to_thread(HEARTBEAT.touch)
                    print(f"Recovery scan completed: {count} expired holds resolved", flush=True)
                except Exception as exc:
                    logging.error("Recovery scan failed: %s", type(exc).__name__)
                    if interval is None:
                        raise SystemExit(1) from None
                if interval is None:
                    return
                await asyncio.sleep(interval)
        finally:
            await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true")
    group.add_argument("--interval-seconds", type=int, choices=[60])
    group.add_argument("--health", action="store_true")
    args = parser.parse_args()
    if args.health:
        raise SystemExit(
            0 if HEARTBEAT.exists() and time.time() - HEARTBEAT.stat().st_mtime < 180 else 1
        )
    asyncio.run(serve(args.interval_seconds))


if __name__ == "__main__":
    main()
