"""Authenticated record list, detail, and manual correction (PATCH) endpoints."""

from __future__ import annotations

import logging
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.api.deps import get_genai_client, require_api_key
from app.api.documents import (
    load_crosschecks_by_record,
    to_event_response,
    to_record_response,
)
from app.config import Settings, get_settings
from app.db import get_db
from app.extraction.client import GenAIClient
from app.extraction.extractor import (
    normalize_currency,
    normalize_invoice_number,
    normalize_supplier_name,
    parse_decimal,
)
from app.models import ProcessingEvent, Record, RecordLineItem, RecordRevision
from app.schemas import (
    RecordListResponse,
    RecordPatchRequest,
    RecordResponse,
    format_money,
    format_quantity,
)
from app.search.embeddings import embed_records
from app.search.query import RecordFilterParams, apply_record_filters
from app.validation.service import log_processing_event, revalidate_and_crosscheck_record

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/records",
    tags=["records"],
    dependencies=[Depends(require_api_key)],
)


def _parse_optional_decimal_query(raw: str | None, param_name: str) -> Decimal | None:
    if raw is None or not raw.strip():
        return None
    val, ok = parse_decimal(raw)
    if not ok or val is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "INVALID_QUERY_PARAM",
                "message": f"Query parameter '{param_name}' must be a valid decimal number.",
            },
        )
    return val


def _serialize_line_items_for_diff(items: list[RecordLineItem]) -> list[dict[str, str | None]]:
    return [
        {
            "description": item.description,
            "quantity": format_quantity(item.quantity),
            "unit_price": format_money(item.unit_price),
            "amount": format_money(item.amount),
        }
        for item in items
    ]


def _load_record_events(db: Session, record: Record) -> list[ProcessingEvent]:
    return list(
        db.scalars(
            select(ProcessingEvent)
            .where(
                or_(
                    ProcessingEvent.record_id == record.id,
                    ProcessingEvent.source_file_id == record.source_file_id,
                )
            )
            .order_by(ProcessingEvent.created_at.asc())
        ).all()
    )


def _load_full_record(db: Session, record_id: uuid.UUID) -> Record | None:
    return db.scalar(
        select(Record)
        .where(Record.id == record_id)
        .options(
            selectinload(Record.source_file),
            selectinload(Record.line_items),
            selectinload(Record.validation_issues),
            selectinload(Record.revisions),
        )
    )


@router.get("", response_model=RecordListResponse)
def list_records(
    file_id: uuid.UUID | None = Query(default=None),
    document_type: str | None = Query(default=None),
    source_kind: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    needs_review: bool | None = Query(default=None),
    issue_code: str | None = Query(default=None),
    crosscheck_outcome: str | None = Query(default=None),
    supplier: str | None = Query(default=None),
    invoice_number: str | None = Query(default=None),
    number: str | None = Query(default=None, description="Alias for invoice_number."),
    currency: str | None = Query(default=None),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    min_total: str | None = Query(default=None),
    max_total: str | None = Query(default=None),
    min_amount: str | None = Query(default=None, description="Alias for min_total."),
    max_amount: str | None = Query(default=None, description="Alias for max_total."),
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> RecordListResponse:
    """Paginated list of extracted records with structured keyword/range/status filters."""
    eff_number = invoice_number if invoice_number is not None else number
    eff_min = _parse_optional_decimal_query(
        min_total if min_total is not None else min_amount,
        "min_total" if min_total is not None else "min_amount",
    )
    eff_max = _parse_optional_decimal_query(
        max_total if max_total is not None else max_amount,
        "max_total" if max_total is not None else "max_amount",
    )

    filters = RecordFilterParams(
        file_id=file_id,
        document_type=document_type,
        source_kind=source_kind,
        status=status_filter,
        needs_review=needs_review,
        issue_code=issue_code,
        crosscheck_outcome=crosscheck_outcome,
        supplier=supplier,
        invoice_number=eff_number,
        currency=currency,
        date_from=date_from,
        date_to=date_to,
        min_total=eff_min,
        max_total=eff_max,
    )

    count_stmt = apply_record_filters(select(func.count()).select_from(Record), filters)
    total = db.scalar(count_stmt) or 0

    stmt = (
        apply_record_filters(select(Record), filters)
        .options(
            selectinload(Record.source_file),
            selectinload(Record.line_items),
            selectinload(Record.validation_issues),
            selectinload(Record.revisions),
        )
        .order_by(Record.created_at.desc(), Record.segment_index.asc())
        .limit(limit)
        .offset(offset)
    )
    rows = db.scalars(stmt).all()
    rec_ids = [rec.id for rec in rows]
    cc_by_record = load_crosschecks_by_record(db, rec_ids)

    return RecordListResponse(
        total=total,
        limit=limit,
        offset=offset,
        items=[
            to_record_response(
                rec,
                rec.source_file.original_filename if rec.source_file else "",
                cross_checks=cc_by_record.get(rec.id, []),
            )
            for rec in rows
        ],
    )


@router.get("/{record_id}", response_model=RecordResponse)
def get_record_detail(
    record_id: uuid.UUID,
    db: Session = Depends(get_db),
) -> RecordResponse:
    """Get full record detail including validation errors, revision/event history, and cross-checks."""
    record = _load_full_record(db, record_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Record '{record_id}' was not found.",
            },
        )
    cc_by_record = load_crosschecks_by_record(db, [record.id])
    events = [to_event_response(ev) for ev in _load_record_events(db, record)]
    return to_record_response(
        record,
        record.source_file.original_filename if record.source_file else "",
        cross_checks=cc_by_record.get(record.id, []),
        events=events,
    )


