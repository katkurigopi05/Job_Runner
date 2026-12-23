"""Remember career-ops Map search progress."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "2e4c6a8b0d12"
down_revision = "a3d5f7b9c1e2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "career_ops_map_search_states",
        sa.Column("query", sa.Text(), primary_key=True),
        sa.Column("country", sa.Text(), primary_key=True),
        sa.Column("next_cursor", sa.Text()),
        sa.Column("first_seen_since", sa.DateTime(timezone=True)),
        sa.Column("read_started_at", sa.DateTime(timezone=True)),
        sa.Column("last_full_read_started_at", sa.DateTime(timezone=True)),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column(
            "page_seen_ids",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_table("career_ops_map_search_states")
