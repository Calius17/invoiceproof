"""Generate synthetic evaluation dataset in eval_data/ plus a 1,000-page PDF benchmark.

All company names, invoice numbers, and figures are completely invented.
Leaves samples/ and samples/expected.json untouched.
"""

from __future__ import annotations

import csv
import glob
import json
import random
from decimal import Decimal as D
from pathlib import Path

from openpyxl import Workbook
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SEED = 20261228
OUT_DIR = Path("eval_data")
REF_DATE_STR = "2026-12-28"

SUPPLIERS = [
    "Riverbend Office Supplies Ltd",
    "Delta Medical Equipment Corp",
    "Harborview Tech Distribution",
    "Greenleaf Packaging Co",
    "Summit Industrial Hardware Inc",
    "Northbridge Freight Logistics",
]
RECEIPT_MERCHANTS = [
    "Cornerstone Mart",
    "Metro Fuel & Auto",
    "City Roast Coffee",
    "Lakeside Pharmacy",
    "Express Print Shop",
    "Central Parking Garage",
]
CUSTOMERS = [
    "Beacon Care Services Ltd",
    "Oakridge Manufacturing Inc",
    "Solstice Retail Group",
    "Crestline Engineering PLC",
]
CATALOG = [
    ("A4 paper ream", "450.00"),
    ("Laser toner cartridge", "3200.00"),
    ("Surgical gloves box", "380.00"),
    ("Ergonomic office chair", "5500.00"),
    ("Cat6 Ethernet cable 10m", "250.00"),
    ("Hand sanitizer 1L", "320.00"),
    ("Thermal label roll", "180.00"),
    ("Packing tape 6-pack", "290.00"),
    ("LED desk lamp", "1450.00"),
    ("Whiteboard marker set", "210.00"),
    ("Steel bolt kit M8", "640.00"),
    ("USB-C docking station", "4200.00"),
    ("Safety goggles pair", "310.00"),
    ("Shipping carton large", "140.00"),
]
RECEIPT_ITEMS = [
    ("Bottled water case", "12.50"),
    ("Copy paper single pack", "8.75"),
    ("Diesel fuel liter", "1.45"),
    ("Espresso latte", "5.50"),
    ("Sandwich lunch box", "11.20"),
    ("First aid bandage roll", "6.40"),
    ("Document binding", "4.00"),
    ("Daily parking pass", "18.00"),
    ("Notebook spiral A5", "3.90"),
    ("Printer ink refill", "24.50"),
]


def money(value: D | str | int) -> str:
    return str(D(value).quantize(D("0.01")))


def make_doc(
    rng: random.Random,
    *,
    number: str | None,
    supplier: str,
    inv_date: str,
    currency: str = "USD",
    doc_type: str = "invoice",
    customer: str | None = None,
    n_items: int = 3,
    tax_rate: str = "0.10",
    discount: str = "0.00",
    shipping: str = "0.00",
    total_off: str = "0.00",
    line_amount_off_idx: int | None = None,
    line_amount_off: str = "0.00",
    subtotal_off: str = "0.00",
    layout: str = "classic",
    expected_issues: list[str] | None = None,
) -> dict:
    pool = RECEIPT_ITEMS if doc_type == "receipt" else CATALOG
    chosen = rng.sample(pool, min(n_items, len(pool)))
    lines: list[dict] = []
    for idx, (desc, unit_price) in enumerate(chosen):
        qty = rng.randint(1, 8)
        amt = D(qty) * D(unit_price)
        if line_amount_off_idx == idx:
            amt += D(line_amount_off)
        lines.append(
            {
                "description": desc,
                "quantity": str(qty),
                "unit_price": money(unit_price),
                "amount": money(amt),
            }
        )
    true_sub = sum((D(l["amount"]) for l in lines), D("0.00"))
    sub = true_sub + D(subtotal_off)
    tax = (sub * D(tax_rate)).quantize(D("0.01"))
    disc = D(discount)
    ship = D(shipping)
    total = sub + tax + ship - disc + D(total_off)

    doc: dict = {
        "document_type": doc_type,
        "invoice_number": number,
        "invoice_date": inv_date,
        "supplier_name": supplier,
        "customer_name": customer,
        "currency": currency,
        "subtotal": money(sub),
        "tax": money(tax),
        "discount": money(disc) if disc > 0 else None,
        "shipping": money(ship) if ship > 0 else None,
        "total": money(total),
        "line_items": lines,
        "layout": layout,
        "expected_issues": list(expected_issues or []),
    }
    return doc


