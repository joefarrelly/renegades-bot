# RenegadesCooldownExport

Personal-use WoW addon that exports every known ability's base cooldown to a SavedVariables
file, for bulk import into RenegadesBot's `/setup/` Logs tab instead of typing `cooldown_seconds`
values in by hand.

Single-user addon (not intended for distribution): built and run by one officer's account, not
packaged for CurseForge/Wago.

## Usage

1. Type `/rce` in-game (after visiting your spellbook, so all tabs are loaded).
2. `/reload` or log out so the SavedVariables file is written to disk.
3. Upload `WTF/Account/<account>/SavedVariables/RenegadesCooldownExport.lua` in `/setup/` under
   Logs > Import cooldowns from addon export.

## Format

Exports a flat table keyed by ability name, skipping passives and anything under
`MIN_COOLDOWN_SECONDS` (GCD-length abilities):

```lua
RenegadesCooldownExportDB = {
	["Icebound Fortitude"] = 180,
	["Vampiric Blood"] = 90,
}
```

The import stores every entry in `AbilityCooldownExport` (keyed by name, independent of whether
the ability is tracked yet), backfills `cooldown_seconds` on any already-tracked
`TrackedAbility` that matches, and auto-fills `cooldown_seconds` for any ability added later
whose name matches a stored export.
