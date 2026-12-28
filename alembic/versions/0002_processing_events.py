"""Add processing_events table for full audit logging of pipeline stages and errors.

Revision ID: 0002_processing_events
Revises: 0001_initial_schema
Create Date: 2026-12-28 01:00:00
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0002_processing_events"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE processing_events (
            id             BIGSERIAL PRIMARY KEY,
            source_file_id UUID NULL REFERENCES source_files(id) ON DELETE CASCADE,
            job_id         UUID NULL REFERENCES processing_jobs(id) ON DELETE CASCADE,
            record_id      UUID NULL REFERENCES records(id) ON DELETE SET NULL,
            event_type     VARCHAR(64) NOT NULL,
            level          VARCHAR(16) NOT NULL DEFAULT 'info',
            stage          VARCHAR(32) NULL,
            message        TEXT NOT NULL,
            details_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    op.execute(
        "CREATE INDEX ix_processing_events_file_created ON processing_events (source_file_id, created_at DESC);"
    )
    op.execute(
        "CREATE INDEX ix_processing_events_type_created ON processing_events (event_type, created_at DESC);"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS processing_events;")
