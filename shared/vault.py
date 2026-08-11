"""Great Vault weekly reset boundary, shared by the sync job and web routers."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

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


def meets_mplus_requirement(mplus_runs: list[dict], slots_required: int) -> bool:
    """`slots_required` of the 3 M+ vault slots filled at MPLUS_REQUIREMENT_LEVEL or above:
    since slots are the 1st/4th/8th-highest run this week, requiring N slots is equivalent to
    having at least MPLUS_SLOT_THRESHOLDS[N-1] runs where the run at that rank itself clears the
    bar (any higher-ranked slots are then guaranteed to as well). `slots_required` is the
    officer-editable AppSetting.vault_mplus_slots_required (0 disables the check entirely, always
    returning True, for its "off" option), shared by /checks/'s Vault tab and the Tuesday reminder
    cog (bot/cogs/vault_reminders.py) so both agree on the exact same bar.
    """
    if slots_required <= 0:
        return True
    threshold = MPLUS_SLOT_THRESHOLDS[slots_required - 1]
    if len(mplus_runs) < threshold:
        return False
    ranked = sorted(mplus_runs, key=lambda r: r["keystone_level"], reverse=True)
    return ranked[threshold - 1]["keystone_level"] >= MPLUS_REQUIREMENT_LEVEL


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
WORLD_SLOT_THRESHOLDS = (2, 4, 8)
# Having any 3 slots unlocked, in any combination across Raid/M+/World, guarantees the maximum
# catch-up currency from a bad vault roll regardless of which category they came from: so
# /checks/'s combined "Options" column only ever distinguishes 0/1/2 from "3 or more".
OPTIONS_TARGET = 3


def world_activity_count(
    world_clears: list[dict] | None,
    prey_clears: list[dict] | None,
    weekly_quest_clears: list[dict] | None,
    haranir_clears: list[dict] | None,
    abundance_clears: list[dict] | None,
    fortify_clears: list[dict] | None,
    special_assignment_clears: list[dict] | None,
    stormarion_clears: list[dict] | None,
) -> int:
    """Combined count of World-eligible activities this week, across every tracked source
    (Delves, Prey Hunts, Weekly Quests, Legends of the Haranir, Abundance Weekly, Fortify the
    Runestones, Special Assignments, Stormarion Assault: Zone Events has no usable API signal
    at all beyond Fortify the Runestones, see WeeklyVault's docstring). `prey_clears` and
    `special_assignment_clears` are the only two where the list length is a genuine count of
    separate activities; the rest each only ever contribute 0 or 1 regardless of how many entries
    they hold: completing any single Meta Quest flips every flavor variant to completed
    simultaneously (confirmed real), and Haranir/Abundance/Fortify/Stormarion are each just one
    activity with (for Haranir) two different ways of being satisfied, not separate credits.
    `special_assignment_clears`/`stormarion_clears` currently always resolve empty (a confirmed
    permanent Blizzard API bug), so they contribute nothing in practice today, but cost nothing to
    include either.
    """
    delve_count = sum(entry["count"] for entry in (world_clears or []))
    prey_count = len(prey_clears or [])
    weekly_quest_count = 1 if weekly_quest_clears else 0
    haranir_count = 1 if haranir_clears else 0
    abundance_count = 1 if abundance_clears else 0
    fortify_count = 1 if fortify_clears else 0
    special_assignment_count = len(special_assignment_clears or [])
    stormarion_count = 1 if stormarion_clears else 0
    return (
        delve_count
        + prey_count
        + weekly_quest_count
        + haranir_count
        + abundance_count
        + fortify_count
        + special_assignment_count
        + stormarion_count
    )


def vault_option_count(vault) -> int:
    """Total Great Vault reward slots unlocked this week across Raid/M+/World (0-9) for one
    WeeklyVault row: the same underlying count /checks/'s "Options" column caps display at
    "3+" (OPTIONS_TARGET), returned here uncapped for the vault-reminder cog to compare directly
    against that target.
    """
    raid_filled = sum(
        1 for t in RAID_SLOT_THRESHOLDS if len(vault.raid_kills or []) >= t
    )
    mplus_filled = sum(
        1 for t in MPLUS_SLOT_THRESHOLDS if len(vault.mplus_runs or []) >= t
    )
    world_count = world_activity_count(
        vault.world_clears,
        vault.prey_clears,
        vault.weekly_quest_clears,
        vault.haranir_clears,
        vault.abundance_clears,
        vault.fortify_clears,
        vault.special_assignment_clears,
        vault.stormarion_clears,
    )
    world_filled = sum(1 for t in WORLD_SLOT_THRESHOLDS if world_count >= t)
    return raid_filled + mplus_filled + world_filled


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
