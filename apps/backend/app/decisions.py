"""Only opaque grant IDs and server-defined classifications enter routing history."""

import asyncio
import json
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncEngine

from app.db.queries import Row, run


@dataclass
class Decision:
    key: Row = field(default_factory=dict)
    streaming: bool = False
    policy_id: UUID | None = None
    skipped: list[Row] = field(default_factory=list)
    remaining: set[UUID] = field(default_factory=set)
    attempts: int = 0
    outcome: str = ""
    reason: str = ""
    stop: str = "not_needed"

    def skip(self, grant: UUID, reason: str) -> None:
        self.remaining.discard(grant)
        self.skipped.append({"project_model_id": str(grant), "reason": reason})

    async def record(self, engine: AsyncEngine, rid: str, status: int) -> None:
        if not self.key:
            return
        for grant in sorted(self.remaining):
            self.skip(grant, self.stop)
        final = self.outcome or ("rejected" if not self.attempts else "failed")
        reason = self.reason or {
            401: "unauthorized",
            403: "scope",
            404: "not_visible",
            415: "unsupported_media",
            422: "invalid_request",
            503: "unavailable",
            504: "deadline",
            499: "cancelled",
        }.get(status, "internal")
        if status in (499, 504):
            final = "cancelled" if status == 499 else "timeout"
            reason = (
                "cancelled"
                if status == 499
                else ("timeout" if self.outcome == "timeout" else "deadline")
            )
        async with asyncio.timeout(5), engine.begin() as db:
            await run(
                db,
                """INSERT INTO gateway_requests
                (id,org_id,project_id,key_id,policy_id,streaming,
                 final_status,final_reason,skipped_candidates)
                VALUES(:rid,:oid,:pid,:kid,:policy,:stream,:status,:reason,CAST(:skips AS jsonb))
                ON CONFLICT(id) DO UPDATE SET final_status=excluded.final_status,
                    final_reason=excluded.final_reason,
                    skipped_candidates=excluded.skipped_candidates
                WHERE gateway_requests.org_id=excluded.org_id AND
                    gateway_requests.project_id=excluded.project_id AND
                    gateway_requests.key_id=excluded.key_id""",
                **self.key,
                rid=rid,
                policy=self.policy_id,
                stream=self.streaming,
                status=final,
                reason=reason,
                skips=json.dumps(self.skipped),
            )
