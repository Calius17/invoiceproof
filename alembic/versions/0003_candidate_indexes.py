"""Add composite (invoice_date, total) and related_record_id indexes for targeted validation.

Revision ID: 0003_candidate_indexes
Revises: 0002_processing_events
Create Date: 2026-12-28 22:00:00
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0003_candidate_indexes"
down_revision: Union[str, None] = "0002_processing_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_records_date_total "
        "ON records (invoice_date, total) "
        "WHERE invoice_date IS NOT NULL AND total IS NOT NULL;"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_validation_issues_related_record "
        "ON validation_issues (related_record_id) "
        "WHERE related_record_id IS NOT NULL;"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_validation_issues_related_record;")
    op.execute("DROP INDEX IF EXISTS ix_records_date_total;")
