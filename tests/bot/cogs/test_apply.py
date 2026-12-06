from unittest.mock import MagicMock

from bot.cogs.apply import SurveyStep1View


def _dispatch_keys(view: SurveyStep1View) -> set[tuple[int, str]]:
    return {(item.type.value, item.custom_id) for item in view.children}


async def test_concurrent_step1_views_do_not_share_dispatch_keys() -> None:
    """Two raiders filling in the survey at once must each get their own dropdowns.

    discord.py stores these ephemeral views under message_id=None keyed by (type, custom_id),
    so any shared key would route one raider's picks into the other raider's view.
    """
    cog = MagicMock()
    first = SurveyStep1View(cog)
    second = SurveyStep1View(cog)

    assert len(_dispatch_keys(first)) == len(first.children)
    assert _dispatch_keys(first).isdisjoint(_dispatch_keys(second))
