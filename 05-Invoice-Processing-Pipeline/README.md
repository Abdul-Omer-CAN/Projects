# 05. Intelligent Invoice Processing Pipeline

An AI document-extraction pipeline that turns invoice PDFs and scans into validated, structured data, with a rules engine that routes problem invoices to human review and an evaluation harness that measures exactly how accurate each AI engine is.

**Status:** Milestone 1 (local pipeline + engine benchmark) complete. Next: deploying the pipeline on AWS (see [Roadmap](#roadmap)).

---

## How it works

```
Invoice PDF / scan
      │
      ▼
 1. Extract ──── AI model reads the document → structured JSON
      │          (Claude Haiku on Amazon Bedrock, or Amazon Textract)
      ▼
 2. Validate ─── Pydantic schema + business rules
      │          • quantity × unit price = line amount
      │          • line items sum to the subtotal
      │          • subtotal + tax = total
      │          • invoice date not in the future, due date after invoice date
      ▼
 3. Route ────── valid → store
                 problems → human review, with issue codes and explanations
```

**Extraction.** The Bedrock extractor renders each page to an image and sends it to Claude with a *tool* whose input schema is the invoice format. Forcing that tool call (tool use) guarantees structured output: the model fills our fields and never returns free text. The prompt tells it to transcribe exactly what is printed and **not** fix arithmetic, because catching mistakes is the validator's job.

**Validation.** Validation never crashes on a bad invoice. It returns every problem found, each with a machine-readable code (`TOTAL_MISMATCH`, `DUE_BEFORE_INVOICE_DATE`, ...) and a human-readable message, so a reviewer sees *why* an invoice was flagged. Money is stored as `Decimal`, never `float`.

---

## How the benchmark works

| Piece | What it does |
|---|---|
| **Synthetic dataset** (`synthetic.py`) | 30 invoices across 3 layouts with different wording ("Invoice #" vs "Bill No.", "Total" vs "Balance Due"). Each has a ground-truth answer key. 20% contain a planted billing error, and each planted error breaks exactly one validation rule. Fixed seed, fully reproducible. |
| **Scan simulator** (`degrade.py`) | Makes a "scanned" copy of every invoice at three severities (10 light, 10 medium, 10 heavy): tilt, blur, resolution loss, sensor noise, faded contrast, uneven lighting, JPEG compression. The exact damage settings are recorded per invoice. |
| **Evaluation harness** (`evaluate.py`) | Grades two stages against the answer keys. **Extraction:** every field is compared with ground truth after normalization (dates, currency formats, whitespace). **Validation:** the validator's verdict is compared with the expected issues. |

**Scoring rules** (identical for every engine): names, addresses and descriptions ignore case and punctuation. Invoice numbers must match exactly. A wrong letter always counts as wrong.

**What the harness reports:** field accuracy (overall, and by field type, layout and scan severity), perfect invoices, invented or dropped line items, and validator outcomes: planted errors **caught**, **missed**, or caught **+extra** issues, plus **false alarms** where an AI misread made a correct invoice look wrong.

---

## Results

Three engines on the same 60 documents. **Textract v1** is a straightforward mapping of Textract's fields. **Textract v2** adds two documented fixes for Textract's consistent quirks: it uses Textract's vendor group to separate the vendor name from the address, and reads due dates from printed labels like "Pay By," excluding amount labels like "Balance Due."

### Clean invoices (30)

| Metric | Claude (Bedrock) | Textract v1 | Textract v2 |
|---|---|---|---|
| Field accuracy | **100%** | 93.5% | 99.8% |
| Perfect invoices | **30/30** | 0/30 | 29/30 |
| Money fields | 100% | 100% | 100% |
| Planted errors missed | **0** | 1 | **0** |
| False alarms | **0** | 0 | **0** |
| Cost per invoice | **$0.0045** | $0.01 | $0.01 |
| Avg latency | 2.0s | 1.8s | 1.8s |

### Scanned invoices (30: 10 light, 10 medium, 10 heavy)

| Metric | Claude (Bedrock) | Textract v1 | Textract v2 |
|---|---|---|---|
| Field accuracy | **98.8%** | 89.0% | 95.2% |
| Light / medium / heavy scans | **100 / 100 / 96.6%** | 93.5 / 87.8 / 85.8% | 100 / 93.9 / 91.7% |
| Perfect invoices | **27/30** | 0/30 | 22/30 |
| Wrong line-item count | **1** | 2 | 2 |
| Planted errors missed | **0** | 1 | **0** |
| False alarms | **1** | 3 | 3 |
| Cost per invoice | **$0.0046** | $0.01 | $0.01 |
| Avg latency | 2.5s | 2.3s | 2.3s |

### Key findings

- **On clean invoices, most of Textract's gap was integration code, not the engine.** Better mapping took it from 93.5% to 99.8%, nearly tied with Claude.
- **On scans, Claude stays clearly ahead** (98.8% vs 95.2%, and 96.6% vs 91.7% on heavy scans). Textract's remaining errors are reading failures that mapping can't fix: scrambled word order ("Ltd. Orion Engineering"), dropped or shifted line items, and reading the column header "Description" as a product.
- **Claude is less than half the cost per invoice.** Bedrock is therefore the engine for the AWS pipeline, chosen on measured accuracy, cost and failure behavior.
- **Validation is a safety net for AI misreads.** When a misread breaks the arithmetic (Claude read `966.84` as `966.64` on a heavy scan), the invoice goes to review instead of being stored wrong. But misreads that don't touch the math pass silently ("Orion" read as "Onon"), and only the harness exposes them. That motivates future safeguards like matching names against a known vendor/customer list.
- **Failure modes surfaced by evaluation:** digit misreads, a hallucinated line item (Claude turned the subtotal row into a fake product on a heavy scan), and a planted billing error missed because a due date wasn't extracted (Textract v1).

### Caveats

- **Small dataset.** 30 invoices per condition, so single errors move percentages noticeably.
- **Synthetic documents.** Real invoices are messier. The scan simulator narrows the gap but doesn't close it.
- **Tuned on the test set.** The Textract v2 fixes were developed while looking at these same 60 documents, so its scores are somewhat optimistic. A proper next step is a separate held-out dataset for tuning vs. reporting.

---

## Engineering notes

- **Raw responses are saved.** Textract's full API responses are stored alongside the mapped results, so mapping changes can be re-scored with `--reparse` at **zero cost**, with no API calls. This caught a real bug: a first version of the due-date rule matched "Balance Due" (it contains "due") and turned totals into due dates. The harness showed it immediately, the raw responses showed why, and re-scoring the fix cost nothing.
- **Never pay twice.** Extraction skips invoices that already have results, and `--limit N` allows cheap trial runs.
- **Cost guardrails.** An AWS Budgets action automatically attaches an IAM deny policy for Bedrock and Textract if monthly spend passes $1.
- **Total AI spend for this milestone:** about $1.50.

---

## Quick start

```powershell
python -m pip install -r requirements.txt
$env:PYTHONPATH="src"

# 1. Generate the dataset (clean + scanned)
python -m invoice_pipeline.synthetic --count 30 --seed 42
python -m invoice_pipeline.degrade

# 2. Extract (needs AWS credentials; use --limit 2 for a cheap test)
python -m invoice_pipeline.extract --engine bedrock
python -m invoice_pipeline.extract --engine textract
python -m invoice_pipeline.extract --engine bedrock  --data data/scanned
python -m invoice_pipeline.extract --engine textract --data data/scanned

# 3. Score side by side
python -m invoice_pipeline.evaluate --engines bedrock textract
python -m invoice_pipeline.evaluate --engines bedrock textract --data data/scanned

# Run the test suite
python -m pytest
```

## Project structure

```
src/invoice_pipeline/
├── schema.py          Pydantic invoice model (structure and types)
├── validation.py      business rules → issue codes, never raises
├── synthetic.py       invoice generator with answer keys and planted errors
├── degrade.py         scan simulator (light / medium / heavy)
├── normalize.py       canonical formats for dates, money, text
├── extract.py         runs an engine over a dataset, saves results
├── evaluate.py        evaluation harness and report
└── extractors/
    ├── bedrock.py     Claude on Bedrock via tool use
    └── textract.py    Textract AnalyzeExpense → our format
tests/                 36 tests (pytest)
```

---

## Roadmap

1. ✅ **Local pipeline and benchmark:** schema, validation, synthetic data, scan simulator, two extractors, evaluation harness
2. ⬜ **Core AWS pipeline:** S3 upload → Lambda (extract + validate) → DynamoDB, defined with AWS CDK, idempotent processing
3. ⬜ **Orchestration:** Step Functions, retries, SQS dead-letter queue, "needs review" status with SNS alerts
4. ⬜ **Data lake:** S3 (Parquet) → Glue → Athena SQL analytics (spend per vendor, monthly trends, error rates)
5. ⬜ **Production polish:** CloudWatch dashboard and alarms, load test, GitHub Actions CI/CD
6. ⬜ **Design doc** with architecture diagram and trade-offs
