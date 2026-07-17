# RenegadesExport

Personal-use WoW addon. Currently exports every known ability's base cooldown to a
SavedVariables file, for bulk import into RenegadesBot's `/settings/` Logs tab instead of typing
`cooldown_seconds` values in by hand. May grow other export/interaction features later (e.g.
BoE trade logging), sharing this same addon folder.

Single-user addon (not intended for distribution): built and run by one officer's account, not
packaged for CurseForge/Wago. Copy the `RenegadesExport` folder itself into
`Interface/AddOns/`.

## Usage

1. Type `/re` in-game (after visiting your spellbook, so all tabs are loaded).
2. `/reload` or log out so the SavedVariables file is written to disk.
3. Upload `WTF/Account/<account>/SavedVariables/RenegadesExport.lua` in `/settings/` under
   Logs > Import cooldowns from addon export.

Only the currently active class/spec's spellbook is visible to the addon -- there's no way to
read another class's or spec's abilities from the client. To cover every class/spec, run `/re`
on each character (switching spec and re-running where a class's kit differs meaningfully by
spec), `/reload` after each. The SavedVariables file is account-wide (`WTF/Account/<account>/`,
not per-character) and each run merges into whatever's already saved rather than replacing it,
so cooldowns accumulate across characters and only need uploading once at the end.

## Format

Exports a table keyed by spellID, skipping passives and anything under `MIN_COOLDOWN_SECONDS`
(GCD-length abilities):

```lua
RenegadesExportDB = {
	[48792] = {name = "Icebound Fortitude", cooldown = 180, class = "Death Knight", spec = "Blood"},
	[55233] = {name = "Vampiric Blood", cooldown = 90, class = "Death Knight", spec = "Blood"},
}
```

Keyed by spellID rather than name, since two abilities across different specs of the same class
can share a display name (e.g. Feral's and Guardian's both-named "Berserk" are different spells
with different spellIDs) -- keying by name would silently discard whichever spec's entry wasn't
uploaded most recently. `class`/`spec` are recorded per entry for context on which build
produced it.

The import stores every entry in `AbilityCooldownExport` (keyed by `ability_id`, independent of
whether the ability is tracked yet), backfills `cooldown_seconds`/`ability_id` on any
already-tracked `TrackedAbility` that matches by name, and auto-fills both for any ability added
later whose name matches a stored export. `ability_id` lets a newly-added `TrackedAbility`'s
Wowhead link resolve immediately, instead of waiting for someone to actually cast it in an
ingested log -- the icon still has to wait for a cast event, since the addon can't read WCL's
icon-name string client-side. `TrackedAbility` itself has no spec dimension (unique on
`name`/`wow_class` only), so if two specs export a same-named ability, whichever one the lookup
happens to pick wins for auto-fill purposes -- an officer can always type the correct value in
by hand.
