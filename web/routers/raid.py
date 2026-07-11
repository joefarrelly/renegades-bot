from collections import Counter
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from shared.class_data import ARMOR_TYPE, CLASS_DEFAULT_ROLE, TIER_TOKEN
from shared.models import Raider, Tier, WowAuditRaid
from web.deps import get_session, require_officer
from web.discord_client import (
    fetch_user_tag,
    find_feedback_channel_candidates,
    find_feedback_channel_for_member,
)
from web.wowaudit_client import (
    fetch_characters,
    fetch_raid_detail,
    fetch_upcoming_raids,
)

router = APIRouter(prefix="/raid", dependencies=[Depends(require_officer)])
templates = Jinja2Templates(directory="web/templates")


def _err(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}"


def _ok(url: str, msg: str) -> str:
    return f"{url}?msg={quote(msg)}&type=success"


VALID_ROLES = {"tank", "healer", "ranged", "melee"}

# The guild raids Wed/Thu -- pulling the next 2 upcoming raid days covers exactly one raid week.
UPCOMING_RAID_DAYS = 2

# wowaudit's own per-character role (Tank/Heal/Ranged/Melee), display order for the lineup table.
ROLE_ORDER = {"Tank": 0, "Heal": 1, "Melee": 2, "Ranged": 3}

# Mythic raid size -- the in-game raid frame this view mirrors is a fixed 4x5 grid regardless of
# how many are actually selected, so unfilled slots render as empty rather than the grid shrinking.
RAID_FRAME_SIZE = 20


def _roster_stats(raiders: list[Raider]) -> dict:
    composition: Counter = Counter()
    armor: Counter = Counter()
    tokens: Counter = Counter()

    for r in raiders:
        composition[r.role] += 1
        armor_type = ARMOR_TYPE.get(r.wow_class, "Unknown")
        armor[armor_type] += 1
        token = TIER_TOKEN.get(r.wow_class, "Unknown")
        tokens[token] += 1

    return {
        "composition": {
            "Tank": composition["tank"],
            "Healer": composition["healer"],
            "Ranged": composition["ranged"],
            "Melee": composition["melee"],
            "Total": sum(composition.values()),
        },
        "armor": {k: armor[k] for k in ("Cloth", "Leather", "Mail", "Plate")},
        "tokens": {k: tokens[k] for k in ("Dreadful", "Mystic", "Venerated", "Zenith")},
    }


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


async def _index_context(
    request: Request,
    session: AsyncSession,
    user: dict,
    show_all: bool = False,
) -> dict[str, Any]:
    raids = list(
        await session.scalars(select(WowAuditRaid).order_by(WowAuditRaid.date))
    )
    for raid in raids:
        raid.selection_grid = _selection_grid(raid)

    query = select(Raider).order_by(Raider.character_name)
    if not show_all:
        query = query.where(Raider.is_active == True)  # noqa: E712
    raiders = list(await session.scalars(query))

    all_raiders = list(
        await session.scalars(
            select(Raider)
            .where(Raider.is_active == True)  # noqa: E712
            .order_by(Raider.character_name)
        )
    )

    return {
        "request": request,
        "user": user,
        "raids": raids,
        "raiders": raiders,
        "show_all": show_all,
        "stats": _roster_stats(all_raiders),
    }


