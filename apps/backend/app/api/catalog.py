"""Organization simulator settings and explicit project model grants."""

from typing import Annotated, Literal
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, SecretStr, StrictBool, model_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.accounts import Name
from app.api.tenants import ORG, audit, project, scoped, tagged, version
from app.auth.security import Input, page, security
from app.db.queries import Row, one, run
from app.providers import simulator


async def reject_query_overrides(r: Request) -> None:
    if r.method != "GET" and r.query_params:
        raise HTTPException(422)


router = APIRouter(prefix="/api/v1", dependencies=[Depends(reject_query_overrides)])
PROJECT = ORG + "/projects/{project_id}"
PROVIDERS = ORG + "/providers"
MODELS = ORG + "/models"
PROJECTION = """id,label,slug,kind,enabled,created_at,version,
    envelope IS NOT NULL AS has_credential"""
MODEL = """m.id,m.provider_id,m.public_id,m.enabled,m.version,m.created_at,
    m.context_limit,m.output_limit,m.json_attempt_timeout_ms,m.first_token_timeout_ms,
    true AS streaming,true AS simulated"""
JOIN = """FROM models m JOIN provider_configurations p
    ON (p.org_id,p.id)=(m.org_id,m.provider_id)"""
type Credential = Annotated[SecretStr, Field(min_length=1, max_length=4096)]
type Timer = Annotated[int, Field(strict=True, ge=1, le=600000)]


