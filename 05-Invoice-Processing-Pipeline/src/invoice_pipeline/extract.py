"""Run AI extraction over the generated invoices and save each result to a file.

Usage:
    python -m invoice_pipeline.extract --engine bedrock --limit 3

Results go to data/generated/extracted/<engine>/invoice_XXX.json.
Invoices that already have a result are SKIPPED, so re-running never pays twice
(use --force to redo them).
"""

import argparse
import json
from pathlib import Path

from botocore.exceptions import ClientError

from invoice_pipeline.normalize import normalize_fields


def get_extractor(engine: str):
    if engine == "bedrock":
        from invoice_pipeline.extractors.bedrock import BedrockExtractor
        return BedrockExtractor()
    if engine == "textract":
        from invoice_pipeline.extractors.textract import TextractExtractor
        return TextractExtractor()
    raise ValueError(f"Unknown engine: {engine}")


def run(engine: str, data_dir: Path, limit: int | None, force: bool) -> None:
    pdfs = sorted((data_dir / "pdfs").glob("*.pdf"))
    if not pdfs:
        raise SystemExit(f"No PDFs found in {data_dir / 'pdfs'}. Run the generator first.")
    if limit:
        pdfs = pdfs[:limit]

    out_dir = data_dir / "extracted" / engine
    out_dir.mkdir(parents=True, exist_ok=True)
    extractor = get_extractor(engine)

    done, skipped, total_cost = 0, 0, 0.0
    for pdf in pdfs:
        out_file = out_dir / f"{pdf.stem}.json"
        if out_file.exists() and not force:
            skipped += 1
            continue

        try:
            result = extractor.extract(pdf.read_bytes())
        except ClientError as err:
            code = err.response["Error"]["Code"]
            if code == "AccessDeniedException":
                raise SystemExit(f"AccessDenied on {pdf.name}. If you passed $1 this month, the budget "
                                 f"emergency stop has blocked {engine}. Details: {err}")
            print(f"  {pdf.name}: FAILED ({code}) - {err.response['Error']['Message']}")
            continue

        record = {
            "file": f"pdfs/{pdf.name}",
            "engine": engine,
            "fields": normalize_fields(result["raw"]),
            "raw": result["raw"],
            "latency_s": result["latency_s"],
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
            "cost_usd": result["cost_usd"],
            "confidence": result.get("confidence"),   # Textract only: per-field confidence 0-100
        }
        out_file.write_text(json.dumps(record, indent=2))
        if result.get("api_response"):   # keep the engine's full response for debugging
            (out_dir / "api").mkdir(exist_ok=True)
            (out_dir / "api" / f"{pdf.stem}.json").write_text(json.dumps(result["api_response"], indent=2))
        done += 1
        total_cost += result["cost_usd"]
        print(f"  {pdf.name}: done in {result['latency_s']}s, ${result['cost_usd']:.4f}")

    print(f"\n{engine}: extracted {done}, skipped {skipped} (already done). "
          f"Cost this run: ${total_cost:.4f}")


def reparse(engine: str, data_dir: Path) -> None:
    """Rebuild results from saved raw API responses, without calling the engine again (free)."""
    if engine != "textract":
        raise SystemExit("--reparse is only supported for textract")
    from invoice_pipeline.extractors.textract import parse_expense_response

    out_dir = data_dir / "extracted" / engine
    api_files = sorted((out_dir / "api").glob("*.json"))
    if not api_files:
        raise SystemExit(f"No saved responses in {out_dir / 'api'}. Run an extraction first.")
    for api_file in api_files:
        fields, confidence = parse_expense_response(json.loads(api_file.read_text()))
        record_file = out_dir / api_file.name
        record = json.loads(record_file.read_text())
        record.update({"fields": normalize_fields(fields), "raw": fields, "confidence": confidence})
        record_file.write_text(json.dumps(record, indent=2))
    print(f"{engine}: re-parsed {len(api_files)} saved responses (no API calls, $0.00)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Extract invoice fields with an AI engine.")
    parser.add_argument("--engine", choices=["bedrock", "textract"], required=True)
    parser.add_argument("--data", type=Path, default=Path("data/generated"))
    parser.add_argument("--limit", type=int, help="Only process the first N invoices")
    parser.add_argument("--force", action="store_true", help="Re-extract even if a result exists")
    parser.add_argument("--reparse", action="store_true",
                        help="Rebuild results from saved raw responses instead of calling the engine")
    args = parser.parse_args()
    if args.reparse:
        reparse(args.engine, args.data)
    else:
        run(args.engine, args.data, args.limit, args.force)


if __name__ == "__main__":
    main()
