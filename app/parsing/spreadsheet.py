"""Multi-sheet XLSX, XLS, and CSV parser preserving sheet and 1-based row numbers."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import openpyxl
import xlrd
from defusedxml.common import DefusedXmlException

from app.extraction.extractor import (
    normalize_currency,
    normalize_invoice_number,
    normalize_supplier_name,
    parse_decimal,
    parse_iso_date,
)
from app.schemas import ExtractedDocument, ExtractedLineItem

HEADER_ALIASES: dict[str, set[str]] = {
    "document_type": {"document type", "doc type", "type"},
    "invoice_number": {
        "invoice no",
        "invoice no.",
        "invoice number",
        "invoice #",
        "inv no",
        "inv no.",
        "inv number",
        "inv #",
        "inv_no",
        "invoice_no",
        "invoice_number",
        "bill no",
        "receipt no",
        "document no",
        "doc no",
    },
    "invoice_date": {
        "date",
        "invoice date",
        "inv date",
        "invoice_date",
        "bill date",
        "issue date",
        "doc date",
        "receipt date",
    },
    "supplier_name": {
        "supplier",
        "supplier name",
        "supplier_name",
        "vendor",
        "vendor name",
        "vendor_name",
        "seller",
        "merchant",
        "from",
    },
    "customer_name": {
        "customer",
        "customer name",
        "customer_name",
        "client",
        "buyer",
        "bill to",
        "billed to",
    },
    "subtotal": {"subtotal", "sub total", "sub_total", "net amount", "net total", "net"},
    "tax": {"tax", "vat", "gst", "tax amount", "vat amount", "sales tax", "tax_amount"},
    "discount": {"discount", "disc", "discount amount"},
    "shipping": {"shipping", "freight", "delivery", "shipping fee", "shipping amount"},
    "total": {
        "total",
        "total amount",
        "total_amount",
        "grand total",
        "grand_total",
        "amount due",
        "invoice total",
        "gross total",
    },
    "currency": {"currency", "curr", "ccy"},
    "description": {
        "description",
        "item",
        "item description",
        "line description",
        "product",
        "service",
    },
    "quantity": {"qty", "quantity", "units"},
    "unit_price": {"unit price", "unit_price", "price", "rate"},
    "amount": {"amount", "line amount", "line total", "extended amount", "line_amount"},
}

SUMMARY_ROW_TOKENS = {"total", "grand total", "subtotal", "sum", "totals"}


class SpreadsheetParseError(Exception):
    """Deterministic spreadsheet parsing failure."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ParsedSheetUnit:
    unit_index: int  # 1-based sheet index
    sheet_name: str
    mode: str  # ledger | template | empty
    row_count: int
    raw_text: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ParsedSpreadsheetRecord:
    sheet_name: str
    row_number: int  # 1-based Excel/CSV row number
    mode: str  # spreadsheet_map | gemini_text
    raw_text: str
    extracted: ExtractedDocument | None = None


@dataclass(frozen=True)
class ParsedSpreadsheet:
    total_sheets: int
    units: list[ParsedSheetUnit]
    records: list[ParsedSpreadsheetRecord]


def _normalize_header(raw: str) -> str:
    cleaned = re.sub(r"[\s_\-]+", " ", raw.strip().lower())
    return cleaned.strip(": ")


def _match_header_field(raw: str) -> str | None:
    norm = _normalize_header(raw)
    if not norm:
        return None
    for canonical, aliases in HEADER_ALIASES.items():
        if norm in aliases:
            return canonical
    return None


def _cell_to_str(value: Any, *, datemode: int | None = None, is_xls_date: bool = False) -> str:
    if value is None:
        return ""
    if is_xls_date and datemode is not None and isinstance(value, (int, float)):
        try:
            dt = xlrd.xldate_as_datetime(value, datemode)
            return dt.date().isoformat()
        except Exception:
            return str(value)
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        if value.is_integer():
            return str(int(value))
        return str(value)
    return str(value).strip()


def _parse_flexible_date(raw: str | None) -> date | None:
    if not raw:
        return None
    iso = parse_iso_date(raw)
    if iso is not None:
        return iso
    cleaned = raw.strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(cleaned, fmt).date()
        except ValueError:
            continue
    return None


