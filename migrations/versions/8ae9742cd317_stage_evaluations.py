"""Record offline evaluations and live stage observations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "8ae9742cd317"
down_revision = "7c9e1a3b5d28"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "eval_runs",
        sa.Column("run_id", sa.UUID(), primary_key=True),
        sa.Column("git_sha", sa.String(64), nullable=False),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("dataset_version", sa.String(64), nullable=False),
        sa.Column("model_id", sa.String(256), nullable=False),
        sa.Column("metrics_json", JSONB(), nullable=False),
        sa.Column("passed_gates", sa.Boolean(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_table(
        "llm_traces",
        sa.Column("trace_id", sa.UUID(), primary_key=True),
        sa.Column("run_id", sa.UUID(), sa.ForeignKey("eval_runs.run_id", ondelete="CASCADE")),
        sa.Column("job_id", sa.UUID()),
        sa.Column("profile_id", sa.UUID()),
        sa.Column("stage", sa.String(16), nullable=False),
        sa.Column("prompt_hash", sa.String(64), nullable=False),
        sa.Column("model_id", sa.String(256), nullable=False),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("score", sa.Float()),
        sa.Column("verifier_status", sa.String(8), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("verifier_status IN ('PASS','WARN','BLOCK')", name="ck_trace_status"),
        sa.CheckConstraint("stage IN ('match','tailor','inbox')", name="ck_trace_stage"),
    )
    op.create_index(
        "ix_trace_lookup", "llm_traces", ["profile_id", "job_id", "stage", "created_at"]
    )


def downgrade() -> None:
    op.drop_table("llm_traces")
    op.drop_table("eval_runs")
