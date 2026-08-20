"""/boes/ -- officer-facing BoE item tracker (open to any officer).

Drops are logged from Discord via `/boe_looted` (bot/cogs/boes.py), not created here. This page
drives the sale/payout lifecycle afterwards: Mark Sold (enters the gold amount), then two
independent payout legs once sold -- Mark Traded to Player (`BoeItem.gold_traded`, the raider's
20% cut handed to them in-game) and Mark Deposited to Bank (`BoeItem.guild_cut_deposited`, the
guild's 80% cut banked) -- plus Delete. All three "Mark ..." actions confirm via `openConfirm`
first, since none of them has an undo route short of deleting the whole entry.

Notification for all three legs is posted by `bot/cogs/boes.py`'s `notify_loop` (1 min poll), not
from here, so a mark lands in Discord within a minute. The first two go to the raider's own
Feedbacks channel; the deposit notification always goes to `DISCORD_BOE_FALLBACK_CHANNEL_ID` with
no @mention, since it's officer bookkeeping about the guild's cut rather than something owed to
the raider. When a raider has no Feedbacks channel (true for some officers), all raider-facing BoE
notifications fall back to that same channel with the raider `@mentioned` instead
(`bot/cogs/boes.py:_target_channel`).

`BoeItem.notes` (POST /boes/{id}/notes) is editable inline from this table, super-admin only
(`require_super_admin`, not the page's own `require_officer`): it's normally set once via
`/boe_looted`'s optional `notes` param, but this lets the item's original looter go back and
add/correct it later (e.g. an entry logged before this field existed, or a typo), without needing
a DB shell. Any other officer sees the same cell as plain read-only text.
"""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from shared.models import BoeItem
from web.deps import get_session, require_officer, require_super_admin
from web.season import resolve_season

router = APIRouter(prefix="/boes", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


@router.get("/", response_class=HTMLResponse)
async def boes_index(
    request: Request,
    expansion: str | None = None,
    season: str | None = None,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    all_seasons, season = await resolve_season(session, expansion, season)

    query = select(BoeItem).options(joinedload(BoeItem.raider))
    if season is not None:
        query = query.where(BoeItem.season_id == season.id)
    boes = list(await session.scalars(query.order_by(BoeItem.looted_at.desc())))
    return templates.TemplateResponse(
        "boes/index.html",
        {
            "request": request,
            "user": user,
            "boes": boes,
            "all_seasons": all_seasons,
            "current_season": season,
        },
    )


@router.post("/{boe_id}/sell")
async def mark_sold(
    boe_id: int,
    sale_amount: int = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe and boe.sold_at is None:
        boe.sale_amount = sale_amount
        boe.sold_at = datetime.now(timezone.utc)
        boe.notification_sent = False
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/traded")
async def mark_traded(
    boe_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe and boe.sold_at is not None and not boe.gold_traded:
        boe.gold_traded = True
        boe.gold_traded_at = datetime.now(timezone.utc)
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/deposit")
async def mark_deposited(
    boe_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe and boe.sold_at is not None and not boe.guild_cut_deposited:
        boe.guild_cut_deposited = True
        boe.guild_cut_deposited_at = datetime.now(timezone.utc)
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/notes")
async def update_notes(
    boe_id: int,
    notes: str = Form(""),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_super_admin),
) -> RedirectResponse:
    """Super-admin-only inline edit of BoeItem.notes: see module docstring for why this isn't
    open to every officer the rest of /boes/ is.
    """
    boe = await session.get(BoeItem, boe_id)
    if boe:
        stripped = notes.strip()
        boe.notes = stripped[:200] if stripped else None
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)


@router.post("/{boe_id}/delete")
async def delete_boe(
    boe_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    boe = await session.get(BoeItem, boe_id)
    if boe:
        await session.delete(boe)
        await session.commit()
    return RedirectResponse(url="/boes/", status_code=303)
