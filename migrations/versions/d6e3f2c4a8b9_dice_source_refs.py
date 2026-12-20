"""Record Dice source refs and exact employer job identities."""

from collections import defaultdict

import sqlalchemy as sa
from alembic import op

from packages.core.posting_identity import employer_job_key

revision = "d6e3f2c4a8b9"
down_revision = "c5d2e1b3f7a8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("postings", sa.Column("employer_job_key", sa.String(64)))
    op.add_column("postings", sa.Column("employer_job_collision_key", sa.String(64)))
    op.add_column("postings", sa.Column("willing_to_sponsor", sa.Boolean()))
    op.create_unique_constraint("uq_postings_employer_job_key", "postings", ["employer_job_key"])
    op.create_index(
        "ix_postings_employer_job_collision_key", "postings", ["employer_job_collision_key"]
    )
    op.create_table(
        "posting_source_refs",
        sa.Column("source", sa.String(50), primary_key=True),
        sa.Column("external_id", sa.String(200), primary_key=True),
        sa.Column(
            "posting_id",
            sa.Uuid(),
            sa.ForeignKey("postings.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("detail_url", sa.Text(), nullable=False),
        sa.Column("detail_key", sa.String(64), nullable=False),
        sa.Column("company_name", sa.Text()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_posting_source_refs_posting_id", "posting_source_refs", ["posting_id"])
    op.create_index(
        "ix_posting_source_refs_detail", "posting_source_refs", ["source", "detail_key"]
    )

    connection = op.get_bind()
    identities = defaultdict(list)
    for posting_id, url in connection.execute(sa.text("SELECT id, url FROM postings")):
        if key := employer_job_key(url):
            identities[key].append(posting_id)
    for column, updates in (
        (
            "employer_job_key",
            [{"key": key, "id": ids[0]} for key, ids in identities.items() if len(ids) == 1],
        ),
        (
            "employer_job_collision_key",
            [
                {"key": key, "id": posting_id}
                for key, ids in identities.items()
                if len(ids) > 1
                for posting_id in ids
            ],
        ),
    ):
        if updates:
            connection.execute(
                sa.text(f"UPDATE postings SET {column} = :key WHERE id = :id"), updates
            )


def downgrade() -> None:
    op.drop_table("posting_source_refs")
    op.drop_index("ix_postings_employer_job_collision_key", table_name="postings")
    op.drop_constraint("uq_postings_employer_job_key", "postings", type_="unique")
    op.drop_column("postings", "willing_to_sponsor")
    op.drop_column("postings", "employer_job_collision_key")
    op.drop_column("postings", "employer_job_key")
