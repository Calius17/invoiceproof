"""Deterministic multi-invoice page splitter for PDFs and multi-frame TIFFs."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal

from app.extraction.extractor import normalize_invoice_number

PAGE_COUNTER_RE = re.compile(r"\bpage\s*(\d+)\s*(?:of|/)\s*(\d+)\b", flags=re.IGNORECASE)
DOC_ID_RE = re.compile(
    r"(?:invoice|inv|receipt|credit\s*note|bill)\s*(?:no\.?|number|#|id)\s*[:#-]?\s*([A-Z0-9][A-Z0-9/-]{2,})",
    flags=re.IGNORECASE,
)
DOC_TITLE_RE = re.compile(
    r"^\s*(?:tax\s+invoice|invoice|cash\s+receipt|sales\s+receipt|receipt|bill\s+to\b)",
    flags=re.IGNORECASE,
)
TERMINAL_TOTAL_RE = re.compile(
    r"(?:grand\s*total|total\s*due|amount\s*due|balance\s*due|total\s*paid|change\s*due|\btotal)\s*[:#-]?\s*[^\d\n-]*\d",
    flags=re.IGNORECASE,
)
RECEIPT_FOOTER_RE = re.compile(
    r"\b(?:thank\s+you|auth\s*code|visa|mastercard|change\s+due)\b",
    flags=re.IGNORECASE,
)
CONTINUATION_RE = re.compile(
    r"\b(?:continued|brought\s+forward|carried\s+forward)\b",
    flags=re.IGNORECASE,
)


@dataclass(frozen=True)
class PageInput:
    page_number: int
    text: str
    extraction_method: str = "pdfplumber"
    ocr_confidence: Decimal | None = None
    needs_vision: bool = False
    error: str | None = None


@dataclass(frozen=True)
class DocumentSegment:
    segment_index: int
    page_start: int
    page_end: int
    pages: list[PageInput]
    combined_text: str
    needs_vision: bool = False
    vision_page_numbers: list[int] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass(frozen=True)
class _PageSignals:
    page_num_tuple: tuple[int, int] | None
    norm_doc_id: str | None
    has_doc_title_top: bool
    has_terminal_total_bottom: bool
    has_receipt_footer_bottom: bool
    is_table_continuation_top: bool


def _extract_signals(text: str) -> _PageSignals:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    top_lines = lines[:12]
    bottom_lines = lines[-12:] if lines else []
    top_text = "\n".join(top_lines)
    bottom_text = "\n".join(bottom_lines)

    page_match = PAGE_COUNTER_RE.search(text)
    page_num_tuple = (int(page_match.group(1)), int(page_match.group(2))) if page_match else None

    doc_match = DOC_ID_RE.search(top_text) or DOC_ID_RE.search(text)
    norm_doc_id = normalize_invoice_number(doc_match.group(1)) if doc_match else None

    has_doc_title_top = any(DOC_TITLE_RE.match(line) for line in top_lines)
    has_terminal_total_bottom = any(TERMINAL_TOTAL_RE.search(line) for line in bottom_lines)
    has_receipt_footer_bottom = bool(RECEIPT_FOOTER_RE.search(bottom_text))

    top8_text = "\n".join(lines[:8])
    is_table_continuation_top = bool(CONTINUATION_RE.search(top8_text)) and not has_doc_title_top

    return _PageSignals(
        page_num_tuple=page_num_tuple,
        norm_doc_id=norm_doc_id,
        has_doc_title_top=has_doc_title_top,
        has_terminal_total_bottom=has_terminal_total_bottom,
        has_receipt_footer_bottom=has_receipt_footer_bottom,
        is_table_continuation_top=is_table_continuation_top,
    )


def _should_split(prev: _PageSignals, curr: _PageSignals) -> bool:
    # Rule A: Explicit page counter
    if curr.page_num_tuple is not None:
        current_p, _total_p = curr.page_num_tuple
        if current_p == 1:
            return True
        if current_p > 1:
            return False

    # Rule B: Explicit Document ID comparison
    if prev.norm_doc_id and curr.norm_doc_id:
        return curr.norm_doc_id != prev.norm_doc_id

    # Rule C: Weighted structural score
    score = 0
    if prev.has_terminal_total_bottom and curr.has_doc_title_top:
        score += 3
    if prev.has_terminal_total_bottom and curr.norm_doc_id and curr.norm_doc_id != prev.norm_doc_id:
        score += 2
    if prev.has_receipt_footer_bottom and curr.has_doc_title_top:
        score += 2
    if curr.is_table_continuation_top:
        score -= 3

    return score >= 3


def _build_segment(
    segment_index: int,
    pages: list[PageInput],
    warnings: list[str] | None = None,
    error: str | None = None,
) -> DocumentSegment:
    combined_text = "\n\n".join(
        f"--- Page {p.page_number} ---\n{p.text}" if len(pages) > 1 else p.text
        for p in pages
        if p.text
    )
    vision_pages = [p.page_number for p in pages if p.needs_vision]
    return DocumentSegment(
        segment_index=segment_index,
        page_start=pages[0].page_number,
        page_end=pages[-1].page_number,
        pages=list(pages),
        combined_text=combined_text,
        needs_vision=bool(vision_pages),
        vision_page_numbers=vision_pages,
        warnings=list(warnings or []),
        error=error,
    )


def split_pages_into_segments(
    pages: list[PageInput],
    *,
    max_pages_per_invoice: int = 15,
) -> list[DocumentSegment]:
    """Split a sequence of PDF/TIFF pages into logical invoice/receipt segments."""
    segments: list[DocumentSegment] = []
    current_pages: list[PageInput] = []
    current_signals: _PageSignals | None = None

    def flush_current(extra_warnings: list[str] | None = None) -> None:
        nonlocal current_pages, current_signals
        if current_pages:
            segments.append(
                _build_segment(len(segments), current_pages, warnings=extra_warnings)
            )
            current_pages = []
            current_signals = None

    for page in pages:
        if page.error is not None:
            flush_current()
            segments.append(
                _build_segment(len(segments), [page], error=page.error)
            )
            continue

        non_ws = "".join(page.text.split())
        if len(non_ws) < 15 and not page.needs_vision:
            # Blank separator page closes any open segment
            flush_current()
            continue

        signals = _extract_signals(page.text)

        if not current_pages:
            current_pages = [page]
            current_signals = signals
            continue

        assert current_signals is not None

        # Rule D: Oversize guard
        if len(current_pages) >= max_pages_per_invoice:
            flush_current(extra_warnings=["SEGMENT_OVERSIZED"])
            current_pages = [page]
            current_signals = signals
            continue

        if _should_split(current_signals, signals):
            flush_current()
            current_pages = [page]
            current_signals = signals
        else:
            current_pages.append(page)
            current_signals = signals

    flush_current()
    return segments
