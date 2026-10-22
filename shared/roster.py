"""Which raiders the history-recording syncs (vault, gear snapshots) should cover."""

from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, or_

from shared.models import Raider

# How long after wowaudit drops a raider the vault and gear syncs keep covering them (see
# Raider.deactivated_at). Two weeks spans a full reset either side of a brief roster removal.
SYNC_GRACE = timedelta(days=14)


def history_sync_scope(now: datetime) -> ColumnElement[bool]:
    """WHERE clause for the vault and gear syncs: every active raider, plus any deactivated within
    the last SYNC_GRACE. Display pages still filter on `is_active` alone, so a raider in their
    grace period is recorded but not shown until they're back on the roster.
    """
    return or_(
        Raider.is_active == True,  # noqa: E712
        Raider.deactivated_at >= now - SYNC_GRACE,
    )
