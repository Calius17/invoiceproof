"""Windowed digital PDF text extraction using pdfplumber (no PyMuPDF)."""

from __future__ import annotations

import gc
from dataclasses import dataclass
from pathlib import Path

import pdfplumber
from pdfminer.pdfdocument import PDFEncryptionError, PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError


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
    extraction_method: str = "pdfplumber"


@dataclass(frozen=True)
class ParsedPDF:
    total_pages: int
    pages: list[ParsedPage]
    combined_text: str


def extract_digital_pdf(
    pdf_path: Path,
    *,
    window_pages: int = 25,
    max_pages: int = 1200,
) -> ParsedPDF:
    """Extract text from a digital PDF in bounded page windows to keep memory low."""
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
                    page = pdf.pages[page_idx]
                    try:
                        text = (page.extract_text() or "").strip()
                    finally:
                        page.flush_cache()
                    pages.append(ParsedPage(page_number=page_idx + 1, text=text))
        except (PDFPasswordIncorrect, PDFEncryptionError) as exc:
            raise PDFParseError("ENCRYPTED_FILE", "PDF is password-protected or encrypted.") from exc
        except PDFSyntaxError as exc:
            raise PDFParseError("CORRUPT_FILE", f"Corrupted PDF content: {exc}") from exc
        except Exception as exc:
            raise PDFParseError("CORRUPT_FILE", f"Failed extracting PDF text: {exc}") from exc
        finally:
            gc.collect()

    non_empty_texts = [p.text for p in pages if p.text]
    if not non_empty_texts:
        raise PDFParseError(
            "NO_DIGITAL_TEXT",
            "No digital text layer was extracted from this PDF (it may be scanned or empty).",
        )

    combined_text = "\n\n".join(
        f"--- Page {p.page_number} ---\n{p.text}" if len(pages) > 1 else p.text
        for p in pages
        if p.text
    )
    return ParsedPDF(total_pages=total_pages, pages=pages, combined_text=combined_text)
