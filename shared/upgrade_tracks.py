"""Item upgrade-track decoding from an equipped item's bonus ids (RaiderCurrentGear.bonus_ids).

Blizzard's equipment API says nothing about upgrades in plain text: an item's track and step
(e.g. "Myth 3/6") are only encoded as one bonus id among its `bonus_list`, decoded here against
shared/upgrade_bonuses.json (regenerated each season from Raidbots' bonus data by
scripts/refresh_upgrade_bonuses.py).

A Venomforged item has no step bonus at all: the Venomforged bonus replaces it as a seventh step
on top of the track (Hero 6/6 -> Hero Venomforged at a lower item level than Myth Venomforged), so
it counts as fully upgraded on its own track. Crafted items, and anything with no recognised
bonus, return None and are left out of every count.
"""

import json
from dataclasses import dataclass
from pathlib import Path

MYTH_TRACK = "Myth"

_LOOKUP = json.loads(
    (Path(__file__).resolve().parent / "upgrade_bonuses.json").read_text(
        encoding="utf-8"
    )
)
_STEPS: dict[int, dict] = {int(k): v for k, v in _LOOKUP["steps"].items()}
_VENOMFORGED: dict[int, str] = {int(k): v for k, v in _LOOKUP["venomforged"].items()}


@dataclass(frozen=True)
class ItemUpgrade:
    track: str
    steps_left: int


def item_upgrade(bonus_ids: list[int] | None) -> ItemUpgrade | None:
    """This item's upgrade track and how many steps it has left, or None for a crafted item (or
    anything else with no recognised upgrade bonus).
    """
    for bonus_id in bonus_ids or []:
        step = _STEPS.get(bonus_id)
        if step is not None:
            return ItemUpgrade(step["track"], step["max"] - step["level"])
        track = _VENOMFORGED.get(bonus_id)
        if track is not None:
            return ItemUpgrade(track, 0)
    return None


def upgrade_summary(items: list[tuple[str, list[int] | None]]) -> dict:
    """Totals across one raider's equipped `(slot, bonus_ids)` items: `upgrades_left` (missing
    upgrade steps summed over every upgradeable item) and `non_myth` (`(slot, track)` for each item
    on a track below Myth, in the order given). Crafted items count toward neither.
    """
    upgrades = [
        (slot, upgrade)
        for slot, bonus_ids in items
        if (upgrade := item_upgrade(bonus_ids)) is not None
    ]
    return {
        "upgrades_left": sum(u.steps_left for _, u in upgrades),
        "non_myth": [(slot, u.track) for slot, u in upgrades if u.track != MYTH_TRACK],
    }
