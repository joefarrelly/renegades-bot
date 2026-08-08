"""Reads/writes the single AppSetting row (see shared/models.py), creating it with every flag
defaulting on the first time it's needed. get_app_settings() is the only place this row should be
read or written directly. Lives under shared/ (not web/) since bot/cogs/sync_vault.py's
background sync loop also needs to stamp checks_synced_at, not just the web routes that gate
feature flags off it.
"""

import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from shared.models import AppSetting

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
    Doesn't commit -- see bot/cogs/sync_vault.py:run_checks_sync(), the only caller, which commits
    once all of it has run. Deliberately not called from inside sync_kills()/sync_mounts()/
    sync_vault() themselves, or from /admin/'s individual per-step "Sync ..." buttons -- the
    indicator is meant to reflect a full, successful kills+mounts+vault sync, not any one step on
    its own.
    """
    settings = await get_app_settings(session)
    settings.checks_synced_at = datetime.datetime.now(tz=datetime.timezone.utc)
