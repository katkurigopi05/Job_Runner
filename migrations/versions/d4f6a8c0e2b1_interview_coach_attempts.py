"""Persist structured interview coach attempts and 14-category reports."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "d4f6a8c0e2b1"
down_revision: str | Sequence[str] | None = "f2b4d6e8a1c3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "interview_coach_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "application_id",
            sa.Uuid(),
            sa.ForeignKey("applications.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column(
            "plan_id",
            sa.Uuid(),
            sa.ForeignKey("interview_plans.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("question", sa.String(600), nullable=False),
        sa.Column("question_key", sa.String(64), nullable=False),
        sa.Column("question_type", sa.String(32), nullable=False),
        sa.Column("target_role", sa.String(200), nullable=True),
        sa.Column("grade", sa.String(20), nullable=False),
        sa.Column("mode", sa.String(32), nullable=False),
        sa.Column("metrics", JSONB(), nullable=False),
        sa.Column("report", JSONB(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index(
        "ix_interview_coach_attempts_application_id",
        "interview_coach_attempts",
        ["application_id"],
    )
    op.create_index(
        "ix_interview_coach_attempts_plan_id",
        "interview_coach_attempts",
        ["plan_id"],
    )
    op.create_index(
        "ix_interview_coach_attempts_question_key",
        "interview_coach_attempts",
        ["question_key"],
    )


def downgrade() -> None:
    op.drop_table("interview_coach_attempts")
