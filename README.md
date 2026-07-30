# RenegadesBot

Discord bot + web admin for the Renegades WoW raiding guild.

## Features

**Bot (slash commands)**
- `/mount_poll <boss>`: post a mount want/pass poll after a kill
- `/mount_status <boss>`: show mount want/have summary and kills needed

**Web admin**: officer-only panel at [renegades.wowapp.uk](https://renegades.wowapp.uk), login via Google OAuth
- `/logs/`: Warcraft Logs pull review, ingested automatically during raid nights, or manually by pasting a report URL/code into the "Import report" field. Currently unreleased to other officers, super-admin only while in development. Summary tab (default on opening a pull): the first 6 deaths at a glance. Details tab: every death, defensive cooldown/consumable status, raid cooldown/potion usage, and hits on officer-flagged avoidable-damage abilities. Player tab: pick a raider to see their whole-fight ability-usage timeline. Positions tab: scrubbable/playable replay of every player and boss's position during an officer-defined moment of the pull (e.g. an intermission), optionally overlaid on an uploaded map image. Officers flag per-boss avoidable-damage abilities, heal-absorb debuffs, and position windows from each boss's edit page in `/settings/` (same super-admin-only gating); `/logs/<report>/latest` for a stable page to refresh mid-raid
- `/logs/bosses/<boss>/<difficulty>`: per-boss ability-usage consistency across every ingested pull on one zoomable timeline, tabbed between every raider overlaid (toggle by ability, grouped by collapsible cooldown-type sections with an "x of y selected" count, plus deaths and battle rez as their own toggleable sections) or one picked raider (auto-ticks just their own class's abilities), plus a per-raider/per-ability summary table (pulls attended, uses, median time, spread). The timeline supports click-and-drag panning and mouse-wheel zoom in addition to the zoom slider. Pasting an in-game cooldown-assignment note ("Edit assignments") shows a "Plan" row above the timeline with each assignment's converted time, filtered by the same ability toggles as the real usage below
- `/admin/`: super-admin only. Officer email management, "View As" to browse the site as any other officer (with a persistent "Exit simulation" banner) for verifying permission gating without a second Google account, and an experimental "Run Droptimizer now" button that drives a headless browser through Raidbots to sim every raider automatically and ingest the results into `/raid/`'s BIS tab (plus a single-raider test mode), and a matching pair of buttons that do the same for spec-reference sims, either for every profile in a season or a single profile to test. Every automated sim (real raider or spec-reference) pastes a generated SimC profile into Raidbots rather than looking a character up by name/realm — a real raider's profile is built from their currently-synced gear, race, level, and Sim Spec (set per-raider on `/raid/`'s Roster tab), with a matching talent preset required per class/spec (`/settings/`'s Loot tab); a raider missing any of that is skipped rather than simmed incorrectly. Once a run finishes, a "Retry N failed jobs" button re-submits just the jobs that failed rather than the whole run. A "SimC Export" tool pulls a character's gear from the armory and generates the same kind of SimC profile string by hand, for pasting into Raidbots directly
- `/raid/`: tabbed Upcoming Raids / Roster / BIS / Boss Loot page, with a single "Sync from wowaudit" button that refreshes both the Raids and Roster tabs in one request. Upcoming Raids pulls the next 2 upcoming raid nights from wowaudit, showing signups and a per-boss selection table; detailed view per raid is an in-game-style 4x5 raid frame per boss plus a bench list, reorderable per raid night, with a swap list showing who's in/out between each boss. Roster pulls the team's tracked characters from wowaudit, auto-deactivating anyone no longer tracked, and links each raider to Discord either automatically (detecting the single non-officer member with access to their Feedbacks channel) or via a manual Discord ID fallback. BIS is a best-in-slot loot council view built by pasting finished Raidbots Droptimizer report URLs (raid/M+/crafted, per-raider or a shared spec reference) — per raider, shows their currently-equipped gear (with a "Refresh Gear" button to force an immediate re-sync instead of waiting for the nightly one) against their own sim's top picks and a spec-reference sim's top picks (preferring one that matches the raider's own hero talent tree, with a warning if only a different-hero-tree reference is available), flagging real dps upgrades (color-coded) vs items within a negligible margin of what they already have. Boss Loot flips that view around: pick a raid tier and see, per boss (and, further down, per Mythic+ dungeon), which items are a real upgrade for at least one raider and exactly who still needs one — items nobody needs are hidden entirely, and each raider's row shows every option between the top pick and their own equipped gear, not just a fixed top few. Sections are collapsible (open by default)
- `/checks/`: tabbed Kills / Mounts page, with a single "Sync from Blizzard" button that refreshes both tabs in one request. Kills tab: mythic boss kill tracker by season. Mounts tab: standalone mount want/have tracker per raider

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

## Branch structure

- `dev`: active development; all feature branches target here
- `main`: production; triggers deploy on push

## Tech

- **Bot**: discord.py 2.x, async SQLAlchemy
- **Web**: FastAPI + Jinja2 + Tailwind CDN, Google OAuth
- **DB**: PostgreSQL, migrations via Alembic
- **Infra**: Docker, deployed to VPS via GitHub Actions
