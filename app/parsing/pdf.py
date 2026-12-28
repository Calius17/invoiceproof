"""Windowed PDF text extraction with per-page pypdfium2 + OCR fallback (no PyMuPDF)."""

from __future__ import annotations

import gc
import io
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pdfplumber
import pypdfium2 as pdfium
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError

from app.parsing.ocr import ocr_pil_image

logger = logging.getLogger(__name__)

GARBLED_TOKEN_RE = re.compile(r"\(cid:\d+\)|\ufffd")


class PDFParseError(Exception):
    """Deterministic PDF parsing failure (should not trigger retries)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ParsedPage:
    page_number: int  # 1-based
    text: str
    extraction_method: str = "pdfplumber"  # pdfplumber | ocr_tesseract
    ocr_confidence: Decimal | None = None
    needs_vision: bool = False
    meta: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class ParsedPDF:
    total_pages: int
    pages: list[ParsedPage]
    combined_text: str


def _needs_ocr(digital_text: str, min_digital_chars: int) -> bool:
    """Return True if a PDF page has too little or garbled digital text and needs OCR."""
    non_ws = "".join(digital_text.split())
    if len(non_ws) < min_digital_chars:
        return True
    garbled_hits = sum(len(m.group(0)) for m in GARBLED_TOKEN_RE.finditer(digital_text))
    if len(non_ws) > 0 and (garbled_hits / len(non_ws)) > 0.20:
        return True
    return False


def _render_single_pdf_page_pil(
    pdf_path: Path,
    page_number: int,
    dpi: int = 200,
    *,
    grayscale: bool = True,
):
    """Render one 1-based PDF page via pypdfium2 to a PIL Image, closing C handles immediately."""
    scale = dpi / 72.0
    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        total_pages = len(doc)
        if page_number < 1 or page_number > total_pages:
            raise PDFParseError(
                "PAGE_NOT_FOUND",
                f"Requested page {page_number} is out of range (1..{total_pages}).",
            )
        page = doc[page_number - 1]
        try:
            bitmap = page.render(scale=scale, grayscale=grayscale)
            try:
                return bitmap.to_pil().copy()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        doc.close()


def render_pdf_page_png(
    pdf_path: Path,
    page_number: int,
    dpi: int = 200,
    *,
    grayscale: bool = True,
) -> bytes:
    """Render one 1-based PDF page as PNG bytes for Gemini vision fallback or UI preview."""
    pil_img = _render_single_pdf_page_pil(pdf_path, page_number, dpi=dpi, grayscale=grayscale)
    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    return buf.getvalue()


def render_pdf_page_preview_png(
    pdf_path: Path,
    page_number: int,
    dpi: int = 144,
) -> tuple[bytes, int]:
    """Render one 1-based PDF page as color PNG bytes and return (png_bytes, total_pages)."""
    scale = dpi / 72.0
    try:
        doc = pdfium.PdfDocument(str(pdf_path))
    except Exception as exc:
        raise PDFParseError("CORRUPT_FILE", f"Unable to open PDF for preview: {exc}") from exc
    try:
        total_pages = len(doc)
        if total_pages == 0 or page_number < 1 or page_number > total_pages:
            raise PDFParseError(
                "PAGE_NOT_FOUND",
                f"Requested page {page_number} is out of range (1..{total_pages}).",
            )
        page = doc[page_number - 1]
        try:
            bitmap = page.render(scale=scale, grayscale=False)
            try:
                pil_img = bitmap.to_pil().copy()
            finally:
                bitmap.close()
        finally:
            page.close()
    finally:
        doc.close()

    buf = io.BytesIO()
    pil_img.save(buf, format="PNG")
    return buf.getvalue(), total_pages


def extract_pdf_pages(
    pdf_path: Path,
    *,
    window_pages: int = 25,
    max_pages: int = 1200,
    ocr_min_digital_chars: int = 40,
    ocr_render_dpi: int = 200,
    vision_confidence_threshold: float = 70.0,
    numeric_confidence_threshold: float = 80.0,
    enable_ocr_fallback: bool = True,
    on_page_parsed: Callable[[ParsedPage, int], None] | None = None,
) -> ParsedPDF:
    """Extract text page by page from a PDF, falling back to pypdfium2 + OCR on sparse pages."""
    if not pdf_path.exists() or pdf_path.stat().st_size == 0:
        raise PDFParseError("EMPTY_FILE", "PDF file is missing or empty.")

    try:
        with pdfplumber.open(pdf_path) as pdf:
            total_pages = len(pdf.pages)
    except (PDFPasswordIncorrect, PDFEncryptionError) as exc:
        raise PDFParseError("ENCRYPTED_FILE", "PDF is password-protected or encrypted.") from exc
    except PDFSyntaxError as exc:
        raise PDFParseError("CORRUPT_FILE", f"Invalid or corrupted PDF syntax: {exc}") from exc
    except Exception as exc:
        raise PDFParseError("CORRUPT_FILE", f"Unable to open PDF document: {exc}") from exc

    if total_pages == 0:
        raise PDFParseError("EMPTY_FILE", "PDF contains zero pages.")
    if total_pages > max_pages:
        raise PDFParseError(
            "TOO_MANY_PAGES",
            f"PDF has {total_pages} pages, exceeding limit of {max_pages}.",
        )

    pages: list[ParsedPage] = []
    window = max(1, window_pages)

    for start_idx in range(0, total_pages, window):
        end_idx = min(start_idx + window, total_pages)
        try:
            with pdfplumber.open(pdf_path) as pdf:
                for page_idx in range(start_idx, end_idx):
                    page_number = page_idx + 1
                    try:
                        page = pdf.pages[page_idx]
                        try:
                            digital_text = (page.extract_text() or "").strip()
                        finally:
                            page.flush_cache()

                        if enable_ocr_fallback and _needs_ocr(digital_text, ocr_min_digital_chars):
                            pil_img = _render_single_pdf_page_pil(
                                pdf_path,
                                page_number,
                                dpi=ocr_render_dpi,
                            )
                            ocr_res = ocr_pil_image(
                                pil_img,
                                vision_confidence_threshold=vision_confidence_threshold,
                                numeric_confidence_threshold=numeric_confidence_threshold,
                            )
                            parsed_page = ParsedPage(
                                page_number=page_number,
                                text=ocr_res.text or digital_text,
                                extraction_method="ocr_tesseract",
                                ocr_confidence=ocr_res.ocr_confidence,
                                needs_vision=ocr_res.needs_vision,
                                meta={
                                    "char_count": len(ocr_res.text or digital_text),
                                    "digital_char_count": len(digital_text),
                                    "needs_vision": ocr_res.needs_vision,
                                    "vision_reasons": ocr_res.vision_reasons,
                                    "deskew_angle": ocr_res.deskew_angle,
                                    "osd_rotation": ocr_res.osd_rotation,
                                    "min_numeric_confidence": (
                                        str(ocr_res.min_numeric_confidence)
                                        if ocr_res.min_numeric_confidence is not None
                                        else None
                                    ),
                                    "is_blank": ocr_res.is_blank,
                                },
                            )
                        else:
                            parsed_page = ParsedPage(
                                page_number=page_number,
                                text=digital_text,
                                extraction_method="pdfplumber",
                                ocr_confidence=None,
                                needs_vision=False,
                                meta={
                                    "char_count": len(digital_text),
                                    "needs_vision": False,
                                },
                            )
                    except (PDFPasswordIncorrect, PDFEncryptionError) as exc:
                        raise PDFParseError(
                            "ENCRYPTED_FILE",
                            "PDF is password-protected or encrypted.",
                        ) from exc
                    except Exception as exc:
                        logger.warning(
                            "Failed parsing page %d of %s: %s",
                            page_number,
                            pdf_path.name,
                            exc,
                        )
                        parsed_page = ParsedPage(
                            page_number=page_number,
                            text="",
                            extraction_method="pdfplumber",
                            ocr_confidence=None,
                            needs_vision=False,
                            meta={"error": str(exc)},
                            error=str(exc),
                        )

                    pages.append(parsed_page)
                    if on_page_parsed is not None:
                        on_page_parsed(parsed_page, total_pages)
        except PDFParseError:
            raise
        except (PDFPasswordIncorrect, PDFEncryptionError) as exc:
            raise PDFParseError("ENCRYPTED_FILE", "PDF is password-protected or encrypted.") from exc
        except PDFSyntaxError as exc:
            raise PDFParseError("CORRUPT_FILE", f"Corrupted PDF content: {exc}") from exc
        except Exception as exc:
            raise PDFParseError("CORRUPT_FILE", f"Failed extracting PDF text: {exc}") from exc
        finally:
            gc.collect()

    if all(p.error is not None for p in pages):
        raise PDFParseError("CORRUPT_FILE", f"All PDF pages failed to parse: {pages[0].error}")

    non_empty_or_vision = [p for p in pages if p.text or p.needs_vision]
    if not non_empty_or_vision:
        raise PDFParseError(
            "NO_DIGITAL_TEXT",
            "No text was extracted from this PDF.",
        )

    combined_text = "\n\n".join(
        f"--- Page {p.page_number} ---\n{p.text}" if len(pages) > 1 else p.text
        for p in pages
        if p.text
    )
    return ParsedPDF(total_pages=total_pages, pages=pages, combined_text=combined_text)


def extract_digital_pdf(
    pdf_path: Path,
    *,
    window_pages: int = 25,
    max_pages: int = 1200,
) -> ParsedPDF:
    """Backwards-compatible wrapper for digital-only PDF text extraction."""
    return extract_pdf_pages(
        pdf_path,
        window_pages=window_pages,
        max_pages=max_pages,
        enable_ocr_fallback=False,
    )
