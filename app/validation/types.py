"""Immutable data types for pure validation, duplicate, and cross-check functions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from app.extraction.extractor import normalize_invoice_number, normalize_supplier_name

if TYPE_CHECKING:
    from app.models import Record
    from app.schemas import ExtractedDocument

Severity = Literal["error", "warning"]
CheckKind = Literal["pdf_to_pdf", "pdf_to_excel"]
CrossCheckOutcome = Literal["matched", "discrepancy", "duplicate"]


@dataclass(frozen=True)
class ValidationFinding:
    """Single validation, duplicate, or cross-check issue."""

    code: str
    severity: Severity
    field: str | None
    message: str
    expected_value: str | None = None
    actual_value: str | None = None
    related_record_id: uuid.UUID | None = None


@dataclass(frozen=True)
class LineItemSnapshot:
    """Immutable view of a single extracted line item."""

    line_index: int
    description: str | None = None
    quantity: Decimal | None = None
    unit_price: Decimal | None = None
    amount: Decimal | None = None


@dataclass(frozen=True)
class RecordSnapshot:
    """Pure, ORM-independent snapshot of a logical invoice or receipt record."""

    id: uuid.UUID | None = None
    source_file_id: uuid.UUID | None = None
    original_filename: str | None = None
    source_kind: str = "pdf"
    page_start: int | None = None
    page_end: int | None = None
    sheet_name: str | None = None
    row_number: int | None = None
    document_type: str = "invoice"
    extraction_mode: str = "gemini_text"
    invoice_number: str | None = None
    norm_invoice_number: str | None = None
    invoice_date: date | None = None
    invoice_date_raw: str | None = None
    supplier_name: str | None = None
    norm_supplier_name: str | None = None
    customer_name: str | None = None
    currency: str | None = None
    subtotal: Decimal | None = None
    tax: Decimal | None = None
    discount: Decimal | None = None
    shipping: Decimal | None = None
    total: Decimal | None = None
    line_items: tuple[LineItemSnapshot, ...] = ()
    raw_text: str = ""
    uncertain_fields: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.norm_invoice_number is None and self.invoice_number is not None:
            object.__setattr__(
                self,
                "norm_invoice_number",
                normalize_invoice_number(self.invoice_number),
            )
        if self.norm_supplier_name is None and self.supplier_name is not None:
            object.__setattr__(
                self,
                "norm_supplier_name",
                normalize_supplier_name(self.supplier_name),
            )

    def display_label(self) -> str:
        """Human-readable location label for messages and cross-check responses."""
        name = self.original_filename or (str(self.id)[:8] if self.id else "record")
        if self.sheet_name and self.row_number is not None:
            return f"{name} ({self.sheet_name} #{self.row_number})"
        if self.page_start is not None:
            if self.page_end is not None and self.page_end != self.page_start:
                return f"{name} (pp.{self.page_start}-{self.page_end})"
            return f"{name} (p.{self.page_start})"
        return name

    @classmethod
    def from_orm(
        cls,
        record: Record,
        *,
        original_filename: str | None = None,
    ) -> RecordSnapshot:
        fname = original_filename
        if fname is None and record.source_file is not None:
            fname = record.source_file.original_filename
        return cls(
            id=record.id,
            source_file_id=record.source_file_id,
            original_filename=fname,
            source_kind=record.source_kind,
            page_start=record.page_start,
            page_end=record.page_end,
            sheet_name=record.sheet_name,
            row_number=record.row_number,
            document_type=record.document_type,
            extraction_mode=record.extraction_mode,
            invoice_number=record.invoice_number,
            norm_invoice_number=record.norm_invoice_number,
            invoice_date=record.invoice_date,
            invoice_date_raw=record.invoice_date_raw,
            supplier_name=record.supplier_name,
            norm_supplier_name=record.norm_supplier_name,
            customer_name=record.customer_name,
            currency=record.currency.strip() if isinstance(record.currency, str) else None,
            subtotal=record.subtotal,
            tax=record.tax,
            discount=record.discount,
            shipping=record.shipping,
            total=record.total,
            line_items=tuple(
                LineItemSnapshot(
                    line_index=item.line_index,
                    description=item.description,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    amount=item.amount,
                )
                for item in record.line_items
            ),
            raw_text=record.raw_text,
            uncertain_fields=tuple(record.uncertain_fields or ()),
        )

    @classmethod
    def from_extracted(
        cls,
        doc: ExtractedDocument,
        *,
        raw_text: str = "",
        source_kind: str = "pdf",
        extraction_mode: str = "gemini_text",
        record_id: uuid.UUID | None = None,
    ) -> RecordSnapshot:
        return cls(
            id=record_id,
            source_kind=source_kind,
            document_type=doc.document_type,
            extraction_mode=extraction_mode,
            invoice_number=doc.invoice_number,
            norm_invoice_number=normalize_invoice_number(doc.invoice_number),
            invoice_date=doc.invoice_date,
            invoice_date_raw=doc.invoice_date_raw,
            supplier_name=doc.supplier_name,
            norm_supplier_name=normalize_supplier_name(doc.supplier_name),
            customer_name=doc.customer_name,
            currency=doc.currency,
            subtotal=doc.subtotal,
            tax=doc.tax,
            discount=doc.discount,
            shipping=doc.shipping,
            total=doc.total,
            line_items=tuple(
                LineItemSnapshot(
                    line_index=idx,
                    description=item.description,
                    quantity=item.quantity,
                    unit_price=item.unit_price,
                    amount=item.amount,
                )
                for idx, item in enumerate(doc.line_items)
            ),
            raw_text=raw_text,
            uncertain_fields=tuple(doc.uncertain_fields or ()),
        )


@dataclass(frozen=True)
class CrossCheckFinding:
    """Pairwise cross-check outcome between two records."""

    source_record_id: uuid.UUID
    target_record_id: uuid.UUID
    check_kind: CheckKind
    match_tier: str
    match_confidence: Decimal
    outcome: CrossCheckOutcome
    diff: dict[str, dict[str, str | None]] = field(default_factory=dict)


@dataclass(frozen=True)
class CrossCheckReport:
    """Complete result of PDF-to-PDF and PDF-to-spreadsheet cross-checking."""

    pdf_to_pdf: tuple[CrossCheckFinding, ...] = ()
    pdf_to_excel: tuple[CrossCheckFinding, ...] = ()
    unmatched_doc_ids: tuple[uuid.UUID, ...] = ()
    unmatched_sheet_ids: tuple[uuid.UUID, ...] = ()
