"""Store offers, offer criteria, calendar events and follow-up drafts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "a3d5f7b9c1e2"
down_revision = "f8c4a2d7e9b1"
branch_labels = None
depends_on = None


def _id() -> sa.Column:
    return sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), primary_key=True)


def _created() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _application(on_delete: str, nullable: bool = True) -> sa.Column:
    return sa.Column(
        "application_id",
        sa.Uuid(),
        sa.ForeignKey("applications.id", ondelete=on_delete),
        nullable=nullable,
    )


def upgrade() -> None:
    money = sa.Numeric(12, 2)
    op.create_table(
        "offers",
        _id(),
        sa.Column("company", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        _application("SET NULL"),
        sa.Column("base", money, nullable=False),
        sa.Column("bonus_target_pct", sa.Numeric(5, 2), server_default="0", nullable=False),
        sa.Column("equity_per_year", money, server_default="0", nullable=False),
        sa.Column("sign_on", money, server_default="0", nullable=False),
        sa.Column("currency", sa.Text(), server_default="USD", nullable=False),
        sa.Column("location", sa.Text()),
        sa.Column("work_arrangement", sa.Text()),
        sa.Column("pto_days", sa.Integer()),
        sa.Column("start_date", sa.Date()),
        sa.Column("deadline", sa.Date()),
        sa.Column("deadline_reminded_at", sa.DateTime(timezone=True)),
        sa.Column("notes", sa.Text(), server_default="", nullable=False),
        sa.Column("scores", postgresql.JSONB(), server_default="{}", nullable=False),
        _created(),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "work_arrangement IS NULL OR work_arrangement IN ('onsite', 'hybrid', 'remote')",
            name="ck_offers_work_arrangement",
        ),
    )
    op.create_table(
        "offer_criteria",
        _id(),
        sa.Column("name", sa.Text(), nullable=False, unique=True),
        sa.Column("weight", sa.Integer(), nullable=False),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
    )
    op.create_table(
        "calendar_events",
        _id(),
        sa.Column("uid", sa.Text(), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True)),
        sa.Column("all_day", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("all_day_date", sa.Date()),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("location", sa.Text()),
        sa.Column("source", sa.Text(), nullable=False),
        _application("SET NULL"),
        _created(),
        sa.UniqueConstraint("uid", "starts_at", name="uq_calendar_events_occurrence"),
        sa.CheckConstraint("source IN ('upload', 'ical_url')", name="ck_calendar_events_source"),
    )
    op.create_index("ix_calendar_events_starts_at", "calendar_events", ["starts_at"])
    op.create_table(
        "application_followups",
        _id(),
        _application("CASCADE", nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=False),
        _created(),
        sa.CheckConstraint(
            "provider IN ('local', 'kaggle')", name="ck_application_followups_provider"
        ),
    )
    op.create_index(
        "ix_application_followups_application_id", "application_followups", ["application_id"]
    )


def downgrade() -> None:
    op.drop_index("ix_application_followups_application_id", "application_followups")
    op.drop_table("application_followups")
    op.drop_index("ix_calendar_events_starts_at", "calendar_events")
    op.drop_table("calendar_events")
    op.drop_table("offer_criteria")
    op.drop_table("offers")
