"""Tests for the Step Functions tasks, using in-memory fakes (no AWS, no cost)."""

import io

import pytest
from botocore.exceptions import ClientError

from invoice_pipeline import steps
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


class FakeS3:
    def __init__(self, files):
        self.files = files

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(self.files[Key])}


class FakeExtractor:
    def __init__(self, answer=None, error=None):
        self.answer, self.error = answer, error

    def extract(self, pdf_bytes):
        if self.error:
            raise self.error
        return {"raw": self.answer, "latency_s": 2.1, "cost_usd": 0.0045, "input_tokens": 2400, "output_tokens": 410}


def bedrock_error(code):
    return ClientError({"Error": {"Code": code, "Message": "test"}}, "Converse")


@pytest.fixture
def world(tmp_path, monkeypatch):
    labels = generate_dataset(count=6, out_dir=tmp_path, seed=42, mistake_rate=0.5)
    files = {l["file"]: (tmp_path / l["file"]).read_bytes() for l in labels}
    files["broken.pdf"] = b"this is not a pdf"
    table = FakeTable()
    monkeypatch.setattr(steps, "_s3", lambda: FakeS3(files))
    monkeypatch.setattr(steps, "_table", lambda: table)
    return labels, table, monkeypatch


def run_workflow(label, world_tuple):
    """Run the four steps in order, like Step Functions would."""
    labels, table, monkeypatch = world_tuple
    monkeypatch.setattr(steps, "_extractor", lambda: FakeExtractor(answer=label["fields"]))
    state = steps.check_duplicate({"bucket": "inbox", "key": label["file"]}, None)
    if state["duplicate"]:
        return state
    state = steps.extract(state, None)
    state = steps.validate(state, None)
    return steps.store(state, None)


def test_valid_and_flagged_invoices(world):
    labels, table, _ = world
    for label in labels:
        state = run_workflow(label, world)
        assert state["status"] == ("needs_review" if label["expected_issues"] else "valid")
        assert [i["code"] for i in state["issues"]] == label["expected_issues"]
        assert state["stored"] is True
    assert len(table.items) == 6


def test_second_run_is_flagged_as_duplicate(world):
    labels, table, _ = world
    run_workflow(labels[0], world)
    again = run_workflow(labels[0], world)
    assert again["duplicate"] is True
    assert len(table.items) == 1


def test_corrupt_file_is_a_permanent_error(world):
    _, _, monkeypatch = world
    monkeypatch.setattr(steps, "_extractor", lambda: FakeExtractor(answer={}))
    with pytest.raises(steps.CorruptFileError):
        steps.extract({"bucket": "inbox", "key": "broken.pdf"}, None)


@pytest.mark.parametrize("code", ["ThrottlingException", "ModelTimeoutException", "ServiceUnavailableException"])
def test_temporary_bedrock_errors_become_retryable(world, code):
    labels, _, monkeypatch = world
    monkeypatch.setattr(steps, "_extractor", lambda: FakeExtractor(error=bedrock_error(code)))
    with pytest.raises(steps.TransientAIError):
        steps.extract({"bucket": "inbox", "key": labels[0]["file"]}, None)


def test_access_denied_is_not_retryable(world):
    labels, _, monkeypatch = world
    monkeypatch.setattr(steps, "_extractor", lambda: FakeExtractor(error=bedrock_error("AccessDeniedException")))
    with pytest.raises(ClientError) as info:
        steps.extract({"bucket": "inbox", "key": labels[0]["file"]}, None)
    assert not isinstance(info.value, steps.TransientAIError)


def test_store_race_keeps_one_record(world):
    labels, table, _ = world
    state = run_workflow(labels[0], world)
    second = steps.store(state, None)          # a parallel copy reaching the write second
    assert second["stored"] is False
    assert len(table.items) == 1
