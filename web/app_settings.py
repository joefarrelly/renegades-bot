"""Reads/writes the single AppSetting row (see shared/models.py), creating it with every flag
defaulting on the first time it's needed. Shared by /admin/'s toggle route and any page that
gates a feature on one of these flags (currently just /logs/'s Import report form).
"""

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
