import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from secrets import token_urlsafe
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import StringConstraints
from sqlalchemy.ext.asyncio import AsyncConnection

from app.api.accounts import Challenge, Name
from app.auth.limits import throttle
from app.auth.security import Address, Input, actor, page, security
from app.db.queries import Row, one, run

router = APIRouter(prefix="/api/v1")
ORG = "/organizations/{org_id}"
type Role = Literal["owner", "administrator", "developer", "viewer"]


class Settings(Input):
    name: Name
    slug: Annotated[
        str, StringConstraints(min_length=2, max_length=63, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    ]


class Change(Input):
    role: Role


class Invite(Address):
    role: Role


def permitted(role: str, action: str, target: str | None = None) -> bool:
    match action:
        case "read":
            return role in ("owner", "administrator", "developer", "viewer")
        case "manage":
            return role in ("owner", "administrator")
        case "settings":
            return role == "owner"
        case "member":
            return target in ("owner", "administrator", "developer", "viewer") and (
                role == "owner" or role == "administrator" and target in ("developer", "viewer")
            )
        case _:
            return False


def require(role: str, action: str, target: str | None = None) -> None:
    if not permitted(role, action, target):
        raise HTTPException(403)


def version(r: Request, item: Row) -> None:
    tag = r.headers.get("if-match")
    if not tag:
        raise HTTPException(428)
    if tag != f'"{item["version"]}"':
        raise HTTPException(412)


def tagged(response: Response, item: Row) -> Row:
    response.headers["ETag"] = f'"{item["version"]}"'
    return item


async def audit(
    r: Request,
    db: AsyncConnection,
    oid: UUID,
    uid: UUID,
    action: str,
    target: UUID,
    role: str | None = None,
    changed: list[str] | None = None,
) -> None:
    await run(
        db,
        """INSERT INTO audit_events(org_id,actor_id,action,target_id,request_id,role,changed_fields)
        VALUES(:oid,:uid,:action,:target,:rid,:role,:fields)""",
        fields=changed
        or {
            "organization.created": ["name", "slug", "role"],
            "organization.updated": ["name", "slug"],
            "member.changed": ["role"],
            "member.removed": ["membership"],
            "invitation.created": ["email", "role"],
            "invitation.revoked": ["state"],
            "invitation.accepted": ["state", "role"],
            "project.created": ["name", "slug"],
            "project.updated": ["name", "slug"],
            "project.archived": ["status"],
        }[action],
        oid=oid,
        uid=uid,
        action=action,
        target=target,
        rid=r.state.request_id,
        role=role,
    )


async def organization(db: AsyncConnection, oid: UUID, write: bool) -> Row:
    item = await one(
        db,
        """SELECT id,name,slug,version,created_at FROM organizations
        WHERE id=:oid AND status='active' """
        + ("FOR UPDATE" if write else "FOR SHARE"),
        oid=oid,
    )
    if not item:
        raise HTTPException(404)
    return item


async def membership(db: AsyncConnection, oid: UUID, uid: UUID) -> Row:
    item = await one(
        db,
        """SELECT user_id AS id,role,version,joined_at FROM organization_memberships
        WHERE org_id=:oid AND user_id=:uid""",
        oid=oid,
        uid=uid,
    )
    if not item:
        raise HTTPException(404)
    return item


@asynccontextmanager
async def scoped(
    r: Request, oid: UUID, action: str
) -> AsyncIterator[tuple[AsyncConnection, UUID, Row]]:
    async with r.app.state.engine.begin() as db:
        uid = (await actor(r, db))["id"]
        org = await organization(db, oid, r.method != "GET")
        role = (await membership(db, oid, uid))["role"]
        require(role, action)
        yield db, uid, org | {"role": role}


@router.get("/organizations")
async def organizations(r: Request) -> Row:
    async with r.app.state.engine.begin() as db:
        uid = (await actor(r, db))["id"]
        return await page(
            r,
            db,
            f"orgs:{uid}",
            """SELECT o.id,o.name,o.slug,o.version,
            o.created_at,m.role FROM organizations o
            JOIN organization_memberships m ON m.org_id=o.id
            WHERE m.user_id=:uid AND o.status='active'""",
            uid=uid,
        )


async def add_member(db: AsyncConnection, oid: UUID, uid: UUID, role: str) -> Row:
    return await one(
        db,
        """INSERT INTO organization_memberships(org_id,user_id,role)
        VALUES(:oid,:uid,:role) RETURNING org_id,user_id AS id,role,joined_at,version""",
        oid=oid,
        uid=uid,
        role=role,
    )


@router.post("/organizations", status_code=201)
async def create_organization(r: Request, body: Settings, response: Response) -> Row:
    async with r.app.state.engine.begin() as db:
        uid = (await actor(r, db))["id"]
        org = await one(
            db,
            """INSERT INTO organizations(name,slug) VALUES(:name,:slug)
            RETURNING id,name,slug,version,created_at""",
            **body.model_dump(),
        )
        await run(db, "INSERT INTO budgets(org_id) VALUES(:oid)", oid=org["id"])
        await add_member(db, org["id"], uid, "owner")
        await audit(r, db, org["id"], uid, "organization.created", org["id"], "owner")
        return tagged(response, org | {"role": "owner"})


@router.get(ORG)
async def get_organization(r: Request, org_id: UUID, response: Response) -> Row:
    async with scoped(r, org_id, "read") as (_, __, org):
        return tagged(response, org)


@router.patch(ORG)
async def update_organization(r: Request, org_id: UUID, body: Settings, response: Response) -> Row:
    async with scoped(r, org_id, "settings") as (db, uid, org):
        version(r, org)
        updated = await one(
            db,
            """UPDATE organizations SET name=:name,slug=:slug,updated_at=now(),
            version=version+1 WHERE id=:oid RETURNING id,name,slug,version,created_at""",
            oid=org_id,
            **body.model_dump(),
        )
        await audit(r, db, org_id, uid, "organization.updated", org_id)
        return tagged(response, updated | {"role": org["role"]})


@router.get(ORG + "/members")
async def members(r: Request, org_id: UUID) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        return await page(
            r,
            db,
            f"members:{org_id}:{uid}",
            """SELECT u.id,u.name,
            u.email_canonical AS email,m.role,m.joined_at,m.version FROM organization_memberships m
            JOIN users u ON m.user_id=u.id WHERE m.org_id=:oid""",
            sort="joined_at",
            oid=org_id,
        )


async def modify(r: Request, oid: UUID, target: UUID, role: str | None) -> Row:
    async with scoped(r, oid, "manage") as (db, uid, org):
        member = await membership(db, oid, target)
        require(org["role"], "member", member["role"])
        if role:
            require(org["role"], "member", role)
            version(r, member)
        if (
            member["role"] == "owner"
            and role != "owner"
            and not await one(
                db,
                """SELECT u.id FROM organization_memberships m JOIN users u ON m.user_id=u.id
            WHERE m.org_id=:oid AND m.role='owner' AND m.user_id<>:target
            AND u.disabled_at IS NULL AND u.verified_at IS NOT NULL LIMIT 1""",
                oid=oid,
                target=target,
            )
        ):
            raise HTTPException(409)
        await audit(r, db, oid, uid, "member.changed" if role else "member.removed", target, role)
        if role:
            return await one(
                db,
                """UPDATE organization_memberships SET role=:role,
                updated_at=now(),version=version+1 WHERE org_id=:oid AND user_id=:target
                RETURNING user_id AS id,role,version,joined_at""",
                role=role,
                oid=oid,
                target=target,
            )
        await run(
            db,
            "DELETE FROM organization_memberships WHERE org_id=:oid AND user_id=:target",
            oid=oid,
            target=target,
        )
        return {}


@router.patch(ORG + "/members/{user_id}")
async def change_role(
    r: Request, org_id: UUID, user_id: UUID, body: Change, response: Response
) -> Row:
    return tagged(response, await modify(r, org_id, user_id, body.role))


@router.delete(ORG + "/members/{user_id}", status_code=204)
async def remove_member(r: Request, org_id: UUID, user_id: UUID) -> None:
    await modify(r, org_id, user_id, None)


@router.get(ORG + "/invitations")
async def invitations(r: Request, org_id: UUID) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        return await page(
            r,
            db,
            f"invitations:{org_id}:{uid}",
            """SELECT id,
            email_canonical AS email,role,created_at,expires_at,
            CASE WHEN state='pending' AND expires_at<=now() THEN 'expired' ELSE state END AS state
            FROM organization_invitations WHERE org_id=:oid""",
            oid=org_id,
        )


@router.post(ORG + "/invitations", status_code=201)
async def invite(r: Request, org_id: UUID, body: Invite) -> Row:
    sec = security(r)
    raw = token_urlsafe(32)
    async with scoped(r, org_id, "manage") as (db, uid, org):
        require(org["role"], "member", body.role)
        await throttle(r, "invite", body.canonical)
        await run(
            db,
            """UPDATE organization_invitations SET state='expired'
            WHERE org_id=:oid AND state='pending' AND expires_at<=now()""",
            oid=org_id,
        )
        item = await one(
            db,
            """INSERT INTO organization_invitations
            (org_id,email_canonical,role,inviter_id,digest,expires_at)
            VALUES(:oid,:email,:role,:uid,:digest,now()+interval '48 hours')
            RETURNING id,email_canonical AS email,role,created_at,expires_at,state""",
            oid=org_id,
            email=body.canonical,
            role=body.role,
            uid=uid,
            digest=sec.digest("invite", raw),
        )
        await audit(r, db, org_id, uid, "invitation.created", item["id"], body.role)
    await asyncio.to_thread(sec.inbox.deliver, body.canonical, "invite", raw)
    return item


@router.delete(ORG + "/invitations/{invitation_id}", status_code=204)
async def cancel(r: Request, org_id: UUID, invitation_id: UUID) -> None:
    async with scoped(r, org_id, "manage") as (db, uid, org):
        item = await one(
            db,
            """UPDATE organization_invitations SET state='revoked'
            WHERE org_id=:oid AND id=:id AND state='pending' RETURNING role""",
            oid=org_id,
            id=invitation_id,
        )
        if not item:
            raise HTTPException(404)
        require(org["role"], "member", item["role"])
        await audit(r, db, org_id, uid, "invitation.revoked", invitation_id)


@router.post("/invitations/accept", status_code=201)
async def accept(r: Request, body: Challenge) -> Row:
    digest = security(r).digest("invite", body.token.get_secret_value())
    async with r.app.state.engine.begin() as db:
        user = await actor(r, db)
        await throttle(r, "accept", user["email"])
        ref = await one(
            db,
            """SELECT org_id FROM organization_invitations
            WHERE digest=:d AND email_canonical=:email""",
            d=digest,
            email=user["email"],
        )
        if not ref:
            raise HTTPException(404)
        oid = ref["org_id"]
        await organization(db, oid, True)
        item = await one(
            db,
            """SELECT i.id,i.role,m.role AS authority
            FROM organization_invitations i JOIN organization_memberships m
            ON m.org_id=i.org_id AND m.user_id=i.inviter_id JOIN users u ON u.id=i.inviter_id
            WHERE i.org_id=:oid AND i.digest=:d AND i.email_canonical=:email
            AND i.state='pending' AND i.expires_at>clock_timestamp() AND u.disabled_at IS NULL""",
            oid=oid,
            d=digest,
            email=user["email"],
        )
        if not item:
            raise HTTPException(404)
        require(item["authority"], "member", item["role"])
        await run(
            db,
            """UPDATE organization_invitations SET state='accepted'
            WHERE org_id=:oid AND id=:id""",
            oid=oid,
            id=item["id"],
        )
        result = await add_member(db, oid, user["id"], item["role"])
        await audit(r, db, oid, user["id"], "invitation.accepted", item["id"], item["role"])
        return result


@router.get(ORG + "/projects")
async def projects(r: Request, org_id: UUID) -> Row:
    async with scoped(r, org_id, "read") as (db, uid, _):
        return await page(
            r,
            db,
            f"projects:{org_id}:{uid}",
            """SELECT id,name,slug,
            version,created_at FROM projects WHERE org_id=:oid AND status='active'""",
            oid=org_id,
        )


@router.post(ORG + "/projects", status_code=201)
async def create_project(r: Request, org_id: UUID, body: Settings, response: Response) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        item = await one(
            db,
            """INSERT INTO projects(org_id,name,slug) VALUES(:oid,:name,:slug)
            RETURNING id,name,slug,version,created_at""",
            oid=org_id,
            **body.model_dump(),
        )
        await run(
            db,
            "INSERT INTO budgets(org_id,project_id) VALUES(:oid,:pid)",
            oid=org_id,
            pid=item["id"],
        )
        await audit(r, db, org_id, uid, "project.created", item["id"])
        return tagged(response, item)


async def project(db: AsyncConnection, oid: UUID, pid: UUID) -> Row:
    item = await one(
        db,
        """SELECT id,name,slug,version,created_at FROM projects
        WHERE org_id=:oid AND id=:pid AND status='active'""",
        oid=oid,
        pid=pid,
    )
    if not item:
        raise HTTPException(404)
    return item


@router.get(ORG + "/projects/{project_id}")
async def get_project(r: Request, org_id: UUID, project_id: UUID, response: Response) -> Row:
    async with scoped(r, org_id, "read") as (db, _, __):
        return tagged(response, await project(db, org_id, project_id))


@router.patch(ORG + "/projects/{project_id}")
async def edit_project(
    r: Request, org_id: UUID, project_id: UUID, body: Settings, response: Response
) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        version(r, await project(db, org_id, project_id))
        item = await one(
            db,
            """UPDATE projects SET name=:name,slug=:slug,version=version+1,
            updated_at=now() WHERE org_id=:oid AND id=:pid
            RETURNING id,name,slug,version,created_at""",
            oid=org_id,
            pid=project_id,
            **body.model_dump(),
        )
        await audit(r, db, org_id, uid, "project.updated", project_id)
        return tagged(response, item)


@router.delete(ORG + "/projects/{project_id}", status_code=204)
async def archive(r: Request, org_id: UUID, project_id: UUID) -> None:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        await project(db, org_id, project_id)
        await run(
            db,
            """UPDATE projects SET status='archived',version=version+1,updated_at=now()
            WHERE org_id=:oid AND id=:pid""",
            oid=org_id,
            pid=project_id,
        )
        await audit(r, db, org_id, uid, "project.archived", project_id)


@router.get(ORG + "/audit")
async def audit_log(r: Request, org_id: UUID) -> Row:
    async with scoped(r, org_id, "manage") as (db, uid, _):
        return await page(
            r,
            db,
            f"audit:{org_id}:{uid}",
            """SELECT id,actor_id,action,
            target_id,role,request_id,created_at,changed_fields
            FROM audit_events WHERE org_id=:oid""",
            oid=org_id,
        )
