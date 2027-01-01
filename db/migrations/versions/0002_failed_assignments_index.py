"""Partial index for the intervention-required receipt list (expand-only).

Revision ID: 0002
Revises: 0001
Create Date: 2027-01-01

Evidence: docs/evidence/query-tuning-latest.json (400k-event tenant: 202 ms -> 0.02 ms with the
rewritten query; 96 KiB index). The index alone did not change the original plan; the endpoint
query was rewritten to order by processing_assignments.created_at to match it.
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS assignments_failed_recent ON processing_assignments "
        "(tenant_id, created_at DESC) WHERE status = 'failed'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS assignments_failed_recent")
