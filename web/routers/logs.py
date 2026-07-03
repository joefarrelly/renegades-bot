from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, func, select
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
            select(WarcraftLogsReport)
            .where(WarcraftLogsReport.ignored.is_(False))
            .order_by(WarcraftLogsReport.start_time.desc())
        )
    )
    return templates.TemplateResponse(
        "logs/index.html", {"request": request, "user": user, "reports": reports}
    )


@router.get("/{report_id}/latest", response_class=HTMLResponse)
async def latest_pull(
    request: Request,
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    """Renders this report's most recently ingested pull at a fixed URL (rather than
    redirecting to /fights/{pull_number}) so refreshing the same page during raid always
    shows whatever's newest, instead of getting stuck on the pull that was latest when the
    link was first clicked.
    """
    fight = await session.scalar(
        select(Fight)
        .where(Fight.report_id == report_id)
        .order_by(Fight.pull_number.desc())
        .limit(1)
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="No pulls ingested yet")
    return templates.TemplateResponse(
        "logs/fight.html",
        {
            "request": request,
            "user": user,
            "fight": fight,
            "latest_pull_number": fight.pull_number,
        },
    )


@router.get("/{report_id}/latest-pull-id")
async def latest_pull_id(
    report_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> dict:
    """Cheap poll target for the browser toast: just the highest pull_number ingested so far."""
    pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == report_id)
    )
    return {"pull_number": pull_number}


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
    # Marked ignored rather than deleted outright: the report still exists on WCL, so a hard
    # delete would just have the next raid-night poll re-ingest it from scratch.
    report.ignored = True
    await session.commit()
    return RedirectResponse("/logs/", status_code=303)


@router.get("/{report_id}/fights/{pull_number}", response_class=HTMLResponse)
async def fight_detail(
    request: Request,
    report_id: int,
    pull_number: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    fight = await session.scalar(
        select(Fight).where(
            Fight.pull_number == pull_number, Fight.report_id == report_id
        )
    )
    if fight is None:
        raise HTTPException(status_code=404, detail="Fight not found")
    latest_pull_number = await session.scalar(
        select(func.max(Fight.pull_number)).where(Fight.report_id == report_id)
    )
    return templates.TemplateResponse(
        "logs/fight.html",
        {
            "request": request,
            "user": user,
            "fight": fight,
            "latest_pull_number": latest_pull_number,
        },
    )