def render_doc_text(doc: dict, *, page_header: str | None = None) -> list[str]:
    """Render a document into lines according to its layout style."""
    layout = doc.get("layout", "classic")
    lines: list[str] = []
    if page_header:
        lines.append(page_header)

    if layout == "modern":
        title = "INVOICE" if doc["document_type"] == "invoice" else "RECEIPT"
        lines.append(f"{doc['supplier_name']}   |   {title}")
        if doc["invoice_number"]:
            lines.append(f"INV #: {doc['invoice_number']}")
        if doc["invoice_date"]:
            lines.append(f"Issued: {doc['invoice_date']}")
        if doc["customer_name"]:
            lines.append(f"Customer: {doc['customer_name']}")
        if doc["currency"]:
            lines.append(f"Currency: {doc['currency']}")
        lines.append("-" * 60)
        lines.append(f"{'Item':<26}{'Qty':>5}{'Rate':>13}{'Line Total':>14}")
        for l in doc["line_items"]:
            lines.append(
                f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
            )
        lines.append("-" * 60)
        lines.append(f"Subtotal: {doc['subtotal']}")
        lines.append(f"Tax: {doc['tax']}")
        if doc.get("discount"):
            lines.append(f"Discount: {doc['discount']}")
        if doc.get("shipping"):
            lines.append(f"Shipping: {doc['shipping']}")
        lines.append(f"Amount Due: {doc['total']}")
    elif layout == "receipt":
        lines.append("CASH RECEIPT")
        lines.append(doc["supplier_name"])
        lines.append("=" * 38)
        if doc["invoice_number"]:
            lines.append(f"Receipt No: {doc['invoice_number']}")
        if doc["invoice_date"]:
            lines.append(f"Date: {doc['invoice_date']}")
        if doc["currency"]:
            lines.append(f"Currency: {doc['currency']}")
        lines.append("-" * 38)
        for l in doc["line_items"]:
            lines.append(
                f"{l['description']:<20} {l['quantity']:>2} {l['unit_price']:>6} {l['amount']:>7}"
            )
        lines.append("-" * 38)
        lines.append(f"Subtotal: {doc['subtotal']}")
        lines.append(f"VAT: {doc['tax']}")
        lines.append(f"TOTAL PAID: {doc['total']}")
        lines.append("=" * 38)
        lines.append("Thank you for your business!")
    elif layout == "detailed":
        lines.append("TAX INVOICE")
        lines.append(doc["supplier_name"])
        lines.append("*" * 60)
        if doc["invoice_number"]:
            lines.append(f"Invoice Number: {doc['invoice_number']}")
        if doc["invoice_date"]:
            lines.append(f"Date: {doc['invoice_date']}")
        if doc["customer_name"]:
            lines.append(f"Bill To: {doc['customer_name']}")
        if doc["currency"]:
            lines.append(f"Currency: {doc['currency']}")
        lines.append("")
        lines.append(f"{'Description':<26}{'Qty':>5}{'Unit Price':>13}{'Amount':>14}")
        lines.append("-" * 58)
        for l in doc["line_items"]:
            lines.append(
                f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
            )
        lines.append("-" * 58)
        lines.append(f"Subtotal: {doc['subtotal']}")
        if doc.get("discount"):
            lines.append(f"Discount: -{doc['discount']}")
        if doc.get("shipping"):
            lines.append(f"Shipping: {doc['shipping']}")
        lines.append(f"Tax: {doc['tax']}")
        lines.append(f"Grand Total: {doc['total']}")
    elif layout == "letter":
        lines.append("INVOICE")
        lines.append(f"From: {doc['supplier_name']}")
        if doc["customer_name"]:
            lines.append(f"Bill To: {doc['customer_name']}")
        if doc["invoice_number"]:
            lines.append(f"Reference / Invoice No: {doc['invoice_number']}")
        if doc["invoice_date"]:
            lines.append(f"Date: {doc['invoice_date']}")
        if doc["currency"]:
            lines.append(f"Currency: {doc['currency']}")
        lines.append("")
        lines.append("Please remit payment for the following items:")
        for l in doc["line_items"]:
            lines.append(
                f"- {l['description']}: {l['quantity']} x {l['unit_price']} = {l['amount']}"
            )
        lines.append("")
        lines.append(f"Subtotal: {doc['subtotal']}")
        lines.append(f"Tax: {doc['tax']}")
        lines.append(f"Total Due: {doc['total']}")
    else:  # classic
        title = "TAX INVOICE" if doc["document_type"] == "invoice" else "CASH RECEIPT"
        lines.append(title)
        lines.append(doc["supplier_name"])
        if doc["invoice_number"]:
            lines.append(f"Invoice No: {doc['invoice_number']}")
        if doc["invoice_date"]:
            lines.append(f"Date: {doc['invoice_date']}")
        if doc["customer_name"]:
            lines.append(f"Bill To: {doc['customer_name']}")
        if doc["currency"]:
            lines.append(f"Currency: {doc['currency']}")
        lines.append("")
        lines.append(f"{'Description':<26}{'Qty':>5}{'Unit Price':>13}{'Amount':>14}")
        for l in doc["line_items"]:
            lines.append(
                f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
            )
        lines.append("")
        lines.append(f"Subtotal: {doc['subtotal']}")
        lines.append(f"Tax: {doc['tax']}")
        if doc.get("discount"):
            lines.append(f"Discount: {doc['discount']}")
        if doc.get("shipping"):
            lines.append(f"Shipping: {doc['shipping']}")
        lines.append(f"Total: {doc['total']}")
    return lines


def _pdf_escape(text: str) -> bytes:
    safe = text.encode("latin-1", errors="replace").decode("latin-1")
    safe = safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return safe.encode("latin-1")