class Provider(Input):
    label: Name
    slug: Annotated[str, Field(pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$", min_length=2, max_length=63)]
    kind: Literal["simulator"]
    enabled: StrictBool = False
    credential: Credential | None = None


class ProviderPatch(Input):
    label: Name | None = None
    enabled: StrictBool | None = None
    credential: Credential | None = None


class ModelPatch(Input):
    enabled: StrictBool | None = None
    json_attempt_timeout_ms: Timer | None = None
    first_token_timeout_ms: Timer | None = None


class Grants(Input):
    model_ids: list[UUID] = Field(max_length=100)

    @model_validator(mode="after")
    def unique(self) -> "Grants":
        if len(set(self.model_ids)) != len(self.model_ids):
            raise ValueError
        return self


def changes(body: Input, nullable: set[str]) -> list[str]:
    fields = body.model_fields_set
    if not fields or any(getattr(body, k) is None for k in fields - nullable):
        raise HTTPException(422)
    return sorted(fields)


async def provider(db: AsyncConnection, oid: UUID, pid: UUID) -> Row:
    row = await one(
        db,
        """SELECT version,slug,envelope FROM provider_configurations
        WHERE org_id=:oid AND id=:pid""",
        oid=oid,
        pid=pid,
    )
    if not row:
        raise HTTPException(404)
    return row


def check_envelope(r: Request, oid: UUID, pid: UUID, envelope: bytes | None) -> None:
    if envelope is not None:
        try:
            security(r).unseal(oid, pid, envelope)
        except (InvalidTag, ValueError):
            raise HTTPException(503) from None


@router.get(PROVIDERS)
async def providers(r: Request, org_id: UUID) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        return await page(
            r,
            db,
            f"providers:{org_id}:{uid}",
            f"SELECT {PROJECTION} FROM provider_configurations WHERE org_id=:oid",
            oid=org_id,
        )


@router.post(PROVIDERS, status_code=201)
async def add_provider(r: Request, org_id: UUID, body: Provider, response: Response) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        if body.slug == "route":
            raise HTTPException(422)
        pid = uuid4()
        envelope = security(r).seal(org_id, pid, body.credential) if body.credential else None
        row = await one(
            db,
            f"""INSERT INTO provider_configurations
            (id,org_id,label,slug,kind,enabled,envelope)
            VALUES(:pid,:oid,:label,:slug,'simulator',:enabled,:envelope)
            RETURNING {PROJECTION}""",
            pid=pid,
            oid=org_id,
            label=body.label,
            slug=body.slug,
            enabled=body.enabled,
            envelope=envelope,
        )
        await audit(
            r, db, org_id, uid, "provider.created", pid, changed=sorted(body.model_fields_set)
        )
        return tagged(response, row)


@router.patch(PROVIDERS + "/{provider_id}")
async def edit_provider(
    r: Request, org_id: UUID, provider_id: UUID, body: ProviderPatch, response: Response
) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        old = await provider(db, org_id, provider_id)
        version(r, old)
        fields = changes(body, {"credential"})
        envelope = old["envelope"]
        if "credential" in fields:
            envelope = (
                security(r).seal(org_id, provider_id, body.credential) if body.credential else None
            )
        row = await one(
            db,
            f"""UPDATE provider_configurations SET label=COALESCE(:label,label),
            enabled=COALESCE(:enabled,enabled),envelope=:secret,version=version+1,updated_at=now()
            WHERE org_id=:oid AND id=:pid RETURNING {PROJECTION}""",
            label=body.label,
            enabled=body.enabled,
            secret=envelope,
            oid=org_id,
            pid=provider_id,
        )
        await audit(r, db, org_id, uid, "provider.updated", provider_id, changed=fields)
        return tagged(response, row)


@router.delete(PROVIDERS + "/{provider_id}", status_code=204)
async def disable_provider(r: Request, org_id: UUID, provider_id: UUID) -> None:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await provider(db, org_id, provider_id)
        await run(
            db,
            """UPDATE provider_configurations SET enabled=false,envelope=NULL,
            version=version+1,updated_at=now() WHERE org_id=:oid AND id=:pid""",
            oid=org_id,
            pid=provider_id,
        )
        await audit(
            r, db, org_id, uid, "provider.disabled", provider_id, changed=["enabled", "credential"]
        )


@router.post(PROVIDERS + "/{provider_id}/test")
async def check_provider(r: Request, org_id: UUID, provider_id: UUID, body: Input) -> Row:
    async with scoped(r, org_id, "manage") as (db, _, __):
        row = await provider(db, org_id, provider_id)
        check_envelope(r, org_id, provider_id, row["envelope"])
        return {"simulated": True, "status": "ready"}


@router.post(PROVIDERS + "/{provider_id}/discover")
async def discover(r: Request, org_id: UUID, provider_id: UUID, body: Input) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        row = await provider(db, org_id, provider_id)
        check_envelope(r, org_id, provider_id, row["envelope"])
        items = []
        for name in simulator.MODELS:
            await run(
                db,
                """INSERT INTO models(org_id,provider_id,upstream_name,public_id)
                VALUES(:oid,:pid,:name,:public) ON CONFLICT DO NOTHING""",
                oid=org_id,
                pid=provider_id,
                name=name,
                public=row["slug"] + "/" + name,
            )
            await run(
                db,
                """INSERT INTO model_prices(org_id,model_id,input_rate,output_rate)
                SELECT org_id,id,CASE WHEN upstream_name='compact' THEN 0.5 ELSE 1 END,
                    CASE WHEN upstream_name='compact' THEN 1 ELSE 2 END
                FROM models m WHERE org_id=:oid AND provider_id=:pid AND upstream_name=:name
                AND NOT EXISTS(SELECT FROM model_prices WHERE model_id=m.id)""",
                oid=org_id,
                pid=provider_id,
                name=name,
            )
            items.append(
                await one(
                    db,
                    f"""SELECT {MODEL} FROM models m
                WHERE org_id=:oid AND provider_id=:pid AND upstream_name=:name""",
                    oid=org_id,
                    pid=provider_id,
                    name=name,
                )
            )
        await audit(r, db, org_id, uid, "provider.discovered", provider_id, changed=["models"])
        return {"items": items, "simulated": True}


@router.get(MODELS)
async def catalog(r: Request, org_id: UUID) -> Row:
    async with scoped(r, org_id, "read") as (db, uid, org):
        return await page(
            r,
            db,
            f"catalog:{org_id}:{uid}",
            f"""SELECT {MODEL} {JOIN} WHERE m.org_id=:oid
            AND (:admin OR (m.enabled AND p.enabled))""",
            oid=org_id,
            admin=org["role"] in ("owner", "administrator"),
        )


@router.patch(MODELS + "/{model_id}")
async def edit_model(
    r: Request, org_id: UUID, model_id: UUID, body: ModelPatch, response: Response
) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        current = await one(
            db, "SELECT * FROM models WHERE org_id=:oid AND id=:mid", oid=org_id, mid=model_id
        )
        if not current:
            raise HTTPException(404)
        version(r, current)
        fields = changes(body, {"json_attempt_timeout_ms", "first_token_timeout_ms"})
        values = current | body.model_dump(exclude_unset=True)
        updated = await one(
            db,
            f"""UPDATE models m SET enabled=:enabled,json_attempt_timeout_ms=:js,
            first_token_timeout_ms=:ft,version=version+1,updated_at=now()
            WHERE org_id=:oid AND id=:mid RETURNING {MODEL}""",
            enabled=values["enabled"],
            js=values["json_attempt_timeout_ms"],
            ft=values["first_token_timeout_ms"],
            oid=org_id,
            mid=model_id,
        )
        await audit(r, db, org_id, uid, "model.updated", model_id, changed=fields)
        return tagged(response, updated)


GRANTED = (
    JOIN
    + """ JOIN project_models pm ON (pm.org_id,pm.model_id)=(m.org_id,m.id)
    WHERE pm.org_id=:oid AND pm.project_id=:pid AND pm.enabled AND m.enabled AND p.enabled"""
)


@router.get(PROJECT + "/models")
async def project_catalog(r: Request, org_id: UUID, project_id: UUID) -> Row:
    async with scoped(r, org_id, "read") as (db, uid, _):
        await project(db, org_id, project_id)
        return await page(
            r,
            db,
            f"grants:{org_id}:{project_id}:{uid}",
            f"SELECT {MODEL},pm.id AS project_model_id {GRANTED}",
            oid=org_id,
            pid=project_id,
        )


@router.put(PROJECT + "/models")
async def replace_grants(r: Request, org_id: UUID, project_id: UUID, body: Grants) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        await run(
            db,
            """UPDATE project_models SET enabled=false,version=version+1,updated_at=now()
            WHERE org_id=:oid AND project_id=:pid AND enabled""",
            oid=org_id,
            pid=project_id,
        )
        for mid in body.model_ids:
            if not await one(
                db,
                f"""INSERT INTO project_models(org_id,project_id,model_id)
                SELECT m.org_id,:pid,m.id {JOIN} WHERE m.org_id=:oid AND m.id=:mid
                AND p.enabled AND m.enabled ON CONFLICT(org_id,project_id,model_id)
                DO UPDATE SET enabled=true,version=project_models.version+1,updated_at=now()
                RETURNING id""",
                oid=org_id,
                pid=project_id,
                mid=mid,
            ):
                raise HTTPException(404)
        await audit(r, db, org_id, uid, "project.models", project_id, changed=["model_ids"])
        return {"model_ids": body.model_ids}
