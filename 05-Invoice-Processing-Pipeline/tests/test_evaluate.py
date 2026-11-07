"""Tests for the evaluation harness.

We fake an engine's output by copying the answer keys, then planting reading errors,
and check the scores come out exactly as expected.
"""

import json

from invoice_pipeline.evaluate import evaluate_engine
from invoice_pipeline.synthetic import generate_dataset


def make_fake_extractions(data_dir, labels, engine="fake", tamper=None):
    """Write 'extractions' that are copies of the labels, optionally tampered with."""
    out = data_dir / "extracted" / engine
    out.mkdir(parents=True)
    for label in labels:
        fields = json.loads(json.dumps(label["fields"]))
        if tamper:
            tamper(label, fields)
        stem = label["file"].split("/")[-1].removesuffix(".pdf")
        (out / f"{stem}.json").write_text(json.dumps({"fields": fields, "cost_usd": 0.005, "latency_s": 2.0}))


def test_perfect_extraction_scores_100(tmp_path):
    labels = generate_dataset(count=20, out_dir=tmp_path, seed=3, mistake_rate=0.3)
    make_fake_extractions(tmp_path, labels)

    report = evaluate_engine("fake", tmp_path)
    assert report["field_accuracy"] == 100.0
    assert report["perfect_invoices"] == 20
    planted = sum(1 for l in labels if l["expected_issues"])
    assert report["validator"].get("caught", 0) == planted
    assert report["validator"].get("missed", 0) == 0
    assert report["validator"].get("false_alarm", 0) == 0


def test_formatting_differences_are_not_errors(tmp_path):
    labels = generate_dataset(count=5, out_dir=tmp_path, seed=3, mistake_rate=0)

    def reformat(label, fields):
        fields["total"] = f"${float(fields['total']):,.2f}"   # "$2,339.35"
        fields["vendor_name"] = fields["vendor_name"].upper()  # "NORTHWIND OFFICE SUPPLY"

    make_fake_extractions(tmp_path, labels, tamper=reformat)
    assert evaluate_engine("fake", tmp_path)["field_accuracy"] == 100.0


def test_misread_total_is_scored_and_causes_false_alarm(tmp_path):
    labels = generate_dataset(count=5, out_dir=tmp_path, seed=3, mistake_rate=0)

    def misread_first_total(label, fields):
        if label["file"].endswith("001.pdf"):
            fields["total"] = "99999.99"

    make_fake_extractions(tmp_path, labels, tamper=misread_first_total)
    report = evaluate_engine("fake", tmp_path)

    assert report["field_accuracy"] < 100
    assert report["perfect_invoices"] == 4
    assert report["validator"]["false_alarm"] == 1
    assert any(m["field"] == "total" and m["actual"] == "99999.99" for m in report["mismatches"])


def test_dropped_line_item_counts_as_wrong(tmp_path):
    labels = generate_dataset(count=5, out_dir=tmp_path, seed=3, mistake_rate=0)

    def drop_last_line(label, fields):
        if len(fields["line_items"]) > 1:
            fields["line_items"].pop()

    make_fake_extractions(tmp_path, labels, tamper=drop_last_line)
    report = evaluate_engine("fake", tmp_path)
    assert report["by_group"]["line_items"] < 100


def test_punctuation_in_names_is_ignored_but_wrong_letters_count(tmp_path):
    labels = generate_dataset(count=3, out_dir=tmp_path, seed=3, mistake_rate=0)

    def tweak(label, fields):
        if label["file"].endswith("001.pdf"):
            fields["vendor_address"] = fields["vendor_address"].replace(",", ".")   # punctuation only
        if label["file"].endswith("002.pdf"):
            fields["customer_name"] = fields["customer_name"][:-2] + "XX"          # real misread

    make_fake_extractions(tmp_path, labels, tamper=tweak)
    report = evaluate_engine("fake", tmp_path)
    wrong = {(m["invoice"], m["field"]) for m in report["mismatches"]}
    assert ("invoice_001", "vendor_address") not in wrong
    assert ("invoice_002", "customer_name") in wrong


def test_invented_line_item_is_flagged(tmp_path):
    labels = generate_dataset(count=10, out_dir=tmp_path, seed=3, mistake_rate=1.0)

    def add_fake_row(label, fields):
        fields["line_items"].append({"description": "Fake", "quantity": "1",
                                     "unit_price": fields["subtotal"], "amount": fields["subtotal"]})

    make_fake_extractions(tmp_path, labels, tamper=add_fake_row)
    report = evaluate_engine("fake", tmp_path)
    assert report["line_count_errors"] == 10          # every invented row is visible in the report
    assert report["validator"].get("caught_with_extra", 0) > 0
