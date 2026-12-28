"""File upload validation, real magic-byte sniffing, archive limits, and streaming SHA-256."""

from __future__ import annotations

import hashlib
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

CHUNK_SIZE = 1024 * 1024  # 1 MiB
SNIFF_HEADER_BYTES = 8192

PDF_MAGIC = b"%PDF-"
JPG_MAGIC = b"\xff\xd8\xff"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")
ZIP_MAGICS = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

BINARY_REJECT_PREFIXES = (
    b"MZ",  # PE/DOS executable
    b"\x7fELF",  # ELF executable
    b"\xca\xfe\xba\xbe",  # Mach-O / Java class
    b"\xcf\xfa\xed\xfe",  # Mach-O
    b"\xfe\xed\xfa\xcf",  # Mach-O
    PDF_MAGIC,
    JPG_MAGIC,
    PNG_MAGIC,
    OLE2_MAGIC,
    *TIFF_MAGICS,
    *ZIP_MAGICS,
)

EXT_MAP: dict[str, tuple[str, str, str]] = {
    "pdf": ("pdf", "application/pdf", "pdf"),
    "jpg": ("jpg", "image/jpeg", "image"),
    "jpeg": ("jpg", "image/jpeg", "image"),
    "png": ("png", "image/png", "image"),
    "tif": ("tiff", "image/tiff", "image"),
    "tiff": ("tiff", "image/tiff", "image"),
    "xlsx": (
        "xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "spreadsheet",
    ),
    "xls": ("xls", "application/vnd.ms-excel", "spreadsheet"),
    "csv": ("csv", "text/csv", "spreadsheet"),
}

SUPPORTED_FORMATS_LABEL = "pdf, jpg, png, tiff, xlsx, xls, csv"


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
        return "document"
    name = Path(filename).name.strip()
    return name or "document"


def validate_xlsx_archive(
    file_path: Path,
    *,
    original_filename: str,
    max_uncompressed_bytes: int = 200 * 1024 * 1024,
    max_expansion_ratio: float = 100.0,
    max_entries: int = 2000,
) -> None:
    """Validate that an XLSX file is a real OOXML ZIP archive within safe expansion limits."""
    compressed_total = file_path.stat().st_size
    try:
        with zipfile.ZipFile(file_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > max_entries:
                raise UploadValidationError(
                    code="ARCHIVE_LIMIT_EXCEEDED",
                    message=(
                        f"File '{original_filename}' contains {len(infos)} archive entries, "
                        f"exceeding the limit of {max_entries}."
                    ),
                    status_code=400,
                )

            names = set(zf.namelist())
            if "[Content_Types].xml" not in names:
                raise UploadValidationError(
                    code="UNSUPPORTED_FILE_TYPE",
                    message=(
                        f"File '{original_filename}' is a ZIP archive but not a valid XLSX workbook "
                        "(missing [Content_Types].xml)."
                    ),
                    status_code=400,
                )

            declared_uncompressed = sum(max(0, info.file_size) for info in infos)
            if declared_uncompressed > max_uncompressed_bytes:
                raise UploadValidationError(
                    code="ARCHIVE_LIMIT_EXCEEDED",
                    message=(
                        f"File '{original_filename}' expands to {declared_uncompressed} bytes, "
                        f"exceeding the limit of {max_uncompressed_bytes} bytes."
                    ),
                    status_code=400,
                )

            if compressed_total > 0 and declared_uncompressed > 1024 * 1024:
                ratio = declared_uncompressed / compressed_total
                if ratio > max_expansion_ratio:
                    raise UploadValidationError(
                        code="ARCHIVE_LIMIT_EXCEEDED",
                        message=(
                            f"File '{original_filename}' archive expansion ratio ({ratio:.1f}x) "
                            f"exceeds the limit of {max_expansion_ratio:.1f}x."
                        ),
                        status_code=400,
                    )

            # Verify actual decompressed byte count against spoofed ZIP headers
            actual_uncompressed = 0
            for info in infos:
                if info.is_dir():
                    continue
                with zf.open(info, "r") as member:
                    while True:
                        buf = member.read(65536)
                        if not buf:
                            break
                        actual_uncompressed += len(buf)
                        if actual_uncompressed > max_uncompressed_bytes:
                            raise UploadValidationError(
                                code="ARCHIVE_LIMIT_EXCEEDED",
                                message=(
                                    f"File '{original_filename}' decompressed size exceeds "
                                    f"the limit of {max_uncompressed_bytes} bytes."
                                ),
                                status_code=400,
                            )
            if compressed_total > 0 and actual_uncompressed > 1024 * 1024:
                actual_ratio = actual_uncompressed / compressed_total
                if actual_ratio > max_expansion_ratio:
                    raise UploadValidationError(
                        code="ARCHIVE_LIMIT_EXCEEDED",
                        message=(
                            f"File '{original_filename}' archive expansion ratio ({actual_ratio:.1f}x) "
                            f"exceeds the limit of {max_expansion_ratio:.1f}x."
                        ),
                        status_code=400,
                    )
    except UploadValidationError:
        raise
    except zipfile.BadZipFile as exc:
        raise UploadValidationError(
            code="CORRUPT_FILE",
            message=f"File '{original_filename}' is not a valid or complete XLSX archive: {exc}",
            status_code=400,
        ) from exc
    except RuntimeError as exc:
        if "encrypted" in str(exc).lower():
            raise UploadValidationError(
                code="ENCRYPTED_FILE",
                message=f"File '{original_filename}' is password-protected or encrypted.",
                status_code=400,
            ) from exc
        raise UploadValidationError(
            code="CORRUPT_FILE",
            message=f"Unable to read XLSX archive '{original_filename}': {exc}",
            status_code=400,
        ) from exc


def validate_file_signature(
    file_ext: str,
    header_bytes: bytes,
    file_path: Path,
    *,
    original_filename: str,
    max_archive_uncompressed_bytes: int = 200 * 1024 * 1024,
    max_archive_expansion_ratio: float = 100.0,
    max_archive_entries: int = 2000,
) -> None:
    """Verify real magic bytes (and archive limits for XLSX) match the declared extension."""
    if file_ext == "pdf":
        if not header_bytes.startswith(PDF_MAGIC):
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid PDF document.",
                status_code=400,
            )
    elif file_ext == "jpg":
        if not header_bytes.startswith(JPG_MAGIC):
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid JPEG image.",
                status_code=400,
            )
    elif file_ext == "png":
        if not header_bytes.startswith(PNG_MAGIC):
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid PNG image.",
                status_code=400,
            )
    elif file_ext == "tiff":
        if len(header_bytes) < 4 or header_bytes[:4] not in TIFF_MAGICS:
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid TIFF image.",
                status_code=400,
            )
    elif file_ext == "xlsx":
        if len(header_bytes) < 4 or header_bytes[:4] not in ZIP_MAGICS:
            if header_bytes.startswith(OLE2_MAGIC):
                raise UploadValidationError(
                    code="ENCRYPTED_FILE",
                    message=(
                        f"File '{original_filename}' appears to be an encrypted OOXML workbook "
                        "or legacy XLS container."
                    ),
                    status_code=400,
                )
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid XLSX archive.",
                status_code=400,
            )
        validate_xlsx_archive(
            file_path,
            original_filename=original_filename,
            max_uncompressed_bytes=max_archive_uncompressed_bytes,
            max_expansion_ratio=max_archive_expansion_ratio,
            max_entries=max_archive_entries,
        )
    elif file_ext == "xls":
        if not header_bytes.startswith(OLE2_MAGIC):
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' magic bytes do not match a valid XLS workbook.",
                status_code=400,
            )
    elif file_ext == "csv":
        if b"\x00" in header_bytes or any(
            header_bytes.startswith(prefix) for prefix in BINARY_REJECT_PREFIXES
        ):
            raise UploadValidationError(
                code="UNSUPPORTED_FILE_TYPE",
                message=f"File '{original_filename}' contains binary data and is not a valid CSV.",
                status_code=400,
            )
        decoded: str | None = None
        for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
            try:
                decoded = header_bytes.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None or not decoded.strip():
            raise UploadValidationError(
                code="EMPTY_FILE",
                message=f"File '{original_filename}' contains no readable CSV text.",
                status_code=400,
            )