@router.get("/", response_class=HTMLResponse)
async def raid_index(
    request: Request,
    show_all: bool = False,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> HTMLResponse:
    return templates.TemplateResponse(
        "raid/index.html", await _index_context(request, session, user, show_all)
    )


@router.post("/sync", response_model=None)
async def sync_raids(
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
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
            return RedirectResponse(_err("/raid/", error), status_code=303)
        except httpx.HTTPError as exc:
            return RedirectResponse(
                _err("/raid/", f"Could not reach wowaudit: {exc}"), status_code=303
            )

    now = datetime.now(timezone.utc)
    existing_by_wowaudit_id = {row.wowaudit_id: row for row in existing}
    fetched_ids = {raid["id"] for raid in details}

    # Upsert by wowaudit_id rather than delete-all-then-insert, so an officer's boss_order
    # override (set via the reorder arrows in /raid/{id}) survives a re-sync instead of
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
    return RedirectResponse(
        _ok(
            "/raid/",
            f"Synced {len(details)} upcoming raid{'s' if len(details) != 1 else ''}.",
        ),
        status_code=303,
    )


@router.post("/roster/sync", response_model=None)
async def sync_roster(
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            characters = await fetch_characters(client)
        except httpx.HTTPStatusError as exc:
            error = (
                f"wowaudit API error: {exc.response.status_code} {exc.response.text}"
            )
            return RedirectResponse(_err("/raid/", error), status_code=303)
        except httpx.HTTPError as exc:
            return RedirectResponse(
                _err("/raid/", f"Could not reach wowaudit: {exc}"), status_code=303
            )

    existing = list(await session.scalars(select(Raider)))
    existing_by_name = {r.character_name: r for r in existing}
    fetched_names = {c["name"] for c in characters}

    for char in characters:
        raider = existing_by_name.get(char["name"])
        if raider is None:
            raider = Raider(
                character_name=char["name"],
                realm_slug=char["realm"],
                wow_class=char["class"],
                role=CLASS_DEFAULT_ROLE.get(char["class"], "melee"),
            )
            session.add(raider)
        else:
            raider.realm_slug = char["realm"]
            raider.wow_class = char["class"]
            raider.is_active = True

    # wowaudit's tracked characters are the real raid roster -- anyone no longer in that
    # list has left the roster, same as clicking Deactivate manually.
    deactivated = 0
    for raider in existing:
        if raider.is_active and raider.character_name not in fetched_names:
            raider.is_active = False
            raider.discord_id = None
            raider.discord_tag = None
            deactivated += 1

    await session.commit()
    msg = f"Synced {len(characters)} raiders from wowaudit."
    if deactivated:
        msg += f" {deactivated} deactivated (no longer tracked)."
    return RedirectResponse(_ok("/raid/", msg), status_code=303)


@router.post("/roster/{raider_id}/role")
async def update_role(
    raider_id: int,
    role: str = Form(...),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    if role not in VALID_ROLES:
        raise HTTPException(status_code=422, detail="Invalid role")
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.role = role
    await session.commit()
    return RedirectResponse("/raid/", status_code=303)


@router.post("/roster/{raider_id}/unlink")
async def unlink_raider(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_officer),
) -> RedirectResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")
    raider.discord_id = None
    raider.discord_tag = None
    await session.commit()
    return RedirectResponse("/raid/", status_code=303)


@router.post("/roster/{raider_id}/link-discord", response_model=None)
async def link_discord(
    raider_id: int,
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    async with httpx.AsyncClient(timeout=15) as client:
        candidates = await find_feedback_channel_candidates(
            client, raider.character_name
        )

    if not candidates:
        error = (
            f"No Feedbacks channel found for {raider.character_name}."
            if candidates is None
            else f"No non-officer member found with access to {raider.character_name}'s Feedbacks channel."
        )
        return RedirectResponse(_err("/raid/", error), status_code=303)
    if len(candidates) > 1:
        error = (
            f"{len(candidates)} members have access to {raider.character_name}'s "
            "Feedbacks channel; use the manual link field instead."
        )
        return RedirectResponse(_err("/raid/", error), status_code=303)

    discord_id = candidates[0]["id"]
    already_used = await session.scalar(
        select(Raider).where(Raider.discord_id == discord_id, Raider.id != raider.id)
    )
    if already_used is not None:
        error = f"Discord user is already linked to {already_used.character_name}."
        return RedirectResponse(_err("/raid/", error), status_code=303)

    raider.discord_id = discord_id
    raider.discord_tag = candidates[0]["tag"]
    await session.commit()
    return RedirectResponse(
        _ok("/raid/", f"Linked {raider.character_name} via feedback channel."),
        status_code=303,
    )


@router.post("/roster/{raider_id}/link-discord-manual", response_model=None)
async def link_discord_manual(
    raider_id: int,
    discord_id: str = Form(...),
    session: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    raider = await session.get(Raider, raider_id)
    if raider is None:
        raise HTTPException(status_code=404, detail="Raider not found")

    discord_id = discord_id.strip()
    if not discord_id.isdigit():
        return RedirectResponse(
            _err("/raid/", "Discord ID must be numeric."), status_code=303
        )

    already_used = await session.scalar(
        select(Raider).where(Raider.discord_id == discord_id, Raider.id != raider.id)
    )
    if already_used is not None:
        error = f"Discord user is already linked to {already_used.character_name}."
        return RedirectResponse(_err("/raid/", error), status_code=303)

    async with httpx.AsyncClient(timeout=15) as client:
        channel_name = await find_feedback_channel_for_member(client, discord_id)
        if channel_name is None:
            error = "No Feedbacks channel found with that Discord user; not linked."
            return RedirectResponse(_err("/raid/", error), status_code=303)
        raider.discord_tag = await fetch_user_tag(client, discord_id)

    raider.discord_id = discord_id
    await session.commit()
    return RedirectResponse(
        _ok("/raid/", f"Linked {raider.character_name}: found in #{channel_name}."),
        status_code=303,
    )


@router.get("/{raid_id}", response_class=HTMLResponse)
async def raid_detail(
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
        "raid/detail.html",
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
