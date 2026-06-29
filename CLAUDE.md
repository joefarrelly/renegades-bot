# RenegadesBot

Discord bot + FastAPI admin UI for the Renegades WoW raiding guild.

## Architecture

Two services, one image (`Dockerfile`), shared Postgres via the `web` Docker network:

- **bot** — discord.py 2.x, slash commands, async SQLAlchemy
- **web** — FastAPI + Jinja2 + Tailwind CDN, Google OAuth (officers only)
- **shared/** — SQLAlchemy models and DB session used by both services

## Branch structure

- `dev` — active development; all feature branches target here
- `main` — production; triggers deploy on push to [renegades.wowapp.uk](https://renegades.wowapp.uk)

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

Migrations use plain Alembic — never autogenerate, always write by hand:
```bash
# create a migration
alembic revision -m "describe the change"

# apply
alembic upgrade head
```

`alembic upgrade head` runs automatically on web container startup.

## Model hierarchy

```
Expansion → Tier → Boss → Mount
                        → BossKill → BossKillAttendance
Raider → MountStatus (per raider/mount: wants, has)
```

- `Raider.bnet_rank` — Blizzard guild rank (0 = GM). Ranks ≤ `BNET_OFFICER_MAX_RANK` are officers.
- `Raider.discord_id` — nullable until linked via `/sync_roster` or `/link_raider`.
- `Raider.discord_id_locked` — if true, `/sync_roster` will not clear this raider's Discord link.
- `Tier.season` — e.g. "Season 1". Renamed from `patch`.
- `Mount.drops_per_kill` — default 3. `kills_needed = ceil(wanting / drops_per_kill)`.

## Adding a new cog

1. Create `bot/cogs/<name>.py` with a `setup(bot)` async function
2. Add `"bot.cogs.<name>"` to the `COGS` list in `bot/main.py`
3. `docker compose restart bot`

## Key commands

| Command | Who | What |
|---|---|---|
| `/sync_roster` | Officers | Pull Battle.net roster, re-link Discord accounts via Feedbacks channels |
| `/link_raider @user <name>` | Officers | Manually link a Discord user to a raider (locked — survives `/sync_roster`) |
| `/unlink_raider <name>` | Officers | Remove a manual Discord link and its lock |
| `/roster` | Officers | Show linked raiders |
| `/mount_poll <boss>` | Officers | Post mount want/pass poll after a kill |
| `/mount_status <boss>` | Anyone | Show mount want/have summary and kills needed |

## Web admin pages

- `/mounts/` — mount tracker (read-only, current tier only)
- `/roster/` — raid team (linked raiders by default); toggle to show all
- `/setup/` — CRUD for expansions → tiers → bosses → mounts (drill-down)

## Seeding raid data

```bash
# List available expansions from the Blizzard journal API
docker compose exec web python scripts/seed_raids.py

# Seed a specific expansion (bosses only; add mounts via /setup/)
docker compose exec web python scripts/seed_raids.py "Midnight"
```

After seeding, set `is_current` and `season` on the relevant expansion/tier via `/setup/`.

## Environment

See `.env.example` for all required vars. Key ones:

- `DISCORD_RAIDER_CATEGORY` — category name to scan for per-raider channels (default: `Feedbacks`)
- `BNET_OFFICER_MAX_RANK` — Blizzard ranks ≤ this are treated as officers (default: `2`)
- `ALLOWED_EMAILS` — comma-separated officer emails for web admin access
