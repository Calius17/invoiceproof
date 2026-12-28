"""SQLAlchemy 2 ORM models matching the invoiceproof PostgreSQL + pgvector schema."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    BigInteger,
    Boolean,
    CHAR,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

JSONType = JSON().with_variant(JSONB(), "postgresql")
EmbeddingType = Vector(768).with_variant(JSON(none_as_null=True), "sqlite")
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class SourceFile(Base):
    """Physical uploaded file tracked through background processing."""

    __tablename__ = "source_files"
    __table_args__ = (
        Index("ix_source_files_sha256", "sha256"),
        Index("ix_source_files_status_created", "status", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    stored_path: Mapped[str] = mapped_column(Text, nullable=False)
    mime_type: Mapped[str] = mapped_column(Text, nullable=False)
    file_ext: Mapped[str] = mapped_column(String(16), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    sha256: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    total_units: Mapped[int | None] = mapped_column(Integer, nullable=True)
    processed_units: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    jobs: Mapped[list[ProcessingJob]] = relationship(
        back_populates="source_file",
        cascade="all, delete-orphan",
        order_by="ProcessingJob.created_at.desc()",
    )
    units: Mapped[list[FileUnit]] = relationship(
        back_populates="source_file",
        cascade="all, delete-orphan",
        order_by="FileUnit.unit_index.asc()",
    )
    records: Mapped[list[Record]] = relationship(
        back_populates="source_file",
        cascade="all, delete-orphan",
        order_by="Record.segment_index.asc()",
    )
    events: Mapped[list[ProcessingEvent]] = relationship(
        back_populates="source_file",
        cascade="all, delete-orphan",
        order_by="ProcessingEvent.created_at.asc()",
    )


class ProcessingJob(Base):
    """Background job execution history for a SourceFile."""

    __tablename__ = "processing_jobs"
    __table_args__ = (
        Index("ix_processing_jobs_file_created", "source_file_id", "created_at"),
        Index("ix_processing_jobs_state", "state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_file_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("source_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    rq_job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    trigger: Mapped[str] = mapped_column(String(24), nullable=False, default="upload")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    stage: Mapped[str | None] = mapped_column(String(24), nullable=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    source_file: Mapped[SourceFile] = relationship(back_populates="jobs")


class FileUnit(Base):
    """Checkpointed per-page or per-sheet extracted raw text."""

    __tablename__ = "file_units"
    __table_args__ = (
        UniqueConstraint("source_file_id", "unit_index", name="uq_file_units_file_index"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    source_file_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("source_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    unit_index: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_label: Mapped[str] = mapped_column(String(128), nullable=False)
    extraction_method: Mapped[str] = mapped_column(String(24), nullable=False)
    ocr_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 2), nullable=True)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    meta_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    source_file: Mapped[SourceFile] = relationship(back_populates="units")


class Record(Base):
    """Logical extracted invoice or receipt record."""

    __tablename__ = "records"
    __table_args__ = (
        UniqueConstraint("source_file_id", "segment_index", name="uq_records_file_segment"),
        Index("ix_records_norm_inv_num", "norm_invoice_number"),
        Index("ix_records_supplier_date_total", "norm_supplier_name", "invoice_date", "total"),
        Index("ix_records_date_total", "invoice_date", "total"),
        Index("ix_records_filters", "needs_review", "document_type", "source_kind", "invoice_date"),
        Index("ix_records_total", "total"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_file_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("source_files.id", ondelete="CASCADE"),
        nullable=False,
    )
    segment_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    page_start: Mapped[int | None] = mapped_column(Integer, nullable=True)
    page_end: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sheet_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    row_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    document_type: Mapped[str] = mapped_column(String(16), nullable=False, default="invoice")
    extraction_mode: Mapped[str] = mapped_column(String(24), nullable=False, default="gemini_text")
    extraction_status: Mapped[str] = mapped_column(String(24), nullable=False, default="extracted")
    validation_status: Mapped[str] = mapped_column(String(24), nullable=False, default="valid")
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    invoice_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    norm_invoice_number: Mapped[str | None] = mapped_column(Text, nullable=True)
    invoice_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    invoice_date_raw: Mapped[str | None] = mapped_column(Text, nullable=True)
    supplier_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    norm_supplier_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    customer_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    currency: Mapped[str | None] = mapped_column(CHAR(3), nullable=True)
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    tax: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    discount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    shipping: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    total: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    uncertain_fields: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    evidence_json: Mapped[dict[str, str]] = mapped_column(JSONType, nullable=False, default=dict)
    raw_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float] | None] = mapped_column(EmbeddingType, nullable=True)
    is_manually_corrected: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    source_file: Mapped[SourceFile] = relationship(back_populates="records")
    line_items: Mapped[list[RecordLineItem]] = relationship(
        back_populates="record",
        cascade="all, delete-orphan",
        order_by="RecordLineItem.line_index.asc()",
    )
    validation_issues: Mapped[list[ValidationIssue]] = relationship(
        back_populates="record",
        foreign_keys="ValidationIssue.record_id",
        cascade="all, delete-orphan",
    )
    revisions: Mapped[list[RecordRevision]] = relationship(
        back_populates="record",
        cascade="all, delete-orphan",
        order_by="RecordRevision.created_at.desc()",
    )


class RecordLineItem(Base):
    """Individual line item belonging to an extracted Record."""

    __tablename__ = "record_line_items"
    __table_args__ = (
        UniqueConstraint("record_id", "line_index", name="uq_line_items_record_idx"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="CASCADE"),
        nullable=False,
    )
    line_index: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    quantity: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    unit_price: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)
    amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 4), nullable=True)

    record: Mapped[Record] = relationship(back_populates="line_items")


class ValidationIssue(Base):
    """Validation, duplicate, or cross-check issue attached to a Record."""

    __tablename__ = "validation_issues"
    __table_args__ = (
        Index("ix_validation_issues_record", "record_id"),
        Index("ix_validation_issues_code", "code"),
        Index("ix_validation_issues_related_record", "related_record_id"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="CASCADE"),
        nullable=False,
    )
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    field_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    expected_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    actual_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    related_record_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    record: Mapped[Record] = relationship(
        back_populates="validation_issues",
        foreign_keys=[record_id],
    )


class CrossCheck(Base):
    """Pairwise PDF-to-PDF and PDF-to-Excel cross-check record."""

    __tablename__ = "cross_checks"
    __table_args__ = (
        UniqueConstraint("source_record_id", "target_record_id", name="uq_cross_checks_pair"),
        Index("ix_cross_checks_target", "target_record_id"),
        Index("ix_cross_checks_kind_outcome", "check_kind", "outcome"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="CASCADE"),
        nullable=False,
    )
    target_record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="CASCADE"),
        nullable=False,
    )
    check_kind: Mapped[str] = mapped_column(String(24), nullable=False)
    match_tier: Mapped[str] = mapped_column(String(32), nullable=False)
    match_confidence: Mapped[Decimal] = mapped_column(Numeric(4, 3), nullable=False)
    outcome: Mapped[str] = mapped_column(String(24), nullable=False)
    diff_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)


class RecordRevision(Base):
    """Audit trail of manual user corrections to a Record."""

    __tablename__ = "record_revisions"
    __table_args__ = (
        Index("ix_record_revisions_record", "record_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    record_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="CASCADE"),
        nullable=False,
    )
    changed_fields_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    record: Mapped[Record] = relationship(back_populates="revisions")


class ProcessingEvent(Base):
    """Append-only event log for uploads, parsing, extraction, validation, and errors."""

    __tablename__ = "processing_events"
    __table_args__ = (
        Index("ix_processing_events_file_created", "source_file_id", "created_at"),
        Index("ix_processing_events_type_created", "event_type", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    source_file_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("source_files.id", ondelete="CASCADE"),
        nullable=True,
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("processing_jobs.id", ondelete="CASCADE"),
        nullable=True,
    )
    record_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("records.id", ondelete="SET NULL"),
        nullable=True,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="info")
    stage: Mapped[str | None] = mapped_column(String(32), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    source_file: Mapped[SourceFile | None] = relationship(back_populates="events")
