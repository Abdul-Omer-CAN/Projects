"""Synthetic invoice generator.

Creates realistic invoice PDFs plus a matching label (answer key) for each one,
so extraction accuracy can be measured exactly.

Key idea: the label holds what is PRINTED on the invoice, including any planted
mistake. The AI's job is to read the page faithfully; catching the mistake is
the validator's job. Each label also lists the issue codes the validator
should report, so both stages can be tested.

Usage:
    python -m invoice_pipeline.synthetic --count 30 --seed 42 --out data/generated
"""

import argparse
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

CENT = Decimal("0.01")

# ---------------------------------------------------------------------------
# Fictional vendors and customers (any resemblance to real companies is accidental)
# ---------------------------------------------------------------------------
VENDORS = [
    ("Northwind Office Supply", "418 Harbour St, Toronto, ON M5J 2L1", "office"),
    ("Bluepeak Logistics", "77 Cargo Way, Mississauga, ON L4T 3W2", "logistics"),
    ("Cedar & Pine Furniture Co.", "1290 Elm Ave, Vancouver, BC V6B 1A1", "furniture"),
    ("Brightline IT Services", "55 Queen St W, Suite 900, Toronto, ON M5H 2M9", "it"),
    ("Granite Ridge Catering", "8 Market Lane, Ottawa, ON K1N 5T2", "catering"),
    ("Silverleaf Cleaning Ltd.", "340 King St E, Hamilton, ON L8N 1B9", "cleaning"),
    ("Redwood Print House", "16 Press Rd, Montreal, QC H3B 2Y5", "print"),
    ("Clearwater Facilities Group", "902 Lakeshore Blvd, Burlington, ON L7S 1A3", "cleaning"),
    ("Ironclad Hardware Supply", "2211 Industrial Pkwy, Calgary, AB T2E 7H7", "office"),
    ("Summit Cloud Consulting", "100 Bay St, Floor 12, Toronto, ON M5J 2S1", "it"),
]

CUSTOMERS = [
    "Maple Health Clinics Inc.", "Lakeside Dental Group", "Orion Engineering Ltd.",
    "Harborview Property Management", "Trillium Learning Centre", "Westgate Retail Co.",
]

# (description, unit price range, is quantity fractional e.g. hours)
CATALOG = {
    "office": [("Printer paper (case)", (30, 60), False), ("Toner cartridge", (60, 140), False),
               ("Ergonomic desk chair", (180, 420), False), ("Whiteboard markers (12 pk)", (10, 25), False),
               ("Filing cabinet", (120, 300), False)],
    "logistics": [("Freight shipment - pallet", (150, 600), False), ("Courier delivery", (20, 80), False),
                  ("Warehouse storage (per pallet/month)", (25, 60), False), ("Fuel surcharge", (15, 90), False)],
    "furniture": [("Conference table", (900, 2400), False), ("Office desk", (300, 900), False),
                  ("Bookshelf", (120, 350), False), ("Delivery & assembly", (80, 250), False)],
    "it": [("Consulting (hours)", (95, 185), True), ("Laptop - business model", (900, 1900), False),
           ("Network switch", (200, 800), False), ("Software license (annual)", (120, 900), False),
           ("On-site support (hours)", (85, 150), True)],
    "catering": [("Lunch buffet (per person)", (18, 35), False), ("Coffee service", (60, 150), False),
                 ("Dessert platter", (45, 120), False), ("Staffing (hours)", (30, 55), True)],
    "cleaning": [("Office cleaning (per visit)", (120, 350), False), ("Carpet deep clean", (200, 600), False),
                 ("Window washing", (150, 400), False), ("Janitorial labour (hours)", (28, 45), True)],
    "print": [("Business cards (500)", (40, 90), False), ("Brochures (250)", (150, 400), False),
              ("Banner print", (90, 300), False), ("Design work (hours)", (60, 120), True)],
}

TAX_RATES = [Decimal("0"), Decimal("0.05"), Decimal("0.13"), Decimal("0.15")]

# Mistakes we can plant, each mapping to exactly one validator issue code.
MISTAKES = ["LINE_AMOUNT_MISMATCH", "SUBTOTAL_MISMATCH", "TOTAL_MISMATCH", "DUE_BEFORE_INVOICE_DATE"]

