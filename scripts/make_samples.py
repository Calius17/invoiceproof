"""Synthetic invoices/receipts with ground truth. All names are invented."""
import csv, json, random, shutil, zipfile
from decimal import Decimal as D
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageFilter
from reportlab.pdfgen import canvas
from openpyxl import Workbook
import xlwt

random.seed(42)
OUT = Path("samples"); shutil.rmtree(OUT, ignore_errors=True); OUT.mkdir()
TRUTH = {}
ITEMS = [("A4 paper ream", "450.00"), ("Toner cartridge", "3200.00"), ("Surgical gloves box", "380.00"),
         ("Office chair", "5500.00"), ("Network cable 10m", "250.00"), ("Hand sanitizer 1L", "320.00")]
SUPPLIERS = ["Padma Office Supplies Ltd", "Meghna Medical Traders", "Surma Tech Distribution"]
CUSTOMER = "Demo Care Services Ltd"

def money(x): return str(D(x).quantize(D("0.01")))

def make(number, supplier, date, n=3, kind="invoice", tax_rate="0.15", total_off="0", **over):
    lines = []
    for name, price in random.sample(ITEMS, n):
        q = random.randint(1, 6)
        lines.append(dict(description=name, quantity=str(q), unit_price=price, amount=money(q * D(price))))
    sub = sum(D(l["amount"]) for l in lines)
    tax = (sub * D(tax_rate)).quantize(D("0.01"))
    d = dict(document_type=kind, invoice_number=number, invoice_date=date, supplier_name=supplier,
             customer_name=CUSTOMER if kind == "invoice" else None, subtotal=money(sub), tax=money(tax),
             total=money(sub + tax + D(total_off)), currency="BDT", line_items=lines)
    d.update(over)
    return d

def text_lines(d):
    out = ["TAX INVOICE" if d["document_type"] == "invoice" else "CASH RECEIPT", d["supplier_name"]]
    for label, key in [("Invoice No", "invoice_number"), ("Date", "invoice_date"), ("Bill To", "customer_name")]:
        if d[key]: out.append(f"{label}: {d[key]}")
    out += [f"Currency: {d['currency']}", "", f"{'Description':<24}{'Qty':>4}{'Unit Price':>12}{'Amount':>12}"]
    out += [f"{l['description']:<24}{l['quantity']:>4}{l['unit_price']:>12}{l['amount']:>12}" for l in d["line_items"]]
    out += ["", f"Subtotal: {d['subtotal']}", f"Tax (15%): {d['tax']}", f"Total: {d['total']}"]
    return out

def pdf(name, docs):
    c = canvas.Canvas(str(OUT / name), pagesize=(595, 842), invariant=1)
    for d in docs:
        y = 790
        for line in text_lines(d):
            c.setFont("Courier", 11); c.drawString(50, y, line); y -= 18
        c.showPage()
    c.save()

FONT = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", 26)
def page(d):
    im = Image.new("L", (1240, 1000), 255); dr = ImageDraw.Draw(im); y = 60
    for line in text_lines(d):
        dr.text((80, y), line, fill=20, font=FONT); y += 42
    return im

def degrade(im, angle, blur, noise):
    im = im.rotate(angle, expand=True, fillcolor=255).filter(ImageFilter.GaussianBlur(blur))
    px = im.load()
    for _ in range(int(im.width * im.height * noise)):
        px[random.randrange(im.width), random.randrange(im.height)] = random.randint(0, 180)
    return im

def add(name, docs, issues=()):
    TRUTH[name] = dict(documents=docs, expected_issues=list(issues))

a = make("POS-1001", SUPPLIERS[0], "2026-11-03"); pdf("01_invoice_clean.pdf", [a]); add("01_invoice_clean.pdf", [a])
b = make("MMT-2040", SUPPLIERS[1], "2026-11-07", total_off="50.00"); pdf("02_invoice_wrong_total.pdf", [b]); add("02_invoice_wrong_total.pdf", [b], ["total_mismatch"])
c_ = make(None, SUPPLIERS[2], "2026-11-09"); c_["invoice_number"] = None; pdf("03_invoice_missing_number.pdf", [c_]); add("03_invoice_missing_number.pdf", [c_], ["missing_invoice_number"])
a2 = dict(a); pdf("04_invoice_duplicate.pdf", [a2]); add("04_invoice_duplicate.pdf", [a2], ["duplicate_invoice_of_01 (same bytes: exact duplicate file)"])

