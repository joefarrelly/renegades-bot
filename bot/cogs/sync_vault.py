"""Syncs each active raider's weekly Great Vault progress (Raid + Mythic+ + World rows) from the
Blizzard API, running every 2 hours on the clock (00:00, 02:00, ... 22:00 UTC). See
shared/models.py:WeeklyVault for why this needs a periodic sync rather than being computed live
like the Kills tracker. The Mythic+ row additionally merges in raider.io's weekly runs
(bot/raiderio_client.py, no auth needed) via `_merge_mplus_runs` below: Blizzard's own API is
confirmed live to under-report a character's completed keystone runs some weeks, in a way
raider.io's data can fill in (and vice versa -- neither source alone is complete).

The same 2-hour loop also drives sync_kills()/sync_mounts()/sync_gear() (see run_checks_sync()
below) -- those used to only run as part of the nightly 1am UTC loop in bot/cogs/sync_kills.py,
but /checks/'s Kills, Mounts and current-gear columns (Venomforged, upgrades left, non-Myth)
benefit from the same tighter cadence Vault already has, so they were folded in here rather than
kept on two different schedules.
"""

import datetime
import logging
from collections import defaultdict

import httpx
from discord.ext import commands, tasks
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from bot.blizzard import (
    crest_totals_from_statistics,
    delve_clears_from_statistics,
    fetch_character_achievement_statistics,
    fetch_character_completed_quest_ids,
    fetch_character_dungeon_encounters,
    fetch_character_last_login,
    fetch_character_mplus_current_period,
    fetch_character_raid_encounters,
    get_token,
)
from bot.cogs.mounts import sync_mounts
from bot.cogs.sync_kills import sync_gear, sync_kills
from bot.loop_guard import keep_loop_alive
from bot.raiderio_client import fetch_character_mplus_weekly_runs
from shared.app_settings import (
    reset_vault_toggles_if_new_season,
    touch_checks_synced_at,
)
from shared.database import AsyncSessionLocal
from shared.models import Boss, Raider, Tier, WeeklyVault
from shared.roster import history_sync_scope
from shared.season_resolution import current_season
from shared.vault import DUNGEON_DIFFICULTY_RANK, LONDON, RESET_TIME, current_week_start

log = logging.getLogger(__name__)

# Every 2 hours on the clock (00:00, 02:00, ... 22:00 UTC) rather than a plain
# `tasks.loop(hours=2)` interval, which runs 2 hours after whenever the bot process last started
#: a fixed schedule matches the nightly sync loop's `time=` convention (bot/cogs/sync_kills.py)
# and gives predictable sync times regardless of restarts.
SYNC_TIMES = [
    datetime.time(hour=h, tzinfo=datetime.timezone.utc) for h in range(0, 24, 2)
]

