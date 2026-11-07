"""Tests for invoice validation.

Each test plants one specific mistake and checks the validator catches it,
with the right issue code. This is how we prove the validation actually works.
"""

import copy
from datetime import date

from invoice_pipeline.validation import validate_invoice

TODAY = date(2026, 11, 1)

GOOD_INVOICE = {
    "invoice_number": "INV-1001",
    "vendor_name": "Acme Supplies",
    "invoice_date": "2026-10-15",
    "due_date": "2026-11-14",
    "currency": "usd",
    "line_items": [
        {"description": "Printer paper", "quantity": 3, "unit_price": "12.50", "amount": "37.50"},
        {"description": "Toner cartridge", "quantity": 1, "unit_price": "89.99", "amount": "89.99"},
    ],
    "subtotal": "127.49",
    "tax": "16.57",
    "total": "144.06",
}


def make_invoice(**changes):
    """Copy the good invoice and apply changes, so each test plants one mistake."""
    invoice = copy.deepcopy(GOOD_INVOICE)
    invoice.update(changes)
    return invoice


def issue_codes(result):
    return [issue.code for issue in result.issues]


def test_good_invoice_is_valid():
    result = validate_invoice(GOOD_INVOICE, today=TODAY)
    assert result.is_valid, result.issues
    assert result.invoice.currency == "USD"  # normalized from "usd"


def test_missing_vendor_fails_schema():
    raw = make_invoice()
    del raw["vendor_name"]
    result = validate_invoice(raw, today=TODAY)
    assert issue_codes(result) == ["SCHEMA_INVALID"]
    assert result.issues[0].field == "vendor_name"
    assert result.invoice is None


def test_no_line_items_fails_schema():
    result = validate_invoice(make_invoice(line_items=[]), today=TODAY)
    assert "SCHEMA_INVALID" in issue_codes(result)


def test_negative_total_fails_schema():
    result = validate_invoice(make_invoice(total="-5.00"), today=TODAY)
    assert "SCHEMA_INVALID" in issue_codes(result)


def test_wrong_line_amount_is_caught():
    raw = make_invoice()
    raw["line_items"][0]["amount"] = "40.00"  # 3 x 12.50 is 37.50, not 40.00
    result = validate_invoice(raw, today=TODAY)
    assert "LINE_AMOUNT_MISMATCH" in issue_codes(result)


def test_subtotal_mismatch_is_caught():
    result = validate_invoice(make_invoice(subtotal="120.00", total="136.57"), today=TODAY)
    assert "SUBTOTAL_MISMATCH" in issue_codes(result)


def test_total_mismatch_is_caught():
    result = validate_invoice(make_invoice(total="150.00"), today=TODAY)
    assert issue_codes(result) == ["TOTAL_MISMATCH"]


def test_one_cent_rounding_is_tolerated():
    result = validate_invoice(make_invoice(total="144.07"), today=TODAY)
    assert result.is_valid


def test_future_invoice_date_is_caught():
    result = validate_invoice(make_invoice(invoice_date="2027-01-01", due_date="2027-02-01"), today=TODAY)
    assert "FUTURE_INVOICE_DATE" in issue_codes(result)


def test_due_before_invoice_date_is_caught():
    result = validate_invoice(make_invoice(due_date="2026-10-01"), today=TODAY)
    assert "DUE_BEFORE_INVOICE_DATE" in issue_codes(result)


def test_multiple_problems_are_all_reported():
    raw = make_invoice(subtotal="100.00", total="999.99")
    result = validate_invoice(raw, today=TODAY)
    assert {"SUBTOTAL_MISMATCH", "TOTAL_MISMATCH"} <= set(issue_codes(result))
