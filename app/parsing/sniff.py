"""File upload validation, magic-byte sniffing, and streaming persistence."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

PDF_MAGIC = b"%PDF-"
CHUNK_SIZE = 1024 * 1024  # 1 MiB


class UploadValidationError(Exception):
    """Typed validation failure for uploaded files."""

    def __init__(self, code: str, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


@dataclass(frozen=True)
class SavedUpload:
    file_id: uuid.UUID
    original_filename: str
    stored_path: Path
    file_ext: str
    mime_type: str
    source_kind: str
    sha256: str
    size_bytes: int


def sanitize_filename(filename: str | None) -> str:
    """Strip directory components and fall back to a safe name."""
    if not filename:
        return "document.pdf"
    name = Path(filename).name.strip()
    return name or "document.pdf"


async def save_validated_pdf_upload(
    upload: UploadFile,
    upload_dir: Path,
    max_upload_bytes: int,
) -> SavedUpload:
    """Stream an uploaded digital PDF to disk while validating extension, magic bytes, and size."""
    original_filename = sanitize_filename(upload.filename)
    ext = Path(original_filename).suffix.lower().lstrip(".")
    if ext != "pdf":
        raise UploadValidationError(
            code="UNSUPPORTED_FILE_TYPE",
            message=f"File '{original_filename}' is not a PDF. Only digital PDF uploads are supported on this endpoint.",
            status_code=400,
        )

    upload_dir.mkdir(parents=True, exist_ok=True)
    file_id = uuid.uuid4()
    stored_path = upload_dir / f"{file_id}.pdf"

    hasher = hashlib.sha256()
    total_bytes = 0
    header_bytes = bytearray()

    try:
        with stored_path.open("wb") as out_file:
            while True:
                chunk = await upload.read(CHUNK_SIZE)
                if not chunk:
                    break

                total_bytes += len(chunk)
                if total_bytes > max_upload_bytes:
                    raise UploadValidationError(
                        code="FILE_TOO_LARGE",
                        message=(
                            f"File '{original_filename}' exceeds maximum upload size "
                            f"of {max_upload_bytes // (1024 * 1024)} MB."
                        ),
                        status_code=413,
                    )

                if len(header_bytes) < len(PDF_MAGIC):
                    needed = len(PDF_MAGIC) - len(header_bytes)
                    header_bytes.extend(chunk[:needed])

                hasher.update(chunk)
                out_file.write(chunk)

        if total_bytes == 0:
            raise UploadValidationError(
                code="EMPTY_FILE",
                message=f"File '{original_filename}' is empty (0 bytes).",
                status_code=400,
            )

        if not bytes(header_bytes).startswith(PDF_MAGIC):
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid PDF document.",
                status_code=400,
            )
    except Exception:
        if stored_path.exists():
            stored_path.unlink(missing_ok=True)
        raise

    return SavedUpload(
        file_id=file_id,
        original_filename=original_filename,
        stored_path=stored_path,
        file_ext="pdf",
        mime_type="application/pdf",
        source_kind="pdf",
        sha256=hasher.hexdigest(),
        size_bytes=total_bytes,
    )
