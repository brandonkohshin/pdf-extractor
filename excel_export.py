"""
excel_export.py - Turns the extraction results into a downloadable .xlsx file.

The workbook has two sheets:
  * "Summary"    - one row per uploaded PDF (vendor, date, totals, check result)
  * "Line Items" - one row per line item, with the file and vendor it came from
Mismatched invoices are highlighted in red so they are easy to spot.
"""

from __future__ import annotations

from io import BytesIO

import pandas as pd
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

RED_FILL = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
YELLOW_FILL = PatternFill(start_color="FFEB9C", end_color="FFEB9C", fill_type="solid")
MONEY_FORMAT = "#,##0.00"

MONEY_COLUMNS = {
    "Line Items Sum", "Tax", "Shipping & Fees", "Discount", "Expected Total",
    "Total Amount", "Difference", "Unit Price", "Amount",
}


def build_excel(summary_rows: list[dict], line_item_rows: list[dict]) -> bytes:
    """Build the .xlsx file in memory and return its bytes."""
    summary_df = pd.DataFrame(summary_rows)
    items_df = pd.DataFrame(line_item_rows)

    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        summary_df.to_excel(writer, sheet_name="Summary", index=False)
        items_df.to_excel(writer, sheet_name="Line Items", index=False)

        for sheet_name, df in (("Summary", summary_df), ("Line Items", items_df)):
            _format_sheet(writer.sheets[sheet_name], df)

    return buffer.getvalue()


def _format_sheet(ws, df: pd.DataFrame) -> None:
    # Bold header row, frozen so it stays visible while scrolling.
    for cell in ws[1]:
        cell.font = Font(bold=True)
    ws.freeze_panes = "A2"

    columns = list(df.columns)
    status_col = columns.index("Check") + 1 if "Check" in columns else None

    for col_idx, name in enumerate(columns, start=1):
        letter = get_column_letter(col_idx)

        # Reasonable column width based on the longest value (capped).
        longest = max([len(str(name))] + [len(str(v)) for v in df[name].tolist()]) if len(df) else len(str(name))
        ws.column_dimensions[letter].width = min(max(longest + 2, 10), 60)

        if name in MONEY_COLUMNS:
            for row in range(2, len(df) + 2):
                ws.cell(row=row, column=col_idx).number_format = MONEY_FORMAT

    # Highlight rows that need attention.
    if status_col:
        for row in range(2, len(df) + 2):
            status = ws.cell(row=row, column=status_col).value
            fill = RED_FILL if status in ("MISMATCH", "ERROR") else YELLOW_FILL if status == "NO TOTAL" else None
            if fill:
                for col in range(1, len(columns) + 1):
                    ws.cell(row=row, column=col).fill = fill
