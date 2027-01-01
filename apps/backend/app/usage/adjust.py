"""Offline reconciliation for explicitly granted database principals."""

import argparse
import asyncio
import json
import re
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.settings import Settings
from app.db.connection import open_engine
from app.db.queries import Row, one
from app.usage import ledger


async def adjust(db: AsyncConnection, args: argparse.Namespace) -> Row:
    principal = await one(
        db,
        """SELECT session_user AS operator FROM adjustment_grants
        WHERE org_id=:oid AND operator_name=session_user
        AND session_user NOT IN ('nexus_app','nexus_migrate')""",
        oid=args.org,
    )
    if not principal:
        raise HTTPException(403)
    m = await ledger.lock_attempt(db, args.attempt)
    if not m["dispatched"] or m["org_id"] != args.org:
        raise HTTPException(404)
    if args.input_tokens > m["estimated_input"] or args.output_tokens > m["output_cap"]:
        raise HTTPException(422)
    if not all(
        re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", v)
        for v in (args.reason, args.event_id, args.evidence_ref)
    ):
        raise HTTPException(422)
    changes = await ledger.post(
        db,
        m,
        "manual",
        args.input_tokens,
        args.output_tokens,
        "manual:" + args.event_id,
        actor=principal["operator"],
        reason=args.reason,
        evidence=args.evidence_ref,
        expected=args.expected_revision,
        preview=args.dry_run,
    )
    return changes | {"month": m["period"], "simulated": True}


async def execute(args: argparse.Namespace) -> None:
    engine = open_engine(Settings.load())
    try:
        async with engine.begin() as db:
            result = await adjust(db, args)
        print(json.dumps(result, default=str))
    except HTTPException as exc:
        raise SystemExit(f"Adjustment rejected ({exc.status_code})") from None
    except SQLAlchemyError:
        raise SystemExit("Database operation failed. Check event status before replay.") from None
    finally:
        await engine.dispose()


def arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--org", type=UUID, required=True)
    parser.add_argument("--attempt", type=UUID, required=True)
    parser.add_argument("--expected-revision", type=int, required=True)
    parser.add_argument("--event-id", required=True)
    parser.add_argument("--input-tokens", type=int, required=True)
    parser.add_argument("--output-tokens", type=int, required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--evidence-ref", required=True)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--dry-run", action="store_true")
    group.add_argument("--apply", action="store_true")
    return parser


if __name__ == "__main__":
    asyncio.run(execute(arguments().parse_args()))