def write_multipage_pdf(path: Path, page_lines_list: list[list[str]], *, font_name: str = "Courier") -> None:
    """Write a valid multi-page text PDF using only raw PDF objects (no reportlab needed)."""
    n_pages = len(page_lines_list)
    # Object numbering:
    # 1: Catalog
    # 2: Pages
    # 3: Font
    # For each page i in 0..n_pages-1:
    #   page_obj_id = 4 + 2*i
    #   content_obj_id = 5 + 2*i
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]

    def add_obj(data: bytes) -> None:
        offsets.append(len(out))
        obj_id = len(offsets) - 1
        out.extend(f"{obj_id} 0 obj\n".encode("ascii"))
        out.extend(data)
        out.extend(b"\nendobj\n")

    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n_pages))
    add_obj(b"<< /Type /Catalog /Pages 2 0 R >>")
    add_obj(f"<< /Type /Pages /Kids [{kids}] /Count {n_pages} >>".encode("ascii"))
    add_obj(f"<< /Type /Font /Subtype /Type1 /BaseFont /{font_name} >>".encode("ascii"))

    for i, lines in enumerate(page_lines_list):
        page_obj_id = 4 + 2 * i
        content_obj_id = page_obj_id + 1
        stream_parts = [b"BT", b"/F1 10 Tf", b"42 785 Td"]
        for idx, line in enumerate(lines):
            if idx > 0:
                stream_parts.append(b"0 -15 Td")
            stream_parts.append(b"(" + _pdf_escape(line) + b") Tj")
        stream_parts.append(b"ET")
        stream = b"\n".join(stream_parts)

        add_obj(
            (
                f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_obj_id} 0 R >>"
            ).encode("ascii")
        )
        add_obj(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii") + stream + b"\nendstream"
        )

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    path.write_bytes(bytes(out))


def _load_mono_font(size: int = 24) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
    ]
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size)
    found = glob.glob("/usr/share/fonts/**/*.ttf", recursive=True)
    if found:
        return ImageFont.truetype(found[0], size)
    return ImageFont.load_default()


def render_page_image(lines: list[str], *, font_size: int = 24, width: int = 1280) -> Image.Image:
    font = _load_mono_font(font_size)
    line_h = int(font_size * 1.65)
    height = max(700, 120 + len(lines) * line_h)
    im = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(im)
    y = 60
    for line in lines:
        draw.text((64, y), line, fill=18, font=font)
        y += line_h
    return im


def degrade_image(
    im: Image.Image,
    rng: random.Random,
    *,
    angle: float = 0.0,
    blur: float = 0.0,
    noise: float = 0.0,
    low_contrast: bool = False,
    shadow: bool = False,
) -> Image.Image:
    if shadow:
        px = im.load()
        w, h = im.size
        for x in range(w):
            darken = int(42 * (x / max(1, w)))
            for y in range(h):
                val = px[x, y]
                px[x, y] = max(0, val - darken)
    if low_contrast:
        im = im.point(lambda p: int(115 + (p - 128) * 0.45))
    if abs(angle) > 0.01:
        im = im.rotate(angle, expand=True, fillcolor=245 if low_contrast else 255)
    if blur > 0:
        im = im.filter(ImageFilter.GaussianBlur(blur))
    if noise > 0:
        px = im.load()
        w, h = im.size
        for _ in range(int(w * h * noise)):
            px[rng.randrange(w), rng.randrange(h)] = rng.randint(0, 185)
    return im


def _strip_meta(doc: dict) -> dict:
    """Keep ground-truth fields cleanly separated from layout helper keys."""
    return {
        k: v
        for k, v in doc.items()
        if k != "layout"
    }


def _row_from_doc(doc: dict, *, numeric_as_float: bool = False) -> list:
    def num(v: str | None):
        if v is None:
            return None
        return float(v) if numeric_as_float else v

    return [
        doc["invoice_number"],
        doc["invoice_date"],
        doc["supplier_name"],
        doc["customer_name"],
        num(doc["subtotal"]),
        num(doc["tax"]),
        num(doc["total"]),
        doc["currency"],
    ]


def generate_benchmark_1000_pdf(out_path: Path) -> dict:
    """Generate a separate 1,000-page PDF representing 500 two-page invoices."""
    rng = random.Random(SEED + 999)
    pages: list[list[str]] = []
    for i in range(1, 501):
        supplier = SUPPLIERS[i % len(SUPPLIERS)]
        customer = CUSTOMERS[i % len(CUSTOMERS)]
        inv_num = f"B1K-{i:04d}"
        month = ((i - 1) % 11) + 1
        day = ((i - 1) % 27) + 1
        inv_date = f"2026-{month:02d}-{day:02d}"
        doc = make_doc(
            rng,
            number=inv_num,
            supplier=supplier,
            inv_date=inv_date,
            currency="USD",
            customer=customer,
            n_items=4,
            layout="classic",
        )
        p1 = [
            f"Page 1 of 2",
            "TAX INVOICE",
            supplier,
            f"Invoice No: {inv_num}",
            f"Date: {inv_date}",
            f"Bill To: {customer}",
            "Currency: USD",
            "",
            f"{'Description':<26}{'Qty':>5}{'Unit Price':>13}{'Amount':>14}",
        ]
        for l in doc["line_items"][:2]:
            p1.append(
                f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
            )
        p1.append("")
        p1.append("Continued on page 2...")

        p2 = [
            f"Page 2 of 2",
            f"Invoice No: {inv_num}",
            f"{'Description':<26}{'Qty':>5}{'Unit Price':>13}{'Amount':>14}",
        ]
        for l in doc["line_items"][2:]:
            p2.append(
                f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
            )
        p2.extend(
            [
                "",
                f"Subtotal: {doc['subtotal']}",
                f"Tax: {doc['tax']}",
                f"Total: {doc['total']}",
                "Thank you for your business.",
            ]
        )
        pages.append(p1)
        pages.append(p2)

    write_multipage_pdf(out_path, pages, font_name="Courier")
    return {
        "filename": out_path.name,
        "total_pages": len(pages),
        "expected_segments": 500,
        "size_bytes": out_path.stat().st_size,
    }