def _is_defusedxml_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, DefusedXmlException):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _read_xlsx_sheets(
    file_path: Path,
    max_rows: int,
) -> list[tuple[str, list[tuple[int, list[str]]]]]:
    sheets: list[tuple[str, list[tuple[int, list[str]]]]] = []
    total_rows = 0
    try:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    except Exception as exc:
        if _is_defusedxml_error(exc):
            raise SpreadsheetParseError(
                "UNSAFE_XML",
                f"XLSX workbook contains disallowed XML constructs: {exc}",
            ) from exc
        msg = str(exc)
        if "encrypted" in msg.lower() or "password" in msg.lower():
            raise SpreadsheetParseError(
                "ENCRYPTED_FILE",
                f"XLSX workbook is password-protected or encrypted: {exc}",
            ) from exc
        raise SpreadsheetParseError("CORRUPT_FILE", f"Unable to open XLSX workbook: {exc}") from exc

    try:
        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows: list[tuple[int, list[str]]] = []
            for row_idx, raw_row in enumerate(ws.iter_rows(values_only=True), start=1):
                vals = [_cell_to_str(cell) for cell in raw_row]
                if not any(vals):
                    continue
                total_rows += 1
                if total_rows > max_rows:
                    raise SpreadsheetParseError(
                        "TOO_MANY_ROWS",
                        f"Spreadsheet exceeds maximum row limit of {max_rows}.",
                    )
                rows.append((row_idx, vals))
            sheets.append((sheet_name, rows))
    except SpreadsheetParseError:
        raise
    except Exception as exc:
        if _is_defusedxml_error(exc):
            raise SpreadsheetParseError(
                "UNSAFE_XML",
                f"XLSX worksheet contains disallowed XML constructs: {exc}",
            ) from exc
        raise SpreadsheetParseError("CORRUPT_FILE", f"Unable to read XLSX workbook: {exc}") from exc
    finally:
        wb.close()
    return sheets


def _read_xls_sheets(
    file_path: Path,
    max_rows: int,
) -> list[tuple[str, list[tuple[int, list[str]]]]]:
    sheets: list[tuple[str, list[tuple[int, list[str]]]]] = []
    total_rows = 0
    try:
        wb = xlrd.open_workbook(str(file_path))
    except xlrd.biffh.XLRDError as exc:
        msg = str(exc)
        if "encrypted" in msg.lower() or "password" in msg.lower():
            raise SpreadsheetParseError(
                "ENCRYPTED_FILE",
                f"XLS workbook is password-protected or encrypted: {exc}",
            ) from exc
        raise SpreadsheetParseError("CORRUPT_FILE", f"Unable to open XLS workbook: {exc}") from exc
    except Exception as exc:
        raise SpreadsheetParseError("CORRUPT_FILE", f"Unable to read XLS workbook: {exc}") from exc

    for sheet_name in wb.sheet_names():
        sh = wb.sheet_by_name(sheet_name)
        rows: list[tuple[int, list[str]]] = []
        for r in range(sh.nrows):
            vals = [
                _cell_to_str(
                    sh.cell_value(r, c),
                    datemode=wb.datemode,
                    is_xls_date=(sh.cell_type(r, c) == xlrd.XL_CELL_DATE),
                )
                for c in range(sh.ncols)
            ]
            if not any(vals):
                continue
            total_rows += 1
            if total_rows > max_rows:
                raise SpreadsheetParseError(
                    "TOO_MANY_ROWS",
                    f"Spreadsheet exceeds maximum row limit of {max_rows}.",
                )
            rows.append((r + 1, vals))
        sheets.append((sheet_name, rows))
    return sheets


def _read_csv_sheet(
    file_path: Path,
    max_rows: int,
) -> list[tuple[str, list[tuple[int, list[str]]]]]:
    raw_bytes = file_path.read_bytes()
    if not raw_bytes.strip():
        raise SpreadsheetParseError("EMPTY_FILE", "CSV file is empty.")

    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            text = raw_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SpreadsheetParseError("CORRUPT_FILE", "CSV file could not be decoded as text.")

    rows: list[tuple[int, list[str]]] = []
    reader = csv.reader(io.StringIO(text))
    for row_idx, raw_row in enumerate(reader, start=1):
        vals = [cell.strip() for cell in raw_row]
        if not any(vals):
            continue
        if len(rows) + 1 > max_rows:
            raise SpreadsheetParseError(
                "TOO_MANY_ROWS",
                f"CSV exceeds maximum row limit of {max_rows}.",
            )
        rows.append((row_idx, vals))
    return [("CSV", rows)]


