# RenegadesBot

Discord bot + web admin for the Renegades WoW raiding guild. Web admin: officer-only panel at
[renegades.wowapp.uk](https://renegades.wowapp.uk), login via Google OAuth. The one public page is `/vault/`, a
raider vault and gear accountability board. See `CLAUDE.md` for architecture and feature details.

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
- **Web**: FastAPI + Jinja2 + Tailwind (compiled via `scripts/build_css.sh`), Google OAuth
- **DB**: PostgreSQL, migrations via Alembic
- **Infra**: Docker, deployed to VPS via GitHub Actions
