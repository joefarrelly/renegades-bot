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
Mount (standalone, not linked to a boss)
Raider → MountStatus (per raider/mount: wants, has)
MountPoll (one row per active poll message; re-registered on restart; expires after 30 days)
SeasonSurvey (one row per end-of-tier survey response submitted via Discord)
BoeItem (per BoE drop: raider, armour type, slot, difficulty, sale lifecycle)
WarcraftLogsReport → Fight → FightRawEvents (raw WCL events; Fight.analysis is derived from this)
```

- `Raider.bnet_rank`: Blizzard guild rank (0 = GM). Ranks ≤ `BNET_OFFICER_MAX_RANK` are officers.
- `Raider.discord_id`: nullable until linked via `/sync_roster` or `/link_raider`. All tracking (kills, mounts) filters to linked raiders only (`discord_id IS NOT NULL`).
- `Raider.discord_id_locked`: if true, `/sync_roster` will not clear this raider's Discord link.
- `Raider.role`: `tank | healer | ranged | melee`. Defaults from class on first sync (via `shared/class_data.py`); never overwritten by subsequent syncs. Set per-raider in the web UI.
- `Tier.season`: e.g. "Season 1". Multiple tiers can share a season; kills page groups by season and defaults to the highest.
- `Tier.order`: controls display order within a season on the kills page.
- `Mount.drops_per_kill`: default 3. `kills_needed = ceil(wanting / drops_per_kill)`. Mounts are standalone and not tied to specific bosses.
- `Fight.analysis`: computed JSON (deaths with damage/buff timeline, raid cooldown usage, potion usage) derived from `FightRawEvents` via `bot/wcl_analysis.py:analyze_fight()`. Recompute locally after changing analysis logic with `scripts/reanalyze_fights.py` — no WCL API calls needed, since raw events are already stored.
- `FightRawEvents`: one row per `Fight`, holding ability-name-annotated raw WCL events (deaths, damage_taken, casts, buffs) plus `player_details` (gear/talents, fetched per-fight since loadouts can change between pulls).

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

## Web admin pages

- `/kills/`: mythic boss kill tracker by season; synced from Blizzard daily at 1am UTC; "Sync from Blizzard" button for on-demand sync
- `/mounts/`: standalone mount tracker; want/pass per raider; has_mount set by Blizzard sync only; "Sync from Blizzard" button checks character collections
- `/boes/`: BoE item tracker; log drops via `/boe_looted` Discord command; Mark Sold (enters gold amount, triggers Discord notification within 1 min); Mark Gold Traded; Delete
- `/roster/`: raid team (linked raiders by default); toggle to show all; inline role selector per raider; sidebar with composition, armor type, and tier token breakdowns; Unlink and Deactivate actions per row; Change Character transfers MountStatus rows to the new raider
- `/surveys/`: end-of-tier survey responses; tabbed view: Responses (table with expandable rows) and Planning (role breakdown, flexers, class/armor/token stats); Edit (class/role/off-specs only) and Delete per row
- `/setup/`: CRUD for expansions -> raids -> bosses, plus standalone mounts; "Import from Blizzard" button fetches expansions/raids from the journal API
- `/logs/`: Warcraft Logs pull review; list of ingested reports (title, zone, owner, date) -> pulls within a report -> per-pull death/cooldown breakdown (first 10 deaths get full detail: chronological damage+buff timeline, unused cooldowns, active defensive buffs at death). No manual trigger; ingestion is fully automatic (see below). Delete (entire report, cascades to its pulls) is restricted to the super admin

## Seeding raid data

Preferred: use the **Import from Blizzard** button in `/setup/`. Select an expansion, pick raids, set the season, and import.

CLI fallback:
```bash
docker compose exec web python scripts/seed_raids.py "Midnight"
```

After importing, set `order` on each tier via `/setup/` to control display order on the kills page.

## Warcraft Logs integration

`bot/cogs/logs.py` polls WCL for new reports every 30s, but **only during raid windows**
(Mon early-season/Wed/Thu 19:00-23:30 UK time + 1hr buffer — edit `RAID_DAYS`/`RAID_START`/
`RAID_END` in that file by hand when the schedule changes). Ingestion is incremental: a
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

Raw WCL events (deaths, damage taken, casts, buffs, per-fight gear/talents) are stored in
`FightRawEvents` separately from the computed `Fight.analysis`. This means analysis logic
(`bot/wcl_analysis.py`, `bot/wcl_cooldowns.py`) can be changed and reapplied to already-ingested
fights with `python scripts/reanalyze_fights.py` — no WCL API calls, safe to run anytime.

`bot/wcl_client.py` is the only place that talks to the WCL v2 GraphQL API (OAuth
client-credentials flow). Key constraints learned from the live API, not obvious from the docs:
- Events must be fetched once per report per dataType (not per fight) and grouped locally by
  the `fight` field each event carries — per-fight queries multiply overhead for no benefit.
- The `Buffs` dataType is enormous unfiltered (1M+ events/report) — always pass
  `filterExpression` (WCL query-string syntax) to scope it.
- WCL archives reports after some retention window; archived reports are only accessible via
  the subscriber `/user` API (different OAuth flow), which we don't have. `_ingest_report_data`
  catches `ReportArchivedError` and skips them.

One-off backfill (last 4 weeks only, older reports are likely archived):
```bash
docker compose exec bot python scripts/backfill_wcl_reports.py
```

One-off refresh of `title`/`zone_name`/`owner_name` (and the stale-fight/pull_number cleanup
above) for already-ingested reports, without re-fetching event data:
```bash
docker compose exec bot python scripts/backfill_report_metadata.py
```

## Ajax form pattern

The admin UI avoids full page reloads. All mutating actions use a `data-fetch` attribute on the `<form>` element. A delegated event listener in `base.html` intercepts submit, POSTs via `fetch`, and swaps the `<main>` content from the response (following any 303 redirect transparently).

```html
<form method="post" action="/kills/sync" data-fetch>
  <button type="submit" data-loading="Syncing…">Sync from Blizzard</button>
</form>
```

- `data-fetch`: opt a form into the no-reload pattern.
- `data-loading="…"` on the submit button: text to show while the request is in flight; button is disabled during the request.

When adding new mutating actions to the web UI, always use `data-fetch`. Do not add full-page-reload forms.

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
