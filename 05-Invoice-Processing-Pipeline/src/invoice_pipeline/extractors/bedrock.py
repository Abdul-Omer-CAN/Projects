"""Invoice extraction with a vision LLM (Claude Haiku) on Amazon Bedrock.

How it works:
1. The PDF page is rendered to a PNG image, so the model reads it like a scan or photo.
2. The image is sent with a "tool" whose input schema IS our invoice format.
   Forcing the model to call that tool (toolChoice) guarantees structured output:
   we get a JSON object with our fields, never free text we'd have to parse.
3. The model is told to transcribe exactly what's printed and NOT fix the math.
   Catching mistakes is the validator's job.
"""

import time

import boto3
import pymupdf

REGION = "us-east-2"
MODEL_ID = "us.anthropic.claude-haiku-4-5-20251001-v1:0"

# USD per 1M tokens for Claude Haiku 4.5 (check the Bedrock pricing page; prices can change)
PRICE_INPUT_PER_M = 1.00
PRICE_OUTPUT_PER_M = 5.00

PROMPT = """You are transcribing an invoice image into structured data.

Rules:
- Transcribe values EXACTLY as printed. Do NOT correct arithmetic, even if numbers don't add up.
- Money: digits and decimal point only (e.g. "1856.64"). No currency symbols or thousands separators.
- Dates: format as YYYY-MM-DD.
- Use null for fields that are not on the invoice.
- currency: the 3-letter code shown (e.g. CAD, USD).

Call the record_invoice tool with the result."""

MONEY = {"type": "string", "description": "Digits and decimal point only, exactly as printed"}
OPTIONAL_STRING = {"type": ["string", "null"]}

INVOICE_TOOL = {
    "toolSpec": {
        "name": "record_invoice",
        "description": "Record the fields extracted from an invoice.",
        "inputSchema": {"json": {
            "type": "object",
            "properties": {
                "invoice_number": {"type": "string"},
                "vendor_name": {"type": "string"},
                "vendor_address": OPTIONAL_STRING,
                "customer_name": OPTIONAL_STRING,
                "invoice_date": {"type": "string", "description": "YYYY-MM-DD"},
                "due_date": {"type": ["string", "null"], "description": "YYYY-MM-DD, or null if not shown"},
                "currency": {"type": "string"},
                "line_items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "description": {"type": "string"},
                            "quantity": {"type": "string"},
                            "unit_price": MONEY,
                            "amount": MONEY,
                        },
                        "required": ["description", "quantity", "unit_price", "amount"],
                    },
                },
                "subtotal": MONEY,
                "tax": MONEY,
                "total": MONEY,
            },
            "required": ["invoice_number", "vendor_name", "invoice_date", "line_items", "subtotal", "total"],
        }},
    }
}


def pdf_to_png(pdf_bytes: bytes, dpi: int = 150) -> bytes:
    """Render the first page of a PDF to PNG bytes."""
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        return doc[0].get_pixmap(dpi=dpi).tobytes("png")


class BedrockExtractor:
    name = "bedrock"

    def __init__(self, region: str = REGION, model_id: str = MODEL_ID):
        self.client = boto3.client("bedrock-runtime", region_name=region)
        self.model_id = model_id

    def extract(self, pdf_bytes: bytes) -> dict:
        """Returns {"raw": extracted fields, "latency_s", "input_tokens", "output_tokens", "cost_usd"}."""
        image = pdf_to_png(pdf_bytes)

        start = time.perf_counter()
        response = self.client.converse(
            modelId=self.model_id,
            messages=[{"role": "user", "content": [
                {"image": {"format": "png", "source": {"bytes": image}}},
                {"text": PROMPT},
            ]}],
            toolConfig={"tools": [INVOICE_TOOL], "toolChoice": {"tool": {"name": "record_invoice"}}},
            inferenceConfig={"maxTokens": 2000, "temperature": 0},
        )
        latency = time.perf_counter() - start

        tool_use = next(block["toolUse"] for block in response["output"]["message"]["content"]
                        if "toolUse" in block)
        usage = response["usage"]
        cost = (usage["inputTokens"] * PRICE_INPUT_PER_M + usage["outputTokens"] * PRICE_OUTPUT_PER_M) / 1_000_000

        return {
            "raw": tool_use["input"],
            "latency_s": round(latency, 2),
            "input_tokens": usage["inputTokens"],
            "output_tokens": usage["outputTokens"],
            "cost_usd": round(cost, 6),
        }
