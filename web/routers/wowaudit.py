from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.models import Tier, WowAuditRaid
from web.deps import get_session, require_officer
from web.wowaudit_client import fetch_raid_detail, fetch_upcoming_raids

router = APIRouter(prefix="/wowaudit", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")

# The guild raids Wed/Thu -- pulling the next 2 upcoming raid days covers exactly one raid week.
UPCOMING_RAID_DAYS = 2


# wowaudit's own per-character role (Tank/Heal/Ranged/Melee), display order for the lineup table.
ROLE_ORDER = {"Tank": 0, "Heal": 1, "Melee": 2, "Ranged": 3}

# Mythic raid size -- the in-game raid frame this view mirrors is a fixed 4x5 grid regardless of
# how many are actually selected, so unfilled slots render as empty rather than the grid shrinking.
RAID_FRAME_SIZE = 20


def _selection_grid(raid: WowAuditRaid) -> dict:
    """Builds a boss-by-character selection table from encounters[].selections (wowaudit's raw
    per-boss lineup data -- the same data its own "selections_image" is rendered from). Rows are
    every character referenced by at least one enabled encounter, sorted tank/healer/melee/ranged
    then by name within each group.
    """
    # Keyed by the top-level signup, not signup["character"] -- character.role is the character's
    # default/roster-configured role in wowaudit, while signup.role is their role for this
    # specific raid (e.g. flexing an offspec), which is what the lineup table should show.
    signup_by_character_id = {s["character"]["id"]: s for s in raid.signups}
    encounters = [e for e in raid.encounters if e.get("enabled")]

    row_order: list[int] = []
    seen: set[int] = set()
    per_encounter_selected: list[dict[int, bool]] = []
    for encounter in encounters:
        selected = {
            sel["character_id"]: sel["selected"]
            for sel in encounter.get("selections", [])
        }
        per_encounter_selected.append(selected)
        for character_id in selected:
            if character_id not in seen:
                seen.add(character_id)
                row_order.append(character_id)

    rows = []
    for character_id in row_order:
        signup = signup_by_character_id.get(character_id, {})
        character = signup.get("character", {"name": "Unknown"})
        role = signup.get("role", "")
        rows.append(
            {
                "character": character,
                "role": role,
                "selected": [
                    selected.get(character_id, False)
                    for selected in per_encounter_selected
                ],
            }
        )
    rows.sort(
        key=lambda row: (
            ROLE_ORDER.get(row["role"], len(ROLE_ORDER)),
            row["character"]["name"],
        )
    )
    return {"encounters": encounters, "rows": rows}


async def _setup_boss_order(session: AsyncSession, instance: str) -> dict[str, int]:
    """Maps lowercase boss name -> Boss.order for the raid tier matching wowaudit's instance
    name -- the fallback ordering used when a raid has no officer-set boss_order override (see
    WowAuditRaid.boss_order), rather than whatever order wowaudit's API happens to return
    encounters in.
    """
    tier = await session.scalar(
        select(Tier).options(selectinload(Tier.bosses)).where(Tier.name.ilike(instance))
    )
    if tier is None:
        return {}
    return {boss.name.lower(): boss.order for boss in tier.bosses}


def _encounter_rosters(raid: WowAuditRaid, setup_order: dict[str, int]) -> list[dict]:
    """For each enabled encounter, splits its selections into the in-game-style raid frame
    (selected, sorted tank/healer/melee/ranged then name, padded to a fixed 4x5 grid) and the
    bench (everyone else with a selection entry for that encounter, i.e. signed up but not
    picked for this specific boss). Encounters are ordered by raid.boss_order if an officer has
    set one for this specific raid night, else by setup_order (Boss.order from /setup/).
    """
    signup_by_character_id = {s["character"]["id"]: s for s in raid.signups}

    def _character_role(character_id: int) -> tuple[dict, str]:
        signup = signup_by_character_id.get(character_id, {})
        return signup.get("character", {"name": "Unknown"}), signup.get("role", "")

    encounters = [e for e in raid.encounters if e.get("enabled")]
    if raid.boss_order:
        order = {name: i for i, name in enumerate(raid.boss_order)}
    else:
        order = setup_order
    encounters.sort(key=lambda e: order.get(e["name"].lower(), len(order)))

    rosters = []
    for encounter in encounters:
        selected_ids = []
        benched_ids = []
        for sel in encounter.get("selections", []):
            (selected_ids if sel["selected"] else benched_ids).append(
                sel["character_id"]
            )

        def _sort_key(character_id: int) -> tuple[int, str]:
            character, role = _character_role(character_id)
            return (ROLE_ORDER.get(role, len(ROLE_ORDER)), character["name"])

        selected_ids.sort(key=_sort_key)
        benched_ids.sort(key=_sort_key)

        slots = []
        for cid in selected_ids:
            character, role = _character_role(cid)
            slots.append({**character, "role": role})
        slots += [None] * (RAID_FRAME_SIZE - len(slots))
        rosters.append(
            {
                "name": encounter["name"],
                "slots": slots,
                "benched": [_character_role(cid)[0] for cid in benched_ids],
            }
        )
    return rosters


def _swap_list(rosters: list[dict]) -> list[dict]:
    """Who swaps in/out of the selected 20 between each consecutive boss, in the same order the
    rosters are displayed in.
    """
    transitions = []
    for previous, current in zip(rosters, rosters[1:]):
        previous_ids = {c["id"]: c for c in previous["slots"] if c}
        current_ids = {c["id"]: c for c in current["slots"] if c}
        swapped_out = sorted(
            (c for cid, c in previous_ids.items() if cid not in current_ids),
            key=lambda c: c["name"],
        )
        swapped_in = sorted(
            (c for cid, c in current_ids.items() if cid not in previous_ids),
            key=lambda c: c["name"],
        )
        if swapped_out or swapped_in:
            transitions.append(
                {
                    "from": previous["name"],
                    "to": current["name"],
                    "out": swapped_out,
                    "in": swapped_in,
                }
            )
    return transitions


@router.get("/{raid_id}", response_class=HTMLResponse)
async def wowaudit_raid_detail(
    raid_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    raid = await session.get(WowAuditRaid, raid_id)
    if raid is None:
        raise HTTPException(status_code=404, detail="Raid not found")
    setup_order = await _setup_boss_order(session, raid.instance)
    rosters = _encounter_rosters(raid, setup_order)
    return templates.TemplateResponse(
        "wowaudit/raid_detail.html",
        {
            "request": request,
            "user": user,
            "raid": raid,
            "rosters": rosters,
            "swaps": _swap_list(rosters),
        },
    )


@router.post("/{raid_id}/boss-order")
async def set_boss_order(
    raid_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> JSONResponse:
    raid = await session.get(WowAuditRaid, raid_id)
    if raid is None:
        raise HTTPException(status_code=404, detail="Raid not found")
    data = await request.json()
    raid.boss_order = [name.lower() for name in data.get("names", [])]
    await session.commit()
    return JSONResponse({"ok": True})


@router.get("/", response_class=HTMLResponse)
async def wowaudit_overview(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    raids = list(
        await session.scalars(select(WowAuditRaid).order_by(WowAuditRaid.date))
    )
    for raid in raids:
        raid.selection_grid = _selection_grid(raid)
    return templates.TemplateResponse(
        "wowaudit/index.html",
        {"request": request, "user": user, "raids": raids, "error": None},
    )


@router.post("/sync", response_model=None)
async def trigger_sync(
    request: Request,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse | HTMLResponse:
    existing = list(
        await session.scalars(select(WowAuditRaid).order_by(WowAuditRaid.date))
    )
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            upcoming = await fetch_upcoming_raids(client)
            details = [
                await fetch_raid_detail(client, raid["id"])
                for raid in upcoming[:UPCOMING_RAID_DAYS]
            ]
        except httpx.HTTPStatusError as exc:
            error = (
                f"wowaudit API error: {exc.response.status_code} {exc.response.text}"
            )
            return templates.TemplateResponse(
                "wowaudit/index.html",
                {"request": request, "user": user, "raids": existing, "error": error},
                status_code=502,
            )
        except httpx.HTTPError as exc:
            return templates.TemplateResponse(
                "wowaudit/index.html",
                {
                    "request": request,
                    "user": user,
                    "raids": existing,
                    "error": f"Could not reach wowaudit: {exc}",
                },
                status_code=502,
            )

    now = datetime.now(timezone.utc)
    existing_by_wowaudit_id = {row.wowaudit_id: row for row in existing}
    fetched_ids = {raid["id"] for raid in details}

    # Upsert by wowaudit_id rather than delete-all-then-insert, so an officer's boss_order
    # override (set via the reorder arrows in /wowaudit/{id}) survives a re-sync instead of
    # being wiped every time.
    for raid in details:
        row = existing_by_wowaudit_id.get(raid["id"])
        if row is None:
            row = WowAuditRaid(wowaudit_id=raid["id"])
            session.add(row)
        row.date = raid["date"]
        row.start_time = raid["start_time"]
        row.end_time = raid["end_time"]
        row.instance = raid["instance"]
        row.difficulty = raid["difficulty"]
        row.signups = raid["signups"]
        row.encounters = raid["encounters"]
        row.synced_at = now

    # Drop raids that have fallen out of the upcoming window (e.g. already happened).
    for row in existing:
        if row.wowaudit_id not in fetched_ids:
            await session.delete(row)

    await session.commit()
    return RedirectResponse("/wowaudit/", status_code=303)
