"""OpenCV image preprocessing, Tesseract OCR with confidence scoring, and vision-fallback gating."""

from __future__ import annotations

import io
import logging
import os
import re

os.environ.setdefault("OMP_THREAD_LIMIT", "1")
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytesseract
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

logger = logging.getLogger(__name__)

# Allow large legitimate scans while still protecting against decompression bombs
Image.MAX_IMAGE_PIXELS = 80_000_000

MONEY_LINE_RE = re.compile(
    r"\b(?:subtotal|sub\s*total|tax|vat|gst|total|amount\s*due|balance\s*due|grand\s*total)\b",
    flags=re.IGNORECASE,
)
DECIMAL_AMOUNT_RE = re.compile(r"\b\d{1,3}(?:,\d{3})*\.\d{2}\b|\b\d+\.\d{2}\b")
SUSPICIOUS_INT_AMOUNT_RE = re.compile(r"(?<![.\d-])(\d{5,})(?![.\d])")


class ImageParseError(Exception):
    """Deterministic image/TIFF parsing failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class OCRPageResult:
    text: str
    ocr_confidence: Decimal | None
    min_numeric_confidence: Decimal | None
    needs_vision: bool
    vision_reasons: list[str] = field(default_factory=list)
    deskew_angle: float = 0.0
    osd_rotation: int = 0
    is_blank: bool = False


@dataclass(frozen=True)
class ParsedImagePage:
    page_number: int  # 1-based frame index
    text: str
    extraction_method: str = "ocr_tesseract"
    ocr_confidence: Decimal | None = None
    needs_vision: bool = False
    meta: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class ParsedImageDocument:
    total_pages: int
    pages: list[ParsedImagePage]


def _rotate_gray(gray: np.ndarray, angle_deg: float) -> np.ndarray:
    """Rotate a grayscale image counter-clockwise by angle_deg with white padding."""
    if abs(angle_deg) < 0.05:
        return gray
    h, w = gray.shape[:2]
    center = (w / 2.0, h / 2.0)
    matrix = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    cos_v = abs(matrix[0, 0])
    sin_v = abs(matrix[0, 1])
    new_w = int((h * sin_v) + (w * cos_v))
    new_h = int((h * cos_v) + (w * sin_v))
    matrix[0, 2] += (new_w / 2.0) - center[0]
    matrix[1, 2] += (new_h / 2.0) - center[1]
    return cv2.warpAffine(
        gray,
        matrix,
        (new_w, new_h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=255,
    )


def _detect_osd_rotation(gray: np.ndarray) -> int:
    """Detect 90/180/270-degree page rotation via Tesseract OSD (best-effort)."""
    try:
        osd = pytesseract.image_to_osd(gray, output_type=pytesseract.Output.DICT)
        rotate = int(osd.get("rotate", 0) or 0)
        conf = float(osd.get("orientation_conf", 0.0) or 0.0)
        if rotate in (90, 180, 270) and conf >= 1.5:
            return rotate
    except Exception:
        return 0
    return 0


def _apply_90_rotation(gray: np.ndarray, rotate_cw_deg: int) -> np.ndarray:
    if rotate_cw_deg == 90:
        return cv2.rotate(gray, cv2.ROTATE_90_CLOCKWISE)
    if rotate_cw_deg == 180:
        return cv2.rotate(gray, cv2.ROTATE_180)
    if rotate_cw_deg == 270:
        return cv2.rotate(gray, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return gray


def _estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate small skew (-10..+10 deg) by maximizing horizontal projection profile variance."""
    h, w = gray.shape[:2]
    if h < 40 or w < 40:
        return 0.0

    # Downscale for fast angle search
    scale = min(1.0, 600.0 / float(max(w, h)))
    small = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    _, inv = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # Remove isolated salt-and-pepper pixels before projection
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (2, 2))
    cleaned = cv2.morphologyEx(inv, cv2.MORPH_OPEN, kernel)
    if int(np.count_nonzero(cleaned)) < 50:
        return 0.0

    def score_angle(angle: float) -> float:
        ch, cw = cleaned.shape[:2]
        m = cv2.getRotationMatrix2D((cw / 2.0, ch / 2.0), angle, 1.0)
        rot = cv2.warpAffine(cleaned, m, (cw, ch), flags=cv2.INTER_NEAREST, borderValue=0)
        row_sums = np.sum(rot, axis=1, dtype=np.float64)
        return float(np.var(row_sums))

    best_angle = 0.0
    best_score = score_angle(0.0)

    # Coarse search: -10 to +10 in 1.0 deg steps
    for deg in range(-10, 11):
        sc = score_angle(float(deg))
        if sc > best_score:
            best_score = sc
            best_angle = float(deg)

    # Fine search around best_angle in 0.25 deg steps
    fine_start = best_angle - 1.0
    for step in range(9):
        deg = fine_start + step * 0.25
        sc = score_angle(deg)
        if sc > best_score:
            best_score = sc
            best_angle = deg

    if abs(best_angle) < 0.25:
        return 0.0
    return round(best_angle, 2)


