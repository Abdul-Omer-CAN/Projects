"""Invoice data model.

This is the contract for the whole pipeline: whatever the AI extracts from an
invoice must fit this shape before anything else happens to it.

The schema only checks STRUCTURE (right fields, right types, sensible values).
Business rules, like "do the line items add up to the total?", live in
validation.py, because a structurally fine invoice can still be wrong.
"""

from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator

# Money is stored as Decimal, never float.
# float can't represent most decimals exactly: 0.1 + 0.2 == 0.30000000000000004.
# For financial data that rounding error is a real bug, so Decimal it is.
Money = Decimal


class LineItem(BaseModel):
    """One row on the invoice, e.g. '3 x Printer paper @ $12.50 = $37.50'."""

    model_config = ConfigDict(str_strip_whitespace=True)

    description: str = Field(min_length=1)
    quantity: Decimal = Field(gt=0)
    unit_price: Money = Field(ge=0)
    amount: Money = Field(ge=0)


class Invoice(BaseModel):
    """A fully extracted invoice."""

    model_config = ConfigDict(str_strip_whitespace=True)

    invoice_number: str = Field(min_length=1)
    vendor_name: str = Field(min_length=1)
    vendor_address: str | None = None
    customer_name: str | None = None

    invoice_date: date
    due_date: date | None = None

    currency: str = Field(default="USD", min_length=3, max_length=3)
    line_items: list[LineItem] = Field(min_length=1)

    subtotal: Money = Field(ge=0)
    tax: Money = Field(default=Decimal("0"), ge=0)
    total: Money = Field(ge=0)

    @field_validator("currency")
    @classmethod
    def currency_uppercase(cls, value: str) -> str:
        # Normalize "usd" -> "USD" so grouping by currency works later.
        return value.upper()
