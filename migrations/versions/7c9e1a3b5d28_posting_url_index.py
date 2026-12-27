"""Find a posting by its address without reading the whole table.

A hash index, not a btree: a btree entry stops at about 2,700 bytes, and a longer
address from a board would then fail to store. Addresses are only looked up whole.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "7c9e1a3b5d28"
down_revision: str | Sequence[str] | None = "6b8d0f2a4c17"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_postings_url", "postings", ["url"], postgresql_using="hash")


def downgrade() -> None:
    op.drop_index("ix_postings_url", table_name="postings")