def _detect_header_row(
    rows: list[tuple[int, list[str]]],
) -> tuple[int, dict[int, str], list[str]] | None:
    """Find the header row in the first 15 non-empty rows if >= 3 canonical columns match."""
    best_idx: int | None = None
    best_map: dict[int, str] = {}
    best_raw_headers: list[str] = []

    for list_idx, (_row_num, cells) in enumerate(rows[:15]):
        col_map: dict[int, str] = {}
        seen_fields: set[str] = set()
        for col_idx, cell in enumerate(cells):
            matched = _match_header_field(cell)
            if matched and matched not in seen_fields:
                col_map[col_idx] = matched
                seen_fields.add(matched)
        if len(col_map) >= 3 and len(col_map) > len(best_map):
            best_idx = list_idx
            best_map = col_map
            best_raw_headers = cells

    if best_idx is None:
        return None
    return best_idx, best_map, best_raw_headers


def _is_summary_footer_row(cells: list[str], col_map: dict[int, str]) -> bool:
    non_empty = [c.strip().lower() for c in cells if c.strip()]
    if not non_empty:
        return True
    first = non_empty[0].rstrip(":").strip()
    if first in SUMMARY_ROW_TOKENS:
        inv_col = next((idx for idx, f in col_map.items() if f == "invoice_number"), None)
        if inv_col is None or inv_col >= len(cells):
            return True
        inv_val = cells[inv_col].strip().rstrip(":").strip().lower()
        if not inv_val or inv_val in SUMMARY_ROW_TOKENS:
            return True
    return False


def _format_row_text(sheet_name: str, row_num: int, headers: list[str], cells: list[str]) -> str:
    parts = [f"Sheet: {sheet_name} | Row: {row_num}"]
    for idx, val in enumerate(cells):
        if not val:
            continue
        label = headers[idx] if idx < len(headers) and headers[idx] else f"Col{idx + 1}"
        parts.append(f"{label}: {val}")
    return "\n".join(parts)


