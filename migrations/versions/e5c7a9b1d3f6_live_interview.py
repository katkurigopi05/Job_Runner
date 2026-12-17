"""Live mock interview sessions and turns. No column holds audio or video."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "e5c7a9b1d3f6"
down_revision: str | Sequence[str] | None = "d4f6a8c0e2b1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "interview_live_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("config", JSONB(), nullable=False),
        sa.Column("interview_type", sa.String(32), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("current_difficulty", sa.String(8), nullable=False),
        sa.Column("elapsed_s", sa.Float(), server_default=sa.text("0"), nullable=False),
        sa.Column("active_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("checkpoint", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("memory", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("report", JSONB(), nullable=True),
        sa.Column(
            "application_id",
            sa.Uuid(),
            sa.ForeignKey("applications.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "plan_id",
            sa.Uuid(),
            sa.ForeignKey("interview_plans.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_interview_live_sessions_interview_type",
        "interview_live_sessions",
        ["interview_type"],
    )
    op.create_index(
        "ix_interview_live_sessions_created_at",
        "interview_live_sessions",
        [sa.text("created_at DESC")],
    )
    op.create_table(
        "interview_live_turns",
        sa.Column("id", sa.Uuid(), primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "session_id",
            sa.Uuid(),
            sa.ForeignKey("interview_live_sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("question_key", sa.String(120), nullable=True),
        sa.Column("question_seq", sa.Integer(), nullable=True),
        sa.Column("answer_id", sa.Uuid(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("corrected", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("words", JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("metrics", JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("notes", JSONB(), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("topic", sa.String(80), nullable=True),
        sa.Column("difficulty", sa.String(8), nullable=True),
        sa.Column("source", sa.String(16), nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("session_id", "seq", name="uq_interview_live_turns_seq"),
        sa.UniqueConstraint("session_id", "answer_id", name="uq_interview_live_turns_answer"),
    )


def downgrade() -> None:
    op.drop_table("interview_live_turns")
    op.drop_index("ix_interview_live_sessions_created_at", table_name="interview_live_sessions")
    op.drop_index("ix_interview_live_sessions_interview_type", table_name="interview_live_sessions")
    op.drop_table("interview_live_sessions")
