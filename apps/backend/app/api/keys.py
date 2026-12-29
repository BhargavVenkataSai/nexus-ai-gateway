"""One-time project secrets and safe key projections."""

from secrets import token_urlsafe
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AwareDatetime, Field
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.accounts import Name
from app.api.catalog import GRANTED, PROJECT, changes
from app.api.tenants import audit, project, scoped, tagged, version
from app.auth.security import Input, page, security
from app.db.queries import Row, one, run

router = APIRouter(prefix="/api/v1")
KEYS = PROJECT + "/keys"
type Scope = Literal["models:read", "chat:write"]


class Key(Input):
    label: Name
    scopes: list[Scope] = Field(min_length=1, max_length=2)
    model_ids: list[UUID] | None = Field(default=None, max_length=100)
    expires_at: AwareDatetime | None = None


class Edit(Input):
    label: Name | None = None
    scopes: list[Scope] | None = Field(default=None, min_length=1, max_length=2)
    model_ids: list[UUID] | None = Field(default=None, max_length=100)
    expires_at: AwareDatetime | None = None


SAFE = """SELECT k.id,k.label,k.display_prefix,k.scopes,k.expires_at,k.last_used_at,k.created_at,
    k.version,CASE WHEN k.revoked_at IS NOT NULL THEN 'revoked'
    WHEN k.expires_at<=clock_timestamp() THEN 'expired' ELSE 'active' END AS status,
    CASE WHEN k.restricted THEN ARRAY(SELECT model_id FROM key_models a
        WHERE (a.org_id,a.project_id,a.key_id)=(k.org_id,k.project_id,k.id)
        ORDER BY model_id) END AS model_ids,
    (SELECT count(*) FROM provider_attempts t WHERE
        (t.org_id,t.project_id,t.key_id)=(k.org_id,k.project_id,k.id)) AS attempts
    FROM gateway_api_keys k WHERE k.org_id=:oid AND k.project_id=:pid"""


async def restrictions(
    db: AsyncConnection, oid: UUID, pid: UUID, kid: UUID, ids: list[UUID] | None
) -> None:
    await run(
        db,
        "DELETE FROM key_models WHERE org_id=:oid AND project_id=:pid AND key_id=:kid",
        oid=oid,
        pid=pid,
        kid=kid,
    )
    if ids is None:
        return
    if len(ids) != len(set(ids)):
        raise HTTPException(422)
    for mid in ids:
        if not await one(
            db,
            f"""INSERT INTO key_models(org_id,project_id,key_id,model_id)
            SELECT pm.org_id,pm.project_id,:kid,m.id {GRANTED} AND m.id=:mid RETURNING model_id""",
            oid=oid,
            pid=pid,
            kid=kid,
            mid=mid,
        ):
            raise HTTPException(404)


@router.get(KEYS)
async def list_keys(r: Request, org_id: UUID, project_id: UUID) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        return await page(
            r, db, f"keys:{org_id}:{project_id}:{uid}", SAFE, oid=org_id, pid=project_id
        )


@router.post(KEYS, status_code=201)
async def create_key(
    r: Request, org_id: UUID, project_id: UUID, body: Key, response: Response
) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        if len(set(body.scopes)) != len(body.scopes):
            raise HTTPException(422)
        kid = uuid4()
        prefix = "nx_" + token_urlsafe(9)
        secret = prefix + "." + token_urlsafe(32)
        ids = dict(oid=org_id, pid=project_id, kid=kid)
        await run(
            db,
            """INSERT INTO gateway_api_keys(id,org_id,project_id,creator_id,
                label,scopes,display_prefix,digest,expires_at,restricted)
            VALUES(:kid,:oid,:pid,:uid,:label,:scopes,:prefix,:digest,:expires,:restricted)""",
            **ids,
            uid=uid,
            label=body.label,
            scopes=body.scopes,
            prefix=prefix,
            digest=security(r).gateway_digest(secret),
            expires=body.expires_at,
            restricted=body.model_ids is not None,
        )
        await restrictions(db, org_id, project_id, kid, body.model_ids)
        await audit(r, db, org_id, uid, "key.created", kid, changed=sorted(body.model_fields_set))
        item = await one(db, SAFE + " AND k.id=:kid", **ids)
        if item["status"] != "active":
            raise HTTPException(422)
        return tagged(response, item | {"secret": secret})


@router.patch(KEYS + "/{key_id}")
async def update_key(
    r: Request, org_id: UUID, project_id: UUID, key_id: UUID, body: Edit, response: Response
) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        ids = dict(oid=org_id, pid=project_id, kid=key_id)
        current = await one(db, SAFE + " AND k.id=:kid", **ids)
        if not current or current["status"] != "active":
            raise HTTPException(404)
        version(r, current)
        fields = changes(body, {"model_ids", "expires_at"})
        values = current | body.model_dump(exclude_unset=True)
        if len(set(values["scopes"])) != len(values["scopes"]):
            raise HTTPException(422)
        if "model_ids" in fields:
            await restrictions(db, org_id, project_id, key_id, body.model_ids)
        await run(
            db,
            """UPDATE gateway_api_keys SET label=:label,scopes=:scopes,
            expires_at=:expires,restricted=:restricted,updated_at=now(),version=version+1
            WHERE org_id=:oid AND project_id=:pid AND id=:kid""",
            **ids,
            label=values["label"],
            scopes=values["scopes"],
            expires=values["expires_at"],
            restricted=values["model_ids"] is not None,
        )
        await audit(r, db, org_id, uid, "key.updated", key_id, changed=fields)
        return tagged(response, await one(db, SAFE + " AND k.id=:kid", **ids))


@router.delete(KEYS + "/{key_id}", status_code=204)
async def revoke_key(r: Request, org_id: UUID, project_id: UUID, key_id: UUID) -> None:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        if not await one(
            db,
            """UPDATE gateway_api_keys SET revoked_at=now(),updated_at=now(),
            version=version+1 WHERE org_id=:oid AND project_id=:pid AND id=:kid
            AND revoked_at IS NULL RETURNING id""",
            oid=org_id,
            pid=project_id,
            kid=key_id,
        ):
            raise HTTPException(404)
        await audit(r, db, org_id, uid, "key.revoked", key_id, changed=["revoked_at"])
