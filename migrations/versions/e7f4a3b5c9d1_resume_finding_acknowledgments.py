"""Record owner acknowledgments for a tailored résumé version."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "e7f4a3b5c9d1"
down_revision: str | Sequence[str] | None = "d6e3f2c4a8b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "resume_finding_acknowledgments",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "application_id",
            sa.Uuid(),
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "tailored_version_id",
            sa.Uuid(),
            sa.ForeignKey("resumes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("finding_id", sa.Text(), nullable=False),
        sa.Column("insight_version", sa.Integer(), nullable=False),
        sa.Column(
            "acknowledged_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "tailored_version_id", "finding_id", name="uq_resume_finding_ack_version_finding"
        ),
    )


def downgrade() -> None:
    op.drop_table("resume_finding_acknowledgments")
