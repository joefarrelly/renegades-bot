"""Major cooldowns tracked for Warcraft Logs death/usage analysis.

Matched by ability name against WCL cast events rather than spell ID, since ability names are
stable across talent/scaling changes and WCL already resolves them for us. This is a starting
seed of well-known defensive/external/raid cooldowns per class, not a full spell database —
expect to add to it as officers spot gaps for the current tier's talent builds.

kind:
  - "defensive": self-cast, reduces damage taken or prevents death
  - "external": cast on someone else (defensive cooldowns healers/tanks give raiders)
  - "raid": raid-wide damage/healing cooldown (the "2-minutes" officers ask about)
"""

CLASS_COOLDOWNS: dict[str, list[dict[str, object]]] = {
    "Death Knight": [
        {"name": "Icebound Fortitude", "kind": "defensive", "cooldown_seconds": 180},
        {"name": "Anti-Magic Shell", "kind": "defensive", "cooldown_seconds": 60},
        {"name": "Anti-Magic Zone", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Vampiric Blood", "kind": "defensive", "cooldown_seconds": 90},
    ],
    "Demon Hunter": [
        {"name": "Blur", "kind": "defensive", "cooldown_seconds": 60},
        {"name": "Darkness", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Netherwalk", "kind": "defensive", "cooldown_seconds": 180},
    ],
    "Druid": [
        {"name": "Barkskin", "kind": "defensive", "cooldown_seconds": 60},
        {"name": "Survival Instincts", "kind": "defensive", "cooldown_seconds": 180},
        {"name": "Ironbark", "kind": "external", "cooldown_seconds": 60},
        {"name": "Tranquility", "kind": "raid", "cooldown_seconds": 180},
    ],
    "Evoker": [
        {"name": "Obsidian Scales", "kind": "defensive", "cooldown_seconds": 90},
        {"name": "Renewing Blaze", "kind": "defensive", "cooldown_seconds": 90},
        {"name": "Rewind", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Time Dilation", "kind": "external", "cooldown_seconds": 30},
    ],
    "Hunter": [
        {"name": "Aspect of the Turtle", "kind": "defensive", "cooldown_seconds": 180},
        {"name": "Exhilaration", "kind": "defensive", "cooldown_seconds": 120},
    ],
    "Mage": [
        {"name": "Ice Block", "kind": "defensive", "cooldown_seconds": 240},
        {"name": "Mass Barrier", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Alter Time", "kind": "defensive", "cooldown_seconds": 60},
    ],
    "Monk": [
        {"name": "Fortifying Brew", "kind": "defensive", "cooldown_seconds": 180},
        {"name": "Life Cocoon", "kind": "external", "cooldown_seconds": 120},
        {"name": "Diffuse Magic", "kind": "defensive", "cooldown_seconds": 90},
        {"name": "Revival", "kind": "raid", "cooldown_seconds": 180},
    ],
    "Paladin": [
        {"name": "Divine Shield", "kind": "defensive", "cooldown_seconds": 300},
        {"name": "Blessing of Protection", "kind": "external", "cooldown_seconds": 300},
        {"name": "Blessing of Sacrifice", "kind": "external", "cooldown_seconds": 120},
        {"name": "Aura Mastery", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Ardent Defender", "kind": "defensive", "cooldown_seconds": 120},
        {
            "name": "Guardian of Ancient Kings",
            "kind": "defensive",
            "cooldown_seconds": 300,
        },
    ],
    "Priest": [
        {"name": "Pain Suppression", "kind": "external", "cooldown_seconds": 180},
        {"name": "Guardian Spirit", "kind": "external", "cooldown_seconds": 180},
        {"name": "Divine Hymn", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Fade", "kind": "defensive", "cooldown_seconds": 30},
        {"name": "Desperate Prayer", "kind": "defensive", "cooldown_seconds": 90},
    ],
    "Rogue": [
        {"name": "Cloak of Shadows", "kind": "defensive", "cooldown_seconds": 120},
        {"name": "Feint", "kind": "defensive", "cooldown_seconds": 15},
        {"name": "Crimson Vial", "kind": "defensive", "cooldown_seconds": 15},
    ],
    "Shaman": [
        {"name": "Astral Shift", "kind": "defensive", "cooldown_seconds": 90},
        {"name": "Spirit Link Totem", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Healing Tide Totem", "kind": "raid", "cooldown_seconds": 180},
    ],
    "Warlock": [
        {"name": "Unending Resolve", "kind": "defensive", "cooldown_seconds": 180},
        {"name": "Dark Pact", "kind": "defensive", "cooldown_seconds": 60},
    ],
    "Warrior": [
        {"name": "Shield Wall", "kind": "defensive", "cooldown_seconds": 240},
        {"name": "Rallying Cry", "kind": "raid", "cooldown_seconds": 180},
        {"name": "Last Stand", "kind": "defensive", "cooldown_seconds": 180},
        {"name": "Spell Reflection", "kind": "defensive", "cooldown_seconds": 25},
    ],
}

POTION_ITEM_NAMES = {
    "Potion of Unwavering Focus",
    "Elusive Potion of the Deep Waters",
}

# Personal defensive/external buffs worth checking "was this active at time of death" —
# excludes "raid" kind cooldowns, which are raid-wide and less meaningful per-death.
DEFENSIVE_BUFF_NAMES = {
    cd["name"]
    for cooldowns in CLASS_COOLDOWNS.values()
    for cd in cooldowns
    if cd["kind"] in ("defensive", "external")
}


def defensive_buffs_filter_expression() -> str:
    """WCL filterExpression scoping a Buffs query to just DEFENSIVE_BUFF_NAMES.

    A full report's Buffs event volume is enormous (1M+ events for a raid night) since it
    covers every buff/debuff on every player; this keeps the query to a few dozen events.
    """
    names = ", ".join(f'"{name}"' for name in sorted(DEFENSIVE_BUFF_NAMES))
    return f"ability.name in ({names})"
