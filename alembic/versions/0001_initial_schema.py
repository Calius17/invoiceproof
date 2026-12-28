"""Initial PostgreSQL + pgvector schema for invoiceproof.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-28 00:00:00
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector;")
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm;")

    op.execute(
        """
        CREATE TABLE source_files (
            id                UUID PRIMARY KEY,
            original_filename TEXT NOT NULL,
            stored_path       TEXT NOT NULL,
            mime_type         TEXT NOT NULL,
            file_ext          VARCHAR(16) NOT NULL,
            source_kind       VARCHAR(16) NOT NULL,
            sha256            CHAR(64) NOT NULL,
            size_bytes        BIGINT NOT NULL,
            status            VARCHAR(24) NOT NULL,
            total_units       INTEGER NULL,
            processed_units   INTEGER NOT NULL DEFAULT 0,
            error_code        VARCHAR(64) NULL,
            error_message     TEXT NULL,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    op.execute("CREATE INDEX ix_source_files_sha256 ON source_files (sha256);")
    op.execute(
        "CREATE INDEX ix_source_files_status_created ON source_files (status, created_at DESC);"
    )

    op.execute(
        """
        CREATE TABLE processing_jobs (
            id             UUID PRIMARY KEY,
            source_file_id UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
            rq_job_id      VARCHAR(64) NULL,
            attempt        INTEGER NOT NULL DEFAULT 1,
            trigger        VARCHAR(24) NOT NULL,
            state          VARCHAR(24) NOT NULL,
            stage          VARCHAR(24) NULL,
            metrics_json   JSONB NOT NULL DEFAULT '{}'::jsonb,
            error_message  TEXT NULL,
            started_at     TIMESTAMPTZ NULL,
            finished_at    TIMESTAMPTZ NULL,
            created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    op.execute(
        "CREATE INDEX ix_processing_jobs_file_created ON processing_jobs (source_file_id, created_at DESC);"
    )
    op.execute("CREATE INDEX ix_processing_jobs_state ON processing_jobs (state);")

    op.execute(
        """
        CREATE TABLE file_units (
            id                BIGSERIAL PRIMARY KEY,
            source_file_id    UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
            unit_index        INTEGER NOT NULL,
            unit_label        VARCHAR(128) NOT NULL,
            extraction_method VARCHAR(24) NOT NULL,
            ocr_confidence    NUMERIC(5, 2) NULL,
            raw_text          TEXT NOT NULL,
            meta_json         JSONB NOT NULL DEFAULT '{}'::jsonb,
            CONSTRAINT uq_file_units_file_index UNIQUE (source_file_id, unit_index)
        );
        """
    )

    op.execute(
        """
        CREATE TABLE records (
            id                    UUID PRIMARY KEY,
            source_file_id        UUID NOT NULL REFERENCES source_files(id) ON DELETE CASCADE,
            segment_index         INTEGER NOT NULL,
            source_kind           VARCHAR(16) NOT NULL,
            page_start            INTEGER NULL,
            page_end              INTEGER NULL,
            sheet_name            VARCHAR(128) NULL,
            row_number            INTEGER NULL,
            document_type         VARCHAR(16) NOT NULL DEFAULT 'invoice',
            extraction_mode       VARCHAR(24) NOT NULL DEFAULT 'gemini_text',
            extraction_status     VARCHAR(24) NOT NULL DEFAULT 'extracted',
            validation_status     VARCHAR(24) NOT NULL DEFAULT 'valid',
            needs_review          BOOLEAN NOT NULL DEFAULT FALSE,
            invoice_number        TEXT NULL,
            norm_invoice_number   TEXT NULL,
            invoice_date          DATE NULL,
            invoice_date_raw      TEXT NULL,
            supplier_name         TEXT NULL,
            norm_supplier_name    TEXT NULL,
            customer_name         TEXT NULL,
            currency              CHAR(3) NULL,
            subtotal              NUMERIC(18, 4) NULL,
            tax                   NUMERIC(18, 4) NULL,
            discount              NUMERIC(18, 4) NULL,
            shipping              NUMERIC(18, 4) NULL,
            total                 NUMERIC(18, 4) NULL,
            uncertain_fields      JSONB NOT NULL DEFAULT '[]'::jsonb,
            evidence_json         JSONB NOT NULL DEFAULT '{}'::jsonb,
            raw_text              TEXT NOT NULL,
            search_tsv            TSVECTOR GENERATED ALWAYS AS (
                                      setweight(to_tsvector('simple', coalesce(invoice_number, '')), 'A') ||
                                      setweight(to_tsvector('simple', coalesce(supplier_name, '')), 'A') ||
                                      setweight(to_tsvector('simple', coalesce(customer_name, '')), 'B') ||
                                      setweight(to_tsvector('english', coalesce(raw_text, '')), 'C')
                                  ) STORED,
            embedding             vector(768) NULL,
            is_manually_corrected BOOLEAN NOT NULL DEFAULT FALSE,
            created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_records_file_segment UNIQUE (source_file_id, segment_index)
        );
        """
    )
    op.execute(
        "CREATE INDEX ix_records_norm_inv_num ON records (norm_invoice_number) WHERE norm_invoice_number IS NOT NULL;"
    )
    op.execute(
        "CREATE INDEX ix_records_supplier_date_total ON records (norm_supplier_name, invoice_date, total);"
    )
    op.execute(
        "CREATE INDEX ix_records_filters ON records (needs_review, document_type, source_kind, invoice_date DESC);"
    )
    op.execute("CREATE INDEX ix_records_total ON records (total);")
    op.execute("CREATE INDEX ix_records_search_tsv ON records USING GIN (search_tsv);")
    op.execute(
        "CREATE INDEX ix_records_supplier_trgm ON records USING GIN (supplier_name gin_trgm_ops);"
    )
    op.execute(
        "CREATE INDEX ix_records_embedding_hnsw ON records USING hnsw (embedding vector_cosine_ops);"
    )

    op.execute(
        """
        CREATE TABLE record_line_items (
            id          BIGSERIAL PRIMARY KEY,
            record_id   UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
            line_index  INTEGER NOT NULL,
            description TEXT NULL,
            quantity    NUMERIC(18, 4) NULL,
            unit_price  NUMERIC(18, 4) NULL,
            amount      NUMERIC(18, 4) NULL,
            CONSTRAINT uq_line_items_record_idx UNIQUE (record_id, line_index)
        );
        """
    )

    op.execute(
        """
        CREATE TABLE validation_issues (
            id                BIGSERIAL PRIMARY KEY,
            record_id         UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
            code              VARCHAR(64) NOT NULL,
            severity          VARCHAR(16) NOT NULL,
            field_name        VARCHAR(64) NULL,
            message           TEXT NOT NULL,
            expected_value    TEXT NULL,
            actual_value      TEXT NULL,
            related_record_id UUID NULL REFERENCES records(id) ON DELETE SET NULL,
            created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    op.execute("CREATE INDEX ix_validation_issues_record ON validation_issues (record_id);")
    op.execute("CREATE INDEX ix_validation_issues_code ON validation_issues (code);")

    op.execute(
        """
        CREATE TABLE cross_checks (
            id               UUID PRIMARY KEY,
            source_record_id UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
            target_record_id UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
            check_kind       VARCHAR(24) NOT NULL,
            match_tier       VARCHAR(32) NOT NULL,
            match_confidence NUMERIC(4, 3) NOT NULL,
            outcome          VARCHAR(24) NOT NULL,
            diff_json        JSONB NOT NULL DEFAULT '{}'::jsonb,
            created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_cross_checks_pair UNIQUE (source_record_id, target_record_id)
        );
        """
    )
    op.execute("CREATE INDEX ix_cross_checks_target ON cross_checks (target_record_id);")
    op.execute(
        "CREATE INDEX ix_cross_checks_kind_outcome ON cross_checks (check_kind, outcome);"
    )

    op.execute(
        """
        CREATE TABLE record_revisions (
            id                  BIGSERIAL PRIMARY KEY,
            record_id           UUID NOT NULL REFERENCES records(id) ON DELETE CASCADE,
            changed_fields_json JSONB NOT NULL,
            note                TEXT NULL,
            created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
        );
        """
    )
    op.execute(
        "CREATE INDEX ix_record_revisions_record ON record_revisions (record_id, created_at DESC);"
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS record_revisions;")
    op.execute("DROP TABLE IF EXISTS cross_checks;")
    op.execute("DROP TABLE IF EXISTS validation_issues;")
    op.execute("DROP TABLE IF EXISTS record_line_items;")
    op.execute("DROP TABLE IF EXISTS records;")
    op.execute("DROP TABLE IF EXISTS file_units;")
    op.execute("DROP TABLE IF EXISTS processing_jobs;")
    op.execute("DROP TABLE IF EXISTS source_files;")
