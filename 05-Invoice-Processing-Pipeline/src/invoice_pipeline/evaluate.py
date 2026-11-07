"""Evaluation harness: score AI extraction against the answer keys.

For each invoice it compares the AI's extracted fields with the label (ground truth),
field by field, after normalizing both. It then runs the validator on the AI's output
to see whether planted mistakes are caught and whether misreads cause false alarms.

Usage:
    python -m invoice_pipeline.evaluate --engines bedrock
    python -m invoice_pipeline.evaluate --engines bedrock textract
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

from invoice_pipeline.normalize import normalize_fields
from invoice_pipeline.validation import validate_invoice

# Field groups, so the report shows WHERE an engine struggles.
FIELD_GROUPS = {
    "invoice_number": "text", "vendor_name": "text", "vendor_address": "text", "customer_name": "text",
    "invoice_date": "dates", "due_date": "dates",
    "currency": "money", "subtotal": "money", "tax": "money", "total": "money",
}
LINE_FIELDS = ["description", "quantity", "unit_price", "amount"]


# Scoring rules (applied identically to every engine):
# - Names, addresses and line descriptions: ignore case and punctuation ("Rd," == "rd.").
#   A wrong letter still counts ("Orion" != "Onon").
# - Invoice numbers: exact (ignoring case), because "INV-001" vs "INV001" matters for payments.
# - Dates, money, quantities: compared after normalization (see normalize.py).
LOOSE_TEXT_FIELDS = {"vendor_name", "vendor_address", "customer_name", "description"}


def strip_punctuation(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def same(expected, actual, loose: bool = False) -> bool:
    """Compare two normalized values."""
    if isinstance(expected, str) and isinstance(actual, str):
        if loose:
            return strip_punctuation(expected).casefold() == strip_punctuation(actual).casefold()
        return expected.casefold() == actual.casefold()
    return expected == actual


def compare_fields(expected: dict, actual: dict) -> list[dict]:
    """Return one result per field slot: {field, group, expected, actual, correct}."""
    results = []
    for name, group in FIELD_GROUPS.items():
        results.append({"field": name, "group": group, "expected": expected[name], "actual": actual[name],
                        "correct": same(expected[name], actual[name], loose=name in LOOSE_TEXT_FIELDS)})

    # Line items are compared by position. A missing or extra line counts as wrong fields.
    exp_lines, act_lines = expected["line_items"], actual["line_items"]
    for i in range(max(len(exp_lines), len(act_lines))):
        exp_line = exp_lines[i] if i < len(exp_lines) else {}
        act_line = act_lines[i] if i < len(act_lines) else {}
        for name in LINE_FIELDS:
            e, a = exp_line.get(name), act_line.get(name)
            results.append({"field": f"line_items.{i}.{name}", "group": "line_items",
                            "expected": e, "actual": a,
                            "correct": e is not None and same(e, a, loose=name in LOOSE_TEXT_FIELDS)})
    return results


def validation_outcome(expected_issues: list, found_issues: list) -> str:
    """Classify what the validator did with the AI's output."""
    planted = bool(expected_issues)
    if planted:
        if not set(expected_issues) <= set(found_issues):
            return "missed"
        # Caught the planted mistake, but misreads also triggered other issues
        return "caught" if set(found_issues) == set(expected_issues) else "caught_with_extra"
    return "false_alarm" if found_issues else "passed"


