"""Remember which videos have audio, so the frontend offers to unmute them."""

import sqlalchemy as sa
from alembic import op

revision = "c3f1a7d94e52"
down_revision = "a832b2cdf290"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("mediaitems", sa.Column("has_audio", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("mediaitems", "has_audio")
