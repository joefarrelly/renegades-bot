"""Builds a SimC profile string (gear plus, when available, a talents= line) to paste into
Raidbots' "SimC Addon" input tab -- shared by web/routers/simc_export.py (the standalone officer
tool, driven by a live Blizzard armory lookup) and scripts/run_raidbots_sims.py (driven entirely
from the local DB, see RaiderCurrentGear/Raider.race/Raider.level) so both build byte-identical
output from whichever source of {profile, items} they have.

`items` passed to build_simc_text must already be in the canonical shape
{"slot": <simc slug e.g. "main_hand">, "item_id", "name", "bonus_ids", "gem_ids", "enchant_id"} --
callers translate their own native slot representation (Blizzard's raw equipment-slot enum, or
RaiderCurrentGear.slot, which is already simc-slug-shaped) before calling this.
"""

import zlib
from datetime import datetime

# Version strings the in-game SimC addon stamps into its export header. Raidbots' "SimC Addon"
# tab appears to gate its verified/unverified badge on recognizing this header shape, separately
# from the checksum itself -- these are just the addon/client version, not character data, so
# hardcoding them is safe, but they'll need bumping if a future WoW patch changes the TOC/build.
_SIMC_ADDON_VERSION = "12.1.0-01"
_WOW_VERSION_COMMENT = "12.0.7.68887, TOC 120007"


def simc_slug(text: str) -> str:
    return text.lower().replace("'", "").replace(" ", "_").replace("-", "_")


def simc_addon_checksum(body: str) -> str:
    """Replicate the Adler-32 checksum the in-game SimC addon appends to its export, so
    Raidbots' "SimC Addon" tab shows the pasted profile as verified rather than unverified.
    `body` must be the exact text the checksum is computed over, including its one trailing
    newline (see Simulationcraft/core.lua's GetSimcProfile: checksum is taken right before the
    `# Checksum: <hex>` line is appended, over the un-doubled-pipe form of everything before it).
    """
    return format(zlib.adler32(body.replace("||", "|").encode("utf-8")), "x")


def build_simc_text(
    profile: dict,
    items: list[dict],
    realm_slug: str,
    region: str,
    spec_name: str,
    talent_string: str | None,
) -> str:
    spec_slug = simc_slug(spec_name) if spec_name else ""
    lines = [
        f"# {profile['name']} - {spec_name or 'unknown'} - "
        f"{datetime.now():%Y-%m-%d %H:%M} - {region.upper()}/{realm_slug}",
        f"# SimC Addon {_SIMC_ADDON_VERSION}",
        f"# WoW {_WOW_VERSION_COMMENT}",
        "# Requires SimulationCraft 1000-01 or newer",
        "",
        f'{simc_slug(profile["class_name"])}="{profile["name"]}"',
        f"level={profile['level']}",
        f"race={simc_slug(profile['race_name'])}",
        f"region={region}",
        f"server={realm_slug}",
        "role=",
        "professions=",
        f"spec={spec_slug}",
        f"# loot_spec={spec_slug}",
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
        parts = [f"id={item['item_id']}"]
        if item["enchant_id"]:
            parts.append(f"enchant_id={item['enchant_id']}")
        if item["gem_ids"]:
            parts.append("gem_id=" + "/".join(str(g) for g in item["gem_ids"]))
        if item["bonus_ids"]:
            parts.append("bonus_id=" + "/".join(str(b) for b in item["bonus_ids"]))
        lines.append(f"# {item['name']}")
        lines.append(f"{item['slot']}=,{','.join(parts)}")
    body = "\n".join(lines) + "\n"
    return body + f"# Checksum: {simc_addon_checksum(body)}"