m = [make(f"STD-30{i}", SUPPLIERS[2], f"2026-11-1{i}", n=2) for i in range(1, 4)]
pdf("05_three_invoices.pdf", m); add("05_three_invoices.pdf", m)

r = make("R-5521", "Karnaphuli Mart", "2026-11-12", n=2, kind="receipt")
degrade(page(r), 1.5, 0.6, 0.004).save(OUT / "06_receipt_photo.jpg", quality=55); add("06_receipt_photo.jpg", [r])
s = make("POS-1017", SUPPLIERS[0], "2026-11-15")
degrade(page(s), -2.5, 0.5, 0.006).save(OUT / "07_invoice_scan.png"); add("07_invoice_scan.png", [s])
s2 = make("MMT-2077", SUPPLIERS[1], "2026-11-16")
degrade(page(s2), 0.8, 0.7, 0.003).save(OUT / "08_scanned_only.pdf", resolution=150); add("08_scanned_only.pdf", [s2])
t = [make(f"MMT-21{i}0", SUPPLIERS[1], f"2026-11-2{i}", n=2) for i in (0, 1)]
pages = [degrade(page(x), 1.0, 0.4, 0.002) for x in t]
pages[0].save(OUT / "09_two_page.tiff", save_all=True, append_images=pages[1:], compression="tiff_deflate"); add("09_two_page.tiff", t)

# Register: one row per invoice, used for PDF-to-Excel cross-check
HEAD = ["Invoice No", "Date", "Supplier", "Customer", "Subtotal", "Tax", "Total", "Currency"]
def row(d): return [d["invoice_number"], d["invoice_date"], d["supplier_name"], d["customer_name"],
                    float(d["subtotal"]), float(d["tax"]), float(d["total"]), d["currency"]]
wrong_a = dict(a, total=money(D(a["total"]) - 100))
wb = Workbook(); ws = wb.active; ws.title = "November"; ws.append(HEAD)
for d in [wrong_a, m[0], m[1]]: ws.append(row(d))
extra = make("POS-1099", SUPPLIERS[0], "2026-11-28")
ws2 = wb.create_sheet("Late entries"); ws2.append(HEAD); ws2.append(row(extra))
wb.save(OUT / "10_register.xlsx")
add("10_register.xlsx", [wrong_a, m[0], m[1], extra], ["total of POS-1001 differs from 01_invoice_clean.pdf", "POS-1099 has no matching PDF"])

old = xlwt.Workbook(); sh = old.add_sheet("Register")
legacy = [make(f"STD-40{i}", SUPPLIERS[2], f"2026-10-0{i}", n=2) for i in (1, 2)]
for i, vals in enumerate([HEAD] + [row(d) for d in legacy]):
    for j, v in enumerate(vals): sh.write(i, j, v)
old.save(str(OUT / "11_legacy_register.xls")); add("11_legacy_register.xls", legacy)

csv_docs = [b, s]
with open(OUT / "12_register.csv", "w", newline="", encoding="utf-8") as f:
    w = csv.writer(f); w.writerow(HEAD)
    for d in csv_docs: w.writerow(row(d)[:4] + [d["subtotal"], d["tax"], d["total"], d["currency"]])
add("12_register.csv", csv_docs, ["MMT-2040 total does not equal subtotal + tax"])

(OUT / "13_corrupted.pdf").write_bytes(b"%PDF-1.7\nthis file is broken"); add("13_corrupted.pdf", [], ["corrupted_file"])
(OUT / "14_renamed_program.pdf").write_bytes(b"MZ" + bytes(200)); add("14_renamed_program.pdf", [], ["file_signature_mismatch"])
(OUT / "15_empty.csv").write_bytes(b""); add("15_empty.csv", [], ["empty_file"])

(OUT / "expected.json").write_text(json.dumps(TRUTH, indent=2), encoding="utf-8")
with zipfile.ZipFile("sample_documents.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for p in sorted(OUT.iterdir()): z.write(p, f"samples/{p.name}")
    z.write("make_samples.py", "scripts/make_samples.py")
