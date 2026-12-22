"""Track whether an offer deadline reminder has already rung."""

import sqlalchemy as sa
from alembic import op

revision = "b4e6a8c0d2f4"
down_revision = "a3d5f7b9c1e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "offers",
        sa.Column("deadline_reminded_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("offers", "deadline_reminded_at")