@router.patch("/{record_id}", response_model=RecordResponse)
def patch_record(
    record_id: uuid.UUID,
    payload: RecordPatchRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    client: GenAIClient = Depends(get_genai_client),
) -> RecordResponse:
    """Apply manual corrections with an audit trail, re-run validation & cross-check, and re-embed."""
    record = _load_full_record(db, record_id)
    if record is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "NOT_FOUND",
                "message": f"Record '{record_id}' was not found.",
            },
        )

    fields_set = payload.model_fields_set
    changed_fields: dict[str, Any] = {}
    edited_field_names: set[str] = set()

    def _clean_opt_str(val: str | None) -> str | None:
        if val is None:
            return None
        stripped = val.strip()
        return stripped or None

    # Text / date / enum fields
    if "document_type" in fields_set and payload.document_type is not None:
        if payload.document_type != record.document_type:
            changed_fields["document_type"] = {
                "old": record.document_type,
                "new": payload.document_type,
            }
            record.document_type = payload.document_type
            edited_field_names.add("document_type")

    if "invoice_number" in fields_set:
        new_inv = _clean_opt_str(payload.invoice_number)
        if new_inv != record.invoice_number:
            changed_fields["invoice_number"] = {"old": record.invoice_number, "new": new_inv}
            record.invoice_number = new_inv
            record.norm_invoice_number = normalize_invoice_number(new_inv)
            edited_field_names.add("invoice_number")

    if "invoice_date" in fields_set:
        if payload.invoice_date != record.invoice_date:
            changed_fields["invoice_date"] = {
                "old": record.invoice_date.isoformat() if record.invoice_date else None,
                "new": payload.invoice_date.isoformat() if payload.invoice_date else None,
            }
            record.invoice_date = payload.invoice_date
            if payload.invoice_date is not None and "invoice_date_raw" not in fields_set:
                record.invoice_date_raw = payload.invoice_date.isoformat()
            edited_field_names.add("invoice_date")

    if "invoice_date_raw" in fields_set:
        new_raw_date = _clean_opt_str(payload.invoice_date_raw)
        if new_raw_date != record.invoice_date_raw:
            changed_fields["invoice_date_raw"] = {
                "old": record.invoice_date_raw,
                "new": new_raw_date,
            }
            record.invoice_date_raw = new_raw_date
            edited_field_names.add("invoice_date_raw")

    if "supplier_name" in fields_set:
        new_sup = _clean_opt_str(payload.supplier_name)
        if new_sup != record.supplier_name:
            changed_fields["supplier_name"] = {"old": record.supplier_name, "new": new_sup}
            record.supplier_name = new_sup
            record.norm_supplier_name = normalize_supplier_name(new_sup)
            edited_field_names.add("supplier_name")

    if "customer_name" in fields_set:
        new_cust = _clean_opt_str(payload.customer_name)
        if new_cust != record.customer_name:
            changed_fields["customer_name"] = {"old": record.customer_name, "new": new_cust}
            record.customer_name = new_cust
            edited_field_names.add("customer_name")

    if "currency" in fields_set:
        if payload.currency is None or not payload.currency.strip():
            new_cur = None
        else:
            new_cur = normalize_currency(payload.currency)
            if new_cur is None:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={
                        "code": "INVALID_CURRENCY",
                        "message": f"'{payload.currency}' is not a valid ISO 4217 3-letter currency code.",
                    },
                )
        old_cur = record.currency.strip() if isinstance(record.currency, str) else None
        if new_cur != old_cur:
            changed_fields["currency"] = {"old": old_cur, "new": new_cur}
            record.currency = new_cur
            edited_field_names.add("currency")

    # Exact Decimal money fields
    for money_field in ("subtotal", "tax", "discount", "shipping", "total"):
        if money_field not in fields_set:
            continue
        raw_val = getattr(payload, money_field)
        parsed_val, ok = parse_decimal(raw_val)
        if not ok:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail={
                    "code": "INVALID_DECIMAL",
                    "message": f"Field '{money_field}' value '{raw_val}' is not a valid decimal number.",
                },
            )
        if money_field == "discount" and parsed_val is not None and parsed_val < Decimal("0"):
            parsed_val = abs(parsed_val)
        old_val: Decimal | None = getattr(record, money_field)
        if parsed_val != old_val:
            changed_fields[money_field] = {
                "old": format_money(old_val),
                "new": format_money(parsed_val),
            }
            setattr(record, money_field, parsed_val)
            edited_field_names.add(money_field)

    # Optional line_items replacement
    if "line_items" in fields_set and payload.line_items is not None:
        parsed_items: list[tuple[str | None, Decimal | None, Decimal | None, Decimal | None]] = []
        for idx, item in enumerate(payload.line_items):
            qty, qty_ok = parse_decimal(item.quantity)
            up, up_ok = parse_decimal(item.unit_price)
            amt, amt_ok = parse_decimal(item.amount)
            if not (qty_ok and up_ok and amt_ok):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                    detail={
                        "code": "INVALID_DECIMAL",
                        "message": f"Line item {idx} contains an invalid decimal number.",
                    },
                )
            parsed_items.append((_clean_opt_str(item.description), qty, up, amt))

        old_items_serialized = _serialize_line_items_for_diff(record.line_items)
        db.execute(delete(RecordLineItem).where(RecordLineItem.record_id == record.id))
        db.flush()
        new_orm_items: list[RecordLineItem] = []
        for idx, (desc, qty, up, amt) in enumerate(parsed_items):
            orm_item = RecordLineItem(
                record_id=record.id,
                line_index=idx,
                description=desc,
                quantity=qty,
                unit_price=up,
                amount=amt,
            )
            db.add(orm_item)
            new_orm_items.append(orm_item)
        db.flush()
        new_items_serialized = _serialize_line_items_for_diff(new_orm_items)
        if new_items_serialized != old_items_serialized:
            changed_fields["line_items"] = {
                "old": old_items_serialized,
                "new": new_items_serialized,
            }
            edited_field_names.add("line_items")

    if changed_fields or payload.note:
        # Clear any edited fields from uncertain_fields
        existing_uncertain = list(record.uncertain_fields or [])
        record.uncertain_fields = [
            f
            for f in existing_uncertain
            if f not in edited_field_names
            and not ("line_items" in edited_field_names and f.startswith("line_items["))
        ]
        record.is_manually_corrected = True
        if record.extraction_status == "failed":
            record.extraction_status = "extracted"

        revision = RecordRevision(
            record_id=record.id,
            changed_fields_json=changed_fields,
            note=_clean_opt_str(payload.note),
        )
        db.add(revision)
        db.flush()

        # Re-run validation, duplicate detection, and cross-checking synchronously
        val_metrics = revalidate_and_crosscheck_record(db, record)

        log_processing_event(
            db,
            source_file_id=record.source_file_id,
            record_id=record.id,
            event_type="record_corrected",
            level="info",
            stage="manual_correction",
            message=(
                f"Manually corrected {len(changed_fields)} field(s) on record {record.id}; "
                f"re-validated (errors={val_metrics['errors']}, needs_review={val_metrics['needs_review']})."
            ),
            details={
                "changed_fields": list(changed_fields.keys()),
                "note": _clean_opt_str(payload.note),
                **val_metrics,
            },
        )
        db.commit()

        # Refresh 768-dim embedding so semantic search reflects manual corrections
        try:
            refreshed = _load_full_record(db, record.id)
            if refreshed is not None:
                embed_records(
                    db,
                    [refreshed],
                    client,
                    batch_size=1,
                    output_dimensionality=settings.embedding_dimensions,
                )
                db.commit()
        except Exception as exc:
            logger.warning("Failed to refresh embedding after PATCH for record %s: %s", record.id, exc)
            log_processing_event(
                db,
                source_file_id=record.source_file_id,
                record_id=record.id,
                event_type="embedding_refresh_failed",
                level="warning",
                stage="embed",
                message=f"Could not refresh embedding after manual correction: {exc}",
            )
            db.commit()

    db.expire_all()
    updated = _load_full_record(db, record_id)
    assert updated is not None
    cc_by_record = load_crosschecks_by_record(db, [updated.id])
    events = [to_event_response(ev) for ev in _load_record_events(db, updated)]
    return to_record_response(
        updated,
        updated.source_file.original_filename if updated.source_file else "",
        cross_checks=cc_by_record.get(updated.id, []),
        events=events,
    )
