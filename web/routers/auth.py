from authlib.integrations.starlette_client import OAuth
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.config import Config

from shared.models import OfficerEmail
from web.config import settings
from web.deps import get_session

router = APIRouter()

_config = Config(
    environ={
        "GOOGLE_CLIENT_ID": settings.google_client_id,
        "GOOGLE_CLIENT_SECRET": settings.google_client_secret,
    }
)
oauth = OAuth(_config)
oauth.register(
    name="google",
    server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
    client_kwargs={"scope": "openid email profile"},
)


@router.get("/login")
async def login(request: Request) -> RedirectResponse:
    redirect_uri = f"{settings.base_url}/auth/callback"
    return await oauth.google.authorize_redirect(request, redirect_uri)


@router.get("/auth/callback")
async def auth_callback(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    token = await oauth.google.authorize_access_token(request)
    user_info = token.get("userinfo")
    email = (user_info.get("email") or "").lower()

    is_super_admin = email == settings.super_admin_email.lower()

    if not is_super_admin:
        officer = await session.scalar(
            select(OfficerEmail).where(OfficerEmail.email == email)
        )
        if officer is None:
            return RedirectResponse(url="/unauthorized")

    request.session["user"] = {
        "email": email,
        "name": user_info.get("name"),
        "picture": user_info.get("picture"),
        "is_super_admin": is_super_admin,
    }
    return RedirectResponse(url="/")


@router.get("/logout")
async def logout(request: Request) -> RedirectResponse:
    request.session.clear()
    return RedirectResponse(url="/login")
