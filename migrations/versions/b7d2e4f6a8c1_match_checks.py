"""match checks: remember a hard filter's refusal

`postings_needing_scoring` took the newest open postings a profile had no `Match`
row for, and a refused posting gets none, so every pass took every refused posting
again. On the owner's database (2026-11-28) the newest 2,000 unmatched postings
were all refused and 11,631 that would qualify were never reached. A
`match_checks` row records a refusal, and holds only while the filter inputs and
code (`filters_digest`), the posting's `content_hash` and its location columns are
as they were.

No backfill: the first passes after this write the rows, 2,000 a pass, newest
first, as they reach each refused posting. The downgrade drops the table, and the
pass goes back to taking every refused posting again.

Revision ID: b7d2e4f6a8c1
Revises: fd52bc47f90b
Create Date: 2026-11-28 12:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b7d2e4f6a8c1"
down_revision: str | Sequence[str] | None = "fd52bc47f90b"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "match_checks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("posting_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("filters_digest", sa.String(length=64), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=True),
        sa.Column("state_code", sa.String(length=2), nullable=True),
        sa.Column("is_remote", sa.Boolean(), nullable=True),
        sa.Column("locations_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reasons_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "checked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["posting_id"], ["postings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["profile_id"], ["profiles.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("profile_id", "posting_id", name="uq_match_checks_profile_posting"),
    )


def downgrade() -> None:
    op.drop_table("match_checks")
