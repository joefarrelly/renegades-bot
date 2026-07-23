"""key ability_cooldown_exports by spellID, add class/spec context

Revision ID: 0043
Revises: 0042
Create Date: 2026-07-05
"""

import sqlalchemy as sa

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "ability_cooldown_exports",
        sa.Column("class_name", sa.String(20), nullable=True),
    )
    op.add_column(
        "ability_cooldown_exports",
        sa.Column("spec_name", sa.String(30), nullable=True),
    )

    connection = op.get_bind()
    # Entries from before ability_id was captured can't take part in the new primary key --
    # they'll be replaced the next time the export is re-uploaded.
    connection.execute(
        sa.text("DELETE FROM ability_cooldown_exports WHERE ability_id IS NULL")
    )

    op.alter_column("ability_cooldown_exports", "ability_id", nullable=False)
    op.drop_constraint(
        "ability_cooldown_exports_pkey", "ability_cooldown_exports", type_="primary"
    )
    op.create_primary_key(
        "ability_cooldown_exports_pkey", "ability_cooldown_exports", ["ability_id"]
    )


def downgrade() -> None:
    op.drop_constraint(
        "ability_cooldown_exports_pkey", "ability_cooldown_exports", type_="primary"
    )
    op.alter_column("ability_cooldown_exports", "ability_id", nullable=True)
    op.create_primary_key(
        "ability_cooldown_exports_pkey", "ability_cooldown_exports", ["name"]
    )
    op.drop_column("ability_cooldown_exports", "spec_name")
    op.drop_column("ability_cooldown_exports", "class_name")