def _parse_ledger_sheet(
    sheet_name: str,
    rows: list[tuple[int, list[str]]],
    header_list_idx: int,
    col_map: dict[int, str],
    raw_headers: list[str],
) -> list[ParsedSpreadsheetRecord]:
    has_line_cols = bool({"description", "quantity", "unit_price"} & set(col_map.values()))
    data_rows = rows[header_list_idx + 1 :]

    def get_val(cells: list[str], field_name: str) -> str | None:
        for col_idx, mapped in col_map.items():
            if mapped == field_name and col_idx < len(cells):
                v = cells[col_idx].strip()
                return v if v else None
        return None

    # Build intermediate entries so denormalized line-item rows can group cleanly
    grouped: list[dict[str, Any]] = []
    group_index: dict[tuple[str | None, str | None], int] = {}

    for row_num, cells in data_rows:
        if _is_summary_footer_row(cells, col_map):
            continue

        inv_num = get_val(cells, "invoice_number")
        supplier = get_val(cells, "supplier_name")
        customer = get_val(cells, "customer_name")
        date_raw = get_val(cells, "invoice_date")
        currency = normalize_currency(get_val(cells, "currency"))
        doc_type_raw = (get_val(cells, "document_type") or "invoice").lower()
        doc_type = "receipt" if "receipt" in doc_type_raw else "invoice"

        uncertain: list[str] = []
        bad_numeric: dict[str, str] = {}

        def parse_money(fname: str) -> Decimal | None:
            raw = get_val(cells, fname)
            val, ok = parse_decimal(raw)
            if not ok:
                if fname not in uncertain:
                    uncertain.append(fname)
                if raw is not None:
                    bad_numeric[fname] = raw.strip()
            return val

        subtotal = parse_money("subtotal")
        tax = parse_money("tax")
        discount = parse_money("discount")
        if discount is not None and discount < Decimal("0"):
            discount = abs(discount)
        shipping = parse_money("shipping")
        total = parse_money("total")
        if total is None and not has_line_cols:
            total = parse_money("amount")

        parsed_date = _parse_flexible_date(date_raw)
        if date_raw and parsed_date is None:
            uncertain.append("invoice_date")

        row_text = _format_row_text(sheet_name, row_num, raw_headers, cells)

        line_item: ExtractedLineItem | None = None
        if has_line_cols:
            desc = get_val(cells, "description")
            raw_qty = get_val(cells, "quantity")
            raw_up = get_val(cells, "unit_price")
            raw_amt = get_val(cells, "amount")
            qty, qty_ok = parse_decimal(raw_qty)
            up, up_ok = parse_decimal(raw_up)
            amt, amt_ok = parse_decimal(raw_amt)
            if not qty_ok and raw_qty is not None:
                bad_numeric["quantity"] = raw_qty.strip()
            if not up_ok and raw_up is not None:
                bad_numeric["unit_price"] = raw_up.strip()
            if not amt_ok and raw_amt is not None:
                bad_numeric["amount"] = raw_amt.strip()
            if any(x is not None for x in (desc, qty, up, amt)):
                line_item = ExtractedLineItem(
                    description=desc,
                    quantity=qty,
                    unit_price=up,
                    amount=amt,
                )

        # Group consecutive/shared rows when line-item columns exist and invoice_number is present
        norm_inv = normalize_invoice_number(inv_num)
        norm_sup = normalize_supplier_name(supplier)
        group_key = (norm_sup, norm_inv) if (has_line_cols and norm_inv) else None

        if group_key is not None and group_key in group_index:
            entry = grouped[group_index[group_key]]
            if line_item is not None:
                entry["line_items"].append(line_item)
            # Keep header and invoice total fields that appear only on a later row of the group.
            for field_name, value in (
                ("invoice_date", parsed_date),
                ("invoice_date_raw", date_raw),
                ("customer_name", customer),
                ("currency", currency),
                ("subtotal", subtotal),
                ("tax", tax),
                ("discount", discount),
                ("shipping", shipping),
                ("total", total),
            ):
                if entry[field_name] is None and value is not None:
                    entry[field_name] = value
            for u_field in uncertain:
                if u_field == "invoice_date" and entry["invoice_date"] is not None:
                    continue
                if u_field not in entry["uncertain_fields"]:
                    entry["uncertain_fields"].append(u_field)
            if entry["invoice_date"] is not None and "invoice_date" in entry["uncertain_fields"]:
                entry["uncertain_fields"].remove("invoice_date")
            entry["raw_texts"].append(row_text)
            entry["bad_numeric_fields"].update(bad_numeric)
        else:
            entry = {
                "row_number": row_num,
                "document_type": doc_type,
                "invoice_number": inv_num,
                "invoice_date": parsed_date,
                "invoice_date_raw": date_raw,
                "supplier_name": supplier,
                "customer_name": customer,
                "currency": currency,
                "subtotal": subtotal,
                "tax": tax,
                "discount": discount,
                "shipping": shipping,
                "total": total,
                "line_items": [line_item] if line_item is not None else [],
                "uncertain_fields": uncertain,
                "bad_numeric_fields": bad_numeric,
                "raw_texts": [row_text],
            }
            if group_key is not None:
                group_index[group_key] = len(grouped)
            grouped.append(entry)

    records: list[ParsedSpreadsheetRecord] = []
    for entry in grouped:
        evidence = {
            k: str(entry[k])
            for k in (
                "invoice_number",
                "invoice_date_raw",
                "supplier_name",
                "customer_name",
                "subtotal",
                "tax",
                "total",
                "currency",
            )
            if entry[k] is not None
        }
        doc = ExtractedDocument(
            document_type=entry["document_type"],
            invoice_number=entry["invoice_number"],
            invoice_date=entry["invoice_date"],
            invoice_date_raw=entry["invoice_date_raw"],
            supplier_name=entry["supplier_name"],
            customer_name=entry["customer_name"],
            currency=entry["currency"],
            subtotal=entry["subtotal"],
            tax=entry["tax"],
            discount=entry["discount"],
            shipping=entry["shipping"],
            total=entry["total"],
            line_items=entry["line_items"],
            evidence=evidence,
            uncertain_fields=entry["uncertain_fields"],
            bad_numeric_fields=entry["bad_numeric_fields"],
        )
        records.append(
            ParsedSpreadsheetRecord(
                sheet_name=sheet_name,
                row_number=entry["row_number"],
                mode="spreadsheet_map",
                raw_text="\n\n".join(entry["raw_texts"]),
                extracted=doc,
            )
        )
    return records