def main() -> None:
    rng = random.Random(SEED)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files_truth: dict[str, dict] = {}
    valid_doc_count = 0

    def register(
        filename: str,
        docs: list[dict],
        *,
        file_expected_issues: list[str] | None = None,
        expected_error_code: str | None = None,
        expected_status: str = "completed",
        notes: str = "",
        category: str = "",
    ) -> None:
        nonlocal valid_doc_count
        cleaned_docs = [_strip_meta(d) for d in docs]
        valid_doc_count += len(cleaned_docs)
        files_truth[filename] = {
            "category": category,
            "expected_status": expected_status,
            "expected_error_code": expected_error_code,
            "expected_issues": list(file_expected_issues or []),
            "notes": notes,
            "documents": cleaned_docs,
        }

    # ------------------------------------------------------------------
    # A. Clean digital PDFs (varied layouts, currencies, discount/shipping)
    # ------------------------------------------------------------------
    digital_specs = [
        ("01_inv_classic_usd.pdf", "INV-E1001", SUPPLIERS[0], "2026-09-02", "USD", "classic", "Courier", {}),
        ("02_inv_modern_eur.pdf", "INV-E1002", SUPPLIERS[1], "2026-09-08", "EUR", "modern", "Helvetica", {}),
        ("03_inv_detailed_gbp.pdf", "INV-E1003", SUPPLIERS[2], "2026-09-14", "GBP", "detailed", "Courier", {"discount": "50.00", "shipping": "35.00"}),
        ("04_inv_letter_bdt.pdf", "INV-E1004", SUPPLIERS[3], "2026-09-19", "BDT", "letter", "Times-Roman", {"tax_rate": "0.15"}),
        ("05_inv_classic_cross_pdf.pdf", "INV-E1005", SUPPLIERS[4], "2026-09-25", "USD", "classic", "Courier", {}),
        ("06_inv_modern_bdt.pdf", "INV-E1006", SUPPLIERS[5], "2026-10-03", "BDT", "modern", "Helvetica", {"tax_rate": "0.15"}),
        ("07_inv_detailed_usd.pdf", "INV-E1007", SUPPLIERS[0], "2026-10-11", "USD", "detailed", "Courier", {"discount": "25.00", "shipping": "40.00"}),
        ("08_inv_classic_eur.pdf", "INV-E1008", SUPPLIERS[1], "2026-10-16", "EUR", "classic", "Courier", {"tax_rate": "0.20"}),
        ("09_receipt_clean_no_num.pdf", None, RECEIPT_MERCHANTS[0], "2026-10-18", "USD", "receipt", "Courier", {"doc_type": "receipt", "customer": None}),
        ("10_receipt_clean_with_num.pdf", "RCP-2001", RECEIPT_MERCHANTS[1], "2026-10-21", "USD", "receipt", "Courier", {"doc_type": "receipt", "customer": None}),
        ("11_receipt_modern_gbp.pdf", None, RECEIPT_MERCHANTS[2], "2026-10-25", "GBP", "receipt", "Helvetica", {"doc_type": "receipt", "customer": None}),
        ("12_inv_letter_usd.pdf", "INV-E1012", SUPPLIERS[2], "2026-10-29", "USD", "letter", "Times-Roman", {}),
    ]
    saved_for_dup = None
    saved_for_crosscheck = None
    for fname, num, sup, dt, cur, lay, font, kw in digital_specs:
        d = make_doc(
            rng,
            number=num,
            supplier=sup,
            inv_date=dt,
            currency=cur,
            layout=lay,
            customer=kw.pop("customer", CUSTOMERS[rng.randrange(len(CUSTOMERS))]),
            n_items=rng.randint(2, 4),
            **kw,
        )
        write_multipage_pdf(OUT_DIR / fname, [render_doc_text(d)], font_name=font)
        register(fname, [d], category="digital_pdf_clean", notes=f"layout={lay}, font={font}")
        if fname == "01_inv_classic_usd.pdf":
            saved_for_dup = d
        if fname == "05_inv_classic_cross_pdf.pdf":
            saved_for_crosscheck = d

    # ------------------------------------------------------------------
    # B. Digital PDFs with planted validation errors
    # ------------------------------------------------------------------
    err_total = make_doc(
        rng, number="INV-E2001", supplier=SUPPLIERS[0], inv_date="2026-11-01",
        currency="USD", customer=CUSTOMERS[0], total_off="75.00", layout="classic",
        expected_issues=["TOTAL_MATH_MISMATCH"],
    )
    write_multipage_pdf(OUT_DIR / "13_err_total_mismatch.pdf", [render_doc_text(err_total)])
    register("13_err_total_mismatch.pdf", [err_total], file_expected_issues=["TOTAL_MATH_MISMATCH"], category="planted_error")

    err_line_math = make_doc(
        rng, number="INV-E2002", supplier=SUPPLIERS[1], inv_date="2026-11-02",
        currency="USD", customer=CUSTOMERS[1], n_items=3,
        line_amount_off_idx=1, line_amount_off="30.00", layout="modern",
        expected_issues=["LINE_ITEM_MATH_MISMATCH"],
    )
    write_multipage_pdf(OUT_DIR / "14_err_line_item_math.pdf", [render_doc_text(err_line_math)], font_name="Helvetica")
    register("14_err_line_item_math.pdf", [err_line_math], file_expected_issues=["LINE_ITEM_MATH_MISMATCH"], category="planted_error")

    err_line_sum = make_doc(
        rng, number="INV-E2003", supplier=SUPPLIERS[2], inv_date="2026-11-04",
        currency="EUR", customer=CUSTOMERS[2], n_items=3,
        subtotal_off="120.00", layout="classic",
        expected_issues=["LINE_SUM_MISMATCH"],
    )
    write_multipage_pdf(OUT_DIR / "15_err_line_sum_mismatch.pdf", [render_doc_text(err_line_sum)])
    register("15_err_line_sum_mismatch.pdf", [err_line_sum], file_expected_issues=["LINE_SUM_MISMATCH"], category="planted_error")

    err_missing_num = make_doc(
        rng, number=None, supplier=SUPPLIERS[3], inv_date="2026-11-06",
        currency="USD", customer=CUSTOMERS[0], layout="classic",
        expected_issues=["MISSING_REQUIRED_FIELD"],
    )
    write_multipage_pdf(OUT_DIR / "16_err_missing_inv_num.pdf", [render_doc_text(err_missing_num)])
    register("16_err_missing_inv_num.pdf", [err_missing_num], file_expected_issues=["MISSING_REQUIRED_FIELD"], category="planted_error")

    err_missing_cust = make_doc(
        rng, number="INV-E2005", supplier=SUPPLIERS[4], inv_date="2026-11-07",
        currency="USD", customer=None, layout="classic",
        expected_issues=["MISSING_REQUIRED_FIELD"],
    )
    write_multipage_pdf(OUT_DIR / "17_err_missing_customer.pdf", [render_doc_text(err_missing_cust)])
    register("17_err_missing_customer.pdf", [err_missing_cust], file_expected_issues=["MISSING_REQUIRED_FIELD"], category="planted_error")

    err_future = make_doc(
        rng, number="INV-E2006", supplier=SUPPLIERS[5], inv_date="2027-06-15",
        currency="USD", customer=CUSTOMERS[3], layout="modern",
        expected_issues=["FUTURE_DATE"],
    )
    write_multipage_pdf(OUT_DIR / "18_err_future_date.pdf", [render_doc_text(err_future)], font_name="Helvetica")
    register("18_err_future_date.pdf", [err_future], file_expected_issues=["FUTURE_DATE"], category="planted_error")

    err_impossible = make_doc(
        rng, number="INV-E2007", supplier=SUPPLIERS[0], inv_date="2026-02-30",
        currency="USD", customer=CUSTOMERS[1], layout="classic",
        expected_issues=["IMPOSSIBLE_DATE"],
    )
    write_multipage_pdf(OUT_DIR / "19_err_impossible_date.pdf", [render_doc_text(err_impossible)])
    register("19_err_impossible_date.pdf", [err_impossible], file_expected_issues=["IMPOSSIBLE_DATE"], category="planted_error")

    # Duplicate invoice (different layout/bytes from 01_inv_classic_usd.pdf so SHA-256 differs!)
    assert saved_for_dup is not None
    dup_doc = dict(saved_for_dup, layout="modern", expected_issues=["DUPLICATE_INVOICE"])
    write_multipage_pdf(OUT_DIR / "20_err_duplicate_invoice.pdf", [render_doc_text(dup_doc)], font_name="Helvetica")
    register(
        "20_err_duplicate_invoice.pdf",
        [dup_doc],
        file_expected_issues=["DUPLICATE_INVOICE"],
        category="planted_error",
        notes="Same supplier + invoice_number as 01_inv_classic_usd.pdf with different bytes/layout.",
    )

    # ------------------------------------------------------------------
    # C. One multi-invoice PDF (6 pages -> 4 segments)
    # ------------------------------------------------------------------
    mi_1 = make_doc(
        rng, number="MI-3001", supplier=SUPPLIERS[0], inv_date="2026-11-10",
        currency="USD", customer=CUSTOMERS[0], n_items=4, layout="classic",
    )
    mi_1_p1 = [
        "Page 1 of 2", "TAX INVOICE", mi_1["supplier_name"],
        f"Invoice No: {mi_1['invoice_number']}", f"Date: {mi_1['invoice_date']}",
        f"Bill To: {mi_1['customer_name']}", f"Currency: {mi_1['currency']}", "",
        f"{'Description':<26}{'Qty':>5}{'Unit Price':>13}{'Amount':>14}",
    ] + [
        f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
        for l in mi_1["line_items"][:2]
    ] + ["", "Continued on page 2..."]
    mi_1_p2 = [
        "Page 2 of 2", f"Invoice No: {mi_1['invoice_number']}",
        f"{'Description':<26}{'Qty':>5}{'Unit Price':>13}{'Amount':>14}",
    ] + [
        f"{l['description']:<26}{l['quantity']:>5}{l['unit_price']:>13}{l['amount']:>14}"
        for l in mi_1["line_items"][2:]
    ] + ["", f"Subtotal: {mi_1['subtotal']}", f"Tax: {mi_1['tax']}", f"Total: {mi_1['total']}"]

    mi_2 = make_doc(
        rng, number="MI-3002", supplier=RECEIPT_MERCHANTS[3], inv_date="2026-11-11",
        currency="USD", doc_type="receipt", customer=None, n_items=2, layout="receipt",
    )
    mi_blank = ["", "   "]
    mi_3 = make_doc(
        rng, number="MI-3003", supplier=SUPPLIERS[2], inv_date="2026-11-12",
        currency="EUR", customer=CUSTOMERS[2], n_items=3, layout="modern",
    )
    mi_4 = make_doc(
        rng, number="MI-3004", supplier=SUPPLIERS[4], inv_date="2026-11-13",
        currency="GBP", customer=CUSTOMERS[3], n_items=2, layout="classic",
    )
    write_multipage_pdf(
        OUT_DIR / "21_multi_invoices.pdf",
        [mi_1_p1, mi_1_p2, render_doc_text(mi_2), mi_blank, render_doc_text(mi_3), render_doc_text(mi_4)],
    )
    register(
        "21_multi_invoices.pdf",
        [mi_1, mi_2, mi_3, mi_4],
        category="multi_invoice_pdf",
        notes="6 pages: 2-page invoice + 1-page receipt + blank separator + 2 single-page invoices -> 4 segments.",
    )

    # ------------------------------------------------------------------
    # D. Poor images: JPG, PNG, Scanned PDF, Single & Multi-frame TIFF
    # ------------------------------------------------------------------
    img_specs = [
        ("22_poor_receipt_rotated.jpg", "jpg", "RCP-4001", RECEIPT_MERCHANTS[4], "2026-11-14", "USD", "receipt", None, {"angle": 2.2, "blur": 0.7, "noise": 0.006, "quality": 45}),
        ("23_poor_receipt_shadow.jpg", "jpg", None, RECEIPT_MERCHANTS[5], "2026-11-15", "USD", "receipt", None, {"angle": -1.5, "blur": 0.8, "noise": 0.008, "shadow": True, "quality": 38}),
        ("24_poor_inv_skewed.png", "png", "INV-E4003", SUPPLIERS[0], "2026-11-16", "USD", "invoice", CUSTOMERS[0], {"angle": -3.0, "blur": 0.6, "noise": 0.007}),
        ("25_poor_inv_low_contrast.png", "png", "INV-E4004", SUPPLIERS[1], "2026-11-17", "EUR", "invoice", CUSTOMERS[1], {"angle": 1.2, "blur": 0.9, "noise": 0.005, "low_contrast": True}),
        ("26_poor_inv_wrong_total.png", "png", "INV-E4005", SUPPLIERS[2], "2026-11-18", "USD", "invoice", CUSTOMERS[2], {"angle": 0.8, "blur": 0.5, "noise": 0.004, "total_off": "40.00", "expected_issues": ["TOTAL_MATH_MISMATCH"]}),
        ("27_scanned_blurry.pdf", "spdf", "INV-E4006", SUPPLIERS[3], "2026-11-19", "BDT", "invoice", CUSTOMERS[3], {"angle": 1.4, "blur": 1.0, "noise": 0.005, "tax_rate": "0.15"}),
        ("28_scanned_noisy.pdf", "spdf", "INV-E4007", SUPPLIERS[4], "2026-11-20", "USD", "invoice", CUSTOMERS[0], {"angle": -2.0, "blur": 0.6, "noise": 0.012}),
        ("29_single_scan.tiff", "tiff1", "INV-E4008", SUPPLIERS[5], "2026-11-21", "GBP", "invoice", CUSTOMERS[1], {"angle": 1.8, "blur": 0.5, "noise": 0.004}),
    ]
    for fname, fmt, num, sup, dt, cur, dtype, cust, opts in img_specs:
        d = make_doc(
            rng,
            number=num,
            supplier=sup,
            inv_date=dt,
            currency=cur,
            doc_type=dtype,
            customer=cust,
            n_items=2 if dtype == "receipt" else 3,
            layout="receipt" if dtype == "receipt" else "classic",
            tax_rate=opts.get("tax_rate", "0.10"),
            total_off=opts.get("total_off", "0.00"),
            expected_issues=opts.get("expected_issues"),
        )
        im = render_page_image(render_doc_text(d), font_size=24, width=1080 if dtype == "receipt" else 1320)
        deg = degrade_image(
            im, rng,
            angle=opts.get("angle", 0.0),
            blur=opts.get("blur", 0.0),
            noise=opts.get("noise", 0.0),
            low_contrast=opts.get("low_contrast", False),
            shadow=opts.get("shadow", False),
        )
        out_path = OUT_DIR / fname
        if fmt == "jpg":
            deg.save(out_path, format="JPEG", quality=opts.get("quality", 45))
        elif fmt == "png":
            deg.save(out_path, format="PNG")
        elif fmt == "spdf":
            deg.save(out_path, format="PDF", resolution=150)
        elif fmt == "tiff1":
            deg.save(out_path, format="TIFF", compression="tiff_deflate")
        register(
            fname,
            [d],
            file_expected_issues=opts.get("expected_issues"),
            category="poor_image",
        )

    # Multi-frame TIFF (2 invoices)
    tf_docs = [
        make_doc(rng, number="INV-E4009", supplier=SUPPLIERS[0], inv_date="2026-11-22", currency="USD", customer=CUSTOMERS[0], n_items=2),
        make_doc(rng, number="INV-E4010", supplier=SUPPLIERS[2], inv_date="2026-11-23", currency="EUR", customer=CUSTOMERS[2], n_items=2),
    ]
    tf_imgs = [
        degrade_image(render_page_image(render_doc_text(td)), rng, angle=1.1 * (1 if i == 0 else -1), blur=0.5, noise=0.003)
        for i, td in enumerate(tf_docs)
    ]
    tf_imgs[0].save(OUT_DIR / "30_multiframe_scan.tiff", save_all=True, append_images=tf_imgs[1:], compression="tiff_deflate")
    register("30_multiframe_scan.tiff", tf_docs, category="poor_image", notes="2-frame TIFF")

    # ------------------------------------------------------------------
    # E. Spreadsheets: XLSX (multi-sheet + template), XLS, CSV
    # ------------------------------------------------------------------
    HEAD = ["Invoice No", "Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"]
    assert saved_for_crosscheck is not None
    mismatch_row = dict(
        saved_for_crosscheck,
        total=money(D(saved_for_crosscheck["total"]) - D("100.00")),
        expected_issues=["CROSSCHECK_MISMATCH", "TOTAL_MATH_MISMATCH"],
    )
    xlsx_docs_s1 = [
        mismatch_row,
        make_doc(rng, number="INV-E5001", supplier=SUPPLIERS[1], inv_date="2026-11-24", currency="USD", customer=CUSTOMERS[1], n_items=2),
        make_doc(rng, number="INV-E5002", supplier=SUPPLIERS[2], inv_date="2026-11-25", currency="EUR", customer=CUSTOMERS[2], n_items=2),
    ]
    xlsx_docs_s2 = [
        make_doc(rng, number="INV-E5003", supplier=SUPPLIERS[3], inv_date="2026-11-26", currency="USD", customer=CUSTOMERS[3], n_items=2),
        make_doc(rng, number="INV-E5004", supplier=SUPPLIERS[4], inv_date="2026-11-27", currency="GBP", customer=CUSTOMERS[0], n_items=2),
    ]
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "Register"
    ws1.append(HEAD)
    for d in xlsx_docs_s1:
        ws1.append(_row_from_doc(d, numeric_as_float=True))
    ws2 = wb.create_sheet("LateEntries")
    ws2.append(HEAD)
    for d in xlsx_docs_s2:
        ws2.append(_row_from_doc(d, numeric_as_float=True))
    wb.save(OUT_DIR / "31_register_multisheet.xlsx")
    register(
        "31_register_multisheet.xlsx",
        xlsx_docs_s1 + xlsx_docs_s2,
        file_expected_issues=["CROSSCHECK_MISMATCH", "TOTAL_MATH_MISMATCH"],
        category="spreadsheet_xlsx",
        notes="2 ledger sheets (5 rows); INV-E1005 total intentionally differs by -100.00 from 05_inv_classic_cross_pdf.pdf.",
    )

    # Single-invoice template XLSX (exercises gemini_text path inside spreadsheet!)
    tpl_doc = make_doc(
        rng, number="TPL-5100", supplier=SUPPLIERS[5], inv_date="2026-11-28",
        currency="USD", customer=CUSTOMERS[2], n_items=2, layout="classic",
    )
    wb_tpl = Workbook()
    ws_tpl = wb_tpl.active
    ws_tpl.title = "InvoiceForm"
    for line in render_doc_text(tpl_doc):
        ws_tpl.append([line])
    wb_tpl.save(OUT_DIR / "32_template_invoice.xlsx")
    register("32_template_invoice.xlsx", [tpl_doc], category="spreadsheet_template", notes="Free-form single-invoice XLSX sheet")

    # CSV ledger (with leading-zero invoice number + 1 math error + 1 future date)
    csv_docs = [
        make_doc(rng, number="00520", supplier=SUPPLIERS[0], inv_date="2026-12-01", currency="USD", customer=CUSTOMERS[0], n_items=2),
        make_doc(rng, number="CSV-5202", supplier=SUPPLIERS[1], inv_date="2026-12-02", currency="EUR", customer=CUSTOMERS[1], total_off="25.00", expected_issues=["TOTAL_MATH_MISMATCH"]),
        make_doc(rng, number="CSV-5203", supplier=SUPPLIERS[2], inv_date="2027-02-01", currency="USD", customer=CUSTOMERS[2], expected_issues=["FUTURE_DATE"]),
    ]
    with (OUT_DIR / "33_register.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(HEAD)
        for d in csv_docs:
            w.writerow(_row_from_doc(d, numeric_as_float=False))
    register(
        "33_register.csv",
        csv_docs,
        file_expected_issues=["TOTAL_MATH_MISMATCH", "FUTURE_DATE"],
        category="spreadsheet_csv",
        notes="Includes leading-zero 00520, total mismatch, and future date.",
    )

    # Legacy XLS (use xlwt if available, otherwise copy/note)
    try:
        import xlwt  # type: ignore[import-untyped]

        xls_docs = [
            make_doc(rng, number="XLS-6001", supplier=SUPPLIERS[3], inv_date="2026-10-05", currency="USD", customer=CUSTOMERS[0], n_items=2),
            make_doc(rng, number="XLS-6002", supplier=SUPPLIERS[4], inv_date="2026-10-06", currency="GBP", customer=CUSTOMERS[1], n_items=2),
        ]
        old_wb = xlwt.Workbook()
        sh = old_wb.add_sheet("LegacyRegister")
        for col_i, h in enumerate(HEAD):
            sh.write(0, col_i, h)
        for row_i, d in enumerate(xls_docs, start=1):
            for col_i, val in enumerate(_row_from_doc(d, numeric_as_float=True)):
                sh.write(row_i, col_i, val)
        old_wb.save(str(OUT_DIR / "34_legacy_register.xls"))
        register("34_legacy_register.xls", xls_docs, category="spreadsheet_xls")
    except ImportError:
        print("NOTE: xlwt not installed in this environment; skipping 34_legacy_register.xls generation.")

    # Extra digital receipts/invoices to push well above 40 records cleanly
    extra_specs = [
        ("35_inv_classic_bdt_clean.pdf", "INV-E7001", SUPPLIERS[0], "2026-12-05", "BDT", "invoice", CUSTOMERS[0], "classic"),
        ("36_receipt_coffee_clean.pdf", "RCP-7002", RECEIPT_MERCHANTS[2], "2026-12-06", "USD", "receipt", None, "receipt"),
        ("37_inv_modern_usd_clean.pdf", "INV-E7003", SUPPLIERS[5], "2026-12-08", "USD", "invoice", CUSTOMERS[3], "modern"),
    ]
    for fname, num, sup, dt, cur, dtype, cust, lay in extra_specs:
        d = make_doc(
            rng, number=num, supplier=sup, inv_date=dt, currency=cur,
            doc_type=dtype, customer=cust, n_items=2 if dtype == "receipt" else 3, layout=lay,
        )
        write_multipage_pdf(OUT_DIR / fname, [render_doc_text(d)])
        register(fname, [d], category="digital_pdf_clean")

    # ------------------------------------------------------------------
    # F. Corrupted / invalid files
    # ------------------------------------------------------------------
    (OUT_DIR / "38_corrupt_truncated.pdf").write_bytes(b"%PDF-1.7\n%corrupted truncated bytes")
    register("38_corrupt_truncated.pdf", [], expected_status="failed", expected_error_code="CORRUPT_FILE", category="corrupt_file")

    (OUT_DIR / "39_corrupt_renamed_exe.pdf").write_bytes(b"MZ\x90\x00" + bytes(180))
    register("39_corrupt_renamed_exe.pdf", [], expected_status="rejected", expected_error_code="UNSUPPORTED_FILE_TYPE", category="corrupt_file")

    (OUT_DIR / "40_corrupt_empty.csv").write_bytes(b"")
    register("40_corrupt_empty.csv", [], expected_status="rejected", expected_error_code="EMPTY_FILE", category="corrupt_file")

    (OUT_DIR / "41_corrupt_bad_image.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"broken png payload")
    register("41_corrupt_bad_image.png", [], expected_status="failed", expected_error_code="CORRUPT_FILE", category="corrupt_file")

    (OUT_DIR / "42_corrupt_bad_xlsx.xlsx").write_bytes(b"not a zip archive at all")
    register("42_corrupt_bad_xlsx.xlsx", [], expected_status="rejected", expected_error_code="UNSUPPORTED_FILE_TYPE", category="corrupt_file")

    # ------------------------------------------------------------------
    # G. Separate 1,000-page PDF benchmark
    # ------------------------------------------------------------------
    bench_meta = generate_benchmark_1000_pdf(OUT_DIR / "bench_1000_pages.pdf")

    manifest = {
        "synthetic_data_disclosure": "All invoices, receipts, suppliers, customers, and figures in eval_data/ are synthetically generated.",
        "seed": SEED,
        "reference_date": REF_DATE_STR,
        "total_labeled_records": valid_doc_count,
        "total_files": len(files_truth),
        "benchmark_1000_pdf": bench_meta,
        "files": files_truth,
    }
    (OUT_DIR / "expected.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"Generated {len(files_truth)} eval files ({valid_doc_count} labeled invoices/receipts) + {bench_meta['filename']} ({bench_meta['total_pages']} pages, {bench_meta['size_bytes']} bytes).")


if __name__ == "__main__":
    main()