# Prey Hunt targets, the 3 real repeatable difficulty tiers only: excludes one-off story quests
# also filed under Blizzard's "Prey" quest category (id 656). Sourced from the community
# SavedInstances addon's Modules/Progress.lua (`mn-prey-normal`/`-hard`/`-nightmare`), not
# Blizzard's own API, since several of these ids 404 against Blizzard's quest-data endpoint
# despite being real, confirmed-completable quests. Each entry is one activity in its own right
# (a raider can complete more than one different target in the same week).
_PREY_QUEST_IDS = {
    # Normal
    91095: "Prey: Magister Sunbreaker (Normal)",
    91096: "Prey: Magistrix Emberlash (Normal)",
    91097: "Prey: Senior Tinker Ozwold (Normal)",
    91098: "Prey: L-N-0R the Recycler (Normal)",
    91099: "Prey: Mordril Shadowfell (Normal)",
    91100: "Prey: Deliah Gloomsong (Normal)",
    91101: "Prey: Phaseblade Talasha (Normal)",
    91102: "Prey: Nexus-Edge Hadim (Normal)",
    91103: "Prey: Jo'zolo the Breaker (Normal)",
    91104: "Prey: Zadu, Fist of Nalorakk (Normal)",
    91105: "Prey: The Talon of Jan'alai (Normal)",
    91106: "Prey: The Wing of Akil'zon (Normal)",
    91107: "Prey: Ranger Swiftglade (Normal)",
    91108: "Prey: Lieutenant Blazewing (Normal)",
    91109: "Prey: Petyoll the Razorleaf (Normal)",
    91110: "Prey: Lamyne of the Undercroft (Normal)",
    91111: "Prey: High Vindicator Vureem (Normal)",
    91112: "Prey: Crusader Luxia Maxwell (Normal)",
    91113: "Prey: Praetor Singularis (Normal)",
    91114: "Prey: Consul Nebulor (Normal)",
    91115: "Prey: Executor Kaenius (Normal)",
    91116: "Prey: Imperator Enigmalia (Normal)",
    91117: "Prey: Knight-Errant Bloodshatter (Normal)",
    91118: "Prey: Vylenna the Defector (Normal)",
    91119: "Prey: Lost Theldrin (Normal)",
    91120: "Prey: Neydra the Starving (Normal)",
    91121: "Prey: Thornspeaker Edgath (Normal)",
    91122: "Prey: Thorn-Witch Liset (Normal)",
    91123: "Prey: Grothoz, the Burning Shadow (Normal)",
    91124: "Prey: Dengzag, the Darkened Blaze (Normal)",
    # Hard
    91210: "Prey: Magister Sunbreaker (Hard)",
    91212: "Prey: Magistrix Emberlash (Hard)",
    91214: "Prey: Senior Tinker Ozwold (Hard)",
    91216: "Prey: L-N-0R the Recycler (Hard)",
    91218: "Prey: Mordril Shadowfell (Hard)",
    91220: "Prey: Deliah Gloomsong (Hard)",
    91222: "Prey: Phaseblade Talasha (Hard)",
    91224: "Prey: Nexus-Edge Hadim (Hard)",
    91226: "Prey: Jo'zolo the Breaker (Hard)",
    91228: "Prey: Zadu, Fist of Nalorakk (Hard)",
    91230: "Prey: The Talon of Jan'alai (Hard)",
    91232: "Prey: The Wing of Akil'zon (Hard)",
    91234: "Prey: Ranger Swiftglade (Hard)",
    91236: "Prey: Lieutenant Blazewing (Hard)",
    91238: "Prey: Petyoll the Razorleaf (Hard)",
    91240: "Prey: Lamyne of the Undercroft (Hard)",
    91242: "Prey: High Vindicator Vureem (Hard)",
    91243: "Prey: Crusader Luxia Maxwell (Hard)",
    91244: "Prey: Praetor Singularis (Hard)",
    91245: "Prey: Consul Nebulor (Hard)",
    91246: "Prey: Executor Kaenius (Hard)",
    91247: "Prey: Imperator Enigmalia (Hard)",
    91248: "Prey: Knight-Errant Bloodshatter (Hard)",
    91249: "Prey: Vylenna the Defector (Hard)",
    91250: "Prey: Lost Theldrin (Hard)",
    91251: "Prey: Neydra the Starving (Hard)",
    91252: "Prey: Thornspeaker Edgath (Hard)",
    91253: "Prey: Thorn-Witch Liset (Hard)",
    91254: "Prey: Grothoz, the Burning Shadow (Hard)",
    91255: "Prey: Dengzag, the Darkened Blaze (Hard)",
    # Nightmare
    91211: "Prey: Magister Sunbreaker (Nightmare)",
    91213: "Prey: Magistrix Emberlash (Nightmare)",
    91215: "Prey: Senior Tinker Ozwold (Nightmare)",
    91217: "Prey: L-N-0R the Recycler (Nightmare)",
    91219: "Prey: Mordril Shadowfell (Nightmare)",
    91221: "Prey: Deliah Gloomsong (Nightmare)",
    91223: "Prey: Phaseblade Talasha (Nightmare)",
    91225: "Prey: Nexus-Edge Hadim (Nightmare)",
    91227: "Prey: Jo'zolo the Breaker (Nightmare)",
    91229: "Prey: Zadu, Fist of Nalorakk (Nightmare)",
    91231: "Prey: The Talon of Jan'alai (Nightmare)",
    91233: "Prey: The Wing of Akil'zon (Nightmare)",
    91235: "Prey: Ranger Swiftglade (Nightmare)",
    91237: "Prey: Lieutenant Blazewing (Nightmare)",
    91239: "Prey: Petyoll the Razorleaf (Nightmare)",
    91241: "Prey: Lamyne of the Undercroft (Nightmare)",
    91256: "Prey: High Vindicator Vureem (Nightmare)",
    91257: "Prey: Crusader Luxia Maxwell (Nightmare)",
    91258: "Prey: Praetor Singularis (Nightmare)",
    91259: "Prey: Consul Nebulor (Nightmare)",
    91260: "Prey: Executor Kaenius (Nightmare)",
    91261: "Prey: Imperator Enigmalia (Nightmare)",
    91262: "Prey: Knight-Errant Bloodshatter (Nightmare)",
    91263: "Prey: Vylenna the Defector (Nightmare)",
    91264: "Prey: Lost Theldrin (Nightmare)",
    91265: "Prey: Neydra the Starving (Nightmare)",
    91266: "Prey: Thornspeaker Edgath (Nightmare)",
    91267: "Prey: Thorn-Witch Liset (Nightmare)",
    91268: "Prey: Grothoz, the Burning Shadow (Nightmare)",
    91269: "Prey: Dengzag, the Darkened Blaze (Nightmare)",
    # Season 2 additions, found 2026-08-17 by diffing live /data/wow/quest/category/656 against
    # this dict. Only these 8 matched the existing "Prey: <name> (<difficulty>)" pattern; several
    # other new ids in the category (91277, 92177-92182, 92926, 92945, 93043, 93086, 94446) don't
    # fit that pattern and were left out -- 94446 in particular is the already-known "A
    # Nightmarish Task" reward-pick wrapper, not a real target, same as the Meta Quest wrappers.
    95021: "Prey: Janoa the Fang (Nightmare)",
    95022: "Prey: Kursak the Coiled (Nightmare)",
    95023: "Prey: Batani the Scaled (Nightmare)",
    95024: "Prey: Kadani the Claw (Nightmare)",
    97124: "Prey: Target 31 (Hard)",
    97125: "Prey: Target 32 (Hard)",
    97126: "Prey: Target 33 (Hard)",
    97127: "Prey: Target 34 (Hard)",
}

