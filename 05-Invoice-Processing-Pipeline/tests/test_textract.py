"""Tests for mapping a Textract AnalyzeExpense response onto our invoice format.

Uses a hand-built response in Textract's real shape, so no AWS call (or cost) is needed.
"""

from invoice_pipeline.extractors.textract import parse_expense_response
from invoice_pipeline.normalize import normalize_fields


def field(ftype, text, conf=99.0, currency=None):
    f = {"Type": {"Text": ftype}, "ValueDetection": {"Text": text, "Confidence": conf}}
    if currency:
        f["Currency"] = {"Code": currency}
    return f


RESPONSE = {"ExpenseDocuments": [{
    "SummaryFields": [
        field("INVOICE_RECEIPT_ID", "NW-20260012"),
        field("VENDOR_NAME", "Northwind Office Supply"),
        field("VENDOR_ADDRESS", "418 Harbour St, Toronto,\nON M5J 2L1"),
        field("RECEIVER_NAME", "Maple Health Clinics Inc."),
        field("INVOICE_RECEIPT_DATE", "Jun 27, 2026"),
        field("DUE_DATE", "Jul 12, 2026", conf=97.5),
        field("SUBTOTAL", "2034.22"),
        field("TAX", "305.13"),
        field("AMOUNT_DUE", "CAD 2339.35", conf=96.0),       # Textract may label "Amount Due" this way
        field("VENDOR_NAME", "Northwind", conf=40.0),        # lower-confidence duplicate: ignored
    ],
    "LineItemGroups": [{"LineItems": [
        {"LineItemExpenseFields": [field("ITEM", "Toner cartridge"), field("QUANTITY", "9"),
                                   field("UNIT_PRICE", "95.89"), field("PRICE", "963.01"),
                                   field("EXPENSE_ROW", "Toner cartridge 9 95.89 963.01")]},
        {"LineItemExpenseFields": [field("ITEM", "Filing cabinet"), field("QUANTITY", "7"),
                                   field("UNIT_PRICE", "153.03"), field("PRICE", "1,071.21")]},
    ]}],
}]}


def test_maps_textract_fields_to_our_format():
    fields, confidence = parse_expense_response(RESPONSE)
    clean = normalize_fields(fields)

    assert clean["invoice_number"] == "NW-20260012"
    assert clean["vendor_name"] == "Northwind Office Supply"       # highest confidence wins
    assert clean["vendor_address"] == "418 Harbour St, Toronto, ON M5J 2L1"
    assert clean["invoice_date"] == "2026-06-27"
    assert clean["total"] == "2339.35"                            # fell back to AMOUNT_DUE
    assert clean["currency"] == "CAD"                             # found in the total text
    assert [l["amount"] for l in clean["line_items"]] == ["963.01", "1071.21"]
    assert confidence["due_date"] == 97.5


def test_missing_fields_become_none():
    fields, _ = parse_expense_response({"ExpenseDocuments": [{"SummaryFields": [field("TOTAL", "10.00")]}]})
    assert fields["vendor_name"] is None
    assert fields["line_items"] == []


def labeled(label, text, conf=95.0):
    return {"Type": {"Text": "OTHER"}, "LabelDetection": {"Text": label},
            "ValueDetection": {"Text": text, "Confidence": conf}}


def test_due_date_found_from_printed_label():
    response = {"ExpenseDocuments": [{"SummaryFields": [
        field("INVOICE_RECEIPT_DATE", "2026-05-25"),
        labeled("Pay By", "2026-06-24"),
        labeled("Bill No.", "INV-20260001"),
    ]}]}
    fields, _ = parse_expense_response(response)
    assert fields["due_date"] == "2026-06-24"


def test_merged_vendor_name_and_address_are_split():
    response = {"ExpenseDocuments": [{"SummaryFields": [
        field("VENDOR_NAME", "Granite Ridge Catering 8 Market"),
        field("VENDOR_ADDRESS", "Granite Ridge Catering 8 Market Lane, Ottawa, ON K1N 5T2"),
    ]}]}
    fields, _ = parse_expense_response(response)
    assert fields["vendor_name"] == "Granite Ridge Catering"
    assert fields["vendor_address"] == "8 Market Lane, Ottawa, ON K1N 5T2"


def test_clean_name_and_address_are_left_alone():
    response = {"ExpenseDocuments": [{"SummaryFields": [
        field("VENDOR_NAME", "Northwind Office Supply"),
        field("VENDOR_ADDRESS", "418 Harbour St, Toronto, ON M5J 2L1"),
    ]}]}
    fields, _ = parse_expense_response(response)
    assert fields["vendor_name"] == "Northwind Office Supply"
    assert fields["vendor_address"] == "418 Harbour St, Toronto, ON M5J 2L1"


def test_balance_due_is_not_mistaken_for_a_due_date():
    response = {"ExpenseDocuments": [{"SummaryFields": [
        labeled("Balance Due", "CAD 452.58"),     # an amount, not a date
        labeled("Pay By", "2026-06-24"),
    ]}]}
    fields, _ = parse_expense_response(response)
    assert fields["due_date"] == "2026-06-24"


def test_no_due_date_when_only_amount_labels_say_due():
    response = {"ExpenseDocuments": [{"SummaryFields": [labeled("Amount Due", "CAD 8959.94")]}]}
    fields, _ = parse_expense_response(response)
    assert fields["due_date"] is None


def test_vendor_group_name_and_address_block_are_preferred():
    def grouped(ftype, text):
        return {**field(ftype, text), "GroupProperties": [{"Types": ["VENDOR"], "Id": "v1"}]}
    response = {"ExpenseDocuments": [{"SummaryFields": [
        field("VENDOR_NAME", "Summit Cloud Consulting 100 Bay St."),
        field("VENDOR_ADDRESS", "Summit Cloud Consulting 100 Bay St, Floor 12, Toronto, ON M5J 2S1"),
        grouped("NAME", "Summit Cloud Consulting"),
        grouped("ADDRESS_BLOCK", "100 Bay St, Floor 12, Toronto, ON M5J 2S1"),
        {**field("NAME", "Lakeside Dental Group"), "GroupProperties": [{"Types": ["RECEIVER_BILL_TO"]}]},
    ]}]}
    fields, _ = parse_expense_response(response)
    assert fields["vendor_name"] == "Summit Cloud Consulting"
    assert fields["vendor_address"] == "100 Bay St, Floor 12, Toronto, ON M5J 2S1"
