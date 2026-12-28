"""Structured keyword filtering, PostgreSQL FTS, pgvector semantic search, and hybrid RRF."""

from __future__ import annotations

import logging
import math
import re
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy import Select, and_, case, exists, func, literal, or_, select, text
from sqlalchemy.orm import Session, selectinload

from app.config import Settings
from app.extraction.client import ExtractionClientError, GenAIClient
from app.extraction.extractor import normalize_invoice_number, normalize_supplier_name
from app.models import CrossCheck, Record, RecordLineItem, ValidationIssue

logger = logging.getLogger(__name__)

SearchMode = Literal["hybrid", "keyword", "semantic"]
RRF_K = 60


@dataclass(frozen=True)
class RecordFilterParams:
    """Shared filter parameters for GET /records and GET /search."""

    file_id: uuid.UUID | None = None
    document_type: str | None = None
    source_kind: str | None = None
    status: str | None = None
    needs_review: bool | None = None
    issue_code: str | None = None
    crosscheck_outcome: str | None = None
    supplier: str | None = None
    invoice_number: str | None = None
    currency: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    min_total: Decimal | None = None
    max_total: Decimal | None = None


@dataclass(frozen=True)
class SearchHit:
    record: Record
    score: float
    keyword_score: float | None
    semantic_score: float | None
    snippet: str


@dataclass(frozen=True)
class SearchResultSet:
    query: str
    mode: SearchMode
    effective_mode: SearchMode
    total: int
    hits: list[SearchHit]


