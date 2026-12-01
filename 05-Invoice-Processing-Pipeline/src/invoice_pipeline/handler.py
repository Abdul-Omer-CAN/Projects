"""AWS Lambda entry point: S3 upload -> extract -> validate -> DynamoDB.

Triggered by an S3 "object created" event for each uploaded invoice PDF.

Flow per invoice:
1. Read the PDF from the inbox bucket.
2. Compute its ID: the SHA-256 hash of the file's bytes.
3. Idempotency: if that ID is already in DynamoDB, skip. The same file uploaded
   twice (or an S3 event delivered twice) never calls Claude or creates a record twice.
4. Extract fields with Claude on Bedrock (the milestone 1 extractor).
5. Validate (schema + business rules).
6. Save one record with status "valid" or "needs_review" plus any issues.

Technical errors (Bedrock timeout, throttling) are raised, not swallowed, so Lambda's
built-in retry handles them. A dead-letter queue for repeated failures comes in milestone 3.
"""

import hashlib
import json
import logging
import os
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import unquote_plus

import boto3
from botocore.exceptions import ClientError

from invoice_pipeline.normalize import normalize_fields
from invoice_pipeline.validation import validate_invoice

log = logging.getLogger()
log.setLevel(logging.INFO)

# Created once per Lambda container and reused across invocations (faster warm starts)
_clients = {}


def _s3():
    if "s3" not in _clients:
        _clients["s3"] = boto3.client("s3")
    return _clients["s3"]


def _table():
    if "table" not in _clients:
        _clients["table"] = boto3.resource("dynamodb").Table(os.environ["TABLE_NAME"])
    return _clients["table"]


def _extractor():
    if "extractor" not in _clients:
        from invoice_pipeline.extractors.bedrock import BedrockExtractor
        _clients["extractor"] = BedrockExtractor(
            region=os.environ.get("BEDROCK_REGION", "us-east-2"),
            model_id=os.environ["MODEL_ID"],
        )
    return _clients["extractor"]


def process_invoice(pdf_bytes: bytes, source_key: str, table, extractor) -> dict:
    """Process one invoice. Returns a short outcome summary (also logged)."""
    invoice_id = hashlib.sha256(pdf_bytes).hexdigest()

    # Idempotency check BEFORE the paid AI call
    if table.get_item(Key={"invoice_id": invoice_id}).get("Item"):
        return {"invoice_id": invoice_id, "source_key": source_key, "status": "duplicate_skipped"}

    result = extractor.extract(pdf_bytes)
    fields = normalize_fields(result["raw"])
    validation = validate_invoice({k: v for k, v in fields.items() if v is not None})
    status = "valid" if validation.is_valid else "needs_review"

    item = {
        "invoice_id": invoice_id,
        "source_key": source_key,
        "status": status,
        "fields": fields,
        "issues": [{"code": i.code, "message": i.message, "field": i.field} for i in validation.issues],
        "extraction": {
            "engine": "bedrock",
            "latency_s": Decimal(str(result["latency_s"])),   # DynamoDB needs Decimal, not float
            "cost_usd": Decimal(str(result["cost_usd"])),
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
        },
        "processed_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        # The condition makes the write itself idempotent, even if two copies run at once
        table.put_item(Item=item, ConditionExpression="attribute_not_exists(invoice_id)")
    except ClientError as err:
        if err.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return {"invoice_id": invoice_id, "source_key": source_key, "status": "duplicate_skipped"}
        raise

    return {"invoice_id": invoice_id, "source_key": source_key, "status": status,
            "issues": [i.code for i in validation.issues]}


def handler(event, context):
    outcomes = []
    for record in event.get("Records", []):
        bucket = record["s3"]["bucket"]["name"]
        key = unquote_plus(record["s3"]["object"]["key"])   # S3 encodes spaces as "+"
        pdf_bytes = _s3().get_object(Bucket=bucket, Key=key)["Body"].read()

        outcome = process_invoice(pdf_bytes, key, _table(), _extractor())
        log.info(json.dumps({"event": "invoice_processed", **outcome}))
        outcomes.append(outcome)
    return {"processed": outcomes}
