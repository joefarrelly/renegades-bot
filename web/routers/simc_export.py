"""SimC Export tool: paste an armory realm/character and get back a SimC profile string (gear
plus, when one's configured, a talents= line) to paste into Raidbots as a Custom APL/SimC Addon
input -- the intended replacement for looking a character up by name/realm directly on Raidbots,
since that path has no way to override which spec's talents get simmed.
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


def _simc_slug(text: str) -> str:
    return text.lower().replace("'", "").replace(" ", "_").replace("-", "_")


def _build_simc_text(
    profile: dict,
    items: list[dict],
    realm_slug: str,
    spec_name: str,
    talent_string: str | None,
) -> str:
    spec_slug = _simc_slug(spec_name) if spec_name else ""
    lines = [
        f'{_simc_slug(profile["class_name"])}="{profile["name"]}"',
        f"level={profile['level']}",
        f"race={_simc_slug(profile['race_name'])}",
        f"region={settings.bnet_region}",
        f"server={realm_slug}",
        "role=",
        f"spec={spec_slug}",
        "",
    ]
    if talent_string:
        lines.append(f"talents={talent_string}")
    else:
        lines += [
            "# No talent preset configured for this class/spec in /settings/'s Loot tab --",
            "# paste an in-game 'Copy Loadout' export below:",
            "# talents=",
        ]
    lines.append("")
    for item in items:
        slot = _SLOT_SIMC_NAMES.get(item["slot"])
        if slot is None:
            continue
        parts = [f"id={item['item_id']}"]
        if item["enchant_id"]:
            parts.append(f"enchant_id={item['enchant_id']}")
        if item["gem_ids"]:
            parts.append("gem_id=" + "/".join(str(g) for g in item["gem_ids"]))
        if item["bonus_ids"]:
            parts.append("bonus_id=" + "/".join(str(b) for b in item["bonus_ids"]))
        lines.append(f"# {item['name']}")
        lines.append(f"{slot}=,{','.join(parts)}")
    return "\n".join(lines)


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
        context["result"] = _build_simc_text(
            profile,
            items,
            realm_slug,
            spec_name,
            preset.talent_string if preset else None,
        )
    return templates.TemplateResponse("admin/simc_export.html", context)
