"""Store usage and Share limits by stable action ID. Reset counters at the v10 boundary."""

import sqlalchemy as sa
from alembic import op

revision = "a832b2cdf290"
down_revision = "543b0c11a790"
branch_labels = None
depends_on = None


def _reset(table: str, *columns: sa.Column) -> None:
    # Start SQLite's transaction before the DDL so an interrupted upgrade rolls back.
    op.execute(sa.delete(sa.table(table)))
    op.drop_table(table)
    op.create_table(
        table,
        *columns,
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def upgrade() -> None:
    _reset("sharelimits", sa.Column("action_id", sa.String(8), primary_key=True))
    _reset("usagestats", sa.Column("action_id", sa.String(8), primary_key=True), sa.Column("action_type", sa.String(), nullable=False))


def downgrade() -> None:
    for table in ("sharelimits", "usagestats"):
        _reset(table, sa.Column("action", sa.String(), primary_key=True))
