"""Independent requirement-support judgment on interview evidence pairs."""

import sqlalchemy as sa
from alembic import op

revision = "a1c4e9b2d8f0"
down_revision = "fd52bc47f90b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "interview_judgments",
        sa.Column("support", sa.String(24), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("interview_judgments", "support")