# The weekly "pick one of several, all pay the same reward" Meta Quest choice: confirmed real
# that completing any single one flips every other flavor variant to completed too (Blizzard
# treats the whole group as one shared criterion), so unlike _PREY_QUEST_IDS this is a single
# "did they do it this week" check, never a count. Sourced from SavedInstances' `mn-meta-quest`.
_META_QUEST_IDS = {
    93766: "Midnight: World Quests",
    93767: "Midnight: Arcantina",
    93769: "Midnight: Housing",
    93889: "Midnight: Saltheril's Soiree",
    93890: "Midnight: Abundance",
    93891: "Midnight: Legends of the Haranir",
    93892: "Midnight: Stormarion Assault",
    93909: "Midnight: Delves",
    93910: "Midnight: Prey",
    93911: "Midnight: Dungeons",
    93912: "Midnight: Raid",
    93913: "Midnight: World Boss",
    94457: "Midnight: Battlegrounds",
    95842: "Midnight: Void Assaults",
    95843: "Midnight: Ritual Sites",
    # Found 2026-08-17 by diffing live /data/wow/quest/category/645 against this dict, all
    # confirmed real via /data/wow/quest/{id} (same category, same "Spark of Tides" reward as
    # the ids above). 95468/96727 already existed at the time the original 2026-08-07
    # investigation was done but were missed off this dict; 98232 is new with Season 2's raid
    # zone.
    95468: "Hope in the Darkest Corners",
    96727: "Midnight: Offworld Showdowns",
    98232: "Midnight: Vaults of Atal'Utek",
}

# Legends of the Haranir's 7 one-time intro quests (no `is_weekly` flag: confirmed via
# /data/wow/quest/{id}, a leveling-range questline, not the weekly activity itself) and their
# separately-tracked, same-titled "The Story of X" weekly-repeatable successors (`is_weekly:
# true`). Sourced from Joe's live in-game testing, not SavedInstances: the addon's own
# `mn-legends-of-the-haranir` only lists the one-time set (93910/93891's Meta Quest entry is a
# third, unrelated thing: the reward-pick wrapper, same as _META_QUEST_IDS elsewhere).
_HARANIR_ONE_TIME_IDS = {
    88993: "Wey'nan's Ward",
    88994: "The Cauldron of Echoes",
    88995: "Aln'hara's Bloom",
    88996: "The Echoless Flame",
    88997: "Russula's Outreach",
    88998: "Root of the World",
    88999: "Sky's Hope",
}
_HARANIR_REPEATABLE_IDS = {
    92716: "The Story of Wey'nan's Ward",
    92719: "The Story of the Cauldron of Echoes",
    92720: "The Story of Aln'hara's Bloom",
    92721: "The Story of the Echoless Flame",
    92722: "The Story of Russula's Outreach",
    92724: "The Story of the Root of the World",
    92725: "The Story of Sky's Hope",
}

# "Abundance Weekly": unlike Haranir/Stormarion/Saltheril, a single already-repeatable quest
# with no one-time/successor split, so it's checked the same simple way as _PREY_QUEST_IDS/
# _META_QUEST_IDS (fresh quests/completed membership, no baseline needed).
_ABUNDANCE_QUEST_IDS = {89507: "Abundant Offerings"}

# "Fortify the Runestones": a pick-one-of-4-factions weekly Eversong Woods event (Blizzard's
# own quest data confirms all 4 are real and `is_weekly`), sourced from SavedInstances'
# `mn-fortify-the-runestones` (`type = "any"`). Unlike the Meta Quest group, confirmed live that
# completing one does *not* flip the others: e.g. a raider who's done "Farstriders" this week
# genuinely doesn't show "Magisters"/"Blood Knights"/"Shades of the Row" as done too. Not
# confirmed which (if any) of wowaudit's named columns (Stormarion Assault/Saltheril's Soiree/
# Legends of the Haranir/Abundance Weekly) this actually corresponds to: named distinctly by
# the addon ("Fortify the Runestones", not any of those 4) but tracked here regardless since it's
# a real, working, individually-differentiated weekly World-vault signal either way.
_FORTIFY_RUNESTONES_IDS = {
    90573: "Fortify the Runestones: Magisters",
    90574: "Fortify the Runestones: Blood Knights",
    90575: "Fortify the Runestones: Farstriders",
    90576: "Fortify the Runestones: Shades of the Row",
}