def extract_spreadsheet(
    file_path: Path,
    file_ext: str,
    *,
    max_rows: int = 50000,
    on_sheet_parsed: Callable[[ParsedSheetUnit, int], None] | None = None,
) -> ParsedSpreadsheet:
    """Parse every sheet of an XLSX, XLS, or CSV file, preserving sheet names and row numbers."""
    if not file_path.exists() or file_path.stat().st_size == 0:
        raise SpreadsheetParseError("EMPTY_FILE", "Spreadsheet file is missing or empty.")

    ext = file_ext.lower().lstrip(".")
    if ext == "xlsx":
        raw_sheets = _read_xlsx_sheets(file_path, max_rows=max_rows)
    elif ext == "xls":
        raw_sheets = _read_xls_sheets(file_path, max_rows=max_rows)
    elif ext == "csv":
        raw_sheets = _read_csv_sheet(file_path, max_rows=max_rows)
    else:
        raise SpreadsheetParseError("UNSUPPORTED_FILE_TYPE", f"Unsupported spreadsheet extension: {ext}")

    total_sheets = len(raw_sheets)
    if total_sheets == 0:
        raise SpreadsheetParseError("EMPTY_FILE", "Spreadsheet contains zero sheets.")

    units: list[ParsedSheetUnit] = []
    all_records: list[ParsedSpreadsheetRecord] = []

    for sheet_idx, (sheet_name, rows) in enumerate(raw_sheets, start=1):
        if not rows:
            unit = ParsedSheetUnit(
                unit_index=sheet_idx,
                sheet_name=sheet_name,
                mode="empty",
                row_count=0,
                raw_text="",
                meta={"sheet_name": sheet_name, "row_count": 0, "mode": "empty"},
            )
            units.append(unit)
            if on_sheet_parsed is not None:
                on_sheet_parsed(unit, total_sheets)
            continue

        header_info = _detect_header_row(rows)
        if header_info is not None:
            header_list_idx, col_map, raw_headers = header_info
            sheet_records = _parse_ledger_sheet(
                sheet_name,
                rows,
                header_list_idx,
                col_map,
                raw_headers,
            )
            sheet_text = "\n".join(
                f"Row {rnum}: " + " | ".join(c for c in cells if c)
                for rnum, cells in rows
            )
            unit = ParsedSheetUnit(
                unit_index=sheet_idx,
                sheet_name=sheet_name,
                mode="ledger",
                row_count=len(sheet_records),
                raw_text=sheet_text,
                meta={
                    "sheet_name": sheet_name,
                    "row_count": len(sheet_records),
                    "mode": "ledger",
                    "columns": list(col_map.values()),
                },
            )
            all_records.extend(sheet_records)
        else:
            # Mode B: visual single-invoice template sheet -> pass to Gemini
            sheet_text = "\n".join(
                f"Row {rnum}: " + " | ".join(c for c in cells if c)
                for rnum, cells in rows
            )
            unit = ParsedSheetUnit(
                unit_index=sheet_idx,
                sheet_name=sheet_name,
                mode="template",
                row_count=len(rows),
                raw_text=sheet_text,
                meta={
                    "sheet_name": sheet_name,
                    "row_count": len(rows),
                    "mode": "template",
                },
            )
            all_records.append(
                ParsedSpreadsheetRecord(
                    sheet_name=sheet_name,
                    row_number=rows[0][0],
                    mode="gemini_text",
                    raw_text=sheet_text,
                    extracted=None,
                )
            )

        units.append(unit)
        if on_sheet_parsed is not None:
            on_sheet_parsed(unit, total_sheets)

    if not all_records:
        raise SpreadsheetParseError(
            "EMPTY_FILE",
            "Spreadsheet contains no invoice/receipt data rows.",
        )

    return ParsedSpreadsheet(total_sheets=total_sheets, units=units, records=all_records)
