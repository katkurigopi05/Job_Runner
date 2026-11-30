"""match content hash: rescore a match when its posting's text changes

`postings_needing_scoring` took only postings with no `Match` row, so a posting
first scored on its title (Workday, Oracle and Rippling lists carry no
description) kept that score after its text arrived. On 2026-11-30, 287 matches
had been scored before their text; 11 of them failed a hard filter once it was
read. `matches.content_hash` records the posting's `content_hash` a score was
computed from, and the pass scores a match again when the two differ.

No backfill: existing rows get NULL, which means "not known", so each is scored
again once by the passes after this, 2,000 a pass, newest first. Writing the
posting's current hash instead would claim every existing score was made from
today's text, which is the defect. The downgrade drops the column, and a match
is again never rescored by the pass.

Revision ID: c8e1f3a5b7d9
Revises: 31afcda560b9
Create Date: 2026-11-30 00:45:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c8e1f3a5b7d9"
down_revision: str | Sequence[str] | None = "31afcda560b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("matches", sa.Column("content_hash", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("matches", "content_hash")
