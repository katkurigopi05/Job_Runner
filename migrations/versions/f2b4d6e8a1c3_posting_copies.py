"""posting copies: one row per post, its other listings kept as pointers

On 2026-12-07 the owner ruled that no post is stored more than once. 349 open
postings were another's twin: same company, title, place and description
under a requisition id of their own. A twin becomes a row here, holding its
id and link, and its posting row goes (`packages/crawler/copies.py`).

No data moves in this migration: `make fold-copies` folds what is already
stored, after a backup. The downgrade drops the table; the twins it recorded
are then stored again by the next crawl, as they were before.

Revision ID: f2b4d6e8a1c3
Revises: e5a7c9b1d3f2
Create Date: 2026-12-07 22:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "f2b4d6e8a1c3"
down_revision: str | Sequence[str] | None = "e5a7c9b1d3f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "posting_copies",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("external_id", sa.String(length=200), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["posting_id"], ["postings.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("posting_id", "external_id", name="uq_posting_copies_posting_external"),
    )


def downgrade() -> None:
    op.drop_table("posting_copies")