def evaluate_engine(engine: str, data_dir: Path) -> dict | None:
    extracted_dir = data_dir / "extracted" / engine
    files = sorted(extracted_dir.glob("*.json")) if extracted_dir.exists() else []
    if not files:
        return None

    fields_total = fields_correct = perfect = 0
    by_group = defaultdict(lambda: [0, 0])     # group -> [correct, total]
    by_layout = defaultdict(lambda: [0, 0])
    by_severity = defaultdict(lambda: [0, 0])  # only for degraded ("scanned") datasets
    outcomes = defaultdict(int)
    mismatches, costs, latencies = [], [], []
    line_count_errors = 0   # invoices where line items were invented or dropped

    for file in files:
        extraction = json.loads(file.read_text())
        label = json.loads((data_dir / "labels" / file.name).read_text())

        expected = normalize_fields(label["fields"])
        actual = normalize_fields(extraction["fields"])
        results = compare_fields(expected, actual)
        if len(expected["line_items"]) != len(actual["line_items"]):
            line_count_errors += 1
            mismatches.append({"invoice": file.stem, "field": "(line count)",
                               "expected": len(expected["line_items"]), "actual": len(actual["line_items"])})

        correct = sum(r["correct"] for r in results)
        fields_total += len(results)
        fields_correct += correct
        perfect += correct == len(results)
        by_layout[label["layout"]][0] += correct
        by_layout[label["layout"]][1] += len(results)
        if "severity" in label:
            by_severity[label["severity"]][0] += correct
            by_severity[label["severity"]][1] += len(results)
        for r in results:
            by_group[r["group"]][0] += r["correct"]
            by_group[r["group"]][1] += 1
            if not r["correct"]:
                mismatches.append({"invoice": file.stem, **{k: r[k] for k in ("field", "expected", "actual")}})

        # Run the validator on what the AI read (drop nulls so schema defaults apply)
        ai_fields = {k: v for k, v in actual.items() if v is not None}
        found = [issue.code for issue in validate_invoice(ai_fields).issues]
        outcome = validation_outcome(label["expected_issues"], found)
        outcomes[outcome] += 1
        if outcome in ("missed", "false_alarm", "caught_with_extra"):
            mismatches.append({"invoice": file.stem, "field": "(validator)",
                               "expected": label["expected_issues"], "actual": found})

        costs.append(extraction.get("cost_usd") or 0)
        latencies.append(extraction.get("latency_s") or 0)

    pct = lambda c, t: round(100 * c / t, 1) if t else None
    return {
        "engine": engine,
        "invoices": len(files),
        "field_accuracy": pct(fields_correct, fields_total),
        "perfect_invoices": perfect,
        "by_group": {g: pct(c, t) for g, (c, t) in sorted(by_group.items())},
        "by_layout": {l: pct(c, t) for l, (c, t) in sorted(by_layout.items())},
        "by_severity": {s: pct(c, t) for s, (c, t) in sorted(by_severity.items())},
        "line_count_errors": line_count_errors,
        "validator": dict(outcomes),
        "avg_cost_usd": round(sum(costs) / len(costs), 5),
        "avg_latency_s": round(sum(latencies) / len(latencies), 2),
        "mismatches": mismatches,
    }


def print_report(reports: list[dict]) -> None:
    names = [r["engine"] for r in reports]
    col = lambda values: "".join(f"{str(v):>14}" for v in values)
    print(f"\n{'':<26}{col(names)}")
    print(f"{'Invoices scored':<26}{col(r['invoices'] for r in reports)}")
    print(f"{'Field accuracy %':<26}{col(r['field_accuracy'] for r in reports)}")
    print(f"{'Perfect invoices':<26}{col(str(r['perfect_invoices']) + '/' + str(r['invoices']) for r in reports)}")
    for group in ["text", "dates", "money", "line_items"]:
        print(f"{'  ' + group + ' %':<26}{col(r['by_group'].get(group, '-') for r in reports)}")
    for layout in ["classic", "modern", "compact"]:
        print(f"{'  layout: ' + layout + ' %':<26}{col(r['by_layout'].get(layout, '-') for r in reports)}")
    if any(r["by_severity"] for r in reports):
        for severity in ["light", "medium", "heavy"]:
            print(f"{'  scan: ' + severity + ' %':<26}{col(r['by_severity'].get(severity, '-') for r in reports)}")
    print(f"{'Wrong line-item count':<26}{col(r['line_count_errors'] for r in reports)}")
    for outcome in ["caught", "caught_with_extra", "missed", "passed", "false_alarm"]:
        label = "Validator " + outcome.replace("_with_extra", " +extra")
        print(f"{label:<26}{col(r['validator'].get(outcome, 0) for r in reports)}")
    print(f"{'Avg cost / invoice $':<26}{col(r['avg_cost_usd'] for r in reports)}")
    print(f"{'Avg latency s':<26}{col(r['avg_latency_s'] for r in reports)}")

    for r in reports:
        if r["mismatches"]:
            print(f"\n{r['engine']} mismatches:")
            for m in r["mismatches"]:
                print(f"  {m['invoice']}  {m['field']}: expected {m['expected']!r}, got {m['actual']!r}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Score extraction results against the answer keys.")
    parser.add_argument("--engines", nargs="+", default=["bedrock"])
    parser.add_argument("--data", type=Path, default=Path("data/generated"))
    args = parser.parse_args()

    reports = [r for r in (evaluate_engine(e, args.data) for e in args.engines) if r]
    if not reports:
        raise SystemExit("No extraction results found. Run invoice_pipeline.extract first.")
    print_report(reports)

    out = args.data / "results"
    out.mkdir(exist_ok=True)
    for r in reports:
        (out / f"{r['engine']}_report.json").write_text(json.dumps(r, indent=2))
    print(f"\nFull reports saved to {out}")


if __name__ == "__main__":
    main()
