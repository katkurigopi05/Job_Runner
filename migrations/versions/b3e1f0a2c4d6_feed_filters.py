"""Store explicit work arrangement and employment type on postings."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "b3e1f0a2c4d6"
down_revision: str | Sequence[str] | None = "a7c9e1b3d5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("postings", sa.Column("work_arrangement", sa.String(20), nullable=True))
    op.add_column("postings", sa.Column("employment_type", sa.String(20), nullable=True))


def downgrade() -> None:
    op.drop_column("postings", "employment_type")
    op.drop_column("postings", "work_arrangement")
