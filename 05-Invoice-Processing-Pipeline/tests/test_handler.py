"""Tests for the Lambda handler, using in-memory fakes instead of AWS.

No AWS calls, no cost: the fake table behaves like DynamoDB (including the
conditional write), and the fake extractor returns the answer key as if Claude read it.
"""

import io
import json

import pytest
from botocore.exceptions import ClientError

from invoice_pipeline import handler as h
from invoice_pipeline.synthetic import generate_dataset


class FakeTable:
    def __init__(self):
        self.items = {}

    def get_item(self, Key):
        item = self.items.get(Key["invoice_id"])
        return {"Item": item} if item else {}

    def put_item(self, Item, ConditionExpression=None):
        if ConditionExpression and Item["invoice_id"] in self.items:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": ""}}, "PutItem")
        self.items[Item["invoice_id"]] = Item


class FakeExtractor:
    """Pretends to be Claude: returns the label's fields for whichever PDF it gets."""

    def __init__(self, answers):
        self.answers = answers     # pdf bytes -> fields
        self.calls = 0

    def extract(self, pdf_bytes):
        self.calls += 1
        return {"raw": self.answers[pdf_bytes], "latency_s": 2.1, "cost_usd": 0.0045,
                "input_tokens": 2400, "output_tokens": 410}


@pytest.fixture
def dataset(tmp_path):
    labels = generate_dataset(count=12, out_dir=tmp_path, seed=42, mistake_rate=0.3)
    pdfs = {l["file"]: (tmp_path / l["file"]).read_bytes() for l in labels}
    answers = {pdfs[l["file"]]: l["fields"] for l in labels}
    return labels, pdfs, FakeExtractor(answers)


def test_valid_and_flagged_invoices_get_the_right_status(dataset):
    labels, pdfs, extractor = dataset
    table = FakeTable()
    for label in labels:
        out = h.process_invoice(pdfs[label["file"]], label["file"], table, extractor)
        expected = "needs_review" if label["expected_issues"] else "valid"
        assert out["status"] == expected, label["file"]
        assert out["issues"] == label["expected_issues"]

    assert len(table.items) == 12
    stored = next(iter(table.items.values()))
    assert stored["extraction"]["engine"] == "bedrock"


def test_duplicate_upload_is_skipped_without_calling_the_ai(dataset):
    labels, pdfs, extractor = dataset
    table = FakeTable()
    pdf = pdfs[labels[0]["file"]]

    first = h.process_invoice(pdf, "inbox/a.pdf", table, extractor)
    second = h.process_invoice(pdf, "inbox/a-copy.pdf", table, extractor)   # same bytes, new name

    assert first["status"] in ("valid", "needs_review")
    assert second["status"] == "duplicate_skipped"
    assert extractor.calls == 1          # Claude was only paid for once
    assert len(table.items) == 1


def test_race_between_two_copies_still_writes_once(dataset):
    labels, pdfs, extractor = dataset
    table = FakeTable()
    pdf = pdfs[labels[0]["file"]]

    # Simulate another copy writing the record after our existence check
    original_get = table.get_item
    table.get_item = lambda Key: {}
    h.process_invoice(pdf, "a.pdf", table, extractor)
    out = h.process_invoice(pdf, "a.pdf", table, extractor)
    table.get_item = original_get

    assert out["status"] == "duplicate_skipped"
    assert len(table.items) == 1


def test_handler_reads_s3_event_and_decodes_key(dataset, monkeypatch):
    labels, pdfs, extractor = dataset
    table = FakeTable()
    pdf = pdfs[labels[0]["file"]]

    class FakeS3:
        def get_object(self, Bucket, Key):
            assert Key == "inbox/my invoice.pdf"      # "+" decoded back to a space
            return {"Body": io.BytesIO(pdf)}

    monkeypatch.setattr(h, "_s3", lambda: FakeS3())
    monkeypatch.setattr(h, "_table", lambda: table)
    monkeypatch.setattr(h, "_extractor", lambda: extractor)

    event = {"Records": [{"s3": {"bucket": {"name": "inbox-bucket"},
                                 "object": {"key": "inbox/my+invoice.pdf"}}}]}
    result = h.handler(event, None)
    assert result["processed"][0]["source_key"] == "inbox/my invoice.pdf"
    json.dumps(result)   # the response must be JSON-serializable