# Different layouts use different wording, like real vendors do.
LAYOUTS = {
    "classic": {"title": "INVOICE", "number": "Invoice #", "date": "Invoice Date", "due": "Due Date",
                "bill_to": "Bill To", "subtotal": "Subtotal", "tax": "Tax", "total": "Total",
                "accent": colors.HexColor("#1f3a5f")},
    "modern": {"title": "Invoice", "number": "No.", "date": "Issued", "due": "Payment Due",
               "bill_to": "Billed To", "subtotal": "Sub-total", "tax": "Sales Tax", "total": "Amount Due",
               "accent": colors.HexColor("#0f766e")},
    "compact": {"title": "TAX INVOICE", "number": "Bill No.", "date": "Date", "due": "Pay By",
                "bill_to": "Customer", "subtotal": "Net Amount", "tax": "HST/GST", "total": "Balance Due",
                "accent": colors.HexColor("#7c2d12")},
}


def money(value) -> Decimal:
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass
class GeneratedInvoice:
    fields: dict            # exactly what is printed (the extraction answer key)
    expected_issues: list   # issue codes the validator should report
    layout: str


# ---------------------------------------------------------------------------
# Building the invoice data
# ---------------------------------------------------------------------------
def build_invoice(rng: random.Random, number: int, mistake: str | None) -> GeneratedInvoice:
    vendor_name, vendor_address, category = rng.choice(VENDORS)
    layout = rng.choice(list(LAYOUTS))

    invoice_date = date(2026, 1, 5) + timedelta(days=rng.randint(0, 280))
    has_due_date = rng.random() < 0.85
    due_date = invoice_date + timedelta(days=rng.choice([15, 30, 45, 60])) if has_due_date else None

    # Line items with correct math
    products = rng.sample(CATALOG[category], k=rng.randint(1, min(5, len(CATALOG[category]))))
    line_items = []
    for description, (low, high), fractional in products:
        quantity = Decimal(rng.choice(["0.5", "1.5", "2", "2.5", "4", "7.5", "12"])) if fractional \
            else Decimal(rng.randint(1, 12))
        unit_price = money(rng.uniform(low, high))
        line_items.append({"description": description, "quantity": quantity,
                           "unit_price": unit_price, "amount": money(quantity * unit_price)})

    tax_rate = rng.choice(TAX_RATES)
    currency = rng.choice(["CAD", "CAD", "USD"])

    # Plant a mistake (if any) BEFORE computing totals, so only that one rule breaks.
    if mistake == "LINE_AMOUNT_MISMATCH":
        item = rng.choice(line_items)
        item["amount"] = money(item["amount"] + Decimal(rng.choice([10, 25, 50, 100])))
    if mistake == "DUE_BEFORE_INVOICE_DATE":
        due_date = invoice_date - timedelta(days=rng.randint(3, 30))

    subtotal = money(sum((i["amount"] for i in line_items), Decimal("0")))
    if mistake == "SUBTOTAL_MISMATCH":
        subtotal = money(subtotal + Decimal(rng.choice([20, 45, 100])))
    tax = money(subtotal * tax_rate)
    total = money(subtotal + tax)
    if mistake == "TOTAL_MISMATCH":
        total = money(total - Decimal(rng.choice([15, 30, 75])))

    fields = {
        "invoice_number": f"{rng.choice(['INV', 'NW', 'BL', 'A'])}-{2026}{number:04d}",
        "vendor_name": vendor_name,
        "vendor_address": vendor_address,
        "customer_name": rng.choice(CUSTOMERS),
        "invoice_date": invoice_date.isoformat(),
        "due_date": due_date.isoformat() if due_date else None,
        "currency": currency,
        "line_items": [{k: str(v) for k, v in i.items()} for i in line_items],
        "subtotal": str(subtotal),
        "tax": str(tax),
        "total": str(total),
    }
    return GeneratedInvoice(fields=fields, expected_issues=[mistake] if mistake else [], layout=layout)