# Confirmed real, confirmed-completable quest ids that all currently 404 against Blizzard's own
# quest-data endpoint (/data/wow/quest/{id}): and per that endpoint's own bug reports, any
# quest that 404s there is silently dropped from quests/completed too, so these will always
# resolve empty right now regardless of real completion. Wired up anyway (same `_quest_clears`
# membership check as every other tracked activity) so tracking starts working automatically the
# moment Blizzard fixes this, with no code changes needed then: no active harm in checking a
# quest id set that just happens to currently return nothing.
_SPECIAL_ASSIGNMENT_IDS = {
    91390: "Special Assignment: What Remains of a Temple Broken",
    91796: "Special Assignment: Ours Once More!",
    92063: "Special Assignment: A Hunter's Regret",
    92139: "Special Assignment: Shade and Claw",
    92145: "Special Assignment: The Grand Magister's Drink",
    93013: "Special Assignment: Push Back the Light",
    93244: "Special Assignment: Agents of the Shield",
    93438: "Special Assignment: Precision Excision",
}
_STORMARION_ASSAULT_IDS = {90962: "Stormarion Assault"}

# Vaults of Atal'Utek's weekly (a "Weekly Meta Quest" on Wowhead, but not one of the
# _META_QUEST_IDS pick-one reward wrappers: confirmed live 2026-10-19 that completing it leaves
# every wrapper, including 98232 "Midnight: Vaults of Atal'Utek", uncompleted). Its own World
# credit, so checked separately rather than folded into weekly_quest_clears' single 0-or-1.
_PURGING_THE_VAULTS_IDS = {95520: "Purging the Vaults"}

# Current season's Mythic+ rotation dungeons: confirmed real that a Heroic/Normal/Mythic-0
# (non-keystone) clear of one of these also fills a Great Vault Mythic+ slot (see
# shared/vault.py:ranked_mplus_row), but Blizzard has no season-scoped dungeon-pool endpoint to
# read this from, unlike raid bosses (locally modeled via Tier/Boss). Hardcoded and refreshed by
# hand each season, same provenance/upkeep as this module's quest-id constants above.
_CURRENT_SEASON_DUNGEON_NAMES = {
    "Altar of Fangs",
    "Murder Row",
    "Den of Nalorakk",
    "The Blinding Vale",
    "Voidscar Arena",
    "Kings' Rest",
    "Temple of Sethraliss",
    "Ruby Life Pools",
}


async def _current_season(session: AsyncSession) -> tuple[int | None, set[str]]:
    """The current season's id (shared/season_resolution.py:current_season) and its lowercase
    boss names.
    """
    season = await current_season(session)
    if season is None:
        return None, set()
    bosses = list(
        await session.scalars(
            select(Boss).join(Tier).where(Tier.season_id == season.id)
        )
    )
    return season.id, {b.name.lower() for b in bosses}


def _raid_kills_this_week(
    encounters: list[dict], season_boss_names: set[str], week_start: datetime.date
) -> list[dict]:
    window_start = datetime.datetime.combine(week_start, RESET_TIME, tzinfo=LONDON)
    window_end = window_start + datetime.timedelta(days=7)
    # Blizzard lists some raid instances twice (confirmed real: identical encounter/timestamp
    # data repeated under two different journal instance ids in the same response, same kind of
    # cross-listing quirk as DroptimizerJob's raid_instance_id handling for Sporefall). Since the
    # weekly lockout means a boss can only earn credit at one difficulty per week anyway, keying
    # by boss name naturally collapses both the API's duplicate listing and any lockout-adjacent
    # oddity down to one entry per boss.
    kills_by_boss: dict[str, dict] = {}
    for enc in encounters:
        if enc["boss_name"].lower() not in season_boss_names:
            continue
        timestamp_ms = enc["last_kill_timestamp"]
        if timestamp_ms is None:
            continue
        killed_at = datetime.datetime.fromtimestamp(
            timestamp_ms / 1000, tz=datetime.timezone.utc
        )
        if window_start <= killed_at < window_end:
            kills_by_boss[enc["boss_name"]] = {
                "boss": enc["boss_name"],
                "difficulty": enc["difficulty_type"],
            }
    return list(kills_by_boss.values())


