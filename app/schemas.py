"""Pydantic v2 schemas for Gemini structured output and REST API contracts."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def format_money(value: Decimal | None) -> str | None:
    """Serialize Decimal money as an exact string (at least 2 decimal places, never float)."""
    if value is None:
        return None
    normalized = value.normalize()
    sign, digits, exponent = normalized.as_tuple()
    if not isinstance(exponent, int):
        return str(value)
    if exponent >= -2:
        return f"{value:.2f}"
    return format(normalized, "f")


def format_quantity(value: Decimal | None) -> str | None:
    """Serialize Decimal quantity as a clean exact decimal string."""
    if value is None:
        return None
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


# ---------------------------------------------------------------------------
# Gemini Structured Output Schema (passed to google-genai response_schema)
# ---------------------------------------------------------------------------


class LLMLineItem(BaseModel):
    """Single extracted line item returned by the LLM (numeric strings, never floats)."""

    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None


class ExtractionEvidence(BaseModel):
    """Explicit field-to-snippet evidence mapping (avoids free-form dict in Gemini schema)."""

    document_type: str | None = None
    invoice_number: str | None = None
    invoice_date: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: str | None = None
    tax: str | None = None
    discount: str | None = None
    shipping: str | None = None
    total: str | None = None
    currency: str | None = None


class LLMExtractionResult(BaseModel):
    """Structured output schema matching app/prompts/extraction.md."""

    document_type: Literal["invoice", "receipt"] = "invoice"
    invoice_number: str | None = None
    invoice_date: str | None = None
    invoice_date_raw: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    subtotal: str | None = None
    tax: str | None = None
    discount: str | None = None
    shipping: str | None = None
    total: str | None = None
    currency: str | None = None
    line_items: list[LLMLineItem] = Field(default_factory=list)
    evidence: ExtractionEvidence = Field(default_factory=ExtractionEvidence)
    uncertain_fields: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Normalized Domain Schema (Decimal money, parsed date)
# ---------------------------------------------------------------------------


class ExtractedLineItem(BaseModel):
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None


class ExtractedDocument(BaseModel):
    document_type: Literal["invoice", "receipt"]
    invoice_number: str | None = None
    invoice_date: date | None = None
    invoice_date_raw: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    discount: Decimal | None = None
    shipping: Decimal | None = None
    total: Decimal | None = None
    line_items: list[ExtractedLineItem] = Field(default_factory=list)
    evidence: dict[str, str] = Field(default_factory=dict)
    uncertain_fields: list[str] = Field(default_factory=list)
    bad_numeric_fields: dict[str, str] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# REST API Schemas
# ---------------------------------------------------------------------------


class ErrorDetail(BaseModel):
    code: str
    message: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class HealthResponse(BaseModel):
    status: Literal["ok", "degraded"]
    database: str
    pgvector: bool
    redis: str
    workers: int


class DocumentUploadItem(BaseModel):
    id: uuid.UUID | None = None
    original_filename: str
    source_kind: str | None = None
    status: str
    job_id: uuid.UUID | None = None
    deduplicated: bool = False
    error_code: str | None = None
    error_message: str | None = None


class DocumentUploadResponse(BaseModel):
    id: uuid.UUID | None = None
    original_filename: str
    source_kind: str | None = None
    status: str
    job_id: uuid.UUID | None = None
    deduplicated: bool = False
    error_code: str | None = None
    error_message: str | None = None
    documents: list[DocumentUploadItem] = Field(default_factory=list)


class JobSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    rq_job_id: str | None = None
    attempt: int
    trigger: str
    state: str
    stage: str | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    error_message: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class ProcessingEventResponse(BaseModel):
    id: int
    source_file_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    record_id: uuid.UUID | None = None
    event_type: str
    level: str
    stage: str | None = None
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class DocumentStatusResponse(BaseModel):
    id: uuid.UUID
    original_filename: str
    source_kind: str
    file_ext: str
    size_bytes: int
    status: str
    total_units: int | None = None
    processed_units: int = 0
    record_count: int = 0
    needs_review_count: int = 0
    error_code: str | None = None
    error_message: str | None = None
    jobs: list[JobSummaryResponse] = Field(default_factory=list)
    events: list[ProcessingEventResponse] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class DocumentListResponse(BaseModel):
    total: int
    limit: int = 25
    offset: int = 0
    items: list[DocumentStatusResponse]


class LineItemResponse(BaseModel):
    line_index: int
    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None


class ValidationIssueResponse(BaseModel):
    code: str
    severity: str
    field: str | None = None
    message: str
    expected_value: str | None = None
    actual_value: str | None = None
    related_record_id: uuid.UUID | None = None


class CrossCheckResponse(BaseModel):
    id: uuid.UUID
    check_kind: str
    match_tier: str
    match_confidence: str
    outcome: str
    counterpart_record_id: uuid.UUID
    counterpart_label: str | None = None
    diff: dict[str, Any] = Field(default_factory=dict)


class RecordRevisionResponse(BaseModel):
    id: int
    changed_fields: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None
    created_at: datetime


class RecordResponse(BaseModel):
    id: uuid.UUID
    source_file_id: uuid.UUID
    original_filename: str
    segment_index: int
    source_kind: str
    page_start: int | None = None
    page_end: int | None = None
    sheet_name: str | None = None
    row_number: int | None = None
    document_type: str
    extraction_mode: str
    extraction_status: str
    validation_status: str
    needs_review: bool
    is_manually_corrected: bool = False
    invoice_number: str | None = None
    invoice_date: date | None = None
    invoice_date_raw: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: str | None = None
    tax: str | None = None
    discount: str | None = None
    shipping: str | None = None
    total: str | None = None
    line_items: list[LineItemResponse] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(default_factory=list)
    evidence: dict[str, str] = Field(default_factory=dict)
    validation_issues: list[ValidationIssueResponse] = Field(default_factory=list)
    cross_checks: list[CrossCheckResponse] = Field(default_factory=list)
    revisions: list[RecordRevisionResponse] = Field(default_factory=list)
    events: list[ProcessingEventResponse] = Field(default_factory=list)
    raw_text: str
    created_at: datetime
    updated_at: datetime


class RecordListResponse(BaseModel):
    total: int
    limit: int
    offset: int
    items: list[RecordResponse]


class LineItemPatchInput(BaseModel):
    description: str | None = None
    quantity: str | None = None
    unit_price: str | None = None
    amount: str | None = None


class RecordPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: Literal["invoice", "receipt"] | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    invoice_date_raw: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: str | None = None
    tax: str | None = None
    discount: str | None = None
    shipping: str | None = None
    total: str | None = None
    line_items: list[LineItemPatchInput] | None = None
    note: str | None = None


class ReprocessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["failed_only", "full"] = "failed_only"
    overwrite_manual: bool = False


class ReprocessResponse(BaseModel):
    document_id: uuid.UUID
    job_id: uuid.UUID
    attempt: int
    status: str
    mode: Literal["failed_only", "full"]
    overwrite_manual: bool


class SearchHitResponse(BaseModel):
    record_id: uuid.UUID
    source_file_id: uuid.UUID
    original_filename: str
    score: float
    keyword_score: float | None = None
    semantic_score: float | None = None
    document_type: str
    source_kind: str
    extraction_status: str
    validation_status: str
    needs_review: bool
    is_manually_corrected: bool = False
    invoice_number: str | None = None
    invoice_date: date | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    total: str | None = None
    snippet: str


class SearchResponse(BaseModel):
    query: str
    mode: Literal["hybrid", "keyword", "semantic"]
    effective_mode: Literal["hybrid", "keyword", "semantic"]
    total: int
    limit: int
    offset: int
    items: list[SearchHitResponse]


class DocumentResultResponse(BaseModel):
    document_id: uuid.UUID
    original_filename: str
    status: str
    error_code: str | None = None
    error_message: str | None = None
    record_count: int
    result: RecordResponse | None = None
    records: list[RecordResponse] = Field(default_factory=list)
