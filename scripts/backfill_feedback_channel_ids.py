#!/usr/bin/env python3
"""
One-off backfill of Raider.feedback_channel_id for raiders linked before that column existed.

Usage (from inside the web container):
    python scripts/backfill_feedback_channel_ids.py

Tries two ways to find each already-linked raider's Feedbacks channel, in order:
1. Name match: a channel named exactly (ascii-lowercased) after character_name, the lookup
   bot/cogs/boes.py and bot/cogs/vault_reminders.py used to do live on every notification
   before this column was added.
2. Membership match: the one Feedbacks channel (if exactly one) whose member permission
   overwrites include the raider's already-linked discord_id -- covers a channel named after
   an alt/nickname, since the raider's own Discord account is unambiguous even when the
   channel name isn't.

A raider matching neither (no channel access, or access to more than one Feedbacks channel)
is left alone and printed below; fix those by hand via /raid/'s Roster tab.
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402
from sqlalchemy import select  # noqa: E402

from shared.database import AsyncSessionLocal  # noqa: E402
from shared.models import Raider  # noqa: E402
from web.discord_client import (  # noqa: E402
    MEMBER_OVERWRITE_TYPE,
    VIEW_CHANNEL,
    _ascii_lower,
    _feedback_channels,
)


def _channels_visible_to(discord_id: str, channels: list[dict]) -> list[dict]:
    return [
        c
        for c in channels
        if any(
            o["type"] == MEMBER_OVERWRITE_TYPE
            and o["id"] == discord_id
            and int(o["allow"]) & VIEW_CHANNEL
            for o in c.get("permission_overwrites", [])
        )
    ]


async def backfill() -> None:
    async with httpx.AsyncClient(timeout=15) as client:
        channels = await _feedback_channels(client)
    if channels is None:
        print("No Feedbacks category found.", flush=True)
        return
    channel_by_name = {_ascii_lower(c["name"]): c for c in channels}

    async with AsyncSessionLocal() as session:
        raiders = list(
            await session.scalars(
                select(Raider).where(
                    Raider.discord_id.is_not(None),
                    Raider.feedback_channel_id.is_(None),
                )
            )
        )
        if not raiders:
            print("Nothing to backfill.", flush=True)
            return

        matched = 0
        for raider in raiders:
            channel = channel_by_name.get(_ascii_lower(raider.character_name))
            if channel is None:
                visible = _channels_visible_to(raider.discord_id, channels)
                if len(visible) == 1:
                    channel = visible[0]
                elif len(visible) > 1:
                    names = ", ".join(c["name"] for c in visible)
                    print(
                        f"  {raider.character_name} has access to {len(visible)} channels"
                        f" ({names}), skipping",
                        flush=True,
                    )
                    continue
            if channel is None:
                print(f"  no channel match for {raider.character_name}", flush=True)
                continue
            raider.feedback_channel_id = channel["id"]
            matched += 1
        await session.commit()

    print(f"Backfilled {matched}/{len(raiders)} raider(s).", flush=True)


if __name__ == "__main__":
    asyncio.run(backfill())