def _dungeon_clears_this_week(
    encounters: list[dict], week_start: datetime.date
) -> list[dict]:
    """This week's Heroic/Normal/Mythic-0 (non-keystone) dungeon clears, restricted to
    `_CURRENT_SEASON_DUNGEON_NAMES` (the real Mythic+ profile, fetch_character_mplus_current_period,
    only ever returns keystone runs -- this covers the lower-difficulty runs that also fill a
    Great Vault Mythic+ slot, see shared/vault.py:ranked_mplus_row). Grouped by
    (dungeon_name, difficulty_type): a dungeon run kills several bosses in one sitting, so the
    *last* of those timestamps is used as "when this dungeon was cleared at this difficulty",
    same idea as _raid_kills_this_week's per-boss dedup but one level up (per dungeon instance,
    not per encounter).
    """
    window_start = datetime.datetime.combine(week_start, RESET_TIME, tzinfo=LONDON)
    window_end = window_start + datetime.timedelta(days=7)
    latest_by_group: dict[tuple[str, str], datetime.datetime] = {}
    for enc in encounters:
        if enc["dungeon_name"] not in _CURRENT_SEASON_DUNGEON_NAMES:
            continue
        # Confirmed real that encounters/dungeons also lists a Mythic-Keystone mode (redundant
        # with fetch_character_mplus_current_period's keystone runs) whose entries carry no real
        # NORMAL/HEROIC/MYTHIC difficulty_type: skip anything outside the 3 known non-keystone
        # difficulties rather than crediting an unranked value (shared/vault.py:
        # DUNGEON_DIFFICULTY_RANK).
        if enc["difficulty_type"] not in DUNGEON_DIFFICULTY_RANK:
            continue
        timestamp_ms = enc["last_kill_timestamp"]
        if timestamp_ms is None:
            continue
        killed_at = datetime.datetime.fromtimestamp(
            timestamp_ms / 1000, tz=datetime.timezone.utc
        )
        key = (enc["dungeon_name"], enc["difficulty_type"])
        existing_latest = latest_by_group.get(key)
        if existing_latest is None or killed_at > existing_latest:
            latest_by_group[key] = killed_at
    return [
        {"dungeon_name": dungeon_name, "difficulty": difficulty}
        for (dungeon_name, difficulty), killed_at in latest_by_group.items()
        if window_start <= killed_at < window_end
    ]


MPLUS_RUN_DEDUPE_WINDOW_MS = 5_000


def _merge_mplus_runs(*run_lists: list[dict]) -> list[dict]:
    """Unions any number of keystone-run lists, deduped by dungeon_name plus a
    MPLUS_RUN_DEDUPE_WINDOW_MS tolerance on completed_timestamp, with the first list's entry
    (and, within a list, the first occurrence) winning a tie. Used two ways: to combine
    Blizzard's own API with raider.io within a single sync -- confirmed live (2026-08-21) that
    neither source alone is reliably complete: Blizzard's `current_period.best_runs` is missing
    real, confirmed completions raider.io has, and raider.io (which depends on someone in the
    group having its addon installed) is in turn missing at least one real completion Blizzard's
    own API has -- and to fold that combined list into the WeeklyVault row already on disk so the
    M+ row only ever grows (see sync_vault below).

    An exact-timestamp key isn't enough: confirmed live (2026-09-04) that Blizzard's and
    raider.io's completed_timestamp for the *same* real run can differ by up to 1s (one source's
    own rounding, not two separate runs) -- Fazzbloom's Kings' Rest and Temple of Sethraliss
    runs one week each showed up twice, 1000ms apart, and with the accretive fold above that
    duplicate then never self-corrected on a later sync the way the old overwrite-every-sync
    behavior would have. Two runs of the same dungeon completing within
    MPLUS_RUN_DEDUPE_WINDOW_MS of each other is still not realistically possible for one
    character, so the wider window is safe (contrast bot/wcl_analysis.py's
    GROUP_SOAK_WAVE_WINDOW_MS-style matching, which exists for the opposite reason -- reconciling
    multiple *real*, near-simultaneous WCL events for one moment, not deduping one event reported
    twice).
    """
    merged: list[dict] = []
    seen_timestamps_by_dungeon: dict[str, list[int]] = defaultdict(list)
    for runs in run_lists:
        for run in runs:
            seen = seen_timestamps_by_dungeon[run["dungeon_name"]]
            if any(
                abs(run["completed_timestamp"] - ts) <= MPLUS_RUN_DEDUPE_WINDOW_MS
                for ts in seen
            ):
                continue
            seen.append(run["completed_timestamp"])
            merged.append(run)
    return merged


def _merge_dungeon_clears(*clear_lists: list[dict]) -> list[dict]:
    """Unions any number of non-keystone dungeon-clear lists, deduped by
    (dungeon_name, difficulty), first list winning a tie. Same "M+ row only ever grows" reason as
    _merge_mplus_runs: encounters/dungeons `last_kill_timestamp` is per-season, not per-period,
    so unlike keystone runs a missed week could in principle be re-derived, but folding into the
    stored row keeps both halves of the M+ row consistent and costs nothing.
    """
    merged: dict[tuple[str, str], dict] = {}
    for clears in clear_lists:
        for clear in clears:
            key = (clear["dungeon_name"], clear["difficulty"])
            merged.setdefault(key, clear)
    return list(merged.values())


