"""Step Functions tasks: one function per step of the invoice workflow (milestone 3).

Step Functions passes a JSON dict (the "state") from step to step. Each function
receives it, adds its own results, and returns it.

The PDF itself is never passed between steps (state is limited to 256 KB):
each step that needs it reads it from S3 by bucket + key.

Errors are named on purpose, because Step Functions decides what to do by error name:
- TransientAIError  -> temporary (throttling, timeouts): the workflow retries it
- CorruptFileError  -> permanent: no retry, straight to the dead-letter queue
- anything else     -> treated as permanent too (e.g. AccessDeniedException)
"""

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

from botocore.exceptions import ClientError, ConnectTimeoutError, EndpointConnectionError, ReadTimeoutError

from invoice_pipeline.handler import _extractor, _s3, _table
from invoice_pipeline.normalize import normalize_fields
from invoice_pipeline.validation import validate_invoice

# Bedrock error codes that are worth retrying: the problem is temporary
TRANSIENT_CODES = {
    "ThrottlingException", "ModelTimeoutException", "ServiceUnavailableException",
    "InternalServerException", "ModelNotReadyException",
}


class TransientAIError(Exception):
    """Temporary AI service problem. Step Functions retries this with backoff."""


class CorruptFileError(Exception):
    """The file can't be read as a PDF. Retrying will never help."""


def _read_pdf(bucket: str, key: str) -> bytes:
    return _s3().get_object(Bucket=bucket, Key=key)["Body"].read()


# --- Step 1: the cheap gate before the paid AI call ----------------------------------
def check_duplicate(event, context):
    pdf_bytes = _read_pdf(event["bucket"], event["key"])
    invoice_id = hashlib.sha256(pdf_bytes).hexdigest()           # content fingerprint
    existing = _table().get_item(Key={"invoice_id": invoice_id}).get("Item")
    return {**event, "invoice_id": invoice_id, "duplicate": existing is not None}


# --- Step 2: Claude reads the invoice ---------------------------------------------------
def extract(event, context):
    pdf_bytes = _read_pdf(event["bucket"], event["key"])

    import pymupdf
    try:
        pymupdf.open(stream=pdf_bytes, filetype="pdf").close()
    except Exception as err:
        raise CorruptFileError(f"{event['key']} is not a readable PDF: {err}") from err

    try:
        result = _extractor().extract(pdf_bytes)
    except ClientError as err:
        code = err.response["Error"]["Code"]
        if code in TRANSIENT_CODES:
            raise TransientAIError(f"Bedrock {code}") from err
        raise                                                   # e.g. AccessDenied: permanent
    except (ReadTimeoutError, ConnectTimeoutError, EndpointConnectionError) as err:
        raise TransientAIError(f"Network problem reaching Bedrock: {err}") from err

    return {
        **event,
        "fields": normalize_fields(result["raw"]),
        "extraction": {
            "engine": "bedrock",
            "latency_s": result["latency_s"],
            "cost_usd": result["cost_usd"],
            "input_tokens": result.get("input_tokens"),
            "output_tokens": result.get("output_tokens"),
        },
    }


# --- Step 3: math and logic checks ------------------------------------------------------
def validate(event, context):
    fields = {k: v for k, v in event["fields"].items() if v is not None}
    result = validate_invoice(fields)
    return {
        **event,
        "status": "valid" if result.is_valid else "needs_review",
        "issues": [{"code": i.code, "message": i.message, "field": i.field} for i in result.issues],
    }


# --- Step 4: save the record (both branches use this) -----------------------------------
def store(event, context):
    item = {
        "invoice_id": event["invoice_id"],
        "source_key": event["key"],
        "status": event["status"],
        "fields": event["fields"],
        "issues": event["issues"],
        "extraction": {k: (Decimal(str(v)) if isinstance(v, float) else v)   # DynamoDB: no floats
                       for k, v in event["extraction"].items()},
        "processed_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _table().put_item(Item=item, ConditionExpression="attribute_not_exists(invoice_id)")
        stored = True
    except ClientError as err:
        if err.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        stored = False                                          # a parallel copy saved it first
    return {**event, "stored": stored}