def _escape_like(value: str) -> str:
    """Escape SQL LIKE/ILIKE wildcard characters using backslash as the escape char."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def apply_record_filters(stmt: Select[Any], filters: RecordFilterParams) -> Select[Any]:
    """Apply structured SQL filters to a SELECT statement targeting Record."""
    if filters.file_id is not None:
        stmt = stmt.where(Record.source_file_id == filters.file_id)

    if filters.document_type:
        stmt = stmt.where(Record.document_type == filters.document_type.strip().lower())

    if filters.source_kind:
        stmt = stmt.where(Record.source_kind == filters.source_kind.strip().lower())

    if filters.needs_review is not None:
        stmt = stmt.where(Record.needs_review.is_(filters.needs_review))

    if filters.status:
        st = filters.status.strip().lower()
        if st == "valid":
            stmt = stmt.where(
                Record.extraction_status == "extracted",
                Record.validation_status == "valid",
                Record.needs_review.is_(False),
            )
        elif st == "needs_review":
            stmt = stmt.where(Record.needs_review.is_(True))
        elif st == "failed":
            stmt = stmt.where(Record.extraction_status == "failed")
        elif st == "extracted":
            stmt = stmt.where(Record.extraction_status == "extracted")
        elif st == "corrected":
            stmt = stmt.where(Record.is_manually_corrected.is_(True))
        else:
            stmt = stmt.where(
                or_(
                    Record.validation_status == st,
                    Record.extraction_status == st,
                )
            )

    if filters.supplier:
        raw_sup = filters.supplier.strip()
        norm_sup = normalize_supplier_name(raw_sup)
        clauses = [Record.supplier_name.ilike(f"%{_escape_like(raw_sup)}%", escape="\\")]
        if norm_sup:
            clauses.append(
                Record.norm_supplier_name.ilike(f"%{_escape_like(norm_sup)}%", escape="\\")
            )
        stmt = stmt.where(or_(*clauses))

    if filters.invoice_number:
        raw_num = filters.invoice_number.strip()
        norm_num = normalize_invoice_number(raw_num)
        clauses = [Record.invoice_number.ilike(f"%{_escape_like(raw_num)}%", escape="\\")]
        if norm_num:
            clauses.append(
                Record.norm_invoice_number.ilike(f"%{_escape_like(norm_num)}%", escape="\\")
            )
        stmt = stmt.where(or_(*clauses))

    if filters.currency:
        cur = filters.currency.strip().upper()
        stmt = stmt.where(func.trim(Record.currency) == cur)

    if filters.date_from is not None:
        stmt = stmt.where(Record.invoice_date >= filters.date_from)

    if filters.date_to is not None:
        stmt = stmt.where(Record.invoice_date <= filters.date_to)

    if filters.min_total is not None:
        stmt = stmt.where(Record.total >= filters.min_total)

    if filters.max_total is not None:
        stmt = stmt.where(Record.total <= filters.max_total)

    if filters.issue_code:
        code = filters.issue_code.strip().upper()
        stmt = stmt.where(
            exists(
                select(1).where(
                    and_(
                        ValidationIssue.record_id == Record.id,
                        ValidationIssue.code == code,
                    )
                )
            )
        )

    if filters.crosscheck_outcome:
        outcome = filters.crosscheck_outcome.strip().lower()
        if outcome == "unmatched":
            stmt = stmt.where(
                ~exists(
                    select(1).where(
                        or_(
                            CrossCheck.source_record_id == Record.id,
                            CrossCheck.target_record_id == Record.id,
                        )
                    )
                )
            )
        else:
            stmt = stmt.where(
                exists(
                    select(1).where(
                        and_(
                            or_(
                                CrossCheck.source_record_id == Record.id,
                                CrossCheck.target_record_id == Record.id,
                            ),
                            CrossCheck.outcome == outcome,
                        )
                    )
                )
            )

    return stmt


def _is_postgres(db: Session) -> bool:
    bind = db.get_bind()
    return bind is not None and bind.dialect.name == "postgresql"


def _make_snippet(record: Record, query: str, max_len: int = 180) -> str:
    """Build a short context snippet highlighting where the query appears."""
    raw = re.sub(r"\s+", " ", (record.raw_text or "")).strip()
    if not raw:
        parts = [
            p
            for p in (record.supplier_name, record.invoice_number, record.customer_name)
            if p
        ]
        return " | ".join(parts)[:max_len]

    tokens = [tok for tok in re.findall(r"[a-zA-Z0-9-]+", query) if len(tok) >= 2]
    lower_raw = raw.lower()
    pos = -1
    for tok in tokens:
        idx = lower_raw.find(tok.lower())
        if idx != -1:
            pos = idx
            break

    if pos == -1:
        return (raw[:max_len] + "...") if len(raw) > max_len else raw

    start = max(0, pos - 60)
    end = min(len(raw), start + max_len)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(raw) else ""
    return f"{prefix}{raw[start:end].strip()}{suffix}"


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return float(dot / (norm_a * norm_b))


def _build_postgres_keyword_match_clauses(q_clean: str) -> tuple[str, list[Any]]:
    like_pat = f"%{_escape_like(q_clean)}%"
    norm_q = normalize_invoice_number(q_clean)
    match_clauses: list[Any] = [
        text("records.search_tsv @@ websearch_to_tsquery('english', :q)").bindparams(q=q_clean),
        text("records.search_tsv @@ websearch_to_tsquery('simple', :q)").bindparams(q=q_clean),
        Record.invoice_number.ilike(like_pat, escape="\\"),
        Record.supplier_name.ilike(like_pat, escape="\\"),
        Record.customer_name.ilike(like_pat, escape="\\"),
        Record.raw_text.ilike(like_pat, escape="\\"),
        exists(
            select(1).where(
                and_(
                    RecordLineItem.record_id == Record.id,
                    RecordLineItem.description.ilike(like_pat, escape="\\"),
                )
            )
        ),
    ]
    if norm_q:
        match_clauses.append(
            Record.norm_invoice_number.ilike(f"%{_escape_like(norm_q)}%", escape="\\")
        )
    return like_pat, match_clauses


def _keyword_search_postgres(
    db: Session,
    query: str,
    filters: RecordFilterParams,
    *,
    top_k: int = 100,
) -> tuple[list[tuple[uuid.UUID, float]], int]:
    q_clean = query.strip()
    if not q_clean:
        count_stmt = apply_record_filters(select(func.count()).select_from(Record), filters)
        total = int(db.scalar(count_stmt) or 0)
        stmt = apply_record_filters(select(Record.id), filters).order_by(
            Record.created_at.desc()
        ).limit(top_k)
        return [(rid, 1.0) for rid in db.scalars(stmt).all()], total

    ts_query = func.websearch_to_tsquery("english", q_clean)
    simple_query = func.websearch_to_tsquery("simple", q_clean)
    search_tsv = text("records.search_tsv")
    fts_rank = func.coalesce(func.ts_rank_cd(search_tsv, ts_query), 0.0) + func.coalesce(
        func.ts_rank_cd(search_tsv, simple_query), 0.0
    )

    like_pat, match_clauses = _build_postgres_keyword_match_clauses(q_clean)
    ilike_boost = (
        case((Record.invoice_number.ilike(like_pat, escape="\\"), literal(2.0)), else_=literal(0.0))
        + case((Record.supplier_name.ilike(like_pat, escape="\\"), literal(1.5)), else_=literal(0.0))
        + case((Record.customer_name.ilike(like_pat, escape="\\"), literal(1.0)), else_=literal(0.0))
        + case((Record.raw_text.ilike(like_pat, escape="\\"), literal(0.5)), else_=literal(0.0))
    )
    score_expr = (fts_rank + ilike_boost).label("kw_score")

    count_stmt = apply_record_filters(select(func.count()).select_from(Record), filters).where(
        or_(*match_clauses)
    )
    total = int(db.scalar(count_stmt) or 0)

    stmt = (
        apply_record_filters(select(Record.id, score_expr), filters)
        .where(or_(*match_clauses))
        .order_by(score_expr.desc(), Record.created_at.desc())
        .limit(top_k)
    )
    rows = db.execute(stmt).all()
    return [(row[0], float(row[1] or 0.0)) for row in rows], total


def _keyword_search_sqlite(
    db: Session,
    query: str,
    filters: RecordFilterParams,
    *,
    top_k: int = 100,
) -> tuple[list[tuple[uuid.UUID, float]], int, set[uuid.UUID]]:
    q_clean = query.strip()
    stmt = (
        apply_record_filters(select(Record), filters)
        .options(selectinload(Record.line_items))
        .order_by(Record.created_at.desc())
    )
    records = db.scalars(stmt).all()
    if not q_clean:
        all_ids = {rec.id for rec in records}
        return [(rec.id, 1.0) for rec in records[:top_k]], len(records), all_ids

    q_lower = q_clean.lower()
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", q_lower) if tok]
    scored: list[tuple[uuid.UUID, float]] = []
    for rec in records:
        score = 0.0
        inv = (rec.invoice_number or "").lower()
        sup = (rec.supplier_name or "").lower()
        cust = (rec.customer_name or "").lower()
        raw = (rec.raw_text or "").lower()
        items_text = " ".join((it.description or "").lower() for it in rec.line_items)

        if q_lower in inv:
            score += 4.0
        if q_lower in sup:
            score += 3.0
        if q_lower in cust:
            score += 2.0
        if q_lower in items_text:
            score += 2.0
        if q_lower in raw:
            score += 1.0

        for tok in tokens:
            if tok in inv:
                score += 1.5
            if tok in sup:
                score += 1.2
            if tok in cust:
                score += 0.8
            if tok in items_text:
                score += 0.8
            if tok in raw:
                score += 0.4

        if score > 0.0:
            scored.append((rec.id, score))

    scored.sort(key=lambda pair: pair[1], reverse=True)
    all_ids = {rid for rid, _score in scored}
    return scored[:top_k], len(scored), all_ids


def _semantic_search_postgres(
    db: Session,
    query_vec: list[float],
    filters: RecordFilterParams,
    *,
    top_k: int = 100,
) -> tuple[list[tuple[uuid.UUID, float]], int]:
    count_stmt = apply_record_filters(select(func.count()).select_from(Record), filters).where(
        Record.embedding.is_not(None)
    )
    total = int(db.scalar(count_stmt) or 0)

    distance = Record.embedding.cosine_distance(query_vec)
    similarity = (literal(1.0) - distance).label("sem_score")
    stmt = (
        apply_record_filters(select(Record.id, similarity), filters)
        .where(Record.embedding.is_not(None))
        .order_by(distance.asc())
        .limit(top_k)
    )
    rows = db.execute(stmt).all()
    return [(row[0], float(row[1] or 0.0)) for row in rows], total


def _semantic_search_sqlite(
    db: Session,
    query_vec: list[float],
    filters: RecordFilterParams,
    *,
    top_k: int = 100,
) -> tuple[list[tuple[uuid.UUID, float]], int, set[uuid.UUID]]:
    stmt = apply_record_filters(select(Record.id, Record.embedding), filters).where(
        Record.embedding.is_not(None)
    )
    rows = db.execute(stmt).all()
    scored: list[tuple[uuid.UUID, float]] = []
    for rid, emb in rows:
        if isinstance(emb, list) and emb:
            sim = _cosine_similarity(query_vec, [float(x) for x in emb])
            scored.append((rid, sim))
    scored.sort(key=lambda pair: pair[1], reverse=True)
    all_ids = {rid for rid, _score in scored}
    return scored[:top_k], len(scored), all_ids


def search_records(
    db: Session,
    *,
    query: str,
    mode: SearchMode,
    filters: RecordFilterParams,
    client: GenAIClient | None,
    settings: Settings,
    limit: int = 20,
    offset: int = 0,
) -> SearchResultSet:
    """Execute keyword, semantic (pgvector), or hybrid RRF search with structured filters."""
    q_clean = query.strip()
    is_pg = _is_postgres(db)
    candidate_k = max(100, offset + limit + 50)

    kw_hits: list[tuple[uuid.UUID, float]] = []
    kw_total = 0
    kw_all_ids: set[uuid.UUID] = set()
    sem_hits: list[tuple[uuid.UUID, float]] = []
    sem_total = 0
    sem_all_ids: set[uuid.UUID] = set()
    effective_mode: SearchMode = mode

    if mode in ("keyword", "hybrid"):
        if is_pg:
            kw_hits, kw_total = _keyword_search_postgres(db, q_clean, filters, top_k=candidate_k)
        else:
            kw_hits, kw_total, kw_all_ids = _keyword_search_sqlite(
                db, q_clean, filters, top_k=candidate_k
            )

    if mode in ("semantic", "hybrid") and q_clean:
        if client is None:
            if mode == "semantic":
                raise ExtractionClientError("Embedding client is not configured for semantic search.")
            effective_mode = "keyword"
        else:
            try:
                query_vecs = client.embed_texts(
                    [q_clean],
                    task_type="RETRIEVAL_QUERY",
                    output_dimensionality=settings.embedding_dimensions,
                )
                query_vec = query_vecs[0]
                if is_pg:
                    sem_hits, sem_total = _semantic_search_postgres(
                        db, query_vec, filters, top_k=candidate_k
                    )
                else:
                    sem_hits, sem_total, sem_all_ids = _semantic_search_sqlite(
                        db, query_vec, filters, top_k=candidate_k
                    )
            except Exception as exc:
                if mode == "semantic":
                    raise
                logger.warning("Semantic search failed in hybrid mode; falling back to keyword: %s", exc)
                effective_mode = "keyword"

    kw_scores = {rid: score for rid, score in kw_hits}
    sem_scores = {rid: score for rid, score in sem_hits}

    ranked: list[tuple[uuid.UUID, float]] = []
    if effective_mode == "keyword":
        ranked = kw_hits
        total = kw_total
    elif effective_mode == "semantic":
        ranked = sem_hits
        total = sem_total
    else:
        rrf_scores: dict[uuid.UUID, float] = {}
        for rank_idx, (rid, _score) in enumerate(kw_hits, start=1):
            rrf_scores[rid] = rrf_scores.get(rid, 0.0) + 1.0 / (RRF_K + rank_idx)
        for rank_idx, (rid, _score) in enumerate(sem_hits, start=1):
            rrf_scores[rid] = rrf_scores.get(rid, 0.0) + 1.0 / (RRF_K + rank_idx)
        ranked = sorted(
            rrf_scores.items(),
            key=lambda pair: (pair[1], sem_scores.get(pair[0], -1.0), kw_scores.get(pair[0], 0.0)),
            reverse=True,
        )
        if not q_clean:
            total = kw_total
        elif is_pg:
            _like_pat, match_clauses = _build_postgres_keyword_match_clauses(q_clean)
            hybrid_count_stmt = apply_record_filters(
                select(func.count()).select_from(Record), filters
            ).where(or_(*match_clauses, Record.embedding.is_not(None)))
            total = int(db.scalar(hybrid_count_stmt) or 0)
        else:
            total = len(kw_all_ids | sem_all_ids)

    page_slice = ranked[offset : offset + limit]
    page_ids = [rid for rid, _score in page_slice]

    if not page_ids:
        return SearchResultSet(
            query=q_clean,
            mode=mode,
            effective_mode=effective_mode,
            total=total,
            hits=[],
        )

    records = db.scalars(
        select(Record)
        .where(Record.id.in_(page_ids))
        .options(selectinload(Record.source_file), selectinload(Record.line_items))
    ).all()
    rec_by_id = {rec.id: rec for rec in records}

    hits: list[SearchHit] = []
    for rid, score in page_slice:
        rec = rec_by_id.get(rid)
        if rec is None:
            continue
        hits.append(
            SearchHit(
                record=rec,
                score=round(score, 6),
                keyword_score=round(kw_scores[rid], 6) if rid in kw_scores else None,
                semantic_score=round(sem_scores[rid], 6) if rid in sem_scores else None,
                snippet=_make_snippet(rec, q_clean),
            )
        )

    return SearchResultSet(
        query=q_clean,
        mode=mode,
        effective_mode=effective_mode,
        total=total,
        hits=hits,
    )
