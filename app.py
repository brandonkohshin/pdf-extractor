"""
app.py - The Streamlit web app.

Run it with:   streamlit run app.py
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from excel_export import build_excel
from extractor import (
    PROVIDER_CLAUDE,
    PROVIDER_GEMINI,
    PROVIDERS,
    ExtractionError,
    check_totals,
    extract_invoice,
    model_name,
)

# Read GEMINI_API_KEY, ANTHROPIC_API_KEY and GEMINI_MODEL from the .env file, if there is one.
load_dotenv()

# Which .env variable holds the key for each provider, and the placeholder
# value from .env.example (treated the same as "no key").
KEY_SETTINGS = {
    PROVIDER_GEMINI: ("GEMINI_API_KEY", "your-gemini-api-key-here", "Google AI Studio"),
    PROVIDER_CLAUDE: ("ANTHROPIC_API_KEY", "your-anthropic-api-key-here", "Anthropic"),
}

st.set_page_config(page_title="Invoice & Receipt Extractor", page_icon="🧾", layout="wide")

# Streamlit re-runs this whole script on every click. We remember results here
# so that clicking "Download" doesn't send the PDFs to the AI a second time.
if "results" not in st.session_state:
    st.session_state.results = {}  # (provider, model, file hash) -> result dict


# ---------------------------------------------------------------------------
# Sidebar: AI provider and API key
# ---------------------------------------------------------------------------

with st.sidebar:
    st.header("Settings")
    provider = st.selectbox("AI provider", PROVIDERS, index=0)  # index 0 = Gemini (Free Tier)
    model = model_name(provider)
    st.caption(f"Model: `{model}`")

    key_var, placeholder, key_source = KEY_SETTINGS[provider]
    env_key = os.getenv(key_var, "").strip()
    if env_key == placeholder:
        env_key = ""
    if env_key:
        st.success(f"{key_var} loaded from .env")
        api_key = env_key
    else:
        st.warning(f"No {key_var} found in .env")
        api_key = st.text_input(f"Paste your {key_source} API key", type="password", key=f"key_{provider}").strip()
        st.caption("Tip: put it in a `.env` file so you don't have to paste it every time. See README.md.")

    st.divider()
    if st.button("Clear results"):
        st.session_state.results = {}
        st.rerun()


# ---------------------------------------------------------------------------
# Main page
# ---------------------------------------------------------------------------

st.title("🧾 Invoice & Receipt Extractor")
st.write(
    "Upload one or more PDF invoices or receipts. The AI will pull out the vendor, date, "
    "line items and total, check that the numbers add up, and give you a clean Excel file."
)

uploaded_files = st.file_uploader("Choose PDF files", type=["pdf"], accept_multiple_files=True)


def result_key(data: bytes) -> tuple[str, str, str]:
    """Results are remembered per provider + model, so switching the dropdown
    lets you run the same files through the other AI and compare."""
    return (provider, model, hashlib.sha256(data).hexdigest())


def process_file(name: str, data: bytes) -> dict:
    """Extract one PDF and return a result dict (never raises)."""
    try:
        invoice = extract_invoice(provider, api_key, data)
    except ExtractionError as e:
        return {"file": name, "error": str(e)}
    return {"file": name, "invoice": invoice, "check": check_totals(invoice)}


if uploaded_files:
    files = [(f.name, f.getvalue()) for f in uploaded_files]
    new_files = [(n, d) for n, d in files if result_key(d) not in st.session_state.results]

    if new_files:
        if not api_key:
            st.error(f"Add your {key_source} API key ({key_var} in .env, or paste it in the sidebar) to process files.")
            st.stop()

        if st.button(f"Extract data from {len(new_files)} new file(s) with {provider}", type="primary"):
            progress = st.progress(0.0, text="Starting...")
            for i, (name, data) in enumerate(new_files, start=1):
                progress.progress((i - 1) / len(new_files), text=f"Reading {name} ({i}/{len(new_files)})...")
                st.session_state.results[result_key(data)] = process_file(name, data)
            progress.progress(1.0, text="Done!")
            st.rerun()  # redraw the page with the new results

    # Show results for the files currently uploaded, in upload order.
    results = [st.session_state.results[result_key(d)] for _, d in files if result_key(d) in st.session_state.results]

    if results:
        summary_rows: list[dict] = []
        line_item_rows: list[dict] = []

        for r in results:
            if "error" in r:
                summary_rows.append({"File": r["file"], "Check": "ERROR", "Check Details": r["error"]})
                continue

            inv, chk = r["invoice"], r["check"]
            summary_rows.append({
                "File": r["file"],
                "Vendor": inv.vendor_name,
                "Date": inv.invoice_date,
                "Invoice #": inv.invoice_number,
                "Currency": inv.currency,
                "# Items": len(inv.line_items),
                "Line Items Sum": chk.line_items_sum,
                "Tax": inv.tax,
                "Shipping & Fees": inv.shipping_and_fees,
                "Discount": inv.discount,
                "Expected Total": chk.expected_total,
                "Total Amount": inv.total_amount,
                "Difference": chk.difference,
                "Check": chk.status,
                "Check Details": chk.message,
                "Notes": inv.notes,
            })
            for item in inv.line_items:
                line_item_rows.append({
                    "File": r["file"],
                    "Vendor": inv.vendor_name,
                    "Date": inv.invoice_date,
                    "Description": item.description,
                    "Quantity": item.quantity,
                    "Unit Price": item.unit_price,
                    "Amount": item.amount,
                })

        # --- Overview -------------------------------------------------------
        st.subheader("Summary")
        n_ok = sum(1 for row in summary_rows if row["Check"] == "OK")
        n_bad = sum(1 for row in summary_rows if row["Check"] == "MISMATCH")
        n_other = len(summary_rows) - n_ok - n_bad
        c1, c2, c3 = st.columns(3)
        c1.metric("Totals match", n_ok)
        c2.metric("Mismatches", n_bad)
        c3.metric("Errors / no total", n_other)

        def highlight(row: pd.Series) -> list[str]:
            color = {"MISMATCH": "#FFC7CE", "ERROR": "#FFC7CE", "NO TOTAL": "#FFEB9C"}.get(row.get("Check"), "")
            return [f"background-color: {color}" if color else "" for _ in row]

        summary_df = pd.DataFrame(summary_rows)
        styled = summary_df.style.apply(highlight, axis=1).format(precision=2, na_rep="")
        st.dataframe(styled, hide_index=True)

        # --- Per-file details ---------------------------------------------
        st.subheader("Details")
        for r in results:
            if "error" in r:
                with st.expander(f"❌ {r['file']}"):
                    st.error(r["error"])
                continue
            inv, chk = r["invoice"], r["check"]
            icon = {"OK": "✅", "MISMATCH": "⚠️"}.get(chk.status, "❔")
            with st.expander(f"{icon} {r['file']} — {inv.vendor_name or 'Unknown vendor'}"):
                if chk.status == "OK":
                    st.success(chk.message)
                elif chk.status == "MISMATCH":
                    st.error(chk.message)
                else:
                    st.warning(chk.message)
                if inv.notes:
                    st.info(f"Notes from {provider}: {inv.notes}")
                items = [i.model_dump() for i in inv.line_items]
                if items:
                    st.dataframe(pd.DataFrame(items).style.format(precision=2, na_rep=""), hide_index=True)
                else:
                    st.write("No line items found.")

        # --- Download -----------------------------------------------------
        st.subheader("Download")
        excel_bytes = build_excel(summary_rows, line_item_rows)
        st.download_button(
            "⬇️ Download results as Excel (.xlsx)",
            data=excel_bytes,
            file_name=f"invoices_{datetime.now():%Y%m%d_%H%M%S}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
else:
    st.info("👆 Upload PDF files to get started.")