# ---------------------------------------------------------------------------
# Rendering the PDF
# ---------------------------------------------------------------------------
def render_pdf(inv: GeneratedInvoice, path: Path) -> None:
    f, style = inv.fields, LAYOUTS[inv.layout]
    accent = style["accent"]
    cur = f["currency"]

    doc = SimpleDocTemplate(str(path), pagesize=letter, leftMargin=0.8 * inch, rightMargin=0.8 * inch,
                            topMargin=0.7 * inch, bottomMargin=0.7 * inch,
                            title=f"{style['title']} {f['invoice_number']}")
    small = ParagraphStyle("small", fontName="Helvetica", fontSize=9, leading=12)
    vendor_style = ParagraphStyle("vendor", fontName="Helvetica-Bold", fontSize=15, leading=18, textColor=accent)
    title_style = ParagraphStyle("title", fontName="Helvetica-Bold", fontSize=22, leading=26,
                                 alignment=2 if inv.layout != "compact" else 0)

    def fmt_date(iso):
        return date.fromisoformat(iso).strftime("%b %d, %Y" if inv.layout == "modern" else "%Y-%m-%d")

    meta = [[style["number"], f["invoice_number"]], [style["date"], fmt_date(f["invoice_date"])]]
    if f["due_date"]:
        meta.append([style["due"], fmt_date(f["due_date"])])
    meta_table = Table(meta, colWidths=[1.1 * inch, 1.5 * inch])
    meta_table.setStyle(TableStyle([("FONT", (0, 0), (0, -1), "Helvetica-Bold", 9),
                                    ("FONT", (1, 0), (1, -1), "Helvetica", 9)]))

    vendor_block = [Paragraph(f["vendor_name"], vendor_style), Paragraph(f["vendor_address"], small)]
    if inv.layout == "compact":
        header = [Paragraph(style["title"], title_style), Spacer(1, 6), *vendor_block, Spacer(1, 10), meta_table]
    else:
        header = [Table([[vendor_block, [Paragraph(style["title"], title_style), meta_table]]],
                        colWidths=[3.9 * inch, 3.0 * inch],
                        style=[("VALIGN", (0, 0), (-1, -1), "TOP")])]

    bill_to = [Spacer(1, 18), Paragraph(f"<b>{style['bill_to']}:</b> {f['customer_name']}", small), Spacer(1, 14)]

    rows = [["Description", "Qty", "Unit Price", "Amount"]]
    for item in f["line_items"]:
        qty = item["quantity"].rstrip("0").rstrip(".") if "." in item["quantity"] else item["quantity"]
        rows.append([item["description"], qty, f"{item['unit_price']}", f"{item['amount']}"])
    items_table = Table(rows, colWidths=[3.6 * inch, 0.8 * inch, 1.2 * inch, 1.3 * inch], repeatRows=1)
    items_table.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
        ("BACKGROUND", (0, 0), (-1, 0), accent if inv.layout != "compact" else colors.lightgrey),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white if inv.layout != "compact" else colors.black),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.lightgrey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1),
         [colors.white, colors.HexColor("#f5f7fa")] if inv.layout == "modern" else [colors.white]),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))

    totals = [[style["subtotal"], f"{f['subtotal']}"], [style["tax"], f"{f['tax']}"],
              [style["total"], f"{cur} {f['total']}"]]
    totals_table = Table(totals, colWidths=[1.6 * inch, 1.5 * inch], hAlign="RIGHT")
    totals_table.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -2), "Helvetica", 9),
        ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 11),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("LINEABOVE", (0, -1), (-1, -1), 1, accent),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
    ]))

    footer = [Spacer(1, 30), Paragraph("Thank you for your business. Please include the invoice number "
                                       "with your payment.", small)]
    doc.build([*header, *bill_to, items_table, Spacer(1, 12), totals_table, *footer])


# ---------------------------------------------------------------------------
# Dataset generation
# ---------------------------------------------------------------------------
def generate_dataset(count: int, out_dir: Path, seed: int = 42, mistake_rate: float = 0.2) -> list[dict]:
    """Generate `count` invoices into out_dir/pdfs and out_dir/labels. Returns the labels."""
    rng = random.Random(seed)  # same seed -> identical dataset every time
    pdf_dir, label_dir = out_dir / "pdfs", out_dir / "labels"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    label_dir.mkdir(parents=True, exist_ok=True)

    labels = []
    for n in range(1, count + 1):
        mistake = rng.choice(MISTAKES) if rng.random() < mistake_rate else None
        inv = build_invoice(rng, n, mistake)
        file_id = f"invoice_{n:03d}"
        render_pdf(inv, pdf_dir / f"{file_id}.pdf")

        label = {"file": f"pdfs/{file_id}.pdf", "layout": inv.layout,
                 "expected_issues": inv.expected_issues, "fields": inv.fields}
        (label_dir / f"{file_id}.json").write_text(json.dumps(label, indent=2))
        labels.append(label)
    return labels


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate synthetic invoices with answer keys.")
    parser.add_argument("--count", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--mistake-rate", type=float, default=0.2)
    parser.add_argument("--out", type=Path, default=Path("data/generated"))
    args = parser.parse_args()

    labels = generate_dataset(args.count, args.out, args.seed, args.mistake_rate)
    planted = [l for l in labels if l["expected_issues"]]
    print(f"Generated {len(labels)} invoices in {args.out} ({len(planted)} with planted mistakes)")
    for l in planted:
        print(f"  {l['file']}: {l['expected_issues'][0]}")


if __name__ == "__main__":
    main()
