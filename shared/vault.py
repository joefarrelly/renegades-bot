"""Great Vault weekly reset boundary, shared by the sync job and web routers."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

# Same timezone used for raid-window scheduling in bot/cogs/logs.py.
LONDON = ZoneInfo("Europe/London")

RESET_TIME = time(6, 0)
RESET_WEEKDAY = 2  # Wednesday


def current_week_start(now: datetime | None = None) -> date:
    """The date of the most recent Wednesday 6am London time -- the Great Vault weekly reset
    boundary. A `now` right at/after Wednesday 6am belongs to the week that just started; a `now`
    before that on a Wednesday still belongs to the previous week.
    """
    now = now.astimezone(LONDON) if now else datetime.now(tz=LONDON)
    days_since_reset = (now.weekday() - RESET_WEEKDAY) % 7
    candidate = now.date() - timedelta(days=days_since_reset)
    if now.weekday() == RESET_WEEKDAY and now.time() < RESET_TIME:
        candidate -= timedelta(days=7)
    return candidate
