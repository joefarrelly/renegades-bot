"""Builds a SimC profile string (gear plus, when available, a talents= line) to paste into
Raidbots' "SimC Addon" input tab: used by scripts/run_raidbots_sims.py, driven entirely from
the local DB (see RaiderCurrentGear/Raider.race/Raider.level).

`items` passed to build_simc_text must already be in the canonical shape
{"slot": <simc slug e.g. "main_hand">, "item_id", "name", "bonus_ids", "gem_ids", "enchant_id"} --
RaiderCurrentGear.slot is already simc-slug-shaped.
"""

import zlib
from datetime import datetime

# Version strings the in-game SimC addon stamps into its export header. Raidbots' "SimC Addon"
# tab appears to gate its verified/unverified badge on recognizing this header shape, separately
# from the checksum itself: these are just the addon/client version, not character data, so
# hardcoding them is safe, but they'll need bumping if a future WoW patch changes the TOC/build.
_SIMC_ADDON_VERSION = "12.1.0-02"
_WOW_VERSION_COMMENT = "12.1.0.69299, TOC 120100"


def simc_slug(text: str) -> str:
    return text.lower().replace("'", "").replace(" ", "_").replace("-", "_")


def _simc_class_token(class_name: str) -> str:
    """SimC's own class identifier has no separator between words at all (confirmed against a
    real in-game SimC-addon export for a Demon Hunter: `demonhunter="<name>"`, not
    `demon_hunter="<name>"` -- the latter, simc_slug()'s general convention, silently failed to
    parse at all on Raidbots, landing on "No character loaded" with no error banner). A dedicated
    helper since simc_slug() is correctly used elsewhere in this file (spec=, race=) with its
    underscore behavior.
    """
    return class_name.lower().replace(" ", "").replace("'", "")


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
    # `realm_slug` is Blizzard's own REST API slug convention (hyphenated, e.g.
    # "shattered-hand": see web/wowaudit_client.py:slugify_realm), reused here since it's already
    # stored on Raider -- but confirmed against a real in-game SimC-addon export that SimC's own
    # `server=` value is underscore-separated instead (`shattered_hand`), not Blizzard's hyphenated
    # form: a hyphenated value was silently accepted by Raidbots (no error banner) but produced a
    # report with no resolved realm/guild identity, which wowaudit's own wishlist-upload character
    # matching then rejected. Converting the separator here is equivalent to slugifying the
    # realm's real display name the way SimC itself would, since Blizzard's hyphens sit at exactly
    # the same word boundaries SimC's underscores would.
    simc_realm_slug = realm_slug.replace("-", "_")
    spec_slug = simc_slug(spec_name) if spec_name else ""
    lines = [
        f"# {profile['name']} - {spec_name or 'unknown'} - "
        f"{datetime.now():%Y-%m-%d %H:%M} - {region.upper()}/{realm_slug}",
        f"# SimC Addon {_SIMC_ADDON_VERSION}",
        f"# WoW {_WOW_VERSION_COMMENT}",
        "# Requires SimulationCraft 1000-01 or newer",
        "",
        f'{_simc_class_token(profile["class_name"])}="{profile["name"]}"',
        f"level={profile['level']}",
        f"race={simc_slug(profile['race_name'])}",
        f"region={region}",
        f"server={simc_realm_slug}",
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
