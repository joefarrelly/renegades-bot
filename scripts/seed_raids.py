#!/usr/bin/env python3
"""
Seed raid data from the Blizzard Journal API.

Usage (from inside the web container):
    python scripts/seed_raids.py              # list available expansions
    python scripts/seed_raids.py "Midnight"   # seed a specific expansion

Creates Expansion, Tier (one per raid instance), and Boss records.
Mounts must be added via the web admin at /setup/.
Records are upserted by name so the script is safe to re-run.
"""

import asyncio
import os
import sys
from base64 import b64encode
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx
from dotenv import load_dotenv
from sqlalchemy import select

load_dotenv()

from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Boss, Expansion, Tier  # noqa: E402

_BNET_CLIENT_ID = os.environ["BNET_CLIENT_ID"]
_BNET_CLIENT_SECRET = os.environ["BNET_CLIENT_SECRET"]
_BNET_REGION = os.environ.get("BNET_REGION", "eu")


def _bnet_base(region: str) -> str:
    return f"https://{region}.api.blizzard.com"


def _namespace(region: str) -> str:
    return f"static-{region}"


async def _get_token(client: httpx.AsyncClient) -> str:
    credentials = b64encode(
        f"{_BNET_CLIENT_ID}:{_BNET_CLIENT_SECRET}".encode()
    ).decode()
    resp = await client.post(
        "https://oauth.battle.net/token",
        headers={"Authorization": f"Basic {credentials}"},
        data={"grant_type": "client_credentials"},
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


async def _get(client: httpx.AsyncClient, token: str, region: str, path: str) -> dict:
    resp = await client.get(
        f"{_bnet_base(region)}{path}",
        params={"namespace": _namespace(region), "locale": "en_US"},
        headers={"Authorization": f"Bearer {token}"},
    )
    resp.raise_for_status()
    return resp.json()


async def _fetch_expansions(
    client: httpx.AsyncClient, token: str, region: str
) -> list[dict]:
    data = await _get(client, token, region, "/data/wow/journal-expansion/index")
    return data.get("tiers", [])


async def _fetch_expansion(
    client: httpx.AsyncClient, token: str, region: str, exp_id: int
) -> dict:
    return await _get(client, token, region, f"/data/wow/journal-expansion/{exp_id}")


async def _fetch_instance(
    client: httpx.AsyncClient, token: str, region: str, instance_id: int
) -> dict:
    return await _get(
        client, token, region, f"/data/wow/journal-instance/{instance_id}"
    )


async def seed(expansion_name: str | None) -> None:
    region = _BNET_REGION

    async with httpx.AsyncClient(timeout=30) as client:
        print("Authenticating with Blizzard...")
        token = await _get_token(client)

        print("Fetching journal expansions...")
        expansions = await _fetch_expansions(client, token, region)

        if not expansions:
            print("No expansions returned from the journal API.")
            return

        if expansion_name is None:
            print("\nAvailable expansions:")
            for e in expansions:
                print(f"  [{e['id']}] {e['name']}")
            print("\nRe-run with an expansion name to seed it, e.g.:")
            print('  python scripts/seed_raids.py "The War Within"')
            return

        match = next(
            (e for e in expansions if e["name"].lower() == expansion_name.lower()), None
        )
        if match is None:
            print(f"Expansion '{expansion_name}' not found. Available expansions:")
            for e in expansions:
                print(f"  {e['name']}")
            return

        print(f"\nFetching '{match['name']}' (id={match['id']})...")
        exp_data = await _fetch_expansion(client, token, region, match["id"])

        if "--debug" in sys.argv:
            import json

            print("\nRaw expansion response:")
            print(json.dumps(exp_data, indent=2))
            return

        raid_instances = []
        for inst_ref in exp_data.get("raids", []):
            inst = await _fetch_instance(client, token, region, inst_ref["id"])
            raid_instances.append(inst)
            print(f"  Found raid: {inst.get('name')}")

        if not raid_instances:
            print("No raid instances found for this expansion.")
            return

    # Write to DB
    slug = match["name"].lower().replace(" ", "-").replace("'", "")
    async with AsyncSessionLocal() as session:
        # Upsert expansion
        expansion = await session.scalar(
            select(Expansion).where(Expansion.slug == slug)
        )
        if expansion is None:
            expansion = Expansion(name=match["name"], slug=slug, is_current=False)
            session.add(expansion)
            await session.flush()
            print(f"\nCreated expansion: {expansion.name}")
        else:
            print(f"\nExpansion already exists: {expansion.name}")

        for inst in raid_instances:
            inst_name = inst["name"]
            inst_slug = inst_name.lower().replace(" ", "-").replace("'", "")

            tier = await session.scalar(select(Tier).where(Tier.slug == inst_slug))
            if tier is None:
                tier = Tier(
                    expansion_id=expansion.id,
                    name=inst_name,
                    slug=inst_slug,
                    season="",
                    is_current=False,
                )
                session.add(tier)
                await session.flush()
                print(f"  Created tier: {tier.name}")
            else:
                print(f"  Tier already exists: {tier.name}")

            encounters = inst.get("encounters", [])
            for order, enc in enumerate(encounters, start=1):
                enc_name = enc["name"]
                boss = await session.scalar(
                    select(Boss).where(Boss.tier_id == tier.id, Boss.name == enc_name)
                )
                if boss is None:
                    boss = Boss(
                        tier_id=tier.id,
                        name=enc_name,
                        order=order,
                        is_final=(order == len(encounters)),
                    )
                    session.add(boss)
                    print(f"    Created boss: {boss.name} (order={order})")
                else:
                    print(f"    Boss already exists: {boss.name}")

        await session.commit()

    print("\nDone. Set is_current and add patch numbers via the web admin at /setup/")
    print("Then add mounts to each boss via /setup/ as well.")


if __name__ == "__main__":
    name = sys.argv[1] if len(sys.argv) > 1 else None
    asyncio.run(seed(name))
