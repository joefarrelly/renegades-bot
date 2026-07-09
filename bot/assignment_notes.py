"""Parses the in-game cooldown-assignment note export format used by BossAssignmentNote.

The format is a flat `key:value` stream separated by `;`: a header
(`EncounterID:...;Difficulty:...;Name:...`) followed by repeated records, each starting with a
`time` key, e.g. `time:16;ph:1;tag:Grimaniel;spellid:359816;`. An optional `bossSpell` sometimes
precedes `tag` (the boss ability that triggered the assignment); a record uses either `spellid`
(a WoW spell ID) or `text` (a freeform note) but not both.

The header's `Name` value is sometimes glued directly onto the first record with no `;`
separator (e.g. `Name:Midnighttime:1;ph:1;...`), so records are located by regex rather than by
counting `;`-delimited tokens -- splitting right before each `time:<digits>;` occurrence finds
every record's start regardless of what (if anything) precedes it on the same token.
"""

import re

_RECORD_START_RE = re.compile(r"(?=time:\d+;)")
_INT_FIELDS = {"time", "ph", "spellid", "bossSpell"}


def parse_assignment_note(raw_text: str) -> list[dict]:
    """Returns a list of {time, phase, boss_spell_id, player, spell_id, text} dicts.

    `time` is seconds elapsed since the start of `phase`. `player` is the assignee's name (or
    "everyone"). Exactly one of `spell_id`/`text` is set per record. Raises ValueError if no
    `time`-keyed records are found (e.g. an empty or unrecognised paste).
    """
    chunks = _RECORD_START_RE.split(raw_text)[1:]  # [0] is the header, discarded
    if not chunks:
        raise ValueError("No assignment records found in pasted note")

    records = []
    for chunk in chunks:
        record = {
            "time": None,
            "phase": None,
            "boss_spell_id": None,
            "player": None,
            "spell_id": None,
            "text": None,
        }
        for token in chunk.split(";"):
            token = token.strip()
            if not token or ":" not in token:
                continue
            key, _, value = token.partition(":")
            if key in _INT_FIELDS:
                try:
                    value = int(value)
                except ValueError:
                    continue
            if key == "time":
                record["time"] = value
            elif key == "ph":
                record["phase"] = value
            elif key == "bossSpell":
                record["boss_spell_id"] = value
            elif key == "tag":
                record["player"] = value
            elif key == "spellid":
                record["spell_id"] = value
            elif key == "text":
                record["text"] = value
        records.append(record)
    return records
