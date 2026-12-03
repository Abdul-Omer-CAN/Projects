# 05. Intelligent Invoice Processing Pipeline

An event-driven, serverless AWS pipeline that turns invoice PDFs and scans into validated, structured data. A rules engine routes problem invoices to human review, technical failures land in a dead-letter queue with an alarm, and an evaluation harness measures exactly how accurate each AI engine is.

**Status:** Milestones 1–3 complete. The pipeline is live on AWS: uploading an invoice to S3 starts a Step Functions workflow that checks for duplicates, extracts with Claude on Bedrock, validates, stores the result, and emails a reviewer when something is wrong. Next: the data lake and SQL analytics (see [Roadmap](#roadmap)).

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

## Running on AWS

The whole system is defined as infrastructure as code with the **AWS CDK** (Python): `cdk deploy` creates all 37 resources, `cdk destroy` removes them.

```
S3 upload (.pdf) ──▶ EventBridge rule ──▶ Step Functions workflow:

  [Check duplicate] ── already processed ──▶ Skipped duplicate (end)
        │
  [Extract]  Claude on Bedrock ── TransientAIError ──▶ retry 5s → 10s → 20s
        │                       ── any other error / retries used up ──▶ SQS dead-letter queue ──▶ CloudWatch alarm ──▶ email
  [Validate]
        │
  [Store]    DynamoDB, status "valid" or "needs_review"
        │
    ◇ Needs review? ── yes ──▶ SNS email to the reviewer, with the issues
```

**Design decisions**

- **One Lambda per step.** Failure isolation: a Bedrock timeout retries only the Extract step. Each step has its own memory, timeout and IAM role. Only Extract can call Bedrock, only Store can write to DynamoDB, and Validate has no AWS permissions at all.
- **Idempotency in two layers.** The invoice ID is the SHA-256 hash of the file's contents. *Check duplicate* stops a re-upload (even under a new filename) before the paid AI call. The Store step's conditional write (`attribute_not_exists`) is atomic, so even two copies running at the same moment create only one record.
- **Three kinds of failure, three paths:**

  | Type | Example | Path |
  |---|---|---|
  | Business | Totals don't add up, invalid schema | Stored as `needs_review` → SNS email to a reviewer |
  | Temporary technical | Bedrock throttling or timeout | Retried with exponential backoff, then the dead-letter queue |
  | Permanent technical | Access denied, corrupted file | Dead-letter queue immediately, no retries |

- **Retries by error name.** Step Functions only sees an error's class name, and boto3 reports every Bedrock error as a generic `ClientError`. The Extract step reads the real error code and re-raises temporary ones as `TransientAIError`, the only name on the retry list. Everything else falls through to the catch-all.
- **Failures stay visible.** The dead-letter queue keeps failed invoices for 14 days with the original input and error, so they can be inspected and replayed. A CloudWatch alarm fires once when the queue goes from empty to non-empty and emails the on-call engineer.
- **Cost guardrails.** Pay-per-request DynamoDB and Lambda cost $0 while idle, and logs are kept for two weeks. An AWS Budgets action blocks Bedrock for both the developer account and the Extract Lambda's role if monthly spend passes $1.

**Verified on AWS:** a clean invoice stored as `valid`; an invoice with a planted total mismatch stored as `needs_review` with a review email; a re-uploaded invoice stopped at *Check duplicate*; and a corrupted PDF routed straight to the dead-letter queue, raising the alarm email.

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
- **Total AI spend for the benchmark:** about $1.50.

---

## Quick start

**Deploy to AWS** (needs AWS credentials, Node.js and the CDK CLI: `npm install -g aws-cdk`):

```powershell
python -m pip install -r requirements.txt -r infra/requirements.txt
cd infra
cdk bootstrap                               # once per account and region
cdk deploy -c alertEmail=you@example.com    # confirm the subscription email afterwards
cd ..

python scripts/pipeline.py upload data/generated/pdfs/invoice_001.pdf
python scripts/pipeline.py status           # every invoice and its status
python scripts/pipeline.py issues           # why flagged invoices were flagged
python scripts/pipeline.py failed           # invoices waiting in the dead-letter queue
```

**Run the benchmark locally:**

```powershell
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
infra/
├── app.py             CDK entry point
└── invoice_stack.py   the AWS stack: S3, EventBridge, Step Functions, Lambdas, DynamoDB, SQS, SNS, alarm
scripts/
├── build_lambda.py    packages the code with Linux builds of its libraries (no Docker needed)
└── pipeline.py        upload / status / issues / failed / protect helpers
src/invoice_pipeline/
├── steps.py           the four workflow steps and their named errors
├── handler.py         milestone 2 single-Lambda handler (shared AWS clients)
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
tests/                 54 tests (pytest), including CDK infrastructure tests
```

---

## Roadmap

1. ✅ **Local pipeline and benchmark:** schema, validation, synthetic data, scan simulator, two extractors, evaluation harness
2. ✅ **Core AWS pipeline:** S3 upload → Lambda → DynamoDB, defined with AWS CDK, idempotent, least-privilege
3. ✅ **Orchestration:** EventBridge → Step Functions, retries by error name, SQS dead-letter queue with alarm, SNS review alerts
4. ⬜ **Data lake:** S3 (Parquet) → Glue → Athena SQL analytics (spend per vendor, monthly trends, error rates)
5. ⬜ **Production polish:** CloudWatch dashboard and alarms, load test, GitHub Actions CI/CD
6. ⬜ **Design doc** with architecture diagram and trade-offs
