from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Fight, WarcraftLogsReport
from web.deps import get_session, require_officer

router = APIRouter(prefix="/logs", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def logs_index(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    reports = list(
        await session.scalars(
            select(WarcraftLogsReport).order_by(WarcraftLogsReport.start_time.desc())
        )
    )
    return templates.TemplateResponse(
        "logs/index.html", {"request": request, "user": user, "reports": reports}
    )


@router.get("/{report_id}", response_class=HTMLResponse)
async def report_detail(
    request: Request,
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    report = await session.scalar(
        select(WarcraftLogsReport)
        .where(WarcraftLogsReport.id == report_id)
        .options(selectinload(WarcraftLogsReport.fights))
    )
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    fights = sorted(report.fights, key=lambda f: f.pull_number)
    return templates.TemplateResponse(
        "logs/report.html",
        {"request": request, "user": user, "report": report, "fights": fights},
    )


@router.get("/{report_id}/fights/{fight_id}", response_class=HTMLResponse)
async def fight_detail(
    request: Request,
    report_id: int,
    fight_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    fight = await session.scalar(
        select(Fight).where(Fight.id == fight_id, Fight.report_id == report_id)
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    return templates.TemplateResponse(
        "logs/fight.html", {"request": request, "user": user, "fight": fight}
    )
