"""SimC Export tool: paste an armory realm/character and get back a SimC profile string (gear
plus, when one's configured, a talents= line) to paste into Raidbots as a Custom APL/SimC Addon
input. The profile-building logic itself lives in shared/simc_profile.py, shared with
scripts/run_raidbots_sims.py's DB-driven equivalent for real raiders -- this router's own job is
just translating a live Blizzard armory lookup into that shared function's canonical shape.
"""

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot import blizzard
from shared.class_data import CLASS_SPECS
from shared.models import SimcTalentPreset
from shared.simc_profile import build_simc_text
from web.config import settings
from web.deps import get_session, require_real_super_admin
from web.wowaudit_client import slugify_realm

router = APIRouter(
    prefix="/admin/simc-export", dependencies=[Depends(require_real_super_admin)]
)
templates = Jinja2Templates(directory="web/templates")

# Blizzard's equipment slot enum -> the slot key SimC profiles use.
_SLOT_SIMC_NAMES = {
    "HEAD": "head",
    "NECK": "neck",
    "SHOULDER": "shoulder",
    "SHIRT": "shirt",
    "CHEST": "chest",
    "WAIST": "waist",
    "LEGS": "legs",
    "FEET": "feet",
    "WRIST": "wrist",
    "HANDS": "hands",
    "FINGER_1": "finger1",
    "FINGER_2": "finger2",
    "TRINKET_1": "trinket1",
    "TRINKET_2": "trinket2",
    "BACK": "back",
    "MAIN_HAND": "main_hand",
    "OFF_HAND": "off_hand",
}


def _translate_items(items: list[dict]) -> list[dict]:
    """Blizzard's raw equipment entries (Blizzard slot enum) -> shared.simc_profile's canonical
    item shape (simc-slug slot), dropping any slot with no entry in _SLOT_SIMC_NAMES (e.g. a
    tabard, which SimC has no use for).
    """
    translated = []
    for item in items:
        slot = _SLOT_SIMC_NAMES.get(item["slot"])
        if slot is None:
            continue
        translated.append({**item, "slot": slot})
    return translated


@router.get("/", response_class=HTMLResponse)
async def index(
    request: Request, user: dict = Depends(require_real_super_admin)
) -> HTMLResponse:
    return templates.TemplateResponse(
        "admin/simc_export.html", {"request": request, "user": user}
    )


@router.post("/", response_class=HTMLResponse)
async def generate(
    request: Request,
    realm: str = Form(...),
    name: str = Form(...),
    spec_override: str = Form(""),
    session: AsyncSession = Depends(get_session),
    user: dict = Depends(require_real_super_admin),
) -> HTMLResponse:
    realm_slug = slugify_realm(realm)
    token = await blizzard.get_token()
    async with httpx.AsyncClient(timeout=15) as client:
        profile = await blizzard.fetch_character_profile_summary(
            client, token, realm_slug, name
        )
        items = (
            await blizzard.fetch_character_equipment_full(
                client, token, realm_slug, name
            )
            if profile
            else []
        )

    context = {
        "request": request,
        "user": user,
        "realm": realm,
        "name": name,
        "error": None if profile else f"Could not find {name} on {realm}.",
        "spec_options": CLASS_SPECS.get(profile["class_name"], []) if profile else [],
        "selected_spec": None,
        "result": None,
    }
    if profile:
        spec_name = spec_override or profile["spec_name"] or ""
        context["selected_spec"] = spec_name
        preset = await session.scalar(
            select(SimcTalentPreset).where(
                SimcTalentPreset.wow_class == profile["class_name"],
                SimcTalentPreset.spec == spec_name,
            )
        )
        context["result"] = build_simc_text(
            profile,
            _translate_items(items),
            realm_slug,
            settings.bnet_region,
            spec_name,
            preset.talent_string if preset else None,
        )
    return templates.TemplateResponse("admin/simc_export.html", context)
