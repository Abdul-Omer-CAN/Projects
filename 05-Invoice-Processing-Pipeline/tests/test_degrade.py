"""Tests for the scanner simulator."""

from invoice_pipeline.degrade import degrade_dataset
from invoice_pipeline.synthetic import generate_dataset


def test_scanned_copies_keep_the_same_answer_keys(tmp_path):
    clean = generate_dataset(count=6, out_dir=tmp_path / "clean", seed=5)
    scanned = degrade_dataset(tmp_path / "clean", tmp_path / "scanned", seed=1)

    assert len(scanned) == 6
    for original, scan in zip(clean, scanned):
        assert scan["fields"] == original["fields"]              # same answers
        assert scan["expected_issues"] == original["expected_issues"]
        assert scan["severity"] in {"light", "medium", "heavy"}
        assert (tmp_path / "scanned" / scan["file"]).read_bytes().startswith(b"%PDF")

    assert {s["severity"] for s in scanned} == {"light", "medium", "heavy"}


def test_same_seed_gives_same_damage(tmp_path):
    generate_dataset(count=3, out_dir=tmp_path / "clean", seed=5)
    a = degrade_dataset(tmp_path / "clean", tmp_path / "a", seed=1)
    b = degrade_dataset(tmp_path / "clean", tmp_path / "b", seed=1)
    assert [x["degradation"] for x in a] == [y["degradation"] for y in b]
