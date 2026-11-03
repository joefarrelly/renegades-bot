"""Great Vault weekly reset boundary, shared by the sync job and web routers."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from shared.models import Season

# Same timezone used for raid-window scheduling in bot/cogs/logs.py.
LONDON = ZoneInfo("Europe/London")

RESET_TIME = time(6, 0)
RESET_WEEKDAY = 2  # Wednesday

# Real vault mechanics: the 1st/4th/8th-highest keystone run this week fills each of the 3 M+
# vault slots. The officer-set weekly requirement is all 3 filled at MPLUS_REQUIREMENT_LEVEL or
# above: shared by /checks/'s Vault tab display (web/routers/checks.py) and the Tuesday-morning
# reminder cog (bot/cogs/vault_reminders.py) so both agree on the exact same bar.
MPLUS_SLOT_THRESHOLDS = (1, 4, 8)
MPLUS_REQUIREMENT_LEVEL = 10
# Highest value AppSetting.vault_mplus_slots_required can hold: one entry in MPLUS_SLOT_THRESHOLDS
# per slot, so "require N slots" always has a matching threshold to check against.
MAX_MPLUS_SLOTS_REQUIRED = len(MPLUS_SLOT_THRESHOLDS)


# Confirmed real that Heroic/Normal/Mythic-0 (non-keystone) dungeon clears also fill the Great
# Vault's Mythic+ row alongside keystone runs, ranked below every keystone level: Normal < Heroic
# < Mythic-0 < any Mythic+ level. Keyed by Blizzard's encounters/dungeons `difficulty_type` enum
# (bot/blizzard.py:fetch_character_dungeon_encounters) -- dungeons have no LFR mode, unlike the
# raid difficulty rank in web/routers/checks.py's _DIFFICULTY_RANK.
DUNGEON_DIFFICULTY_RANK = {"NORMAL": 0, "HEROIC": 1, "MYTHIC": 2}


def ranked_mplus_row(mplus_runs: list[dict], dungeon_clears: list[dict]) -> list[dict]:
    """This week's Mythic+ vault row candidates -- real keystone runs (`mplus_runs`) and
    non-keystone Heroic/Normal/Mythic-0 dungeon clears (`dungeon_clears`) -- merged into one list
    and ranked descending by the same ordering the Great Vault itself uses: every keystone run
    outranks every non-keystone clear regardless of level, and within each group higher
    level/difficulty ranks first. Each entry is annotated `{"kind": "keystone", "dungeon_name",
    "keystone_level"}` or `{"kind": "dungeon", "dungeon_name", "difficulty"}`, used by both the
    1st/4th/8th-highest slot-filling logic below and /checks/'s Vault tab display
    (web/routers/checks.py:_mplus_slot_cells).

    Confirmed real (guild-wide, 2026-08-19) that Blizzard's dungeon-encounters endpoint also logs
    a plain MYTHIC-difficulty completion for any dungeon entered via keystone this week, alongside
    the real keystone run itself -- so a `dungeon_clears` entry sharing a `dungeon_name` with an
    `mplus_runs` entry is that same run's residual encounter record, not a separate non-keystone
    clear, and is dropped here rather than inflating the row with a second, phantom slot for one
    dungeon actually run once.
    """
    keystoned_dungeons = {r["dungeon_name"] for r in mplus_runs}
    entries = [
        {
            "kind": "keystone",
            "dungeon_name": r["dungeon_name"],
            "keystone_level": r["keystone_level"],
        }
        for r in mplus_runs
    ] + [
        {
            "kind": "dungeon",
            "dungeon_name": d["dungeon_name"],
            "difficulty": d["difficulty"],
        }
        for d in dungeon_clears
        # Defensive against a stale/unrecognized difficulty value (e.g. a row synced before
        # bot/cogs/sync_vault.py:_dungeon_clears_this_week started filtering to the 3 known
        # non-keystone difficulties): silently excluded rather than crashing the whole row.
        if d["difficulty"] in DUNGEON_DIFFICULTY_RANK
        and d["dungeon_name"] not in keystoned_dungeons
    ]

    def _rank(entry: dict) -> tuple[int, int]:
        if entry["kind"] == "keystone":
            return (2, entry["keystone_level"])
        return (1, DUNGEON_DIFFICULTY_RANK[entry["difficulty"]])

    return sorted(entries, key=_rank, reverse=True)


def meets_mplus_requirement(
    mplus_runs: list[dict], dungeon_clears: list[dict], slots_required: int
) -> bool:
    """`slots_required` of the 3 M+ vault slots filled at MPLUS_REQUIREMENT_LEVEL or above:
    since slots are the 1st/4th/8th-highest run this week, requiring N slots is equivalent to
    having at least MPLUS_SLOT_THRESHOLDS[N-1] runs where the run at that rank itself clears the
    bar (any higher-ranked slots are then guaranteed to as well). `slots_required` is the
    officer-editable AppSetting.vault_mplus_slots_required (0 disables the check entirely, always
    returning True, for its "off" option), shared by /checks/'s Vault tab and the Tuesday reminder
    cog (bot/cogs/vault_reminders.py) so both agree on the exact same bar. `dungeon_clears`
    (Heroic/Normal/Mythic-0) can fill a slot count-wise via ranked_mplus_row, but a non-keystone
    entry never satisfies the level-10 bar itself: real keystone runs always rank above them, so
    the rank-position check below only ever passes on a genuine keystone entry.
    """
    if slots_required <= 0:
        return True
    threshold = MPLUS_SLOT_THRESHOLDS[slots_required - 1]
    ranked = ranked_mplus_row(mplus_runs, dungeon_clears)
    if len(ranked) < threshold:
        return False
    entry = ranked[threshold - 1]
    return (
        entry["kind"] == "keystone"
        and entry["keystone_level"] >= MPLUS_REQUIREMENT_LEVEL
    )


def qualifying_mplus_run_count(mplus_runs: list[dict]) -> int:
    """Runs this week at or above MPLUS_REQUIREMENT_LEVEL, for the reminder message's
    `{mplus_done}` placeholder (bot/cogs/vault_reminders.py)."""
    return sum(1 for r in mplus_runs if r["keystone_level"] >= MPLUS_REQUIREMENT_LEVEL)


def mplus_runs_required(slots_required: int) -> int:
    """Run count needed to fill `slots_required` M+ vault slots, for the reminder message's
    `{mplus_required}` placeholder. 0 if the requirement is switched off."""
    if slots_required <= 0:
        return 0
    return MPLUS_SLOT_THRESHOLDS[slots_required - 1]


# Same reward-slot mechanic as M+ (see MPLUS_SLOT_THRESHOLDS), for the Raid and World rows of the
# Great Vault: shared by /checks/'s Options column (web/routers/checks.py) and
# vault_option_count() below, used by the Tuesday reminder cog once a raider is marked "done with
# M+ vault" (Raider.vault_mplus_done) to fall back to a total-options check instead.
RAID_SLOT_THRESHOLDS = (2, 4, 6)
WORLD_SLOT_THRESHOLDS = (
    2,
    4,
    8,
)  # confirmed against Blizzard's own Great Vault documentation
# Having any 3 slots unlocked, in any combination across Raid/M+/World, guarantees the maximum
# catch-up currency from a bad vault roll regardless of which category they came from: so
# /checks/'s combined "Options" column only ever distinguishes 0/1/2 from "3 or more".
OPTIONS_TARGET = 3

# Hero/Myth crests: the weekly earn cap is cumulative (it grows by CREST_WEEKLY_CAP_STEP each
# season week and unearned allowance carries over), and a few uncapped one-time sources add on
# top of it. Blizzard's lifetime "earned" statistic (WeeklyVault.hero_crests_earned/
# myth_crests_earned) includes those uncapped sources and doesn't separate them, so a raider is
# "capped" once their total reaches the week's cumulative cap plus this season's bonus. The
# bonuses are hardcoded (Joe's own count of this season's one-time uncapped sources, confirmed
# against Myth 550 in week 5 = 5 * 100 + 50): they only change per season and stay similar, so
# update them by hand each season.
CREST_WEEKLY_CAP_STEP = 100
MYTH_CREST_UNCAPPED_BONUS = 50
HERO_CREST_UNCAPPED_BONUS = 80


def crest_target(season_week: int, uncapped_bonus: int) -> int:
    """Lifetime crests a raider needs by the end of `season_week` to be fully capped: the
    cumulative weekly cap plus the season's uncapped one-time bonus. A preseason week (0 or
    below) has no cap accrued yet, only the bonus.
    """
    return max(season_week, 0) * CREST_WEEKLY_CAP_STEP + uncapped_bonus


def crests_uncapped(week: date, season: Season | None) -> bool:
    """Whether Blizzard had lifted the weekly crest cap by `week` (a `current_week_start`
    Wednesday), per `Season.crests_uncapped_date`. The week containing that date counts, so an
    officer can enter whichever day they noticed rather than the exact reset. Once uncapped there's
    no cap left to fall short of, so every raider counts as capped for that week onward.
    """
    if season is None or season.crests_uncapped_date is None:
        return False
    return week + timedelta(days=7) > season.crests_uncapped_date


def season_week_number(
    week: date, first_week: date | None, season: Season | None
) -> int | None:
    """Season week number for `week`: 1 at `first_week` (whichever week is earliest in the
    season's synced `WeeklyVault` data, no manual "where did this season start" step), shifted
    down by the number of preseason weeks when `season` has both its dates set, so a patch-launch
    week that predates the real season start numbers as Week 0 (or lower) rather than Week 1.
    None when there's no synced data yet to anchor `first_week` from. Shared by /checks/'s Vault
    tab week-number columns (web/routers/checks.py) and the Tuesday reminder cog's crest-cap
    check (bot/cogs/vault_reminders.py), so both agree on the same week number for the same week.
    """
    if first_week is None:
        return None
    preseason_weeks = 0
    if season is not None and season.preseason_start_date and season.season_start_date:
        preseason_weeks = (
            season.season_start_date - season.preseason_start_date
        ).days // 7
    return (week - first_week).days // 7 + 1 - preseason_weeks


def world_activity_count(vault) -> int:
    """Combined count of World-eligible activities this week for one WeeklyVault row (or None,
    counted as 0), across every tracked source (Delves incl. Kindo'jan's Labyrinth, Prey Hunts,
    Weekly Quests, Legends of the Haranir, Abundance Weekly, Fortify the Runestones, Special
    Assignments, Stormarion Assault, Purging the Vaults: Zone Events has no usable API signal at
    all beyond Fortify the Runestones, see WeeklyVault's docstring). `world_clears` sums each
    entry's `count`; `prey_clears` and `special_assignment_clears` are the only lists where the
    length is a genuine count of separate activities; the rest each only ever contribute 0 or 1
    regardless of how many entries they hold: completing any single Meta Quest flips every
    flavor variant to completed simultaneously (confirmed real), and Haranir/Abundance/Fortify/
    Stormarion/Purging the Vaults are each just one activity with (for Haranir) two different
    ways of being satisfied, not separate credits. `special_assignment_clears`/
    `stormarion_clears` currently always resolve empty (a confirmed permanent Blizzard API bug),
    so they contribute nothing in practice today, but cost nothing to include either.
    """
    if vault is None:
        return 0
    delve_count = sum(entry["count"] for entry in (vault.world_clears or []))
    counted_lists = [vault.prey_clears, vault.special_assignment_clears]
    single_credit_lists = [
        vault.weekly_quest_clears,
        vault.haranir_clears,
        vault.abundance_clears,
        vault.fortify_clears,
        vault.stormarion_clears,
        vault.purging_the_vaults_clears,
    ]
    return (
        delve_count
        + sum(len(clears or []) for clears in counted_lists)
        + sum(1 for clears in single_credit_lists if clears)
    )


def vault_row_progress(vault) -> list[tuple[str, int, tuple[int, ...]]]:
    """Per-row (name, activity count, slot thresholds) for one WeeklyVault row, in the Great
    Vault's own Raid/Dungeon/World order. The M+ count is ranked_mplus_row's length, so a
    keystone's residual Mythic encounter record isn't counted twice, matching /checks/' Vault tab.
    """
    mplus_row = ranked_mplus_row(vault.mplus_runs or [], vault.dungeon_clears or [])
    return [
        ("Raid", len(vault.raid_kills or []), RAID_SLOT_THRESHOLDS),
        ("Dungeon", len(mplus_row), MPLUS_SLOT_THRESHOLDS),
        ("World", world_activity_count(vault), WORLD_SLOT_THRESHOLDS),
    ]


def slots_filled(count: int, thresholds: tuple[int, ...]) -> int:
    """How many of a row's slots `count` activities unlock."""
    return sum(1 for t in thresholds if count >= t)


def vault_option_count(vault) -> int:
    """Total Great Vault reward slots unlocked this week across Raid/M+/World (0-9) for one
    WeeklyVault row: the same underlying count /checks/'s "Options" column caps display at
    "3+" (OPTIONS_TARGET), returned here uncapped for the vault-reminder cog to compare directly
    against that target. M+ slot count includes both real keystone runs and Heroic/Normal/
    Mythic-0 dungeon clears (see ranked_mplus_row): any of the 3 slots can be filled by either.
    """
    return sum(
        slots_filled(count, thresholds)
        for _, count, thresholds in vault_row_progress(vault)
    )


def current_week_start(now: datetime | None = None) -> date:
    """The date of the most recent Wednesday 6am London time: the Great Vault weekly reset
    boundary. A `now` right at/after Wednesday 6am belongs to the week that just started; a `now`
    before that on a Wednesday still belongs to the previous week.
    """
    now = now.astimezone(LONDON) if now else datetime.now(tz=LONDON)
    days_since_reset = (now.weekday() - RESET_WEEKDAY) % 7
    candidate = now.date() - timedelta(days=days_since_reset)
    if now.weekday() == RESET_WEEKDAY and now.time() < RESET_TIME:
        candidate -= timedelta(days=7)
    return candidate
