"""
extractor.py - Sends a PDF to an AI model and gets back clean, structured invoice data.

Two AI providers are supported:
  * Google Gemini  (free tier available) - uses the `google-genai` package
  * Anthropic Claude                     - uses the `anthropic` package

How it works, in three steps:
  1. The PDF bytes are sent to the chosen model.
  2. The model is asked to fill in the `Invoice` structure defined below. Both
     providers support "structured outputs", which force the reply to match
     that structure, and we validate it with Pydantic either way.
  3. `check_totals()` adds up the line items and compares them to the total.
"""

from __future__ import annotations

import base64
import copy
import os
from dataclasses import dataclass
from typing import Optional

import anthropic
from google import genai
from google.genai import errors as genai_errors
from google.genai import types as genai_types
from pydantic import BaseModel, Field, ValidationError

# The names shown in the app's sidebar dropdown.
PROVIDER_GEMINI = "Gemini (Free Tier)"
PROVIDER_CLAUDE = "Claude"
PROVIDERS = [PROVIDER_GEMINI, PROVIDER_CLAUDE]  # first one is the default

# The Claude model used for extraction.
CLAUDE_MODEL = "claude-opus-5-5"

# The Gemini model can be changed in .env with GEMINI_MODEL=...
DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
# Suggested when the free tier's daily limit is hit (it has higher free limits).
FALLBACK_GEMINI_MODEL = "gemini-3.5-flash-lite"


def gemini_model() -> str:
    """The Gemini model name from .env, or the default."""
    return os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL


def model_name(provider: str) -> str:
    """The model that will be used for the given provider."""
    return gemini_model() if provider == PROVIDER_GEMINI else CLAUDE_MODEL

# If the line items and the total differ by more than this, we flag a mismatch.
# One cent covers normal rounding on printed receipts.
TOLERANCE = 0.01

# Size limits per uploaded PDF. Claude accepts requests up to 32 MB and Gemini
# accepts inline files in requests up to about 20 MB. Files are base64-encoded
# (about 33% bigger) when sent, so we stop a little before those limits and
# show a friendly message instead.
MAX_PDF_BYTES = {
    PROVIDER_CLAUDE: 24 * 1024 * 1024,
    PROVIDER_GEMINI: 14 * 1024 * 1024,
}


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

USER_PROMPT = "Extract the invoice/receipt data from this document."


# ---------------------------------------------------------------------------
# Calling Claude
# ---------------------------------------------------------------------------

class ExtractionError(Exception):
    """Raised with a beginner-friendly message when extraction fails."""


def extract_invoice(provider: str, api_key: str, pdf_bytes: bytes) -> Invoice:
    """Send one PDF to the chosen provider and return the extracted `Invoice`."""
    limit = MAX_PDF_BYTES[provider]
    if len(pdf_bytes) > limit:
        raise ExtractionError(
            f"This PDF is too large for {provider} (limit is about {limit // (1024 * 1024)} MB). "
            "Try compressing it or splitting it."
        )

    if provider == PROVIDER_GEMINI:
        return _extract_with_gemini(api_key, pdf_bytes)
    if provider == PROVIDER_CLAUDE:
        return _extract_with_claude(api_key, pdf_bytes)
    raise ExtractionError(f"Unknown provider: {provider}")


# --- Google Gemini ---------------------------------------------------------

def _inline_refs(schema: dict) -> dict:
    """Return a copy of a Pydantic JSON schema with every "$ref" replaced by
    the definition it points to. Nested `LineItem` objects are written out in
    place, which every Gemini model accepts."""
    schema = copy.deepcopy(schema)
    defs = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(copy.deepcopy(defs[node["$ref"].split("/")[-1]]))
            return {key: resolve(value) for key, value in node.items()}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


INVOICE_JSON_SCHEMA = _inline_refs(Invoice.model_json_schema())


def _extract_with_gemini(api_key: str, pdf_bytes: bytes) -> Invoice:
    model = gemini_model()
    client = genai.Client(api_key=api_key)

    try:
        response = client.models.generate_content(
            model=model,
            contents=[
                genai_types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
                USER_PROMPT,
            ],
            config=genai_types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                response_mime_type="application/json",
                response_json_schema=INVOICE_JSON_SCHEMA,
            ),
        )
    except genai_errors.ClientError as e:  # 4xx: a problem with the request or the key
        if e.code == 429:
            tip = "Wait a minute and retry"
            if model != FALLBACK_GEMINI_MODEL:
                tip += f", or set GEMINI_MODEL={FALLBACK_GEMINI_MODEL} in .env and restart the app"
            raise ExtractionError(
                f"Gemini rate limit reached for {model}. Free-tier keys have per-minute and daily limits. {tip}."
            )
        if e.code in (401, 403) or "API key" in (e.message or ""):
            raise ExtractionError("Your Gemini API key was rejected. Check GEMINI_API_KEY in your .env file.")
        if e.code == 404:
            raise ExtractionError(f"Gemini model '{model}' was not found. Check GEMINI_MODEL in your .env file.")
        raise ExtractionError(f"Gemini couldn't process this file ({e.code}): {e.message}")
    except genai_errors.ServerError as e:  # 5xx: Google's side is busy or down
        raise ExtractionError(f"Gemini is busy or unavailable right now ({e.code}). Try again in a minute.")
    except genai_errors.APIError as e:
        raise ExtractionError(f"The Gemini API returned an error ({e.code}): {e.message}")
    except Exception as e:  # usually a network problem
        raise ExtractionError(f"Couldn't connect to the Gemini API. Check your internet connection. ({e})")

    if response.prompt_feedback and response.prompt_feedback.block_reason:
        raise ExtractionError("Gemini declined to process this document.")
    candidate = response.candidates[0] if response.candidates else None
    finish = candidate.finish_reason if candidate else None
    if finish == genai_types.FinishReason.MAX_TOKENS:
        raise ExtractionError("The document has too many line items to extract in one go.")
    if finish not in (None, genai_types.FinishReason.STOP):
        raise ExtractionError(f"Gemini stopped early ({finish.name}) and didn't return invoice data.")

    try:
        return Invoice.model_validate_json(response.text or "")
    except ValidationError:
        raise ExtractionError("Gemini's reply couldn't be read as invoice data. Please try again.")


# --- Anthropic Claude ------------------------------------------------------

def _extract_with_claude(api_key: str, pdf_bytes: bytes) -> Invoice:
    client = anthropic.Anthropic(api_key=api_key)
    pdf_b64 = base64.standard_b64encode(pdf_bytes).decode("ascii")

    try:
        response = client.beta.messages.parse(
            model=CLAUDE_MODEL,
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
                        {"type": "text", "text": USER_PROMPT},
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
