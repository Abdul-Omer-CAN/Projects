"""Invoice validation: schema checks + business rules.

Design decision: validation never raises on a bad invoice. It returns a
ValidationResult listing every problem found. That way the pipeline can route
the invoice to human review WITH the reasons attached ("total doesn't match
line items"), instead of crashing on the first error.

Bad invoices are a normal business event, not an exception.
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from pydantic import ValidationError

from invoice_pipeline.schema import Invoice

# Allow 1 cent of rounding difference when comparing amounts.
TOLERANCE = Decimal("0.01")


@dataclass
class Issue:
    code: str      # machine-readable, e.g. "TOTAL_MISMATCH" (for dashboards/queries)
    message: str   # human-readable, shown to the reviewer
    field: str | None = None


@dataclass
class ValidationResult:
    invoice: Invoice | None          # None if the data didn't even fit the schema
    issues: list[Issue] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.issues


def validate_invoice(raw: dict, today: date | None = None) -> ValidationResult:
    """Validate raw extracted data. Returns every problem found, never raises."""
    today = today or date.today()

    # Step 1: schema (structure and types)
    try:
        invoice = Invoice.model_validate(raw)
    except ValidationError as err:
        issues = [
            Issue(
                code="SCHEMA_INVALID",
                message=e["msg"],
                field=".".join(str(part) for part in e["loc"]),
            )
            for e in err.errors()
        ]
        return ValidationResult(invoice=None, issues=issues)

    # Step 2: business rules (only possible once the structure is valid)
    issues = check_business_rules(invoice, today)
    return ValidationResult(invoice=invoice, issues=issues)


def check_business_rules(invoice: Invoice, today: date) -> list[Issue]:
    issues: list[Issue] = []

    # Each line: quantity x unit price should equal the line amount
    for i, item in enumerate(invoice.line_items):
        expected = item.quantity * item.unit_price
        if abs(expected - item.amount) > TOLERANCE:
            issues.append(Issue(
                code="LINE_AMOUNT_MISMATCH",
                message=f"Line {i + 1} ('{item.description}'): {item.quantity} x {item.unit_price} "
                        f"= {expected:.2f}, but the invoice says {item.amount}",
                field=f"line_items.{i}.amount",
            ))

    # Line items should add up to the subtotal
    lines_sum = sum((item.amount for item in invoice.line_items), Decimal("0"))
    if abs(lines_sum - invoice.subtotal) > TOLERANCE:
        issues.append(Issue(
            code="SUBTOTAL_MISMATCH",
            message=f"Line items add up to {lines_sum:.2f}, but the subtotal says {invoice.subtotal}",
            field="subtotal",
        ))

    # Subtotal + tax should equal the total
    expected_total = invoice.subtotal + invoice.tax
    if abs(expected_total - invoice.total) > TOLERANCE:
        issues.append(Issue(
            code="TOTAL_MISMATCH",
            message=f"Subtotal {invoice.subtotal} + tax {invoice.tax} = {expected_total:.2f}, "
                    f"but the total says {invoice.total}",
            field="total",
        ))

    # Dates should make sense
    if invoice.invoice_date > today:
        issues.append(Issue(
            code="FUTURE_INVOICE_DATE",
            message=f"Invoice date {invoice.invoice_date} is in the future",
            field="invoice_date",
        ))
    if invoice.due_date and invoice.due_date < invoice.invoice_date:
        issues.append(Issue(
            code="DUE_BEFORE_INVOICE_DATE",
            message=f"Due date {invoice.due_date} is before invoice date {invoice.invoice_date}",
            field="due_date",
        ))

    return issues
