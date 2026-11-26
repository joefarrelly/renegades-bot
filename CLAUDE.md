# RenegadesBot

Discord bot + FastAPI admin UI for the Renegades WoW raiding guild.

## Architecture

Two services, one image (`Dockerfile`), shared Postgres via the `web` Docker network:

- **bot**: discord.py 2.x, slash commands, async SQLAlchemy
- **web**: FastAPI + Jinja2 + Tailwind (compiled), Google OAuth (officers only)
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

Tailwind is compiled to `web/static/css/app.css` (committed), not the runtime CDN. After
changing Tailwind classes in any template, run `bash scripts/build_css.sh`; CI fails if the
committed `app.css` is stale.

## Testing

`tests/` mirrors `shared`/`bot`/`web` package structure. Tests run against the real dev Postgres
(`tests/conftest.py`'s `session` fixture), each wrapped in a transaction rolled back afterward, so
they never leave data behind:
```bash
docker compose exec web python -m pytest
```
Run with `python -m pytest`, not bare `pytest` — only `python -m` puts `/app` on `sys.path` the
way the container needs.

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
SurveyQuestion (officer-editable custom text question on the survey's Discord form; answers snapshot the label onto SeasonSurvey.answers)
BoeItem (per BoE drop: raider, armour type, slot, difficulty, sale lifecycle, player/guild cut payout tracking, officer-only freetext notes)
WarcraftLogsReport → Fight → FightRawEvents (raw WCL events; Fight.analysis is derived from this)
Fight → FightAbilityUsage (lean, precomputed ability-usage timing for the boss consistency view)
TalentNode (Blizzard talent tree node id -> ability name; refreshed weekly)
TrackedAbility (per-class defensive/external/raid cooldown, or universal healthstone/healing/combat potion; officer-managed)
AbilityCooldownExport (name -> cooldown_seconds from the most recent addon export; independent of TrackedAbility)
WowAuditRaid (one row per upcoming raid night pulled from wowaudit; signups/encounters/boss_order)
AbilityDisplayName (per-boss spellID -> officer-given human-readable name; shown everywhere that ability appears on /logs/'s pull page, officer-managed)
RequiredBuffGroup (label + spell IDs checked by /logs/'s Buffs tab; officer-managed)
RequiredEnchant (per slot, rank 2 + rank 1 enchant IDs checked by /logs/'s Buffs tab; officer-managed)
DroptimizerSimRun (one row per /admin/ Droptimizer-automation run, all-raiders or single-raider test; progress/status, experimental)
DroptimizerJobGearSnapshot (per raider+DroptimizerJob.key, last confirmed-simmed gear signature; lets an unchanged raider's job be skipped)
DroptimizerConsumableOption (officer-added flask/food/potion value pool; picked by presets below)
DroptimizerConsumablePreset (per class+spec flask/food/potion override for automated Droptimizer runs)
SimcTalentPreset (per class+spec SimC talent loadout string, used by the automated Droptimizer sims)
DroptimizerCraftedStatsPreset (per class+spec override for Raidbots' crafted-gear "Preferred Stats" dropdown and QE Live's "Secondaries" dropdown, used by the automated profession-item Droptimizer sims and QE Live Upgrade Finder runs)
QeUpgradeFinderSim (one row per healer raider, overwritten on each ingest except Mythic/Heroic raid items, which coexist via a per-item difficulty tag: questionablyepic.com/live Upgrade Finder result, % HPS gain per item, experimental)
QeUpgradeFinderRun (one row per /admin/ QE Live-automation run, all-healers or single-raider test; progress/status, experimental)
QeGearSnapshot (per raider, last confirmed-run gear signature; lets an unchanged healer's run be skipped)
WowauditWishlistUpload (per raider, last Heroic/Mythic report_ids /admin/'s wowaudit upload pushed; lets a raider's own more-recent upload be preserved)
WowauditUploadRun (one row per /admin/ wowaudit upload run, manual or scheduled; per-raider uploaded/preserved/failed/skipped detail, experimental)
WeeklyVault (one row per raider/week: Great Vault Raid+M+ progress (M+ row includes both keystone runs and Heroic/Normal/Mythic-0 dungeon clears, ranked below any keystone), reconstructed/snapshotted from Blizzard since no vault endpoint exists; M+ keystone runs are additionally merged with raider.io's data, see WeeklyVault docstring; also lifetime Hero/Myth Mistcrest totals from Blizzard statistics)
RaiderGearSnapshot (one row per raider/day: equipped item level, upserted each gear sync for a gearing-trend graph)
Quiz → QuizQuestion → QuizAnswer (live Discord quiz run from /quiz/: multiple choice or officer-marked free text; one answer per Discord user per question)
```

- `Raider`: one character on the tracked roster; upserted from wowaudit by `character_name`.
- `Tier` / `Boss`: raid instance and encounter, both officer-ordered by drag-to-reorder in `/settings/`.
- `Mount`: standalone tracked mount, not tied to any boss.
- `Fight` / `FightRawEvents` / `FightAbilityUsage`: one pull, its stored raw WCL events, and its lean precomputed ability-usage timeline.
- `TrackedAbility`: officer-managed cooldown/consumable definition, matched against WCL casts by name.
- `AbilityCooldownExport`: spellID -> cooldown, from the addon export and Blizzard's talent data.
- `BossFlaggedAbility`: officer-flagged avoidable-damage ability or heal-absorb debuff on a boss.
- `BossAssignmentNote`: officer-pasted in-game cooldown-assignment note per boss+difficulty.
- `AbilityDisplayName`: officer-given readable name for a spell on one boss.
- `BossMapImage` / `BossPositionWindow` / `FightPositionCapture`: background image, officer-defined pull moment, and cached position samples for position playback.
- `RequiredBuffGroup`: officer-configured buff requirement checked by `/logs/`'s Buffs tab.
- `RequiredEnchant`: officer-configured per-slot enchant requirement checked by `/logs/`'s Buffs tab.
- `WowAuditRaid`: one upcoming raid night pulled from wowaudit, with an officer boss-order override.
- `WowauditWishlistUpload` / `WowauditUploadRun`: last-pushed report ids per raider, and per-run per-raider upload detail (uploaded/preserved/failed/skipped + why).
- `DroptimizerSim` / `QeUpgradeFinderSim`: ingested Raidbots (DPS) and QE Live (healer) upgrade reports.
- `DroptimizerSimRun` / `QeUpgradeFinderRun`: progress/status of one automation run.
- `DroptimizerJobGearSnapshot` / `QeGearSnapshot`: last confirmed-simmed gear signature, to skip unchanged raiders.
- `DroptimizerConsumableOption` / `DroptimizerConsumablePreset` / `SimcTalentPreset` / `DroptimizerCraftedStatsPreset`: per-class+spec inputs for the automated sims.
- `RaiderCurrentGear` / `RaiderGearSnapshot`: today's equipped gear (synced every 2 hours), and a daily item-level history row.
- `WeeklyVault`: per raider/week Great Vault progress, reconstructed from Blizzard activity data.

Full rationale for every model (nullability reasons, upsert keys, cross-references, confirmed-via-live-API
gotchas) lives in the class docstrings in `shared/models.py`. Keep it there, not here.

## Adding a new cog

1. Create `bot/cogs/<name>.py` with a `setup(bot)` async function
2. Add `"bot.cogs.<name>"` to the `COGS` list in `bot/main.py`
3. `docker compose restart bot`

## Officer check

Slash commands restricted to officers use `@is_officer()` from `bot/checks.py`, which checks `DISCORD_OFFICER_ROLE_IDS`. Falls back to `manage_guild` permission if no role IDs are configured.

## Key commands

| Command | Who | What |
|---|---|---|
| `/mount_poll <mount>` | Officers | Post persistent mount want/pass poll (30-day expiry; survives bot restarts) |
| `/post_season_survey` | Officers | Post end-of-tier survey embed; raiders click to fill in a 2-step class/role/feedback form |
| `/summary <message_id> [dm_to] [public]` | Officers | Groq-summarised catch-up of this channel from a given message to now; ephemeral by default, optional DM to a member or public post (needs `GROQ_API_KEY` + Message Content intent) |

## Web admin pages

- `/checks/`: any officer. Kills, Mounts, Vault and Gear progress trackers. No sync button; syncs run on a schedule.
- `/vault/`: public, no login. Raider accountability board plus a two-week copy of `/checks/`' Vault table, linked from the Tuesday vault reminder.
- `/boes/`: any officer. BoE sale/payout lifecycle for drops logged from Discord via `/boe_looted`.
- `/raid/`: any officer. Upcoming Raids, Roster, BIS and Boss Loot: wowaudit sync, Discord linking, and the Droptimizer/QE-Live-backed loot council view. Plus an NSRT tab, visible/reachable only to the real (non-impersonated) super admin: v1/groundwork only (boss+difficulty picker), no note builder yet.
- `/surveys/`: any officer. End-of-tier survey responses, a Planning tab, and a Questions tab editing the posted embed text and custom questions.
- `/settings/`: any officer. Raid Setup, Mounts, Logs, Loot and Vault configuration, plus the per-boss edit page (flagged abilities, map images, position windows, and a read-only Custom Logic section listing that boss's hardcoded mechanics from `bot.wcl_analysis.custom_boss_logic`).
- `/logs/`: any officer, except report import/delete which are super-admin. Warcraft Logs pull review, the per-boss ability-usage consistency view at `/logs/bosses/`, and a per-boss+difficulty mechanics summary aggregated across a whole report's pulls at `/logs/<report_id>/summary`.
- `/quiz/`: super admin plus `QUIZ_ADMIN_EMAILS` (who must also be officers to log in). Build a quiz (multiple choice and/or free text marked 0-5) and host it live in Discord: web posts/edits the messages over REST, `bot/cogs/quiz.py` records the button answers.
- `/admin/`: super-admin only (checked against the real identity, not an impersonation), hash-based tabs (General / Droptimizer / QE Live / wowaudit Upload, same pattern as `/settings/`). Officer emails, View As, feature toggles, manual sync buttons, the Droptimizer/QE Live automation runs, and a wowaudit wishlist upload button with a per-raider log (`WowauditUploadRun`) of what was uploaded, preserved, failed, or skipped and why.

Each page's detailed behavior, route-level rationale and UI gotchas live in the module docstring of
its router in `web/routers/`. Keep new detail there, not here.

## Seeding raid data

Add expansions, seasons, and raids manually in `/settings/`'s Raid Setup tab (each level has its
own "Add ..." form). Raid/boss creation is manual only — there is no Blizzard-import path, so a
new raid can be added ahead of Blizzard's own journal API being updated for it.

After adding raids, drag to reorder tiers in `/settings/` to control display order on the kills page.

Each new season, also run `python scripts/refresh_upgrade_bonuses.py` and commit the regenerated
`shared/upgrade_bonuses.json`, or `/checks/`' upgrades-left/non-Myth counts won't recognise new items.

## Warcraft Logs integration

`bot/cogs/logs.py` polls WCL for new reports, but **only during raid windows**
(Mon early-season/Wed/Thu 19:00-23:00 UK time + 1hr buffer — edit `RAID_DAYS`/`RAID_START`/
`RAID_END` in that file by hand when the schedule changes). Within a raid window the poll
interval adapts (`PRE_LIVE_POLL_INTERVAL`/`LIVE_POLL_INTERVAL`/`POST_PULL_QUIET_INTERVAL`) to cut
down on WCL API points spent on ticks unlikely to find anything new.

The poll is short-circuited by the `WCL_INGESTION_ENABLED` env var (default `true`) — set to
`false` on whichever instance (usually local, while prod is live) shouldn't be hitting the WCL
API, so a local dev bot and the prod bot never double up polling/ingesting the same guild's
reports. The nightly `sync_boss_example_phases` call in `bot/cogs/sync_kills.py` is deliberately
not gated by this flag.

Ingestion is incremental and idempotent: every poll re-checks the fight list and only fetches
newly-finished pulls. Raw WCL events are stored in `FightRawEvents` separately from the computed
`Fight.analysis`, so analysis logic can be changed and reapplied to already-ingested fights with
`python scripts/reanalyze_fights.py` — no WCL API calls, safe to run anytime.

Whole-table backfill scripts batch in chunks (`BATCH_SIZE`), and reanalyze goes one fight per
session, rather than loading everything into one session: the VPS has ~3.7GiB RAM plus a
swapfile at `/swapfile`, and a single heavy pull's raw JSON parses to several hundred MB.

Implementation rationale lives in code, not here:
- WCL API quirks and query constraints (event batching, `Buffs`/`Healing` volume, `hostilityType`,
  actor `type` vs `subType`, `includeResources`, archived reports, no map imagery): module
  docstring of `bot/wcl_client.py`.
- Poll/ingestion behavior (metadata re-check, filler reclassification and `pull_number`
  renumbering, loop exception safety, talent-gating): module docstring of `bot/cogs/logs.py`.
- Position capture and coordinate calibration: module docstring of `bot/wcl_positions.py`.

One-off backfill (last 4 weeks only, older reports are likely archived):
```bash
docker compose exec bot python scripts/backfill_wcl_reports.py
```

One-off refresh of `title`/`zone_name`/`owner_name` (and the stale-fight/`pull_number` cleanup
described in `bot/cogs/logs.py`) for already-ingested reports, without re-fetching event data:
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

One-off recompute of `FightRawEvents.damage_ability_names` using each report's live actor
types, so a boss-owned Pet-typed actor casting a possessed player's own spec abilities (e.g.
The Coiled Altar's Mind Control) isn't mistaken for a roster player and left uncaught by the
script above — re-fetches only cheap actor-list metadata, no event data:
```bash
docker compose exec bot python scripts/backfill_ability_name_actor_types.py
```

One-off backfill of `FightPositionCapture` for pulls ingested before position capture moved into
ingestion — scoped to one report at a time (defaults to the most recently ingested) rather than
the whole history, so real WCL point cost can be checked on a small batch first:
```bash
docker compose exec bot python scripts/backfill_position_captures.py
```

One-off backfill of `FightRawEvents.corrosive_spit_casts` (Twin Fangs' Eternal Venom violations
section) for pulls ingested before that column existed:
```bash
docker compose exec bot python scripts/backfill_corrosive_spit_casts.py
```

One-off backfill of `FightRawEvents.boss_casts`/`boss_cast_ability_names` (the consistency page's
"Boss casts & timers" group) for the current season only — unlike the scripts above this has a
real WCL API cost (~20 points/report), and older reports are outside WCL's archive window anyway:
```bash
docker compose exec bot python scripts/backfill_boss_casts.py
```

One-off backfill of `FightRawEvents.interrupts` (boss-agnostic; The Coiled Altar's "Wail of Terror
interrupts" Mechanics-tab group is the first consumer) for the current season only, same real WCL
API cost as the boss casts backfill above:
```bash
docker compose exec bot python scripts/backfill_interrupts.py
```

One-off backfill of Entombed Sentinels' Vitriolic Stasis self-buff events onto
`FightRawEvents.boss_casts` (the Mark violations Mechanics-tab group's post-intermission grace
anchor), merged into the existing list rather than overwriting it — cheap, name-filtered fetch
even for non-Entombed reports:
```bash
docker compose exec bot python scripts/backfill_entombed_vitriolic_stasis.py
```

One-off backfill of `FightRawEvents.broodling_position_events` (Mythic Twin Fangs' "Broodling
interrupts" Mechanics-tab group) for pulls with a stored Rouse the Brood cast, real WCL API cost
(~5 points per Broodling wave):
```bash
docker compose exec bot python scripts/backfill_broodling_positions.py
```

One-off backfill of `FightRawEvents.coiled_altar_ghost_spawns` (Mythic Coiled Altar ghost-collision
"likely mover"), only for reports with a Mythic Coiled Altar pull, one small WCL query each:
```bash
docker compose exec bot python scripts/backfill_coiled_altar_ghost_spawns.py
```

## UI conventions

- Any WoW ability/spell/item shown in the admin UI must include its icon (`https://wow.zamimg.com/images/wow/icons/small/{{ icon }}`) and a Wowhead link (`https://www.wowhead.com/spell={{ ability_id }}`) when those fields are available, falling back to plain text otherwise. This is the pattern already used for defensive cooldown status in `/logs/<report_id>` and applies to any future ability/item listing. Wowhead's tooltip widget (`https://wow.zamimg.com/widgets/power.js`, loaded once site-wide in `base.html` with `colorLinks`/`iconizeLinks`/`renameLinks` disabled since we render our own icon/text) auto-attaches a hover tooltip to any `<a href="https://www.wowhead.com/spell=...">` on the page, including ones inserted dynamically by JS after page load (confirmed working in `settings/boss_form.html`'s and `settings/index.html`'s search-as-you-type result lists): no manual refresh/re-scan call needed. When a search/browse result is meant to be clicked to *select* rather than navigate (e.g. filling a name field), keep it as a real `<a href="...wowhead.com/spell=...">` for the tooltip and either `e.preventDefault()` the click (single-select flows) or `e.stopPropagation()` it off the parent `<label>` (multi-select checkbox flows) rather than swapping it for a `<button>`/`<span>`, which would lose the tooltip.
- No em dashes (`&mdash;`/`—`) in raid cooldown usage or potion usage listings, or in any new UI copy. Use plain punctuation (colon, period, or just a space) instead.
- Against the `bg-gray-950` page background, use `text-gray-400` (not `text-gray-500`/`text-gray-600`) for secondary/muted text — those darker shades fall below ~4.5:1 contrast and are hard to read. `text-gray-600` is still fine for genuinely low-emphasis elements (decorative icons, disabled state).
- Back navigation to a parent page uses the breadcrumb pattern app-wide (`settings/boss_form.html` is the original), not a plain `&larr; Back` text link: `<div class="flex items-center gap-2 mb-6 text-sm">`, each ancestor an `<a class="text-gray-400 hover:text-white">` followed by `<span class="text-gray-600">›</span>`, ending in the current page as `<span class="text-white font-semibold text-base">`. Used in `/logs/`'s report (`Logs › {report}`), pull (`Logs › {report} › {boss}`), bosses (`Logs › Bosses`), and boss-consistency (`Logs › Bosses › {boss}`) pages.
- Every clickable action (not plain page-to-page navigation like "Raids →"/"Bosses →" breadcrumbs) needs visible chrome — a border and/or background — at rest, not just a color change on hover. Bare colored text with no border/background reads as a label, not a button, and is easy to miss entirely; this applies even to actions tucked into a dense table row. Buttons follow one color convention app-wide, so a given action always looks the same regardless of which page it's on:
  - **Primary** (Save/Add/Submit/Import): `bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium px-4 py-1.5 rounded transition-colors`.
  - **Secondary** (Edit/Search/Sync/Duplicate/Browse — a real but non-destructive action): `bg-gray-700 hover:bg-gray-600 text-gray-200 text-sm px-4 py-1.5 rounded border border-gray-600 transition-colors`; a smaller row-action variant drops the background and keeps just the border — `text-gray-300 hover:text-white border border-gray-700 hover:border-gray-500 px-2-3 py-1 rounded transition-colors`.
  - **Cancel** (discard/close without saving): a bordered, transparent-fill button so it's clearly a button and not just a stray label, but kept neutral — `text-gray-300 hover:text-white border border-gray-700 hover:border-gray-500 px-4 py-1.5 rounded transition-colors`. Deliberately not red: red is reserved exclusively for destructive actions, so it always means "this deletes/destroys something" with no exceptions to second-guess.
  - **Destructive** (Delete/Remove/Unlink/Deactivate/Recalibrate/the chip "×" remover): red at rest, not just on hover — a muted-gray-until-hover treatment makes a destructive action easy to miss, which is the opposite of what it's for. Say "Delete"/"Remove" in words rather than a bare "×" glyph wherever there's room for a label. Row-action chips (including single, non-dense-list actions like "Delete log" on a report page) use `text-red-400 hover:text-red-300 border border-red-900/50 hover:border-red-700 px-2-3 py-1 rounded transition-colors`; full solid buttons (e.g. the confirm-modal Delete in `base.html`) use `bg-red-700 hover:bg-red-600 text-white font-medium rounded transition-colors`; the circular chip-remove "×" (only used where there's no room for a text label, e.g. removing a flagged-ability pill) uses `text-red-400 hover:text-red-300 hover:bg-red-950 rounded-full`.
  - **Play/media controls** (position-playback Play button): green (`bg-green-700 hover:bg-green-600 text-white`), so a "go" action doesn't visually blend into the same gray as every neutral secondary button next to it.

## Ajax form pattern

The admin UI avoids full page reloads and never stuffs one-off UI state into a navigable URL's query string (that's reserved for real, bookmarkable GET state like `?season=`). One delegated `submit` listener in `base.html` drives three patterns:

**1. Full-page swap** (default) — `data-fetch` on the `<form>`. POSTs via `fetch`, follows a 303 redirect, swaps `<main>` from the response, updates the URL/title via `history.replaceState`. `data-loading="…"` sets the submit button's in-flight text; all controls are disabled for the duration (`FormData` is captured first, since disabled fields are dropped from it); a `WeakSet` blocks a double-submit on the same form. `data-lock-group="<name>"` additionally disables every *other* form sharing that name while this one is in flight — for forms easy to confuse mid-action across rows (roster Discord-link forms). Hash-based tabs (`/settings/`) survive a redirect via `location.hash` reapplied client-side, since `Response.url` strips URL fragments.

**2. Fragment swap** — add `data-fragment-target="#id"`, for patching one element instead of the whole page (protects other in-progress client state on the page). Sends `fragment=1` in the body; server returns JSON instead of a redirect: `{"html": "..."}` replaces the target (parsed via a `<template>`, not a `<div>` — a `<div>`'s `innerHTML` mishandles table-context markup like `<td>`), `{"removed": true}` removes it, both can carry `"toast"`/`"toast_type"`. `"extra_fragments": {"#other-id": "<html>", ...}` patches additional elements in the same response, for state split across more than one element (see `raid.py:_discord_cell_fragment`). `data-open-group="<name>"` + `data-close-url="..."` marks an exclusive panel (only one open at a time, e.g. the roster Discord picker) — opening one auto-closes any other in the same group via a direct fetch to its close URL. Every fragment renders from the same Jinja macro the page's full render uses (`templates.get_template(...).module.render_x(...)`), never hand-built in JS. `bulk_create_tracked_abilities` is the one exception (creates cards across multiple sections at once, doesn't fit a single target) — stays plain JSON with its own `MutationObserver`-based JS in `settings/index.html`.

**3. Client-owned UI** — no server round trip, for state with no server data behind it (`openConfirm()`, see below).

When adding new mutating actions to the web UI, always use one of these three. Do not add full-page-reload forms, and do not encode transient UI state into a redirect's query string.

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

- `DISCORD_RAIDER_CATEGORY`: category name to scan for per-raider channels (default: `Feedbacks`), used by both bot and web (`/raid/`'s "Link via feedback channel")
- `DISCORD_TOKEN` / `DISCORD_GUILD_ID` / `DISCORD_OFFICER_ROLE_IDS`: used by both bot and web: web calls Discord's REST API directly (`web/discord_client.py`) for feedback-channel Discord linking, with no gateway connection of its own
- `BNET_CLIENT_ID` / `BNET_CLIENT_SECRET` / `BNET_REGION`: used by both bot and web for Blizzard API calls
- `SUPER_ADMIN_EMAIL`: single email address with super admin access; can manage officer emails via `/admin/`
- `QUIZ_ADMIN_EMAILS`: comma-separated officer emails who can also use `/quiz/`
- `DISCORD_APPLY_CHANNEL_ID`: channel ID where survey submissions are posted as an officer-visible embed
- `DISCORD_BOE_FALLBACK_CHANNEL_ID`: fallback channel for BoE notifications when the looting raider has no personal Feedbacks channel (the raider is `@mentioned` instead); also always used for the guild-cut-deposited notification regardless of whether the raider has a channel
- `DISCORD_BOE_OUTSTANDING_REMINDER_USER_ID`: Discord user ID DM'd nightly at 19:30 UK with any sold BoEs still owing a player payout or guild bank deposit (`bot/cogs/boes.py`'s `outstanding_loop`)
- `WARCRAFTLOGS_CLIENT_ID` / `WARCRAFTLOGS_CLIENT_SECRET`: WCL v2 API client-credentials, from https://www.warcraftlogs.com/api/clients/
- `WARCRAFTLOGS_GUILD_ID`: numeric guild ID from the guild's WCL page URL (`warcraftlogs.com/guild/id/<this>`)
- `WCL_INGESTION_ENABLED`: default `true`; set `false` to disable the raid-night poll so a local instance doesn't double up on live report ingestion against a live prod instance. The nightly `Boss.example_phases` cache (`bot/wcl_phases.py:sync_boss_example_phases()`) always runs regardless of this flag: it's one cheap query per boss, not a live poll, and prod (where this flag is typically `false`) is the instance that actually needs the phase dropdowns populated in `/settings/`
- `WOWAUDIT_API_KEY`: wowaudit Public API key, from your team's Public API page on wowaudit.com (auth is a single team-scoped key, sent as a raw `Authorization` header value, no `Bearer` prefix)
- `GROQ_API_KEY`: Groq free-tier key (https://console.groq.com/keys) for `/summary`'s channel catch-up; blank disables the command. Free-tier size/rate handling lives in `bot/groq_client.py`'s docstring
- `DROPTIMIZER_AUTOMATION_ENABLED`: default `true`; experimental kill switch for `/admin/`'s "Run Droptimizer now" button (see the `/admin/` section above) — set `false` to hide the button and 404 the endpoint without removing the feature's code. Also checked by the scheduled cog (`bot/cogs/sync_droptimizer_sims.py`), so setting this `false` disables both the manual button and the Monday/Wednesday/Thursday 5am UTC automatic run.
