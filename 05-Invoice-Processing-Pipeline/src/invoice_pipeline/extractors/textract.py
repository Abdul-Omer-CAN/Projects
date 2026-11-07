"""Invoice extraction with Amazon Textract AnalyzeExpense.

Textract is a purpose-built document reader, not a general LLM. AnalyzeExpense
returns fields it has already labeled (VENDOR_NAME, TOTAL, DUE_DATE...) plus line
items, each with a confidence score. This module maps those labels onto our
invoice format.

Differences from the Bedrock extractor worth knowing:
- No prompt: we can't tell Textract what we want, only map what it returns.
- Values come back as printed text ("$2,339.35", "Jun 27, 2026"); normalize.py cleans them.
- Each value has a confidence score (0-100), which we keep for later analysis.

Mapping v2 changes (documented, applied the same way to every invoice):
- Vendor name/address come from Textract's VENDOR group (its NAME and ADDRESS_BLOCK
  fields), which separate the name from the address. The merged VENDOR_NAME /
  VENDOR_ADDRESS fields are only a fallback, cleaned by splitting at the street number.
- Due dates are also read from the printed label ("Pay By", "Payment Due") when Textract
  doesn't classify the field itself. Labels about amounts ("Balance Due", "Amount Due")
  are excluded, and the value must actually be a date.
"""

import re
import time

import boto3

from invoice_pipeline.extractors.bedrock import pdf_to_png
from invoice_pipeline.normalize import normalize_date

REGION = "us-east-2"
PRICE_PER_PAGE = 0.01   # AnalyzeExpense, USD per page (check the Textract pricing page)

# Textract field type -> our field. Listed in order of preference when several exist.
SUMMARY_MAP = {
    "invoice_number": ["INVOICE_RECEIPT_ID"],
    "vendor_name": ["VENDOR_NAME", "NAME"],
    "vendor_address": ["VENDOR_ADDRESS", "ADDRESS"],
    "customer_name": ["RECEIVER_NAME"],
    "invoice_date": ["INVOICE_RECEIPT_DATE", "ORDER_DATE"],
    "due_date": ["DUE_DATE"],
    "subtotal": ["SUBTOTAL"],
    "tax": ["TAX"],
    "total": ["TOTAL", "AMOUNT_DUE"],
}
# Some labels Textract doesn't classify. Fall back to the printed label next to the value.
LABEL_FALLBACKS = {
    "due_date": re.compile(r"\b(due|pay\s*by|payment\s*due)\b", re.I),
}
# "Balance Due" / "Amount Due" are totals, not due dates (a bug in the first v2 run)
LABEL_EXCLUDE = re.compile(r"amount|balance|total", re.I)
ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

LINE_MAP = {"description": "ITEM", "quantity": "QUANTITY", "unit_price": "UNIT_PRICE", "amount": "PRICE"}


def _label_fallback(fields: list, pattern) -> dict | None:
    """Find a value whose printed label matches pattern, e.g. 'Pay By' -> due date."""
    best = None
    for f in fields:
        label = f.get("LabelDetection", {}).get("Text", "")
        value = f.get("ValueDetection", {})
        if not (label and value.get("Text")) or not pattern.search(label) or LABEL_EXCLUDE.search(label):
            continue
        if not ISO_DATE.match(normalize_date(value["Text"]) or ""):
            continue  # the value must actually be a date
        conf = value.get("Confidence", 0)
        if best is None or conf > best["confidence"]:
            best = {"text": value["Text"], "confidence": round(conf, 1)}
    return best


def _split_name_and_address(name: str | None, address: str | None) -> tuple:
    """Textract often merges the vendor name and address block.

    Street addresses start with a number, so:
    - name:    cut at the first word starting with a digit  ("Acme Co 8 Market" -> "Acme Co")
    - address: drop the words before the first word starting with a digit
    """
    def first_digit_word(text):
        return next((i for i, w in enumerate(text.split()) if w[:1].isdigit()), None)

    if name:
        i = first_digit_word(name)
        if i:  # only cut if there are words before the number
            name = " ".join(name.split()[:i]).rstrip(",. ")
    if address:
        i = first_digit_word(address)
        if i:
            address = " ".join(address.split()[i:])
    return name, address