def _mplus_runs_this_week(runs: list[dict], week_start: datetime.date) -> list[dict]:
    """Filters out any run whose `completed_timestamp` falls outside this week's window.

    Guards against fetch_character_mplus_current_period's `current_period.best_runs` still
    reflecting the *previous* period right after reset: confirmed live (2026-08-26) that a
    character whose Blizzard profile data hadn't refreshed since the reset produced a new week's
    WeeklyVault row with an exact duplicate of the prior week's runs (same dungeon/level/
    completed_timestamp carried over verbatim), since that endpoint's period grouping alone
    isn't a reliable week boundary. Same window-timestamp reasoning as
    _raid_kills_this_week/_dungeon_clears_this_week, applied here to both Blizzard's and
    raider.io's Mythic+ sources after they're merged.
    """
    window_start = datetime.datetime.combine(week_start, RESET_TIME, tzinfo=LONDON)
    window_end = window_start + datetime.timedelta(days=7)
    return [
        run
        for run in runs
        if window_start
        <= datetime.datetime.fromtimestamp(
            run["completed_timestamp"] / 1000, tz=datetime.timezone.utc
        )
        < window_end
    ]


async def _fold_previous_week_runs(
    session: AsyncSession,
    raider_id: int,
    week_start: datetime.date,
    previous_week_runs: list[dict],
) -> None:
    """Folds raider.io's previous-week runs into last week's stored WeeklyVault row, so a run
    raider.io only learned about after last week's final sync (confirmed real 2026-10-07: a pug
    run with no other raider.io addon users in the group) still lands on the right row. Runs every
    sync rather than once per reset: raider.io keeps the previous week available until the next
    reset and may pick up a straggler at any point during it, and the merge is idempotent. Never
    creates a row: a raider with no row for last week wasn't being tracked then.
    """
    previous_week_start = week_start - datetime.timedelta(days=7)
    in_window = _mplus_runs_this_week(previous_week_runs, previous_week_start)
    if not in_window:
        return
    row = await session.scalar(
        select(WeeklyVault).where(
            WeeklyVault.raider_id == raider_id,
            WeeklyVault.week_start == previous_week_start,
        )
    )
    if row is None:
        return
    stored = row.mplus_runs or []
    merged = _merge_mplus_runs(stored, in_window)
    if len(merged) > len(stored):
        log.info(
            "Recovered %d late M+ run(s) for raider %d, week %s",
            len(merged) - len(stored),
            raider_id,
            previous_week_start,
        )
        row.mplus_runs = merged


def _world_clears_this_week(
    delve_stats: list[dict], baseline: list[dict]
) -> list[dict]:
    """This week's per-delve clears: current lifetime `quantity` minus `baseline`'s for the same
     delve name, clamped at 0 (Blizzard's own counters only ever increase, but defensive against a
     stat being renamed/removed between syncs). A delve absent from `baseline` (first ever clear
     since the baseline was captured) is treated as a 0 starting point, crediting the full amount
    : see WeeklyVault's docstring for why this delta needs a captured baseline at all.
    """
    baseline_by_name = {d["name"]: d["quantity"] for d in baseline}
    clears = []
    for stat in delve_stats:
        delta = stat["quantity"] - baseline_by_name.get(stat["name"], 0)
        if delta > 0:
            clears.append({"delve": stat["name"], "count": delta})
    return clears


def _played_since_reset(
    last_login: datetime.datetime | None, week_start: datetime.date
) -> bool:
    """Whether the character has logged in since `week_start`'s reset. Blizzard only refreshes
    profile data on login, so until then quests/completed still lists last week's weekly
    completions and would credit them to the new week. An unknown last login counts as not
    played: a missed completion self-corrects on the next sync, a wrongly credited one misleads.
    """
    if last_login is None:
        return False
    return last_login >= datetime.datetime.combine(
        week_start, RESET_TIME, tzinfo=LONDON
    )


def _quest_clears(completed_ids: set[int], known_quests: dict[int, str]) -> list[dict]:
    """Every known quest id present in `completed_ids`, as {"quest_id", "name"}. No baseline/delta
    needed (unlike _world_clears_this_week): relies on quests/completed itself dropping a
    weekly-repeatable quest back out at the next reset, confirmed true 2026-08-17 (see
    WeeklyVault's docstring), but only after the character's first login since the reset, so
    callers pass an empty set until _played_since_reset.
    """
    return [
        {"quest_id": qid, "name": name}
        for qid, name in known_quests.items()
        if qid in completed_ids
    ]