async def save_validated_upload(
    upload: UploadFile,
    upload_dir: Path,
    max_upload_bytes: int,
    *,
    max_archive_uncompressed_bytes: int = 200 * 1024 * 1024,
    max_archive_expansion_ratio: float = 100.0,
    max_archive_entries: int = 2000,
) -> SavedUpload:
    """Stream an uploaded file to disk while validating extension, real signature, limits, and SHA-256."""
    original_filename = sanitize_filename(upload.filename)
    raw_ext = Path(original_filename).suffix.lower().lstrip(".")
    if raw_ext not in EXT_MAP:
        raise UploadValidationError(
            code="UNSUPPORTED_FILE_TYPE",
            message=(
                f"File '{original_filename}' has unsupported extension '.{raw_ext or 'none'}'. "
                f"Supported formats: {SUPPORTED_FORMATS_LABEL}."
            ),
            status_code=400,
        )

    file_ext, mime_type, source_kind = EXT_MAP[raw_ext]
    upload_dir.mkdir(parents=True, exist_ok=True)
    file_id = uuid.uuid4()
    stored_path = upload_dir / f"{file_id}.{file_ext}"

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

                if len(header_bytes) < SNIFF_HEADER_BYTES:
                    needed = SNIFF_HEADER_BYTES - len(header_bytes)
                    header_bytes.extend(chunk[:needed])

                hasher.update(chunk)
                out_file.write(chunk)

        if total_bytes == 0:
            raise UploadValidationError(
                code="EMPTY_FILE",
                message=f"File '{original_filename}' is empty (0 bytes).",
                status_code=400,
            )

        validate_file_signature(
            file_ext,
            bytes(header_bytes),
            stored_path,
            original_filename=original_filename,
            max_archive_uncompressed_bytes=max_archive_uncompressed_bytes,
            max_archive_expansion_ratio=max_archive_expansion_ratio,
            max_archive_entries=max_archive_entries,
        )
    except Exception:
        if stored_path.exists():
            stored_path.unlink(missing_ok=True)
        raise

    return SavedUpload(
        file_id=file_id,
        original_filename=original_filename,
        stored_path=stored_path,
        file_ext=file_ext,
        mime_type=mime_type,
        source_kind=source_kind,
        sha256=hasher.hexdigest(),
        size_bytes=total_bytes,
    )


# Backwards-compatible alias for earlier imports
save_validated_pdf_upload = save_validated_upload
