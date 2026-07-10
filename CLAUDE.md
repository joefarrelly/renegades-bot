# RenegadesBot

Discord bot + FastAPI admin UI for the Renegades WoW raiding guild.

## Architecture

Two services, one image (`Dockerfile`), shared Postgres via the `web` Docker network:

- **bot**: discord.py 2.x, slash commands, async SQLAlchemy
- **web**: FastAPI + Jinja2 + Tailwind CDN, Google OAuth (officers only)
- **shared/**: SQLAlchemy models and DB session used by both services

## Branch structure

- `dev`: active development; all feature branches target here
- `main`: production; triggers deploy on push to [renegades.wowapp.uk](https://renegades.wowapp.uk)

Two bot tokens in use: prod token on the VPS, dev token in local `.env`. Never swap them.

## Running locally

Start the shared Postgres first (only needed once):
```bash
cd ../web && docker compose up -d
```

Then start the bot and web:
```bash
docker compose up --build
```

Web admin: http://localhost:5010  
Bot reloads on file change. Restart the bot service after changes to bot code:
```bash
docker compose restart bot
```

## Database

PostgreSQL via shared `web` network. User/DB: `renegades`/`renegades`.

Migrations use plain Alembic; never autogenerate, always write by hand:
```bash
# create a migration
alembic revision -m "describe the change"

# apply
alembic upgrade head
```

`alembic upgrade head` runs automatically on web container startup. Alembic is the sole schema authority. Do not call `create_tables()` anywhere.

## Model hierarchy

```
Expansion → Tier → Boss → RaiderKill (per raider/boss: have they killed it)
Boss → BossFlaggedAbility (per boss: avoidable-damage ability or heal-absorb debuff; officer-managed)
Boss → BossAssignmentNote (per boss+difficulty: pasted in-game cooldown-assignment note)
Boss → BossMapImage (per boss: officer-uploaded background image, shared across position windows)
Boss → BossPositionWindow (per boss: officer-defined pull moment for position-playback in /logs/)
BossPositionWindow → FightPositionCapture (per pull: cached player/boss position samples for one window)
Mount (standalone, not linked to a boss)
Raider → MountStatus (per raider/mount: wants, has)
MountPoll (one row per active poll message; re-registered on restart; expires after 30 days)
SeasonSurvey (one row per end-of-tier survey response submitted via Discord)
BoeItem (per BoE drop: raider, armour type, slot, difficulty, sale lifecycle)
WarcraftLogsReport → Fight → FightRawEvents (raw WCL events; Fight.analysis is derived from this)
Fight → FightAbilityUsage (lean, precomputed ability-usage timing for the boss consistency view)
TalentNode (Blizzard talent tree node id -> ability name; refreshed weekly)
TrackedAbility (per-class defensive/external/raid cooldown, or universal healthstone/healing/combat potion; officer-managed)
AbilityCooldownExport (name -> cooldown_seconds from the most recent addon export; independent of TrackedAbility)
WowAuditRaid (one row per upcoming raid night pulled from wowaudit; signups/encounters/boss_order)
AbilityDisplayName (per-boss spellID -> officer-given human-readable name; Summary tab only, officer-managed)
RequiredBuffGroup (label + spell IDs checked by /check_buffs; officer-managed)
```

- `Raider.bnet_rank`: Blizzard guild rank (0 = GM). Ranks ≤ `BNET_OFFICER_MAX_RANK` are officers.
- `Raider.discord_id`: nullable until linked via `/sync_roster` or `/link_raider`. All tracking (kills, mounts) filters to linked raiders only (`discord_id IS NOT NULL`).
- `Raider.discord_id_locked`: if true, `/sync_roster` will not clear this raider's Discord link.
- `Raider.role`: `tank | healer | ranged | melee`. Defaults from class on first sync (via `shared/class_data.py`); never overwritten by subsequent syncs. Set per-raider in the web UI.
- `Tier.season`: e.g. "Season 1". Multiple tiers can share a season; kills page groups by season and defaults to the highest.
- `Tier.order`: controls display order within a season on the kills page. Set automatically (next value for the expansion) when a tier is created, then changed only by drag-to-reorder in `/setup/`.
- `Mount.drops_per_kill`: default 3. `kills_needed = ceil(wanting / drops_per_kill)`. Mounts are standalone and not tied to specific bosses.
- `Fight.analysis`: computed JSON (deaths with damage/heal/absorb/buff timeline, raid cooldown usage, potion usage, per-death cooldown/consumable status) derived from `FightRawEvents` via `bot/wcl_analysis.py:analyze_fight()`. Recompute locally after changing analysis logic, or after adding/editing a `TrackedAbility`, with `bot/wcl_reanalyze.py:reanalyze_all_fights()` (CLI wrapper: `scripts/reanalyze_fights.py`) — no WCL API calls needed, since raw events are already stored. Also runs automatically every night as part of the 1am UTC sync loop in `bot/cogs/sync_kills.py`.
- `FightAbilityUsage.usage`: lean JSON list (`{player, class, name, kind, ability_id, icon, timestamp_ms, target, target_class}`) of every `TrackedAbility` cast by every actor in the fight (not just raiders who died), restricted to the kinds shown on the boss consistency view (`bot/tracked_abilities.py:CONSISTENCY_KINDS` — excludes interrupt/dispel), plus a synthetic `kind="death"` entry per death (`name` always `"Death"`, `bot/wcl_analysis.py:death_usage_entries()`) so deaths plot/filter on the same timeline with no separate UI path — not a real `TrackedAbility` row, so it needs no officer setup (see `web/routers/logs.py:DEATH_PSEUDO_ABILITY`). `target`/`target_class` are only populated for `kind="external"`/`"battle_res"` (who the cast landed on, resolved from the cast event's `targetID`); every other kind is self-cast or an undirected raid-wide cooldown, so they're left `null`. Computed via `bot/wcl_analysis.py:fight_ability_usage()` and populated as a side effect of the same `reanalyze_all_fights()` pass that recomputes `Fight.analysis` (no separate job/trigger). Kept deliberately separate from `Fight.analysis`, which averages ~400KB/fight (dominated by per-death hit-by-hit timelines) — the consistency view needs to page through every pull of a boss at once and can't afford that per-fight cost.
- `Fight.fight_percentage`: WCL's "how far into the fight" remaining-percentage metric (0 = kill); shown on wipe cards in `/logs/<report_id>`.
- `FightRawEvents`: one row per `Fight`, holding ability-name-annotated raw WCL events (deaths, damage_taken, casts, buffs, healing, debuffs) plus `player_details` (gear/talents, fetched per-fight since loadouts can change between pulls). WCL synthesizes a `"fake": true` Casts event for every tick of a channeled ability (e.g. Tranquility) alongside the one genuine cast — `analyze_fight()` filters these out. `debuffs` is boss-applied (NPC-sourced) debuffs on players, fight-wide (WCL `Debuffs` dataType, `hostilityType: Friendlies` — confirmed ~1-10k events/report, cheap enough to fetch unfiltered by name unlike `Buffs`); WCL actor type `"Pet"` covers player-owned pets/totems/summons, only `"NPC"` is an actual boss/add, so the NPC-source filter must check `type == "NPC"` specifically, not `!= "Player"`. `damage_ability_names`/`debuff_ability_names` are small per-fight caches of distinct `{name, ability_id, icon}` derived from `damage_taken`/`debuffs` at ingest time (`bot/wcl_analysis.py:distinct_ability_names`), so `BossFlaggedAbility` search doesn't have to unnest raw events per keystroke (confirmed 13s+ without this cache on a boss with 234 ingested pulls, vs. ~40ms with it). `termination_matrix_buffs`/`termination_matrix_casts`/`termination_matrix_interrupts` are Midnight Falls-specific (empty for every other boss): the boss-side "Terminate" wave, fetched three ways (WCL `Buffs`/`Casts` dataTypes, `hostilityType: Enemies`, filtered to `ability.name = "Terminate"`; `Interrupts` dataType, unfiltered then narrowed client-side to `extraAbilityGameID` matching Terminate's spell id, since `Interrupts`' own `ability` field is the interrupting spell, not the interrupted one) on the Termination Matrix adds, which WCL collapses onto one shared actor id with no per-instance id to key off (confirmed on `Casts` too, not just `Buffs`). `bot/wcl_analysis.py:terminate_add_context()` derives, per death, which "wave" (cast cycle, clustered from `applybuff` timestamps within `WAVE_START_CLUSTER_MS` of each other since the 3 adds don't always share one exact millisecond) and which specific add killed the raid, plus how many of the 4 stacks were successfully kicked before the fatal cast landed. Marker resolution merges all three event types (none reliably carries the officer-set raid target marker on every event) and eliminates against every marker seen across the *whole* wave, not capped at the death — the culprit is often only marked/kicked for the first time after it's already killed someone. A 2-way ambiguity (most commonly the wave's opening simultaneous cast, before any add is marked yet, or a marker reused mid-wave once its original add clears) resolves with a soft lean toward whichever candidate's most recent activity sits closest to the death (`marker`/`kicks_landed` is the likely one, `marker_alt`/`kicks_landed_alt` the other); 3-or-more-way ambiguity is left fully unresolved (`marker: None`) rather than reported as "could be any of them". `kicks_landed` is cross-checked against `Interrupts` events for the same marker and flagged (`kicks_landed_uncertain`) if they disagree. Backfilled onto already-ingested pulls via `scripts/backfill_termination_matrix_buffs.py` (these fields didn't exist at ingest time for older pulls). `dawn_crystal_debuffs` is also Midnight Falls-specific: the self-applied "Glimmering" debuff (WCL `Debuffs` dataType, `hostilityType: Friendlies`, filtered to `ability.name = "Glimmering"`, source == target so *not* restricted to NPC-sourced entries like `debuffs` above) marking who currently holds a Dawn Crystal. Getting hit by Heaven's Glaives/Dark Quasar/Starsplinter/Criticality while holding one spawns a soak orb on the floor — a mistake regardless of `BossFlaggedAbility` config, so `bot/wcl_analysis.py:dawn_crystal_violations()` matches against a hardcoded ability-name set rather than an officer-configurable list, computed live per request (same reasoning as `avoidable_damage_hits()`) and shown as its own section on the Summary tab. Backfilled via `scripts/backfill_dawn_crystal_debuffs.py`.
- `TrackedAbility`: replaces what used to be a hardcoded `CLASS_COOLDOWNS` dict plus the separate `LogsConsumable` table. `wow_class` is null for universal entries (`kind`: `healthstone | healing_potion | combat_potion`); set to a class name for per-class cooldowns (`kind`: `defensive | external | raid | healing | dps | battle_res | interrupt | dispel`, with `cooldown_seconds`). `raid` is raid-wide damage mitigation (Anti-Magic Zone, Aura Mastery); `healing` is a raid-wide healing cooldown with no damage-reduction component (Tranquility, Divine Hymn); `battle_res` is in-combat resurrection (Rebirth, Raise Ally, ...); `interrupt`/`dispel` are matched the same way as everything else (against Casts events by name), no separate WCL Interrupts/Dispels dataType fetch. Healthstone/healing potion are single-use per pull (Blizzard's shared "Potion" category cooldown), not a real elapsed-time cooldown. `ability_id`/`icon` are captured from our own ingested Casts events (global across all reports, not per-pull) when the row is added/edited in `/setup/`, and self-heal on the next reanalyze once the ability has actually been cast by anyone. Matched by ability name, not spell ID — see `bot/tracked_abilities.py`.
- `BossFlaggedAbility`: an ability officers have flagged as meaningful on a given boss, officer-managed via the boss edit page in `/setup/`. Matched against `Fight.boss_name` by lowercase string comparison, not a foreign key — `Fight.boss_name` is captured verbatim from WCL at ingest time. `kind` is `avoidable_damage` (raiders should never be hit by this; matched against `damage_ability_names`/`DamageTaken`) or `heal_absorb` (a boss debuff that blocks incoming healing; matched against `debuff_ability_names`/`Debuffs`) — not auto-detected, since WCL doesn't tag which debuffs block healing, so officers flag them the same way as avoidable abilities. `ability_id`/`icon` resolved via `web/routers/setup.py:_lookup_boss_ability`. Both avoidable-damage hits (`bot/wcl_analysis.py:avoidable_damage_hits()`) and heal-absorb-debuff-active-at-potion-use (`bot/wcl_analysis.py:active_debuffs_at()`) are computed live per request, not stored on `Fight.analysis`, so editing a boss's flagged list applies to already-ingested pulls immediately without a reanalyze.
- `BossAssignmentNote`: an officer-pasted in-game cooldown-assignment note for one `(boss_id, difficulty)` (unique together — pasting again replaces it), edited directly on `/logs/bosses/<boss>/<difficulty>` rather than in `/setup/`. `raw_text` is the note verbatim: the standard in-game assignment-string export format, a flat `key:value` stream separated by `;` (header `EncounterID:...;Difficulty:...;Name:...` followed by repeated records like `time:16;ph:1;tag:Grimaniel;spellid:359816;`) — parsed by `bot/assignment_notes.py:parse_assignment_note()` into `assignments` (`[{time, phase, boss_spell_id, player, spell_id, text}, ...]`), stored alongside the raw text so it doesn't need re-parsing per page view. The header's `Name` value is sometimes glued directly onto the first `time:` record with no separator (`Name:Midnighttime:1;...`), so records are located by regex (splitting right before each `time:<digits>;` occurrence) rather than by counting `;`-delimited tokens. `spell_id` is a real WoW spell ID and matched directly against `TrackedAbility.ability_id` (no fuzzy name matching); `time`/`phase` are converted to an absolute pull timestamp via `Boss.example_phases`, using the *first* occurrence of a given phase id (a phase can recur, e.g. an intermission loop) — see `web/routers/logs.py:_assignment_note_context`. Freeform `text` entries (e.g. `tag:everyone;text:Personals`) are parsed and stored but not displayed yet.
- `AbilityCooldownExport`: every spellID/name/cooldown/class/spec entry from the most recently uploaded `RenegadesExport` addon export (see `addon/RenegadesExport/README.md`), keyed by `ability_id` (the WoW spellID, always unique) rather than name, since two abilities across different specs of the same class can share a display name (e.g. Feral's and Guardian's both-named "Berserk") but never share a spellID. `class_name`/`spec_name` are context only; `TrackedAbility` itself has no spec dimension, so same-name-different-spec entries still can't both back one `TrackedAbility` row. Populated by `bot/tracked_abilities.py:store_cooldown_export()` on every import. `lookup_exported_cooldown()`/`lookup_exported_ability_id()` auto-fill `cooldown_seconds`/`ability_id` when a `TrackedAbility` is added later (single or bulk) with nothing typed in, matching by name (picking arbitrarily if more than one spec exported that name), so officers don't need to re-upload the export or add the ability first; `ability_id` also lets a newly-added ability's Wowhead link resolve before anyone has cast it in an ingested log (see `bot/wcl_reanalyze.py:lookup_ability`).
- `Boss.example_phases`: cached `[{id, seconds}]` phase-transition list from this boss's most recently ingested pull (WCL's `phaseTransitions`), refreshed nightly via `bot/wcl_phases.py:sync_boss_example_phases()` (wired into the 1am UTC loop in `bot/cogs/sync_kills.py`, also runnable on demand via the "Run nightly sync now" button in `/admin/`). Populates the phase dropdowns on the Position Windows form entirely server-side, no client-side WCL fetch — phase timings can shift after a boss nerf/tuning pass, so this stays current automatically instead of needing an officer to notice and refresh it.
- `BossMapImage`: an officer-uploaded background image (e.g. a zone map exported via a tool like wow.export, or an in-game screenshot) for a boss, stored in Postgres (this repo has no persistent upload volume). Uploaded once per boss via the Map Images section in `/setup/`, then selected (not re-uploaded) per `BossPositionWindow` below, so multiple windows can share one image while each keeps independent zoom/offset framing. `width`/`height` are read via Pillow on upload. Deleting an image is rejected (both at the app layer, for a clean error, and at the DB layer via a plain FK) while any `BossPositionWindow` still references it.
- `BossPositionWindow`: an officer-configured moment of a pull (e.g. "Intermission", "Pre-Knockback") for the position-playback view in `/logs/`, managed from the boss edit page in `/setup/`. Resolved per pull against that pull's own WCL `phaseTransitions` (fetched live, not stored), so a window survives fights of variable length without an absolute timestamp; `start_phase_id`/`end_phase_id` match WCL's phase `id`, `*_offset_ms` shifts the boundary earlier/later relative to that phase's start. `Boss.position_windows` is ordered by `(start_phase_id, start_offset_ms)` rather than creation order, so `/logs/` always lays windows out in the order they occur within a pull regardless of the order an officer added them. `bounding_box` ({minX, minY, maxX, maxY} in WCL's raw coordinate units) is calibrated once from whichever pull is captured first, then reused as a fixed coordinate frame for every later pull of that window instead of being recomputed per pull (an auto-fit-to-observed-movement box would change the effective zoom pull to pull, fighting against a static background image) — cleared via the "Recalibrate" action in `/setup/` if the first pull turns out unrepresentative. `derive_bounding_box()` (`bot/wcl_positions.py`) trims to the 2nd/98th percentile of observed x/y rather than true min/max before padding, so one outlier sample (a player who kited off, died and walked back, briefly disconnected) in the calibrating pull can't stretch the box and misframe every pull after it. The calibration panel in `/setup/` also lets an officer edit the four `bounding_box` numbers directly (posted as part of the same `POST /setup/position-windows/{id}/edit` submission as everything else in the modal, not a separate endpoint), each as a paired slider + exact-value number input, with a live preview — the panel inverts the current capture's already-normalized samples back to raw coordinates client-side (exact, since normalization is a simple affine transform) and re-normalizes them against whatever's dragged/typed, redrawing the dots before anything is saved. Sliders start centered on the derived box and widen automatically if a typed value falls outside their current range (e.g. pasting an exact value copied from another environment's calibration to keep two instances in sync), so the number input is always authoritative. Useful for correcting a skewed box without waiting on Recalibrate + hoping the next pull is cleaner, or for matching a calibration already dialed in elsewhere. Saving deletes cached `FightPositionCapture` rows for that window (same as Recalibrate), since their `samples` were normalized against the old box. `map_image_id` optionally points at one of the boss's `BossMapImage` rows (selected via a thumbnail picker in `/setup/`, not uploaded here); `zoom`/`offset_x_pct`/`offset_y_pct` (see `crop_box()`, which reads pixel dimensions off the linked `BossMapImage`) always crop that image to a true square of its real pixels before stretching it into the always-square playback SVG, so the displayed map is never distorted regardless of the source image's aspect ratio — adjustable only in `/setup/`, via drag-to-pan/scroll-to-zoom against the most recently ingested pull that reached this window (or manually, as a fallback) — there is no calibration control in `/logs/` itself. Changing which image a window points at resets its zoom/offset back to defaults, since the old framing was tuned for a different image. The "Duplicate" action (`POST /setup/position-windows/{id}/duplicate`) copies an existing window's map image, zoom, offset, and `bounding_box` (plus phase config as a starting point) into a new window — for bosses with several windows sharing one background/framing (e.g. "Line + Spread 1/2/3") — since those windows typically share the same coordinate frame too; officers use "Recalibrate" on the copy if it turns out not to match.
- `FightPositionCapture`: cached player/boss x/y position samples for one (`Fight`, `BossPositionWindow`) pair, captured from WCL right after the pull is ingested (`bot/cogs/logs.py`, `bot/wcl_positions.py:capture_position_window`) for every `BossPositionWindow` configured on that boss, so `/logs/` never makes a live WCL call just from an officer opening a pull's Positions tab. `capture_position_window` reuses `phaseTransitions` already returned by ingestion's bulk `fetch_report_fights` call rather than issuing a separate query per window. Also captured on-demand as a fallback (`web/routers/logs.py:_capture_position_window`) for pulls ingested before this existed, or a window added after its pull already happened — see `scripts/backfill_position_captures.py` for backfilling a specific report. Samples come from `DamageTaken`/`Healing` events (players) and `DamageDone` events targeting the fight's actual boss unit(s) (`bot/wcl_client.py:fetch_fight_boss_actors`, matched via `subType == "Boss"` on `enemyNPCs` — the encounter/boss-slot name doesn't always match the in-combat unit name), all with `includeResources: true` so WCL's periodic resource-bar sampling carries `x`/`y`/`hitPoints`. WCL exposes no map imagery via its API (`ReportMap`/`GameMap` are just `{id, name}`) — confirmed raw `x` maps directly to screen-x, raw `y` needs inverting for a normal top-down map. World markers (the raid-leader-placed ground icons) are not retrievable from WCL at all: they carry no source/target actor or ability id (`WORLD_MARKER_PLACED,<mapID>,<index>,<x>,<y>` in the raw combat log), so they don't fit anywhere in WCL's actor/ability-centric event model. Target markers (the icon assigned to a unit via `SET_RAID_TARGET`) are a different thing and *are* retrievable — not as a dedicated dataType, but as an optional `sourceMarker`/`targetMarker` field WCL attaches to any regular event (Buffs, DamageTaken, ...) whenever the actor happens to be marked at that moment; see `terminate_add_context` under `FightRawEvents` above for how this is used to identify a specific marked add.
- `WowAuditRaid`: one row per upcoming raid night, pulled from the wowaudit Public API (https://wowaudit.com/api) on demand via the "Sync from wowaudit" button in `/wowaudit/` — never fetched live on page view. `signups`/`encounters` are stored as wowaudit's raw JSON for `GET /v1/raids/{id}` rather than modeled relationally, since wowaudit remains the source of truth and there's nothing to join against locally; `encounters[].selections` (a per-boss list of `{character_id, selected, class, role}`) is wowaudit's real per-boss lineup data — the same data its own `selections_image` field is rendered from, which we don't store (see `web/routers/wowaudit.py:_selection_grid`/`_encounter_rosters`). Each signup carries two role fields that can disagree: `signup.character.role` is the character's default/roster-configured role in wowaudit, while the top-level `signup.role` is their role for that specific raid (e.g. flexing an offspec) — the latter is what's shown. `boss_order` is an officer-set override (via reorder arrows in `/wowaudit/{id}`, `POST /wowaudit/{id}/boss-order`) of boss display order for that specific raid night, falling back to `Boss.order` from `/setup/` (matched by tier name against wowaudit's `instance` field) when unset. Sync upserts by `wowaudit_id` rather than delete-all-then-insert, so a `boss_order` override survives a re-sync; only the next 2 upcoming raid days are pulled (`UPCOMING_RAID_DAYS`), matching the guild's Wed/Thu schedule.
- `AbilityDisplayName`: officer-given human-readable name for a spell, scoped to one boss (`boss_id` + `ability_id`, unique together — the same spellID could in principle recur on a different boss with a different desired name). Managed from the boss edit page in `/setup/`, the same search-as-you-type pattern (and the same `damage_ability_names` cache/query) as `BossFlaggedAbility`'s Avoidable Abilities section — `ability_id`/`icon` are resolved at creation time, not typed in. Only consulted by the Summary tab's first-deaths list in `/logs/<report_id>/fights/<pull>`, matched against the pull's own `boss_name` — every other view (Details, Player, boss consistency) keeps showing WCL's own name, since those already pair it with the ability's icon and a Wowhead tooltip.
- `RequiredBuffGroup`: an officer-configured requirement checked by `/check_buffs` (label + `ability_ids`), managed in `/setup/`'s Logs tab. Replaces the old hardcoded `REQUIRED_BUFF_GROUPS` list in `bot/cogs/buff_check.py` — read fresh from the database on every command run, so edits apply immediately with no bot restart.

## Adding a new cog

1. Create `bot/cogs/<name>.py` with a `setup(bot)` async function
2. Add `"bot.cogs.<name>"` to the `COGS` list in `bot/main.py`
3. `docker compose restart bot`

## Officer check

Slash commands restricted to officers use `@is_officer()` from `bot/checks.py`, which checks `DISCORD_OFFICER_ROLE_IDS`. Falls back to `manage_guild` permission if no role IDs are configured.

## Key commands

| Command | Who | What |
|---|---|---|
| `/sync_roster` | Officers | Pull Battle.net roster, re-link Discord accounts via Feedbacks channels |
| `/link_raider @user <name>` | Officers | Manually link a Discord user to a raider (locked; survives `/sync_roster`) |
| `/unlink_raider <name>` | Officers | Remove a manual Discord link and its lock |
| `/roster` | Officers | Show linked raiders |
| `/mount_poll <mount>` | Officers | Post persistent mount want/pass poll (30-day expiry; survives bot restarts) |
| `/post_season_survey` | Officers | Post end-of-tier survey embed; raiders click to fill in a 2-step class/role/feedback form |
| `/check_buffs` | Officers | Check every player in the most recently ingested pull picked up each required buff group (`RequiredBuffGroup` rows, managed in `/setup/`'s Logs tab — a player must have at least one buff from a group's `ability_ids`, independently of the other groups; read fresh from the database on every run, so editing a group in `/setup/` takes effect immediately with no bot restart). Checked via WCL's `table` query (`bot/wcl_client.py:fetch_report_table`), not `events` — a `table` aura's `bands` reflect real uptime within the queried window even if the buff was applied before the pull started, unlike `events`, which only returns an `applybuff` if one fired inside that exact window (Vantus Runes/Folios are applied once and stay active far longer than a single pull, so most pulls have no fresh apply event at all). Scoped to just the pull via `fightIDs`; per-player breakdown requires one `table` call per roster member (`targetID`) since omitting it collapses every buffed player into one combined timeline — confirmed ~1 API point per player against the live API, so a 20-player roster costs ~20 points regardless of how many buff groups are checked. No `filterExpression` is passed on these per-player calls — confirmed against the live API that combining `filterExpression` with `targetID` on this query silently returns zero auras even when the aura is genuinely active, so each call returns the player's full unfiltered aura table and the required ability ids are matched client-side instead |

## Web admin pages

- `/kills/`: mythic boss kill tracker by season; synced from Blizzard daily at 1am UTC; "Sync from Blizzard" button for on-demand sync
- `/mounts/`: standalone mount tracker; want/pass per raider; has_mount set by Blizzard sync only; "Sync from Blizzard" button checks character collections
- `/boes/`: BoE item tracker; log drops via `/boe_looted` Discord command; Mark Sold (enters gold amount, triggers Discord notification within 1 min); Mark Gold Traded; Delete
- `/roster/`: raid team (linked raiders by default); toggle to show all; inline role selector per raider; sidebar with composition, armor type, and tier token breakdowns; Unlink and Deactivate actions per row; Change Character transfers MountStatus rows to the new raider
- `/surveys/`: end-of-tier survey responses; tabbed view: Responses (table with expandable rows) and Planning (role breakdown, flexers, class/armor/token stats); Edit (class/role/off-specs only) and Delete per row
- `/setup/`: tabbed (client-side) — Expansions & Raids, Mounts, and Logs (the Logs tab, plus each boss edit page's Avoidable Abilities/Heal Absorb Debuffs/Map Images/Position Windows sections, are super-admin only while `/logs/` itself is unreleased to other officers — gated via `require_super_admin` in `web/routers/setup.py` and hidden client-side via `user.is_super_admin` in the templates). Expansions & Raids is CRUD for expansions -> raids -> bosses, plus "Import from Blizzard" fetching expansions/raids from the journal API. An expansion's raids and their bosses live on one page (`/setup/expansions/{id}`, breadcrumbed `Expansions › {expansion}`): each raid is a collapsed accordion row (drag its grip handle to reorder, persisted via `POST /setup/tiers/reorder`) that expands to list its bosses, with a "+ Add Boss" button at the bottom opening a small modal (name/order); raid "Edit" (name/slug/season) is also a modal rather than a separate page, since a raid holds little beyond that, unlike a boss, which has its own settings page (breadcrumbed `Expansions › {expansion} › {raid} › {boss}`) for the sections below. Each boss's edit page has two `BossFlaggedAbility` CRUD sections — Avoidable Abilities (search-as-you-type against that boss's own ingested `DamageTaken` events) and Heal Absorb Debuffs (same pattern, against `Debuffs`) — plus an Ability Display Names section (same search, reusing the Avoidable Abilities search endpoint since a death-causing ability is by definition a damage-taken one; picking a search result fills a hidden ability_id field, then an officer types the display name and submits, see `AbilityDisplayName` above). All three searches exclude ability ids already added for that boss (matched by id, not name, same reasoning as `BossFlaggedAbility` below) so re-searching doesn't keep surfacing an already-flagged/already-named ability; the display-name search passes `for_display_names=1` on the shared Avoidable Abilities endpoint so it excludes against `ability_display_names` instead of `boss_flagged_abilities`, since the two are unrelated sets (`web/routers/setup.py:search_avoidable_abilities`). a Map Images section (upload raw/uncropped `BossMapImage`s, no pre-cropping needed; delete is blocked while any position window still uses the image) and a Position Windows section: an "Add" form at the top creates a `BossPositionWindow` (label, start/end phase picked from a dropdown populated server-side from `Boss.example_phases`, offsets in seconds, a thumbnail picker for one of the boss's uploaded map images or none), and each existing window is a row (thumbnail or "No image", label, phase range, "Calibrated"/"Not calibrated") that expands its own edit panel inline on click -- an accordion, not a modal, since a modal's own scroll container fought with the calibration image's scroll-to-zoom handler (scrolling the modal past the image accidentally zoomed the map). Only one window's panel is open at a time; opening another collapses whichever was already open. Each panel is one `<form>` with a single Save button covering the same basic fields as Add, plus, once a map image is selected, a calibration section (`GET /setup/position-windows/{id}/calibration-sample`, lazily fetched the first time that window's panel is expanded) rendered inside the same form -- a drag-to-pan/scroll-to-zoom SVG replay against the most recently ingested pull that reached that window, with zoom/offset/bounding-box each also exposed as a paired slider + exact-value number input (kept in sync, sliders auto-widening if a typed value falls outside their range so pasting an exact value copied from elsewhere always works). All of it posts together with the basic fields in one request to `POST /setup/position-windows/{id}/edit` -- zoom/offset need only a map image; the bounding-box fields are always shown once a map image is selected, even with no captured pull yet (e.g. to type in values copied from another environment's calibration ahead of the first pull), but stay nameless in the DOM (so the browser omits them from the submitted form) until an officer actually edits one, so leaving them untouched and saving other fields never overwrites an uncalibrated window with a degenerate all-zero box; bounding-box values are rounded to whole numbers in the UI (WCL's raw coordinate units run into the thousands, where sub-1 precision is noise) without affecting the precision used to redraw a real capture's dots. The preview map (capped at `max-w-sm` so it doesn't stretch full page width) sits to the left with its Play/scrub controls underneath, and the framing/bounding-box sliders sit to its right; dots are labeled with the player's name (and the boss's), styled to match the real playback view in `/logs/` (class-colored text offset beside the dot) minus that view's hover-to-highlight, which isn't useful on a static preview. "Save" persists to the database; "Reset" restores the panel's fields to their last-saved values without closing it, and "Cancel" does the same then closes -- both needed because the calibration fields (zoom/offset/bounding-box) are populated by JS after a lazy fetch rather than a rendered HTML `value` attribute, so a plain `form.reset()` alone would blank them instead of restoring them. A "Reset box (auto-derive from next pull)" action sits below the form once a window has a bounding box, clearing it so the next viewed pull re-derives one from scratch -- distinct from the manual sliders, which are for when the correct numbers are already known (e.g. matching another environment's calibration). Duplicate/Delete stay as row-level actions next to each row (see `BossPositionWindow` above for what Duplicate copies). Mounts is CRUD for standalone mounts. Logs is CRUD for `TrackedAbility` (both universal consumables and per-class cooldowns, including `interrupt`/`dispel`) — a search box queries ability names already seen in our own ingested logs rather than requiring exact WCL spelling, and a "browse casts by class" picker lists everything a given class has actually cast in our logs that isn't tracked yet, for classifying without knowing WCL's exact ability names up front (tick several results, set a per-ability cooldown next to each, and bulk-add them under one shared class/kind via `POST /setup/tracked-abilities/bulk`, instead of submitting the single-add form once per ability; a blank cooldown is left unset, same as clearing the field on a manual add). "Import cooldowns from addon export" uploads a WoW addon SavedVariables file (`bot/tracked_abilities.py:parse_cooldown_export`, format documented in `addon/README.md`), stores every name/cooldown pair in `AbilityCooldownExport` regardless of whether that ability is tracked yet, and immediately sets `cooldown_seconds` on any already-tracked ability whose name matches, since real cooldowns are game data, not something derivable from our logs. Abilities added later (single or bulk add) auto-fill `cooldown_seconds` from the stored export if left blank, so officers don't need to add the ability before importing. Adding/editing/deleting/bulk-adding a `TrackedAbility` or importing cooldowns auto-triggers a reanalyze in the background (`bot/wcl_reanalyze.py:spawn_reanalyze_subprocess`, spawning `scripts/reanalyze_fights.py` as a separate OS process rather than calling `reanalyze_all_fights()` in-process, since that loop is pure CPU-bound Python with no `await` inside it and would otherwise block the web server's event loop for the whole pass) so the change applies to already-ingested pulls immediately. The Logs tab also has a smaller CRUD section, same inline-edit card pattern as Consumables: Required Buff Groups (label + comma-separated spell IDs, see `RequiredBuffGroup` above)
- `/logs/`: super-admin only (unreleased to other officers; router-level `require_super_admin` in `web/routers/logs.py`). Warcraft Logs pull review; list of ingested reports (title, zone, owner, date) -> pulls-as-cards within a report (kill/wipe badge, wipe % via `fight_percentage`) -> per-pull review page, tabbed Summary/Details/Player/Positions (Summary is the default tab on opening a pull). Pull numbers shown in both the report's pull-card grid and the per-pull page header (`web/routers/logs.py:_boss_pull_numbers`) are scoped per boss+difficulty (Pull 1/2 on one boss, then Pull 1 again on the next), not `Fight.pull_number` itself (which counts every pull in the report regardless of boss, and still backs the actual `/logs/<report_id>/fights/<pull_number>` routing/ordering). The per-pull page header also shows combat duration, wipe % (on a wipe), and the deepest phase reached (no separate elapsed time -- combat duration already covers that), live-fetched per page view from WCL (`web/routers/logs.py:_fight_phase_transitions`, using `bot.wcl_client.fetch_fight_phase_data` -- not stored, same rationale as `BossPositionWindow`'s live phase resolution) rather than cached, since phase reach is only useful for the specific pull being viewed. Summary: the first 6 deaths this pull, in order, each showing the class-colored player name, the killing ability (Wowhead-linked, `ability_display_names.get(...)`-overridden if an `AbilityDisplayName` exists for it — Details/Player/boss-consistency views intentionally keep showing WCL's raw name instead), and the time of death; for a death caused by Midnight Falls' "Terminate", also shows the target-marker icon (`web/static/images/target-markers/`) and "cast N" (`terminate_context`, see `FightRawEvents.termination_matrix_buffs` above) when derivable. Below that, a "Dawn Crystal violations" section (hidden if empty) lists every hit this pull matched by `dawn_crystal_violations()` (see `FightRawEvents.dawn_crystal_debuffs` above) as "<player> hit by <ability> while holding crystal (mm:ss)" -- its own row format, not the chip macro Details' avoidable-damage hits use, since damage amount/hp% aren't relevant here. Details: every death shown (not capped), each with a chronological damage/heal/absorb/buff timeline (healing collapses into one expandable group per run), defensive cooldown/consumable status (every tracked one shown, not just missed ones — off-cooldown/never-used in orange, still-on-cooldown in gray, each with icon + Wowhead link + HP% at time of use for consumables), active defensive buffs at death, raid cooldown usage, potion usage (Combat potions and Healthstones & healing potions are separate sections, each listing real uses as chips plus a comma-separated "No X used"/"No Y used" line per roster member who didn't use one that pull — healthstone and healing potion are checked independently, since a raider can use both in one pull; healthstone/healing-potion entries also show HP% at use and any officer-flagged heal-absorb debuff active at that moment), and avoidable-damage hits (any hit on a `BossFlaggedAbility` of kind `avoidable_damage` this pull). Player: pick one raider from the pull's roster (class-colored badges, first one selected by default) to see their whole-fight chronological ability-usage timeline (any `TrackedAbility` kind — cooldowns/potions/interrupts/dispels, not just around a death), their avoidable-damage hits, and their death card if they died — all computed live per request from `FightRawEvents`, not stored on `Fight.analysis` (see `web/routers/logs.py:_fight_view_context`). Positions (only shown if the boss has any `BossPositionWindow` configured): every configured window shown side by side (captioned, ordered chronologically, up to 3 per row — this tab uses a wider page container than the rest of `/logs/` to fit them), each a scrubbable/playable SVG replay of every player's (and the boss's, rendered as a black square) position during that window, captured from WCL at ingestion time and served straight from Postgres (see `FightPositionCapture` above) rather than fetched live on tab open; a scrub bar/play button to replay it, but no calibration control here -- map alignment is done in `/setup/` (see below). `/logs/<report_id>/latest` renders the newest pull at a fixed URL (not a redirect) so refreshing during raid always shows whatever's currently newest. Only while viewing that `/latest` page does the browser poll `/logs/<report_id>/latest-pull-id` (cheap `MAX(pull_number)` query, no WCL API cost) every 4s and show a dismiss-free banner ("New pull ingested — click to reload") linking to `/latest` when a newer pull lands, so officers reviewing a death don't need to guess when the next pull finished -- browsing the report's pull-card grid or a specific older `/fights/<pull_number>` page doesn't poll, since those are typically viewed well after the raid night's over. An "Import report" field at the top of `/logs/` (`POST /logs/import`, `web/routers/logs.py:import_report`) lets a super admin manually ingest a single report by pasting its WCL URL or bare code, through the same `bot.cogs.logs.ingest_report`/`_ingest_report_data` path the raid-night poller uses — for seeding a handful of test reports into an environment (e.g. prod) to configure flagged abilities/position windows without waiting for the next raid night. Idempotent like the poller: re-submitting the same report only fetches fights not already stored; re-submitting a previously-deleted (`ignored`) report un-ignores and re-ingests it. `_ingest_report_data` catches the `IntegrityError` from two concurrent calls racing to insert the same new report (e.g. a rushed double-submit of this form, or overlapping with a raid-night poll) and bails out on the losing call rather than crashing, trusting the winning call to finish the ingestion. Delete (entire report, cascades to its pulls) is restricted to the super admin. `/logs/bosses`: every ingested `(boss_name, difficulty)` combo with pull count and last-seen date -> `/logs/bosses/<boss-slug>/<difficulty-slug>` (e.g. `/logs/bosses/midnight-falls/mythic` for `Fight.boss_name="Midnight Falls"`/`difficulty="Mythic"` -- `web/routers/logs.py:_slugify`/`_resolve_boss_slug`, resolved back to the real values by a cheap distinct-combo scan rather than a stored slug column), an all-raiders ability-usage consistency view across every pull of that boss (most recent raid night first, capped to the most recent 15 nights), reading only `FightAbilityUsage.usage` and `FightRawEvents.player_details` (never `casts`/`Fight.analysis`, both far more expensive to load across many pulls at once — see `web/routers/logs.py:_boss_consistency_context`). The view is tabbed client-side ("All raiders" / "By player", no server round trip on switch): "All raiders" is the original overlay described below; "By player" picks one raider (class-colored chips built from every attendee seen across the included pulls) and, once picked, auto-ticks every ability relevant to their class (plus class-less universal consumables) from a flat, alphabetical list rather than the kind-grouped sections -- abilities belonging to other classes are hidden entirely rather than just unticked, since a raider can never use them. Each tab keeps its own independent tick state, so switching tabs never disturbs the other's selections. "All raiders" groups abilities by kind, each in a collapsible section (click the header to expand) with per-group "All"/"None" toggles and a live "x of y selected" count; all start unticked, consumables share one section, and every kind (including ones with nothing configured yet) always shows so it's visibly ready to be filled in via `/setup/`. Ticking/unticking many chips at once (a group's "All"/"None", or auto-ticking a picked player's abilities) batches the resulting timeline-dot visibility update into one pass across the whole page rather than one pass per chip -- confirmed the naive per-chip version was the actual source of a felt multi-second lag when a player's ~10 abilities auto-tick together, not React-style overhead. Selecting a player defers that (still real, if now much cheaper) filtering work by two animation frames so a "Loading {name}'s usage..." hint has a chance to actually paint first, and the ability list stays hidden until filtering completes rather than flashing unfiltered. Each tick renders as the ability's own Wowhead icon at its use timestamp with a class-colored hover tooltip, on a per-pull timeline with a sticky, horizontally-scroll-synced time axis and a 100%-1000% zoom slider (dashed 30s reference gridlines throughout) for separating overlapping icons. `fights (lower(boss_name), difficulty, report_id)` and `warcraftlogs_reports (ignored, start_time)` have dedicated indexes (migration `0047`) covering this view's two main queries -- functional on `lower(boss_name)` since every lookup already goes through `func.lower(...)`, rather than a stored lowercase column, since `boss_name` is write-once at ingest and never updated afterward. A "Consistency by raider" table underneath gives a compact per-(raider, ability) summary: pulls attended, uses, median use time, and the 25th-75th percentile window. If a `BossAssignmentNote` exists for this boss+difficulty, a "Plan" row (icons with a yellow ring, to distinguish from real usage) sits above the time axis, sticky the same way, showing each matched assignment at its converted absolute time — filtered by the exact same ability chips/toggles that control the real timeline below (the icons share the `.ability-use`/`data-ability` class and attribute, so no separate filter UI or JS is needed). It's a genuinely separate sticky box from the axis (not nested inside the horizontally-scrolling timeline container) with its own width/scrollLeft sync mirroring the axis's approach — nesting it inside the scrolling container was tried and silently breaks page-level stickiness, since an ancestor with non-`visible` `overflow-x` forces the browser to compute its `overflow-y` as `auto`, making that container (rather than the page) the sticky containing block. The box reserves a fixed height tall enough for the tooltip to pop into so `overflow-hidden` (deliberately on both axes, not just `-x`, to avoid retriggering that same quirk) never actually clips it. "Edit assignments"/"Delete" live in the zoom-controls bar; editing pastes/replaces the raw note text via `POST /logs/bosses/<boss-slug>/<difficulty-slug>/assignment-note` (`/assignment-note/delete` to remove), both `require_super_admin`. Deaths (`kind="death"`, see `FightAbilityUsage.usage` above) and battle rez (`kind="battle_res"`) are filterable timeline entries alongside every other tracked ability, in their own kind sections ("Deaths", "Battle rez"); a death's timeline dot always renders as a fixed skull glyph rather than the killing ability's icon (which varies pull to pull and would be harder to spot at a glance than one consistent marker), and an `external`/`battle_res` use's hover tooltip shows who it was cast on ("X on Y") when a target was resolved. The whole tabs/legend/timeline/stats block stays hidden behind a spinner until the page's init script has finished computing every group's "x of y selected" count and binding chip listeners, swapped in in one go, so officers never see the legend render with blank counts and then jump. The "All"/"None" per-group toggles use the same bordered row-action chrome as other buttons in the app (not bare text) so they read as clickable. The timeline (`#timeline-scroll`) supports left-click-drag panning, both horizontally within the zoomed timeline and vertically via the page's own scroll (the container has no vertical overflow of its own), and mouse-wheel zoom (same 100%-1000% range as the slider, which stays in sync) as an alternative to dragging the zoom slider.
- `/admin/`: super-admin only, and always gated on the *real* logged-in identity (`require_real_super_admin` in `web/deps.py`) rather than any active impersonation, so it stays reachable to exit a simulation. Officer email management (add/remove; the `SUPER_ADMIN_EMAIL` account always has access regardless of this list). "View As": pick any configured officer to browse the site as them (`POST /admin/impersonate` sets `session["impersonate_email"]`; `web/deps.py:get_effective_user` is what `require_officer`/`require_super_admin` actually check against, so pages render exactly as that officer would see them) — used to verify permission gating like the `/logs/` lock above without needing a second Google account. A persistent banner (`base.html`, reads `request.session` directly rather than the effective user, since the whole point is it must render even when the simulated user isn't a super admin) offers "Exit simulation" (`POST /admin/stop-impersonating`) from any page. "Run nightly sync now" runs the same steps as the scheduled 1am UTC loop (`bot/cogs/sync_kills.py`) on demand — Blizzard kill/mount sync, talent nodes, the `Boss.example_phases` cache, and a backgrounded fight reanalyze — instead of waiting for the next scheduled run.
- `/wowaudit/`: two-column list of the next 2 upcoming raid days pulled from wowaudit (`WowAuditRaid`, see Model hierarchy above), each with a "Detailed view" link and a per-raider × per-boss selection table (raider, role, ✓/× per enabled boss). "Sync from wowaudit" upserts by `wowaudit_id`. `/wowaudit/<id>`: per-boss in-game-style raid frame — a fixed 4x5 grid of the selected 20 (class-colored background, 🛡️/✚ next to Tank/Heal names, empty dashed slots if under 20 selected) plus a "Benched" chip list underneath, two boss cards per row in the order set by `boss_order`/`Boss.order`(see above), with ↑/↓ reorder arrows per card (`POST /wowaudit/<id>/boss-order`). A "Swaps between bosses" section at the top shows who's subbed out (red −) and in (green +) between each consecutive boss in that order.

## Seeding raid data

Preferred: use the **Import from Blizzard** button in `/setup/`. Select an expansion, pick raids, set the season, and import.

CLI fallback:
```bash
docker compose exec web python scripts/seed_raids.py "Midnight"
```

After importing, drag to reorder tiers in `/setup/` to control display order on the kills page.

## Warcraft Logs integration

`bot/cogs/logs.py` polls WCL for new reports, but **only during raid windows**
(Mon early-season/Wed/Thu 19:00-23:00 UK time + 1hr buffer — edit `RAID_DAYS`/`RAID_START`/
`RAID_END` in that file by hand when the schedule changes). Within a raid window the poll
interval adapts to cut down on WCL API points spent on ticks unlikely to find anything new:
60s until a live report is detected (`PRE_LIVE_POLL_INTERVAL`), 10s once one's live
(`LIVE_POLL_INTERVAL`), then back to 60s for a quiet period right after a pull is ingested
(`POST_PULL_QUIET_INTERVAL`), since another pull finishing within a minute of the last is very
unlikely. A report counts as "live" only if its `endTime` was updated recently
(`LIVE_REPORT_STALE_AFTER`), so an already-finished report still sitting in the poll's one-day
lookback window doesn't keep it at the tight interval all night. The poll is also short-circuited by
the `WCL_INGESTION_ENABLED` env var (default `true`) — set to `false` on whichever instance
(usually local, while prod is live) shouldn't be hitting the WCL API, so a local dev bot and the
prod bot never double up polling/ingesting the same guild's reports. The nightly
`sync_boss_example_phases` WCL call in `bot/cogs/sync_kills.py` is not gated by this flag, since
it's one cheap query per boss rather than a live poll, and prod is normally the instance with
this flag off. Ingestion is incremental: a
live-logged report grows fight-by-fight through the night, so every poll re-checks the fight
list and only fetches/stores newly-finished pulls, never re-ingesting a whole report. Trash/
filler segments (`encounterID == 0`) are filtered out — only real boss pulls are stored.

A report's `title`/`zone_name`/`owner_name` are re-checked on every poll, not just captured once
at first sight — a report that's still live when first polled has no zone yet, so WCL only
classifies it once logging is further along. The same re-check also catches the "boss reset"
case: a pull that briefly looked like a real attempt (non-zero `encounterID`) at poll time, then
got reclassified as filler once the report finalized. Previously-stored fights that WCL now
considers filler are deleted (with their `FightRawEvents`) and `pull_number` is renumbered to
stay contiguous. `difficulty` is stored as a name (`DIFFICULTY_NAMES` in `bot/cogs/logs.py`:
LFR/Normal/Heroic/Mythic), not WCL's raw numeric code.

Raw WCL events (deaths, damage taken, casts, buffs, healing, per-fight gear/talents) are stored
in `FightRawEvents` separately from the computed `Fight.analysis`. This means analysis logic
(`bot/wcl_analysis.py`, `bot/tracked_abilities.py`) can be changed and reapplied to already-ingested
fights with `python scripts/reanalyze_fights.py` — no WCL API calls, safe to run anytime. The
same reanalysis (`bot/wcl_reanalyze.py:reanalyze_all_fights()`) also runs automatically as a
background task whenever a `TrackedAbility` is added/edited/deleted from `/setup/`, and nightly
as part of the 1am UTC sync loop in `bot/cogs/sync_kills.py`. Both `reanalyze_all_fights()` and
`scripts/backfill_damage_ability_names.py` process fights/rows in batches of `BATCH_SIZE` (10),
each batch in its own session committed before the next is fetched, rather than loading the
entire table into one session — confirmed via local benchmarking that holding every row's raw
JSON blobs (deaths/damage_taken/casts/buffs) in memory at once on a full history scales into the
multi-GB range and was getting OOM-killed on the VPS (see the VPS's ~3.7GiB total RAM and
swapfile at `/swapfile`, sized to give one-off scripts like these headroom for occasional spikes
rather than sizing for sustained load).

Healing is fetched per-fight (not per-report like the other event types) — an unfiltered
report-wide Healing query is 1M+ events, confirmed against the live API — scoped to just that
fight's dying players and their death windows (`DEATH_WINDOW_MS` before the earliest death
through the latest). WCL's Healing dataType conflates real heals (`type: "heal"`) with damage
shields being consumed (`type: "absorbed"`, e.g. Will of the Necropolis) — both are tracked
separately (green vs purple in the timeline) since an absorb consumption isn't "healed up" and
carries no HP snapshot.

Defensive cooldown talent-gating uses `TalentNode` (Blizzard Game Data API talent-tree node id
-> ability name, refreshed weekly via `bot/wcl_talents.py:sync_talent_nodes()`, folded into the
existing daily 1am sync loop in `bot/cogs/sync_kills.py`) cross-referenced against each player's
`combatantInfo.talentTree` node ids from `fetch_player_details()` — a cooldown gated behind a
talent node is only flagged "available but unused" if the player actually has that talent.

The same `sync_talent_nodes()` call also populates `AbilityCooldownExport` from each talent
node's `spell_tooltip.cooldown` field (a formatted string like `"1 min cooldown"`, parsed to
seconds by `bot/wcl_talents.py:_parse_cooldown_seconds`) — static Blizzard game data covering
every class/spec's talent-tree cooldowns without needing to log into (or own) a character of
that class, unlike the `RenegadesExport` addon. Both sources write into the same
`AbilityCooldownExport` table (keyed by spellID) and share `bot/tracked_abilities.py:backfill_tracked_abilities()`
to apply newly-known cooldowns/ability_ids onto already-tracked abilities; the addon remains
useful only as a supplement for base/innate abilities that aren't part of the modern talent
tree at all.

The raid-window poller (`Logs._poll`, `tasks.loop(seconds=30)`) must never let an unhandled
exception escape its coroutine — discord.ext.tasks permanently stops a loop on one, silently
ending ingestion for the rest of the raid night (a real production incident: a WCL masterData
quirk on a brand-new live report crashed the loop with no recovery until the bot was manually
restarted). `_poll` catches all exceptions, not just `httpx.HTTPError`.

`bot/wcl_client.py` is the only place that talks to the WCL v2 GraphQL API (OAuth
client-credentials flow). Key constraints learned from the live API, not obvious from the docs:
- Events must be fetched once per report per dataType (not per fight) and grouped locally by
  the `fight` field each event carries — per-fight queries multiply overhead for no benefit.
- The `Buffs` dataType is enormous unfiltered (1M+ events/report) — always pass
  `filterExpression` (WCL query-string syntax) to scope it.
- WCL archives reports after some retention window; archived reports are only accessible via
  the subscriber `/user` API (different OAuth flow), which we don't have. `_ingest_report_data`
  catches `ReportArchivedError` and skips them.
- `hostilityType` (`Friendlies` | `Enemies`) scopes an `events()` query by which side the
  *target* is on — `Debuffs` + `hostilityType: Friendlies` returns boss-applied debuffs on
  players (~1-10k events/report, confirmed against the live API), cheap enough to fetch
  unfiltered by ability name unlike `Buffs`. `masterData.actors` must request the `type` field
  (not just `subType`) to tell real bosses/adds (`type: "NPC"`) apart from player-owned pets/
  totems/summons (`type: "Pet"`) — a naive `!= "Player"` filter lets pet-attributed self-debuffs
  through as if they were boss mechanics.

Position-playback (`/logs/` Positions tab, see `bot/wcl_positions.py:capture_position_window`,
called from `bot/cogs/logs.py` right after each pull is ingested for every configured
`BossPositionWindow`, with `web/routers/logs.py:_capture_position_window` as a fallback for
older pulls) fetches `DamageTaken`/`Healing`/`DamageDone` events with `includeResources: true` —
WCL periodically (roughly once/sec/actor) attaches `x`/`y`/`hitPoints`/`facing` to the event's
*target*, not the source. The fight's actual boss unit(s) are found via `fetch_fight_boss_actors`
(`enemyNPCs` filtered to `subType == "Boss"`), not by matching `Fight.boss_name` against the
unit's name — confirmed on a live report that the encounter/boss-slot name and the in-combat unit
name don't always match, and some encounters have multiple boss-tagged units.
`ReportFight.phaseTransitions` (`{id, startTime}`) resolves an officer-defined
`BossPositionWindow` into an absolute timestamp per pull, so a window survives fights of variable
length; `fetch_report_fights` now returns `phaseTransitions` on every fight in its one bulk
per-report query, so ingestion feeds it straight into `capture_position_window` instead of
issuing a separate `fetch_fight_phase_data` call per window (that call remains for callers
without the bulk fetch in hand, i.e. the `/logs/` fallback and `bot/wcl_phases.py`'s nightly
example-phases sync). WCL exposes no map/floorplan imagery via the API at all (`ReportMap`/
`GameMap` are just `{id, name}`); Blizzard's own `UiMapAssignment` DB2 table (browsable via
wago.tools) also doesn't reconcile with WCL's raw coordinate scale (confirmed by cross-checking
against the raw combat log's own advanced-logging position fields for the same pull — the two
coordinate spaces don't share a consistent scale factor), so there's no way to auto-calibrate an
uploaded map image against WCL's coordinates; officers align them by eye via drag/zoom instead
(see `BossPositionWindow` above). World markers (`WORLD_MARKER_PLACED` in the raw combat log)
are not retrievable from WCL's API at all, at any zoom/calibration.

One-off backfill (last 4 weeks only, older reports are likely archived):
```bash
docker compose exec bot python scripts/backfill_wcl_reports.py
```

One-off refresh of `title`/`zone_name`/`owner_name` (and the stale-fight/pull_number cleanup
above) for already-ingested reports, without re-fetching event data:
```bash
docker compose exec bot python scripts/backfill_report_metadata.py
```

One-off re-fetch of ability icons, player HP, `fight_percentage`, and boss `Debuffs` onto
already-ingested fights (fields added to the WCL queries after those fights were first
ingested) — re-fetches events from WCL, unlike `reanalyze_fights.py`:
```bash
docker compose exec bot python scripts/backfill_fight_events.py
```

One-off recompute of `FightRawEvents.damage_ability_names`/`debuff_ability_names` from
already-stored `damage_taken`/`debuffs` — no WCL API calls, safe to run anytime:
```bash
docker compose exec bot python scripts/backfill_damage_ability_names.py
```

One-off backfill of `FightPositionCapture` for pulls ingested before position capture moved into
ingestion — scoped to one report at a time (defaults to the most recently ingested) rather than
the whole history, so real WCL point cost can be checked on a small batch first:
```bash
docker compose exec bot python scripts/backfill_position_captures.py
```

One-off backfill of `FightRawEvents.termination_matrix_buffs` for pulls ingested before this
field existed (cheap even across the whole history, since the query is filtered to
`ability.name = "Terminate"` and returns nothing for reports that aren't Midnight Falls):
```bash
docker compose exec bot python scripts/backfill_termination_matrix_buffs.py
```

## UI conventions

- Any WoW ability/spell/item shown in the admin UI must include its icon (`https://wow.zamimg.com/images/wow/icons/small/{{ icon }}`) and a Wowhead link (`https://www.wowhead.com/spell={{ ability_id }}`) when those fields are available, falling back to plain text otherwise. This is the pattern already used for defensive cooldown status in `/logs/<report_id>` and applies to any future ability/item listing. Wowhead's tooltip widget (`https://wow.zamimg.com/widgets/power.js`, loaded once site-wide in `base.html` with `colorLinks`/`iconizeLinks`/`renameLinks` disabled since we render our own icon/text) auto-attaches a hover tooltip to any `<a href="https://www.wowhead.com/spell=...">` on the page, including ones inserted dynamically by JS after page load (confirmed working in `setup/boss_form.html`'s and `setup/index.html`'s search-as-you-type result lists) -- no manual refresh/re-scan call needed. When a search/browse result is meant to be clicked to *select* rather than navigate (e.g. filling a name field), keep it as a real `<a href="...wowhead.com/spell=...">` for the tooltip and either `e.preventDefault()` the click (single-select flows) or `e.stopPropagation()` it off the parent `<label>` (multi-select checkbox flows) rather than swapping it for a `<button>`/`<span>`, which would lose the tooltip.
- No em dashes (`&mdash;`/`—`) in raid cooldown usage or potion usage listings, or in any new UI copy. Use plain punctuation (colon, period, or just a space) instead.
- Against the `bg-gray-950` page background, use `text-gray-400` (not `text-gray-500`/`text-gray-600`) for secondary/muted text — those darker shades fall below ~4.5:1 contrast and are hard to read. `text-gray-600` is still fine for genuinely low-emphasis elements (decorative icons, disabled state).
- Every clickable action (not plain page-to-page navigation like "Raids →"/"Bosses →" breadcrumbs) needs visible chrome — a border and/or background — at rest, not just a color change on hover. Bare colored text with no border/background reads as a label, not a button, and is easy to miss entirely; this applies even to actions tucked into a dense table row. Buttons follow one color convention app-wide, so a given action always looks the same regardless of which page it's on:
  - **Primary** (Save/Add/Submit/Import): `bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium px-4 py-1.5 rounded transition-colors`.
  - **Secondary** (Edit/Search/Sync/Duplicate/Browse — a real but non-destructive action): `bg-gray-700 hover:bg-gray-600 text-gray-200 text-sm px-4 py-1.5 rounded border border-gray-600 transition-colors`; a smaller row-action variant drops the background and keeps just the border — `text-gray-300 hover:text-white border border-gray-700 hover:border-gray-500 px-2-3 py-1 rounded transition-colors`.
  - **Cancel** (discard/close without saving): a bordered, transparent-fill button so it's clearly a button and not just a stray label, but kept neutral — `text-gray-300 hover:text-white border border-gray-700 hover:border-gray-500 px-4 py-1.5 rounded transition-colors`. Deliberately not red: red is reserved exclusively for destructive actions, so it always means "this deletes/destroys something" with no exceptions to second-guess.
  - **Destructive** (Delete/Remove/Unlink/Deactivate/Recalibrate/the chip "×" remover): red at rest, not just on hover — a muted-gray-until-hover treatment makes a destructive action easy to miss, which is the opposite of what it's for. Say "Delete"/"Remove" in words rather than a bare "×" glyph wherever there's room for a label. Row-action chips (including single, non-dense-list actions like "Delete log" on a report page) use `text-red-400 hover:text-red-300 border border-red-900/50 hover:border-red-700 px-2-3 py-1 rounded transition-colors`; full solid buttons (e.g. the confirm-modal Delete in `base.html`) use `bg-red-700 hover:bg-red-600 text-white font-medium rounded transition-colors`; the circular chip-remove "×" (only used where there's no room for a text label, e.g. removing a flagged-ability pill) uses `text-red-400 hover:text-red-300 hover:bg-red-950 rounded-full`.
  - **Play/media controls** (position-playback Play button): green (`bg-green-700 hover:bg-green-600 text-white`), so a "go" action doesn't visually blend into the same gray as every neutral secondary button next to it.

## Ajax form pattern

The admin UI avoids full page reloads. All mutating actions use a `data-fetch` attribute on the `<form>` element. A delegated event listener in `base.html` intercepts submit, POSTs via `fetch`, and swaps the `<main>` content from the response (following any 303 redirect transparently, and updating the URL bar/title to match via `history.replaceState`).

```html
<form method="post" action="/kills/sync" data-fetch>
  <button type="submit" data-loading="Syncing…">Sync from Blizzard</button>
</form>
```

- `data-fetch`: opt a form into the no-reload pattern.
- `data-loading="…"` on the submit button: text to show while the request is in flight.
- All of the form's controls (not just the submit button) are disabled for the duration of the request, and a `WeakSet` of in-flight forms ignores a resubmit attempt on a form that's already mid-request — guards against a rushed double-submit (e.g. clicking Import again before a slow request finishes) racing the same request twice against the backend. `FormData` is captured before disabling controls, since disabled fields are omitted from it.
- A form with `enctype="multipart/form-data"` (file upload) is sent as raw `FormData` with no explicit `Content-Type` header, so the browser sets the multipart boundary itself — `URLSearchParams` would flatten any file field to its filename string and drop the file contents. Non-multipart forms are still sent as `URLSearchParams`.

When adding new mutating actions to the web UI, always use `data-fetch`. Do not add full-page-reload forms.

On a page with client-side (hash-based) tabs like `/setup/`, route handlers don't need to (and shouldn't) put the tab's hash on their redirect target — `Response.url` always strips any URL fragment per the Fetch spec, so a `Location: /setup/#logs` header is invisible to the client regardless. The ajax handler in `base.html` instead reapplies the page's current `location.hash` onto the new URL itself (when the redirect lands back on the same pathname) before calling `history.replaceState`, so the active tab survives any mutating action on that page automatically.

The Class Cooldowns section of `/setup/` (Logs tab) is the one exception to the `data-fetch` full-`<main>`-swap pattern above, since a full swap there would reset the "browse casts by class" picker's in-progress state (open results, selected class) every time a card was added, edited, or deleted. Its forms skip `data-fetch` entirely and post to the same `/setup/tracked-abilities/*` endpoints with a `?fragment=1` query param instead: `bulk_create_tracked_abilities`/`update_tracked_ability`/`delete_tracked_ability` (`web/routers/setup.py`) check for it and, when present, return JSON (the affected ability's card HTML, rendered via the shared `setup/_tracked_ability_card.html` macro, or just `{"ok": true}` for a delete) instead of the normal redirect. Dedicated JS in `setup/index.html` (not the shared handler in `base.html`) patches just the affected card into or out of the Class Cooldowns grid. The consumables list uses the same two edit/delete endpoints but without `?fragment=1`, so it still gets the plain redirect/full-swap behavior — it has no picker state to protect. `setup/_tracked_ability_card.html`'s `render_card` macro is the single source of truth for a tracked-ability card's markup, called both from `index.html`'s normal page render and standalone from Python (`templates.get_template(...).module.render_card(...)`) when building a fragment response.

## Confirm dialogs

Never use the browser-native `confirm()` dialog. Use the shared modal in `base.html` instead:

```html
<form method="post" action="/some/delete" data-fetch>
  <button type="button"
    onclick="openConfirm('Delete this thing?', () => this.closest('form').requestSubmit())"
    class="...">Delete</button>
</form>
```

`openConfirm(message, onConfirm)` is a global function defined in `base.html`. The button must be `type="button"` so it doesn't submit the form directly. `requestSubmit()` is called inside the callback, which triggers the `data-fetch` handler as normal.

## Environment

See `.env.example` for all required vars. Key ones:

- `DISCORD_RAIDER_CATEGORY`: category name to scan for per-raider channels (default: `Feedbacks`)
- `BNET_OFFICER_MAX_RANK`: Blizzard ranks ≤ this are treated as officers (default: `2`)
- `BNET_CLIENT_ID` / `BNET_CLIENT_SECRET` / `BNET_REGION`: used by both bot and web for Blizzard API calls
- `SUPER_ADMIN_EMAIL`: single email address with super admin access; can manage officer emails via `/admin/`
- `DISCORD_APPLY_CHANNEL_ID`: channel ID where survey submissions are posted as an officer-visible embed
- `WARCRAFTLOGS_CLIENT_ID` / `WARCRAFTLOGS_CLIENT_SECRET`: WCL v2 API client-credentials, from https://www.warcraftlogs.com/api/clients/
- `WARCRAFTLOGS_GUILD_ID`: numeric guild ID from the guild's WCL page URL (`warcraftlogs.com/guild/id/<this>`)
- `WCL_INGESTION_ENABLED`: default `true`; set `false` to disable the raid-night poll so a local instance doesn't double up on live report ingestion against a live prod instance. The nightly `Boss.example_phases` cache (`bot/wcl_phases.py:sync_boss_example_phases()`) always runs regardless of this flag -- it's one cheap query per boss, not a live poll, and prod (where this flag is typically `false`) is the instance that actually needs the phase dropdowns populated in `/setup/`
- `WOWAUDIT_API_KEY`: wowaudit Public API key, from your team's Public API page on wowaudit.com (auth is a single team-scoped key, sent as a raw `Authorization` header value, no `Bearer` prefix)