def _best_fields(fields: list) -> dict:
    """Group Textract fields by type, keeping the highest-confidence value of each type."""
    best = {}
    for f in fields:
        ftype = f.get("Type", {}).get("Text")
        value = f.get("ValueDetection", {})
        text = value.get("Text")
        if not ftype or not text:
            continue
        conf = value.get("Confidence", 0)
        if ftype not in best or conf > best[ftype]["confidence"]:
            best[ftype] = {"text": text, "confidence": round(conf, 1),
                           "currency": f.get("Currency", {}).get("Code")}
    return best


def _vendor_group_field(fields: list, ftype: str) -> dict | None:
    """Highest-confidence field of ftype that Textract tagged as belonging to the VENDOR group."""
    best = None
    for f in fields:
        if f.get("Type", {}).get("Text") != ftype:
            continue
        groups = [t for g in f.get("GroupProperties", []) for t in g.get("Types", [])]
        value = f.get("ValueDetection", {})
        if "VENDOR" in groups and value.get("Text"):
            conf = value.get("Confidence", 0)
            if best is None or conf > best["confidence"]:
                best = {"text": value["Text"], "confidence": round(conf, 1)}
    return best


def _pick(best: dict, types: list) -> dict | None:
    return next((best[t] for t in types if t in best), None)


def parse_expense_response(response: dict) -> tuple[dict, dict]:
    """Turn a raw AnalyzeExpense response into (fields in our format, confidence per field)."""
    doc = response["ExpenseDocuments"][0]
    summary = _best_fields(doc.get("SummaryFields", []))

    fields, confidence = {}, {}
    for ours, theirs in SUMMARY_MAP.items():
        hit = _pick(summary, theirs)
        if not hit and ours in LABEL_FALLBACKS:
            hit = _label_fallback(doc.get("SummaryFields", []), LABEL_FALLBACKS[ours])
        fields[ours] = hit["text"] if hit else None
        if hit:
            confidence[ours] = hit["confidence"]

    # Prefer the VENDOR group's separate name and address; fall back to splitting the merged fields
    raw_fields = doc.get("SummaryFields", [])
    group_name = _vendor_group_field(raw_fields, "NAME")
    group_address = _vendor_group_field(raw_fields, "ADDRESS_BLOCK")
    name, address = _split_name_and_address(fields["vendor_name"], fields["vendor_address"])
    if group_name:
        name, confidence["vendor_name"] = group_name["text"], group_name["confidence"]
    if group_address:
        address, confidence["vendor_address"] = group_address["text"], group_address["confidence"]
    fields["vendor_name"], fields["vendor_address"] = name, address

    # Currency: Textract may attach a currency code to amounts; otherwise look for one in the total text
    total_hit = _pick(summary, SUMMARY_MAP["total"])
    currency = total_hit and total_hit.get("currency")
    if not currency and total_hit:
        match = re.search(r"\b([A-Z]{3})\b", total_hit["text"])
        currency = match.group(1) if match else None
    fields["currency"] = currency

    line_items = []
    for group in doc.get("LineItemGroups", []):
        for item in group.get("LineItems", []):
            row = _best_fields(item.get("LineItemExpenseFields", []))
            line = {ours: (row[theirs]["text"] if theirs in row else None) for ours, theirs in LINE_MAP.items()}
            if any(line.values()):
                line_items.append(line)
    fields["line_items"] = line_items
    return fields, confidence


class TextractExtractor:
    name = "textract"

    def __init__(self, region: str = REGION):
        self.client = boto3.client("textract", region_name=region)

    def extract(self, pdf_bytes: bytes) -> dict:
        # Send the same PNG image Bedrock sees, so the comparison is fair
        image = pdf_to_png(pdf_bytes)

        start = time.perf_counter()
        response = self.client.analyze_expense(Document={"Bytes": image})
        latency = time.perf_counter() - start

        fields, confidence = parse_expense_response(response)
        return {
            "raw": fields,
            "api_response": {k: v for k, v in response.items() if k != "ResponseMetadata"},
            "confidence": confidence,
            "latency_s": round(latency, 2),
            "cost_usd": PRICE_PER_PAGE,
        }
