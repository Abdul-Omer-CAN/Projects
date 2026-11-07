from invoice_pipeline.normalize import normalize_date, normalize_fields, normalize_money, normalize_quantity


def test_money_formats():
    assert normalize_money("$2,339.35") == "2339.35"
    assert normalize_money("CAD 2339.35") == "2339.35"
    assert normalize_money(2339.3) == "2339.30"
    assert normalize_money(None) is None


def test_date_formats():
    assert normalize_date("Jun 27, 2026") == "2026-06-27"
    assert normalize_date("2026-06-27") == "2026-06-27"
    assert normalize_date(None) is None


def test_quantity_formats():
    assert normalize_quantity("2.50") == "2.5"
    assert normalize_quantity("3") == "3"
    assert normalize_quantity(12) == "12"


def test_extraction_and_label_normalize_to_same_thing():
    ai_output = {"vendor_name": " Northwind  Office Supply", "invoice_date": "Jun 27, 2026",
                 "currency": "cad", "total": "$2,339.35",
                 "line_items": [{"description": "Toner", "quantity": "9.0", "unit_price": "95.89", "amount": "963.01"}]}
    label = {"vendor_name": "Northwind Office Supply", "invoice_date": "2026-06-27",
             "currency": "CAD", "total": "2339.35",
             "line_items": [{"description": "Toner", "quantity": "9", "unit_price": "95.89", "amount": "963.01"}]}
    assert normalize_fields(ai_output) == normalize_fields(label)


def test_scan_damaged_dates():
    assert normalize_date("Jun 27. 2026") == "2026-06-27"   # comma read as a period
    assert normalize_date("Feb 14,2026") == "2026-02-14"    # missing space
    assert normalize_date("Mar 11 2026") == "2026-03-11"    # comma missing
    assert normalize_date("2026-05-25") == "2026-05-25"     # ISO dates unaffected
