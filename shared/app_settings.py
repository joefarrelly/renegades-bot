"""Reads/writes the single AppSetting row (see shared/models.py), creating it with every flag
defaulting on the first time it's needed. get_app_settings() is the only place this row should be
read or written directly. Lives under shared/ (not web/) since bot/cogs/sync_vault.py's
background sync loop also needs to stamp checks_synced_at, not just the web routes that gate
feature flags off it.
"""

import datetime

from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import AppSetting, Raider

APP_SETTINGS_ID = 1


async def get_app_settings(session: AsyncSession) -> AppSetting:
    settings = await session.get(AppSetting, APP_SETTINGS_ID)
    if settings is None:
        settings = AppSetting(id=APP_SETTINGS_ID)
        session.add(settings)
        await session.commit()
    return settings


async def touch_checks_synced_at(session: AsyncSession) -> None:
    """Stamps checks_synced_at with the current time, for /checks/'s "Last synced" indicator.
    Doesn't commit: see bot/cogs/sync_vault.py:run_checks_sync(), the only caller, which commits
    once all of it has run. Deliberately not called from inside sync_kills()/sync_mounts()/
    sync_vault() themselves, or from /admin/'s individual per-step "Sync ..." buttons: the
    indicator is meant to reflect a full, successful kills+mounts+vault sync, not any one step on
    its own.
    """
    settings = await get_app_settings(session)
    settings.checks_synced_at = datetime.datetime.now(tz=datetime.timezone.utc)


async def reset_vault_toggles_if_new_season(
    session: AsyncSession, season_id: int | None
) -> int:
    """Resets every raider's Raider.vault_mplus_done/vault_fully_done/vault_crests_done to False
    the first time this is called for a season different from the one they were last reset for
    (AppSetting.vault_toggles_reset_season_id). Called from bot/cogs/sync_vault.py:sync_vault()
    with each run's resolved current season id, so the reset happens automatically on the first
    vault sync of a new season rather than needing an officer to remember to clear these by hand.

    Returns the number of raiders actually reset (0 if season_id is None, or already matches what
    was last reset for). Doesn't commit: the caller commits alongside the rest of that sync pass.
    """
    if season_id is None:
        return 0
    settings = await get_app_settings(session)
    if settings.vault_toggles_reset_season_id == season_id:
        return 0
    result = await session.execute(
        update(Raider)
        .where(
            or_(
                Raider.vault_mplus_done.is_(True),
                Raider.vault_fully_done.is_(True),
                Raider.vault_crests_done.is_(True),
            )
        )
        .values(vault_mplus_done=False, vault_fully_done=False, vault_crests_done=False)
    )
    settings.vault_toggles_reset_season_id = season_id
    return result.rowcount
