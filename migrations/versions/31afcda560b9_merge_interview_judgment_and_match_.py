"""merge interview judgment and match checks

Joins the interview judgment migration (a1c4e9b2d8f0, uncommitted and already
applied here on 2026-11-29) with main's match_checks (b7d2e4f6a8c1), so
`make migrate` has one head again. No schema change. Commit it together with
a1c4e9b2d8f0: on its own it names a revision main does not have.

Revision ID: 31afcda560b9
Revises: a1c4e9b2d8f0, b7d2e4f6a8c1
Create Date: 2026-11-29 00:41:59.827916

"""

from collections.abc import Sequence

# revision identifiers, used by Alembic.
revision: str = "31afcda560b9"
down_revision: str | Sequence[str] | None = ("a1c4e9b2d8f0", "b7d2e4f6a8c1")
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
