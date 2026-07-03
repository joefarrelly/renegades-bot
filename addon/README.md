# RenegadesCooldownExport

Placeholder for a personal-use WoW addon that exports known ability cooldowns to a
SavedVariables file, to bulk-import real `cooldown_seconds` values into `/setup/` instead of
typing them in by hand. Not built yet -- parked pending design.

Single-user addon (not intended for distribution): built and run by one officer's account, not
packaged for CurseForge/Wago.

## Planned format

Exports a flat table keyed by ability name:

```lua
RenegadesCooldownExportDB = {
	["Icebound Fortitude"] = 180,
	["Vampiric Blood"] = 90,
}
```

The web side will parse this SavedVariables file and update `TrackedAbility.cooldown_seconds`
for any name that matches an existing row.
