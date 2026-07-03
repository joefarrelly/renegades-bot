"""Recompute Fight.analysis for every already-ingested fight from stored FightRawEvents.

Shared by scripts/reanalyze_fights.py (manual CLI run) and the setup web UI (auto-triggered
whenever a TrackedAbility is added/edited/deleted, so officers see the change applied to
past pulls immediately rather than only to future ingests). No Warcraft Logs API calls.
"""

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from bot.tracked_abilities import CONSISTENCY_KINDS
from bot.wcl_analysis import (
    actors_from_player_details,
    analyze_fight,
    fight_ability_usage,
)
from bot.wcl_talents import load_talent_node_names, player_talents_from_details
from shared.database import AsyncSessionLocal
from shared.models import Fight, FightAbilityUsage, TrackedAbility


async def lookup_ability(
    session: AsyncSession, name: str
) -> tuple[int | None, str | None]:
    """Ability id/icon for `name` from our own ingested Casts events, if it's ever been cast
    in a logged pull. Global across every report we've ingested, not just one -- so a
    tracked ability added before anyone had used it gets picked up here the first time they do.
    """
    row = (
        await session.execute(
            text(
                """
                SELECT (elem->>'abilityGameID')::int AS ability_id, elem->>'ability_icon' AS icon
                FROM fight_raw_events, jsonb_array_elements(casts::jsonb) AS elem
                WHERE elem->>'ability_name' = :name
                LIMIT 1
                """
            ),
            {"name": name},
        )
    ).first()
    return (row.ability_id, row.icon) if row else (None, None)


async def reanalyze_all_fights() -> tuple[int, int]:
    """Returns (updated, skipped) fight counts."""
    talent_node_names = await load_talent_node_names()
    talent_gated_names = set(talent_node_names.values())

    async with AsyncSessionLocal() as session:
        fights = list(
            await session.scalars(
                select(Fight).options(
                    selectinload(Fight.raw_events), selectinload(Fight.ability_usage)
                )
            )
        )

        tracked_rows = list(await session.scalars(select(TrackedAbility)))
        for row in tracked_rows:
            if row.icon is None:
                row.ability_id, row.icon = await lookup_ability(session, row.name)
        tracked_abilities = [
            {
                "name": r.name,
                "wow_class": r.wow_class,
                "kind": r.kind,
                "cooldown_seconds": r.cooldown_seconds,
                "ability_id": r.ability_id,
                "icon": r.icon,
            }
            for r in tracked_rows
        ]

        skipped = 0
        updated = 0
        for fight in fights:
            if fight.raw_events is None:
                skipped += 1
                continue

            actors = actors_from_player_details(fight.raw_events.player_details)
            player_talents = player_talents_from_details(
                fight.raw_events.player_details, talent_node_names
            )
            fight.analysis = analyze_fight(
                actors=actors,
                deaths=fight.raw_events.deaths,
                damage_taken=fight.raw_events.damage_taken,
                casts=fight.raw_events.casts,
                buffs=fight.raw_events.buffs,
                talent_gated_names=talent_gated_names,
                player_talents=player_talents,
                healing=fight.raw_events.healing,
                tracked_abilities=tracked_abilities,
            )

            usage = fight_ability_usage(
                actors,
                fight.raw_events.casts,
                tracked_abilities,
                set(CONSISTENCY_KINDS),
            )
            if fight.ability_usage is None:
                fight.ability_usage = FightAbilityUsage(fight_id=fight.id, usage=usage)
            else:
                fight.ability_usage.usage = usage

            updated += 1

        await session.commit()

    return updated, skipped
