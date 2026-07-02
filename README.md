# RenegadesBot

Discord bot + web admin for the Renegades WoW raiding guild.

## Features

**Bot (slash commands)**
- `/sync_roster`: pull Battle.net guild roster and auto-link Discord accounts
- `/roster`: show linked raiders
- `/mount_poll <boss>`: post a mount want/pass poll after a kill
- `/mount_status <boss>`: show mount want/have summary and kills needed

**Web admin**: officer-only panel at [renegades.wowapp.uk](https://renegades.wowapp.uk), login via Google OAuth
- `/logs/`: Warcraft Logs pull review — deaths, defensive cooldown/consumable status, and raid cooldown/potion usage per pull, ingested automatically during raid nights; `/logs/<report>/latest` for a stable page to refresh mid-raid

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
