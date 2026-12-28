"""Authenticated hybrid, keyword, and pgvector semantic search endpoint."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.deps import get_genai_client, require_api_key
from app.api.records import _parse_optional_decimal_query
from app.config import Settings, get_settings
from app.db import get_db
from app.extraction.client import ExtractionClientError, GenAIClient
from app.schemas import SearchHitResponse, SearchResponse, format_money
from app.search.query import RecordFilterParams, search_records

router = APIRouter(
    prefix="/search",
    tags=["search"],
    dependencies=[Depends(require_api_key)],
)


@router.get("", response_model=SearchResponse)
def search_documents_and_records(
    q: str = Query(default="", description="Keyword or natural-language semantic search query."),
    mode: Literal["hybrid", "keyword", "semantic"] = Query(default="hybrid"),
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
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    client: GenAIClient = Depends(get_genai_client),
) -> SearchResponse:
    """Search extracted records using keyword FTS, pgvector semantic similarity, or hybrid RRF."""
    if mode == "semantic" and not q.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "code": "MISSING_QUERY",
                "message": "Query parameter 'q' is required when mode='semantic'.",
            },
        )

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

    try:
        result = search_records(
            db,
            query=q,
            mode=mode,
            filters=filters,
            client=client,
            settings=settings,
            limit=limit,
            offset=offset,
        )
    except ExtractionClientError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "EMBEDDING_UNAVAILABLE",
                "message": str(exc),
            },
        ) from exc

    return SearchResponse(
        query=result.query,
        mode=result.mode,
        effective_mode=result.effective_mode,
        total=result.total,
        limit=limit,
        offset=offset,
        items=[
            SearchHitResponse(
                record_id=hit.record.id,
                source_file_id=hit.record.source_file_id,
                original_filename=(
                    hit.record.source_file.original_filename if hit.record.source_file else ""
                ),
                score=hit.score,
                keyword_score=hit.keyword_score,
                semantic_score=hit.semantic_score,
                document_type=hit.record.document_type,
                source_kind=hit.record.source_kind,
                extraction_status=hit.record.extraction_status,
                validation_status=hit.record.validation_status,
                needs_review=hit.record.needs_review,
                is_manually_corrected=hit.record.is_manually_corrected,
                invoice_number=hit.record.invoice_number,
                invoice_date=hit.record.invoice_date,
                supplier_name=hit.record.supplier_name,
                customer_name=hit.record.customer_name,
                currency=(
                    hit.record.currency.strip()
                    if isinstance(hit.record.currency, str)
                    else None
                ),
                total=format_money(hit.record.total),
                snippet=hit.snippet,
            )
            for hit in result.hits
        ],
    )
