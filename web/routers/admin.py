from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import OfficerEmail
from web.config import settings
from web.deps import get_session, require_super_admin

router = APIRouter(prefix="/admin", dependencies=[Depends(require_super_admin)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def admin_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> HTMLResponse:
    officers = list(
        await session.scalars(select(OfficerEmail).order_by(OfficerEmail.email))
    )
    return templates.TemplateResponse(
        "admin/index.html",
        {
            "request": request,
            "user": user,
            "officers": officers,
            "super_admin_email": settings.super_admin_email.lower(),
        },
    )


@router.post("/officers/add")
async def add_officer(
    email: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    email = email.strip().lower()
    existing = await session.scalar(
        select(OfficerEmail).where(OfficerEmail.email == email)
    )
    if existing is None:
        session.add(OfficerEmail(email=email, added_at=datetime.utcnow()))
        await session.commit()
    return RedirectResponse("/admin/", status_code=303)


@router.post("/officers/remove/{officer_id}")
async def remove_officer(
    officer_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    officer = await session.get(OfficerEmail, officer_id)
    if officer is None:
        raise HTTPException(status_code=404, detail="Not found")
    await session.delete(officer)
    await session.commit()
    return RedirectResponse("/admin/", status_code=303)
