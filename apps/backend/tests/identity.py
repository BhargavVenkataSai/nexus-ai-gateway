import secrets
from uuid import uuid4

from httpx import AsyncClient, Response

from app.main import app


def address() -> str:
    return uuid4().hex + "@example.org"


def link(email: str, purpose: str) -> str:
    path = app.state.security.inbox.file(email, purpose)
    return str(path.read_text()).split("=", 1)[1]


def bearer(response: Response) -> dict[str, str]:
    assert response.status_code == 200, response.status_code
    return {"Authorization": "Bearer " + response.json()["access_token"]}


def credentials() -> dict[str, str]:
    return {"email": address(), "password": secrets.token_urlsafe(24)}


async def account(c: AsyncClient, creds: dict[str, str] | None = None) -> Response:
    creds = creds or credentials()
    email = creds["email"]
    assert (await c.post("auth/register", json=creds | {"name": "Alice"})).status_code == 202
    proof = {"token": link(email, "verify"), "password": creds["password"]}
    assert (await c.post("auth/verify", json=proof)).status_code == 204
    result = await c.post("auth/login", json=creds)
    assert result.status_code == 200
    return result


def settings() -> dict[str, str]:
    return {"name": "Demo", "slug": uuid4().hex}


async def organization(c: AsyncClient, owner: Response) -> str:
    result = await c.post("organizations", headers=bearer(owner), json=settings())
    assert result.status_code == 201 and result.json()["role"] == "owner"
    return "organizations/" + str(result.json()["id"])


async def join(c: AsyncClient, org: str, owner: Response, user: Response, role: str) -> None:
    email = user.json()["user"]["email"]
    invitation = await c.post(
        org + "/invitations", headers=bearer(owner), json={"role": role, "email": email}
    )
    assert invitation.status_code == 201
    result = await c.post(
        "invitations/accept", headers=bearer(user), json={"token": link(email, "invite")}
    )
    assert result.status_code == 201 and result.json()["role"] == role