def _haranir_clears_this_week(
    completed_ids: set[int], one_time_baseline: list[int]
) -> list[dict]:
    """Legends of the Haranir's 7 one-time intro quests are non-repeatable: once completed, a
    quest id never leaves quests/completed again, so a raw membership check against them would
    show every week as "done" forever after the first ever completion. Only credits a one-time
    quest that's newly present since `one_time_baseline` (that week's first-sync snapshot, see
    WeeklyVault.haranir_baseline), the same reasoning as _world_clears_this_week's delta for
    Delves. The 7 weekly-repeatable "Story of X" successors are checked the plain way instead,
    same confirmed weekly-reset behavior as _quest_clears.
    """
    baseline_set = set(one_time_baseline)
    clears = [
        {"quest_id": qid, "name": name}
        for qid, name in _HARANIR_ONE_TIME_IDS.items()
        if qid in completed_ids and qid not in baseline_set
    ]
    clears += _quest_clears(completed_ids, _HARANIR_REPEATABLE_IDS)
    return clears


def _apply_quest_clears(row: WeeklyVault, weekly_quest_ids: set[int]) -> None:
    """Sets every quests/completed-backed World column on `row` from `weekly_quest_ids`
    (empty until the character has logged in since reset, see _played_since_reset)."""
    row.prey_clears = _quest_clears(weekly_quest_ids, _PREY_QUEST_IDS)
    row.weekly_quest_clears = _quest_clears(weekly_quest_ids, _META_QUEST_IDS)
    row.haranir_clears = _haranir_clears_this_week(
        weekly_quest_ids, row.haranir_baseline
    )
    row.abundance_clears = _quest_clears(weekly_quest_ids, _ABUNDANCE_QUEST_IDS)
    row.fortify_clears = _quest_clears(weekly_quest_ids, _FORTIFY_RUNESTONES_IDS)
    row.special_assignment_clears = _quest_clears(
        weekly_quest_ids, _SPECIAL_ASSIGNMENT_IDS
    )
    row.stormarion_clears = _quest_clears(weekly_quest_ids, _STORMARION_ASSAULT_IDS)
    row.purging_the_vaults_clears = _quest_clears(
        weekly_quest_ids, _PURGING_THE_VAULTS_IDS
    )


async def _sync_raider_vault(
    client: httpx.AsyncClient,
    token: str,
    session: AsyncSession,
    raider: Raider,
    *,
    week_start: datetime.date,
    now: datetime.datetime,
    season_id: int | None,
    season_boss_names: set[str],
) -> None:
    """Upserts one raider's WeeklyVault row for `week_start` from fresh Blizzard/raider.io
    data. Lets an httpx.TransportError (connection dropped mid-response, timeout) propagate
    rather than treating it as an empty result: the fetch helpers' empty fallback would
    overwrite this week's raid kills/quest clears with nothing, and on a row's first sync of
    the week would permanently set world_baseline/haranir_baseline from an empty response.
    """
    encounters = await fetch_character_raid_encounters(
        client, token, raider.realm_slug, raider.character_name
    )
    raid_kills = _raid_kills_this_week(encounters, season_boss_names, week_start)
    blizzard_mplus_runs = await fetch_character_mplus_current_period(
        client, token, raider.realm_slug, raider.character_name
    )
    raiderio_runs = await fetch_character_mplus_weekly_runs(
        client, raider.realm_slug, raider.character_name
    )
    mplus_runs = _mplus_runs_this_week(
        _merge_mplus_runs(blizzard_mplus_runs, raiderio_runs.this_week),
        week_start,
    )
    await _fold_previous_week_runs(
        session, raider.id, week_start, raiderio_runs.previous_week
    )
    dungeon_encounters = await fetch_character_dungeon_encounters(
        client, token, raider.realm_slug, raider.character_name
    )
    dungeon_clears = _dungeon_clears_this_week(dungeon_encounters, week_start)
    statistics = await fetch_character_achievement_statistics(
        client, token, raider.realm_slug, raider.character_name
    )
    delve_stats = delve_clears_from_statistics(statistics)
    crest_totals = crest_totals_from_statistics(statistics)
    completed_quest_ids = await fetch_character_completed_quest_ids(
        client, token, raider.realm_slug, raider.character_name
    )
    last_login = await fetch_character_last_login(
        client, token, raider.realm_slug, raider.character_name
    )
    # haranir_baseline below still snapshots the full (possibly stale) list: a stale list is
    # exactly the state at reset, which is what a baseline should capture.
    weekly_quest_ids = (
        completed_quest_ids if _played_since_reset(last_login, week_start) else set()
    )

    existing = await session.scalar(
        select(WeeklyVault).where(
            WeeklyVault.raider_id == raider.id,
            WeeklyVault.week_start == week_start,
        )
    )
    if existing is None:
        existing = WeeklyVault(raider_id=raider.id, week_start=week_start)
        session.add(existing)
    if existing.world_baseline is None:
        existing.world_baseline = delve_stats
    if existing.haranir_baseline is None:
        existing.haranir_baseline = [
            qid for qid in _HARANIR_ONE_TIME_IDS if qid in completed_quest_ids
        ]
    existing.raid_kills = raid_kills
    # Accrue rather than replace: Blizzard only exposes the *current* M+ period, so
    # once it rolls at reset there is nothing to re-derive last week's runs from. A
    # sync that lands after Blizzard's period boundary but before this row stops
    # being `current_week_start()`'s row (the two are not aligned to the minute)
    # would otherwise overwrite a full week's `mplus_runs` with the now-empty
    # source. Folding into what's on disk means the M+ row only ever grows.
    existing.mplus_runs = _merge_mplus_runs(existing.mplus_runs or [], mplus_runs)
    existing.dungeon_clears = _merge_dungeon_clears(
        existing.dungeon_clears or [], dungeon_clears
    )
    existing.world_clears = _world_clears_this_week(
        delve_stats, existing.world_baseline
    )
    _apply_quest_clears(existing, weekly_quest_ids)
    # Keep the stored total when Blizzard didn't return the stat (failed fetch)
    # rather than overwriting it with "unknown".
    if "hero" in crest_totals:
        existing.hero_crests_earned = crest_totals["hero"]
    if "myth" in crest_totals:
        existing.myth_crests_earned = crest_totals["myth"]
    existing.season_id = season_id
    existing.synced_at = now


