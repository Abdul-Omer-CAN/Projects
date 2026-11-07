"""Normalization: put extracted values into one canonical format.

AI models write the same correct value in different ways:
    "Jun 27, 2026" vs "2026-06-27"      "$2,339.35" vs "2339.35"
Normalizing both the extraction and the answer key before comparing means a
correct answer is never marked wrong just because of formatting.
"""

import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

CENT = Decimal("0.01")
DATE_FORMATS = ["%Y-%m-%d", "%b %d, %Y", "%b %d %Y", "%B %d, %Y", "%d %b %Y", "%d %B %Y", "%m/%d/%Y", "%Y/%m/%d"]


def normalize_text(value) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


def normalize_money(value) -> str | None:
    """'$2,339.35' / 'CAD 2339.35' / 2339.35 -> '2339.35'"""
    if value is None:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(value))
    if not cleaned:
        return None
    try:
        return str(Decimal(cleaned).quantize(CENT))
    except InvalidOperation:
        return None


def normalize_quantity(value) -> str | None:
    """'2.50' / '2.5' / 2.5 -> '2.5';  '3.00' -> '3'"""
    if value is None:
        return None
    cleaned = re.sub(r"[^0-9.\-]", "", str(value))
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        return None
    text = format(number.normalize(), "f")
    return text


def normalize_date(value) -> str | None:
    """'Jun 27, 2026' / '2026-06-27' -> '2026-06-27'"""
    if value is None:
        return None
    if isinstance(value, date):
        return value.isoformat()
    text = normalize_text(value)
    if not text:
        return None
    # Scans often turn the comma into a period or drop the space: "Jun 27. 2026", "Feb 14,2026"
    text = re.sub(r"(\d{1,2})\s*[.,]\s*(\d{4})$", r"\1, \2", text)
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text  # leave unparseable dates as-is; they'll simply score as wrong


def normalize_currency(value) -> str | None:
    text = normalize_text(value)
    return text.upper() if text else None


def normalize_fields(raw: dict) -> dict:
    """Return a copy of an extraction (or label) in canonical form."""
    return {
        "invoice_number": normalize_text(raw.get("invoice_number")),
        "vendor_name": normalize_text(raw.get("vendor_name")),
        "vendor_address": normalize_text(raw.get("vendor_address")),
        "customer_name": normalize_text(raw.get("customer_name")),
        "invoice_date": normalize_date(raw.get("invoice_date")),
        "due_date": normalize_date(raw.get("due_date")),
        "currency": normalize_currency(raw.get("currency")),
        "line_items": [
            {
                "description": normalize_text(item.get("description")),
                "quantity": normalize_quantity(item.get("quantity")),
                "unit_price": normalize_money(item.get("unit_price")),
                "amount": normalize_money(item.get("amount")),
            }
            for item in (raw.get("line_items") or [])
        ],
        "subtotal": normalize_money(raw.get("subtotal")),
        "tax": normalize_money(raw.get("tax")),
        "total": normalize_money(raw.get("total")),
    }
