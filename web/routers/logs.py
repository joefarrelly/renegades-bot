from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Fight, FightRawEvents, WarcraftLogsReport
from web.deps import get_session, require_officer, require_super_admin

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


@router.post("/{report_id}/delete")
async def delete_report(
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    report = await session.get(WarcraftLogsReport, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    fight_ids = list(
        await session.scalars(select(Fight.id).where(Fight.report_id == report_id))
    )
    await session.execute(
        delete(FightRawEvents).where(FightRawEvents.fight_id.in_(fight_ids))
    )
    await session.execute(delete(Fight).where(Fight.report_id == report_id))
    await session.delete(report)
    await session.commit()
    return RedirectResponse("/logs/", status_code=303)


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
