"""resume role: the role a base résumé is written for

On 2026-12-04 the owner saved ten role bases, each made from one general base.
They back the same required skills and share most of its text, so
`pick_resume` tied on coverage, sat inside `MIN_MARGIN` on similarity and kept
the profile's own résumé: 6 of 80 sampled postings got their role's base.
`resumes.role` names the role a base is for (a key of `roles.ROLE_ALIASES`),
and the picker prefers it for a posting whose title names that role.

No backfill: NULL is "a general base", which is what every existing row is.
The downgrade drops the column, and the picker reads no role again.

Revision ID: e5a7c9b1d3f2
Revises: c8e1f3a5b7d9
Create Date: 2026-12-04 10:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e5a7c9b1d3f2"
down_revision: str | Sequence[str] | None = "c8e1f3a5b7d9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("resumes", sa.Column("role", sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column("resumes", "role")
