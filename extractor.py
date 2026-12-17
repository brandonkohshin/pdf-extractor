"""
extractor.py - Sends a PDF to Claude and gets back clean, structured invoice data.

How it works, in three steps:
  1. The PDF bytes are base64-encoded and sent to Claude as a "document".
  2. Claude is asked to fill in the `Invoice` structure defined below. The
     Anthropic SDK's `parse()` helper guarantees the reply matches that
     structure (this is called "structured outputs").
  3. `check_totals()` adds up the line items and compares them to the total.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Optional

import anthropic
from pydantic import BaseModel, Field

# The Claude model used for extraction.
MODEL = "claude-opus-5-5"

# If the line items and the total differ by more than this, we flag a mismatch.
# One cent covers normal rounding on printed receipts.
TOLERANCE = 0.01

# Claude's API accepts PDF requests up to 32 MB. Base64 makes files ~33% bigger,
# so we stop a little before that and give a friendly message instead.
MAX_PDF_BYTES = 24 * 1024 * 1024


# ---------------------------------------------------------------------------
# The shape of the data we want back from Claude
# ---------------------------------------------------------------------------

class LineItem(BaseModel):
    description: str = Field(description="What was bought, as written on the document.")
    quantity: Optional[float] = Field(description="Quantity, or null if not shown.")
    unit_price: Optional[float] = Field(description="Price per unit, or null if not shown.")
    amount: float = Field(description="Line total for this item (quantity x unit price, after any per-line discount).")


class Invoice(BaseModel):
    vendor_name: Optional[str] = Field(description="The business that issued the invoice/receipt.")
    invoice_date: Optional[str] = Field(description="Invoice or purchase date in YYYY-MM-DD format, or null if not found.")
    invoice_number: Optional[str] = Field(description="Invoice / receipt number, or null if not shown.")
    currency: Optional[str] = Field(description="3-letter currency code such as USD, EUR, MYR, or null if unclear.")
    line_items: list[LineItem]
    tax: Optional[float] = Field(description="Total tax / VAT / GST / service tax, or null if none is shown.")
    shipping_and_fees: Optional[float] = Field(description="Shipping, delivery, service or other extra charges not listed as line items, or null.")
    discount: Optional[float] = Field(description="Whole-document discount as a POSITIVE number, or null. Do not include per-line discounts already reflected in line amounts.")
    total_amount: Optional[float] = Field(description="The final total / amount due printed on the document, or null if not found.")
    notes: Optional[str] = Field(description="Anything unclear or hard to read (smudges, handwriting, cut-off text), or null.")


SYSTEM_PROMPT = """You extract data from invoices and receipts, which are often messy: \
scanned, skewed, handwritten, faded, or in mixed languages.

Rules:
- Copy numbers exactly as printed. Never invent or "fix" numbers so they add up; \
a separate step checks the arithmetic, and a mismatch is useful information.
- Use plain numbers for money (no currency symbols, no thousands separators).
- Only list real purchased items as line items. Put tax, shipping/fees and \
document-level discounts in their own fields, not in line_items.
- If a field is genuinely missing or unreadable, use null and mention it in notes.
- If the PDF contains several invoices, extract only the first one and say so in notes."""


# ---------------------------------------------------------------------------
# Calling Claude
# ---------------------------------------------------------------------------

class ExtractionError(Exception):
    """Raised with a beginner-friendly message when extraction fails."""


def extract_invoice(client: anthropic.Anthropic, pdf_bytes: bytes) -> Invoice:
    """Send one PDF to Claude and return the extracted `Invoice`."""
    if len(pdf_bytes) > MAX_PDF_BYTES:
        raise ExtractionError("This PDF is too large (limit is about 24 MB). Try compressing it or splitting it.")

    pdf_b64 = base64.standard_b64encode(pdf_bytes).decode("ascii")

    try:
        response = client.beta.messages.parse(
            model=MODEL,
            max_tokens=16000,
            system=SYSTEM_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "document",
                            "source": {"type": "base64", "media_type": "application/pdf", "data": pdf_b64},
                        },
                        {"type": "text", "text": "Extract the invoice/receipt data from this document."},
                    ],
                }
            ],
            output_format=Invoice,
            # If Claude's safety filters ever wrongly decline a harmless invoice,
            # this lets the API retry automatically on a suitable fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.AuthenticationError:
        raise ExtractionError("Your Anthropic API key was rejected. Check ANTHROPIC_API_KEY in your .env file.")
    except anthropic.PermissionDeniedError:
        raise ExtractionError("Your API key doesn't have access to this model. Check your Anthropic Console account.")
    except anthropic.RateLimitError:
        raise ExtractionError("Rate limit reached. Wait a minute and try again, or upload fewer files at once.")
    except anthropic.BadRequestError as e:
        raise ExtractionError(f"Claude couldn't read this file (it may be corrupted or password-protected): {e.message}")
    except anthropic.APIStatusError as e:
        raise ExtractionError(f"The Anthropic API returned an error ({e.status_code}): {e.message}")
    except anthropic.APIConnectionError:
        raise ExtractionError("Couldn't connect to the Anthropic API. Check your internet connection.")

    if response.stop_reason == "refusal":
        raise ExtractionError("Claude declined to process this document.")
    if response.stop_reason == "max_tokens":
        raise ExtractionError("The document has too many line items to extract in one go.")

    invoice = response.parsed_output
    if invoice is None:
        raise ExtractionError("Claude's reply couldn't be read as invoice data. Please try again.")
    return invoice


# ---------------------------------------------------------------------------
# Checking the arithmetic
# ---------------------------------------------------------------------------

@dataclass
class TotalsCheck:
    line_items_sum: float
    expected_total: float  # line items + tax + fees - discount
    difference: Optional[float]  # printed total - expected total
    status: str  # "OK", "MISMATCH" or "NO TOTAL"
    message: str


def _money(value: Optional[float]) -> float:
    return round(value or 0.0, 2)


def check_totals(invoice: Invoice) -> TotalsCheck:
    """Check that line items (plus tax and fees, minus discount) add up to the total."""
    items_sum = round(sum(item.amount for item in invoice.line_items), 2)
    extras = _money(invoice.tax) + _money(invoice.shipping_and_fees) - _money(invoice.discount)
    expected = round(items_sum + extras, 2)

    if invoice.total_amount is None:
        return TotalsCheck(items_sum, expected, None, "NO TOTAL", "No total amount was found on the document.")

    total = round(invoice.total_amount, 2)
    difference = round(total - expected, 2)

    if abs(difference) <= TOLERANCE:
        return TotalsCheck(items_sum, expected, difference, "OK", "Line items add up to the total.")

    # Common case: tax is already included in the line prices (e.g. VAT-inclusive receipts).
    if invoice.tax and abs(total - (expected - _money(invoice.tax))) <= TOLERANCE:
        return TotalsCheck(items_sum, expected, 0.0, "OK", "Line items add up to the total (tax is included in item prices).")

    return TotalsCheck(
        items_sum,
        expected,
        difference,
        "MISMATCH",
        f"Line items (plus tax/fees, minus discount) come to {expected:,.2f}, "
        f"but the document total is {total:,.2f} (off by {difference:+,.2f}).",
    )