async def sync_vault() -> tuple[int, int]:
    """Upserts this week's WeeklyVault row for every active raider, Discord-linked or not, plus
    any deactivated within shared/roster.py:SYNC_GRACE (a week missed here can't be backfilled
    later, see Raider's docstring), and bulk-
    resets every raider's vault_mplus_done/vault_fully_done toggle the first run of a new season
    (see shared/app_settings.py:reset_vault_toggles_if_new_season). Returns
    (raiders_checked, rows_updated).
    """
    try:
        token = await get_token()
    except httpx.HTTPError as exc:
        log.error("Failed to get Blizzard token for vault sync: %s", exc)
        return 0, 0

    week_start = current_week_start()
    now = datetime.datetime.now(tz=datetime.timezone.utc)

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(select(Raider).where(history_sync_scope(now)))
        )
        season_id, season_boss_names = await _current_season(session)
        await reset_vault_toggles_if_new_season(session, season_id)

        rows_updated = 0
        async with httpx.AsyncClient(timeout=15) as client:
            for raider in raiders:
                try:
                    await _sync_raider_vault(
                        client,
                        token,
                        session,
                        raider,
                        week_start=week_start,
                        now=now,
                        season_id=season_id,
                        season_boss_names=season_boss_names,
                    )
                except httpx.TransportError as exc:
                    log.warning(
                        "Vault sync: skipped %s, Blizzard/raider.io request failed: %r",
                        raider.character_name,
                        exc,
                    )
                    continue
                rows_updated += 1

        await session.commit()

    return len(raiders), rows_updated


async def run_checks_sync() -> None:
    """Runs Kills, Mounts, Vault, and Gear sync back to back and, only if every step actually ran
    (not just returned its usual "nothing to do" zeroes), stamps AppSetting.checks_synced_at for
    /checks/'s "Last synced" indicator. A Blizzard token failure is checked up front (the same
    preflight the old /checks/ "Sync from Blizzard" button used) rather than inferred from a
    (0, 0) return, since sync_kills()/sync_mounts()/sync_vault()/sync_gear() each swallow a
    token failure per-raider and return (0, 0) either way: indistinguishable from "nothing to
    sync" otherwise.
    """
    try:
        await get_token()
    except httpx.HTTPError as exc:
        log.error("Checks sync aborted, Blizzard token error: %s", exc)
        return

    checked, added = await sync_kills()
    log.info("Kill sync: %d raiders checked, %d new kills", checked, added)
    checked, updated = await sync_mounts()
    log.info("Mount sync: %d raiders checked, %d statuses updated", checked, updated)
    checked, updated = await sync_vault()
    log.info("Vault sync: %d raiders checked, %d rows updated", checked, updated)
    checked, touched = await sync_gear()
    log.info("Gear sync: %d raiders checked, %d items touched", checked, touched)

    async with AsyncSessionLocal() as session:
        await touch_checks_synced_at(session)
        await session.commit()


class SyncVault(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.sync_loop.start()

    def cog_unload(self) -> None:
        self.sync_loop.cancel()

    @tasks.loop(time=SYNC_TIMES)
    @keep_loop_alive("Checks sync")
    async def sync_loop(self) -> None:
        await run_checks_sync()

    @sync_loop.before_loop
    async def before_sync(self) -> None:
        await self.bot.wait_until_ready()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(SyncVault(bot))
