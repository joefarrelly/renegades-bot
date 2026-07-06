"""reclassify raid-wide healing cooldowns from 'raid' kind to 'healing'

Revision ID: 0027
Revises: 0026
Create Date: 2026-07-03
"""

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None

# These were seeded as "raid" (the catch-all raid-wide kind at the time), but are healing
# cooldowns (Tranquility et al.), not damage-mitigation ones like Anti-Magic Zone/Aura Mastery --
# split into their own "healing" kind so the two aren't lumped together.
_HEALING_COOLDOWNS = [
    "Tranquility",
    "Rewind",
    "Revival",
    "Divine Hymn",
    "Healing Tide Totem",
]


def upgrade() -> None:
    names = ", ".join(f"'{name}'" for name in _HEALING_COOLDOWNS)
    op.execute(
        f"UPDATE tracked_abilities SET kind = 'healing' "
        f"WHERE kind = 'raid' AND name IN ({names})"
    )


def downgrade() -> None:
    names = ", ".join(f"'{name}'" for name in _HEALING_COOLDOWNS)
    op.execute(
        f"UPDATE tracked_abilities SET kind = 'raid' "
        f"WHERE kind = 'healing' AND name IN ({names})"
    )