def preprocess_for_ocr(
    pil_image: Image.Image,
) -> tuple[np.ndarray, np.ndarray, float, int, bool]:
    """Fix orientation & skew, convert to grayscale, denoise, and threshold.

    Returns (oriented_deskewed_gray, thresholded_binary, deskew_angle, osd_rotation, is_blank).
    """
    transposed = ImageOps.exif_transpose(pil_image)
    gray = np.array(transposed.convert("L"), dtype=np.uint8)

    # Blank check: almost no dark pixels
    dark_ratio = float(np.mean(gray < 235))
    if dark_ratio < 0.0008:
        return gray, gray, 0.0, 0, True

    # Remove isolated 1px salt-and-pepper speckles at native resolution before any upscaling
    denoised = cv2.medianBlur(gray, 3)

    # Upscale only genuinely small images so punctuation stays legible
    h, w = denoised.shape[:2]
    if max(h, w) < 1000:
        scale = min(2.0, 1200.0 / float(max(h, w)))
        denoised = cv2.resize(denoised, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)

    osd_rotation = _detect_osd_rotation(denoised)
    if osd_rotation:
        denoised = _apply_90_rotation(denoised, osd_rotation)

    deskew_angle = _estimate_skew_angle(denoised)
    if abs(deskew_angle) >= 0.25:
        denoised = _rotate_gray(denoised, deskew_angle)

    _, thresh = cv2.threshold(denoised, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return denoised, thresh, deskew_angle, osd_rotation, False


def _has_suspicious_decimal_drop(text: str) -> bool:
    """Detect likely dropped decimal point on a money summary line (e.g. 'Subtotal: 1475000')."""
    if not DECIMAL_AMOUNT_RE.search(text):
        return False
    for line in text.splitlines():
        if not MONEY_LINE_RE.search(line):
            continue
        if DECIMAL_AMOUNT_RE.search(line):
            continue
        if SUSPICIOUS_INT_AMOUNT_RE.search(line):
            return True
    return False


def ocr_pil_image(
    pil_image: Image.Image,
    *,
    vision_confidence_threshold: float = 70.0,
    numeric_confidence_threshold: float = 80.0,
    min_text_chars: int = 25,
) -> OCRPageResult:
    """Preprocess an image and run Tesseract OCR with confidence and vision-fallback signals."""
    _gray, thresh, deskew_angle, osd_rotation, is_blank = preprocess_for_ocr(pil_image)
    if is_blank:
        return OCRPageResult(
            text="",
            ocr_confidence=Decimal("100.00"),
            min_numeric_confidence=None,
            needs_vision=False,
            vision_reasons=[],
            deskew_angle=0.0,
            osd_rotation=0,
            is_blank=True,
        )

    data = pytesseract.image_to_data(
        thresh,
        config="--oem 3 --psm 6",
        output_type=pytesseract.Output.DICT,
    )

    lines_map: dict[tuple[int, int, int], list[str]] = {}
    confidences: list[float] = []
    numeric_confidences: list[float] = []

    n_boxes = len(data.get("text", []))
    for idx in range(n_boxes):
        word = (data["text"][idx] or "").strip()
        if not word:
            continue
        key = (
            int(data["block_num"][idx]),
            int(data["par_num"][idx]),
            int(data["line_num"][idx]),
        )
        lines_map.setdefault(key, []).append(word)

        raw_conf = data["conf"][idx]
        try:
            conf_val = float(raw_conf)
        except (TypeError, ValueError):
            conf_val = -1.0
        if conf_val >= 0.0:
            confidences.append(conf_val)
            if any(ch.isdigit() for ch in word):
                numeric_confidences.append(conf_val)

    text = "\n".join(" ".join(words) for words in lines_map.values()).strip()
    non_ws_len = len("".join(text.split()))

    mean_conf: Decimal | None = None
    if confidences:
        mean_conf = Decimal(f"{sum(confidences) / len(confidences):.2f}")

    min_num_conf: Decimal | None = None
    if numeric_confidences:
        min_num_conf = Decimal(f"{min(numeric_confidences):.2f}")

    vision_reasons: list[str] = []
    if non_ws_len < min_text_chars:
        vision_reasons.append(f"sparse_ocr_text({non_ws_len}<{min_text_chars})")
    if mean_conf is None or float(mean_conf) < vision_confidence_threshold:
        vision_reasons.append(
            f"low_mean_confidence({mean_conf}<{vision_confidence_threshold:.1f})"
        )
    if min_num_conf is not None and float(min_num_conf) < numeric_confidence_threshold:
        vision_reasons.append(
            f"low_numeric_confidence({min_num_conf}<{numeric_confidence_threshold:.1f})"
        )
    if _has_suspicious_decimal_drop(text):
        vision_reasons.append("suspicious_missing_decimal")

    return OCRPageResult(
        text=text,
        ocr_confidence=mean_conf,
        min_numeric_confidence=min_num_conf,
        needs_vision=bool(vision_reasons),
        vision_reasons=vision_reasons,
        deskew_angle=deskew_angle,
        osd_rotation=osd_rotation,
        is_blank=False,
    )


def extract_image_file(
    image_path: Path,
    *,
    max_pages: int = 1200,
    vision_confidence_threshold: float = 70.0,
    numeric_confidence_threshold: float = 80.0,
    on_page_parsed: Callable[[ParsedImagePage, int], None] | None = None,
) -> ParsedImageDocument:
    """Extract text via OpenCV + Tesseract from JPG, PNG, or multi-frame TIFF."""
    if not image_path.exists() or image_path.stat().st_size == 0:
        raise ImageParseError("EMPTY_FILE", "Image file is missing or empty.")

    try:
        with Image.open(image_path) as img:
            total_frames = int(getattr(img, "n_frames", 1) or 1)
            if total_frames <= 0:
                raise ImageParseError("EMPTY_FILE", "Image contains zero frames.")
            if total_frames > max_pages:
                raise ImageParseError(
                    "TOO_MANY_PAGES",
                    f"Image has {total_frames} frames, exceeding limit of {max_pages}.",
                )

            pages: list[ParsedImagePage] = []
            for frame_idx, frame in enumerate(ImageSequence.Iterator(img), start=1):
                try:
                    frame_copy = frame.copy()
                    ocr_res = ocr_pil_image(
                        frame_copy,
                        vision_confidence_threshold=vision_confidence_threshold,
                        numeric_confidence_threshold=numeric_confidence_threshold,
                    )
                    parsed_page = ParsedImagePage(
                        page_number=frame_idx,
                        text=ocr_res.text,
                        extraction_method="ocr_tesseract",
                        ocr_confidence=ocr_res.ocr_confidence,
                        needs_vision=ocr_res.needs_vision,
                        meta={
                            "char_count": len(ocr_res.text),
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
                except Exception as exc:
                    logger.warning("Failed OCR on frame %d of %s: %s", frame_idx, image_path.name, exc)
                    parsed_page = ParsedImagePage(
                        page_number=frame_idx,
                        text="",
                        extraction_method="ocr_tesseract",
                        ocr_confidence=None,
                        needs_vision=False,
                        meta={"error": str(exc)},
                        error=str(exc),
                    )
                pages.append(parsed_page)
                if on_page_parsed is not None:
                    on_page_parsed(parsed_page, total_frames)
    except ImageParseError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ImageParseError("CORRUPT_FILE", f"Invalid or corrupted image file: {exc}") from exc

    if all(p.error is not None for p in pages):
        raise ImageParseError(
            "CORRUPT_FILE",
            f"All image frames failed to decode: {pages[0].error}",
        )

    return ParsedImageDocument(total_pages=total_frames, pages=pages)


def render_image_frame_png(image_path: Path, page_number: int = 1) -> bytes:
    """Return an upright, deskewed PNG of a specific image/TIFF frame for Gemini vision."""
    with Image.open(image_path) as img:
        target_idx = max(0, page_number - 1)
        if getattr(img, "n_frames", 1) > 1:
            img.seek(target_idx)
        transposed = ImageOps.exif_transpose(img.copy())
        gray = np.array(transposed.convert("L"), dtype=np.uint8)
        osd_rot = _detect_osd_rotation(gray)
        if osd_rot:
            gray = _apply_90_rotation(gray, osd_rot)
        skew = _estimate_skew_angle(gray)
        if abs(skew) >= 0.25:
            gray = _rotate_gray(gray, skew)
        out_img = Image.fromarray(gray)
        buf = io.BytesIO()
        out_img.save(buf, format="PNG")
        return buf.getvalue()
