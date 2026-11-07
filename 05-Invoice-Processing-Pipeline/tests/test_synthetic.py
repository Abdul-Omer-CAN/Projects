"""Tests for the synthetic invoice generator.

These prove the answer keys are trustworthy BEFORE any AI is involved:
clean invoices must pass validation, and every planted mistake must be
caught as exactly the issue the label says.
"""

from datetime import date

from invoice_pipeline.synthetic import generate_dataset
from invoice_pipeline.validation import validate_invoice

TODAY = date(2026, 11, 1)


def test_labels_match_validator(tmp_path):
    labels = generate_dataset(count=60, out_dir=tmp_path, seed=7, mistake_rate=0.3)

    for label in labels:
        result = validate_invoice(label["fields"], today=TODAY)
        found = [issue.code for issue in result.issues]
        assert found == label["expected_issues"], (label["file"], found)

    # Sanity: the dataset actually contains both clean and broken invoices
    assert any(l["expected_issues"] for l in labels)
    assert any(not l["expected_issues"] for l in labels)


def test_pdfs_are_created(tmp_path):
    labels = generate_dataset(count=5, out_dir=tmp_path, seed=1)
    for label in labels:
        pdf = tmp_path / label["file"]
        assert pdf.exists()
        assert pdf.read_bytes().startswith(b"%PDF")


def test_same_seed_gives_same_dataset(tmp_path):
    first = generate_dataset(count=10, out_dir=tmp_path / "a", seed=42)
    second = generate_dataset(count=10, out_dir=tmp_path / "b", seed=42)
    assert first == second


def test_all_layouts_are_used(tmp_path):
    labels = generate_dataset(count=30, out_dir=tmp_path, seed=42)
    assert {l["layout"] for l in labels} == {"classic", "modern", "compact"}
