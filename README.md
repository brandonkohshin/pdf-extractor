# 🧾 PDF Invoice & Receipt Extractor

A simple web app that reads messy PDF invoices and receipts and turns them into a clean Excel spreadsheet.

Upload one or more PDFs, and the app will:

1. **Extract** the vendor name, date, invoice number, currency, line items, tax, and total amount using AI. You choose the provider in the sidebar:
   - **Gemini (Free Tier)**, Google's model and the default. A free API key is enough.
   - **Claude**, Anthropic's model (paid API).
2. **Check the math**: it adds up the line items (plus tax and fees, minus discounts) and flags any invoice where that doesn't match the printed total.
3. **Export** everything to an `.xlsx` file, with mismatched invoices highlighted in red.

Scanned, photographed, skewed, or handwritten PDFs are fine. Both models read the page images as well as the text.

---

## What you need

- **Python 3.10 or newer**: check with `python --version` (or `python3 --version` on macOS/Linux).
- **An API key** for at least one provider:
  - **Gemini (free):** create a key at <https://aistudio.google.com/apikey>. The free tier has per-minute and daily request limits.
  - **Claude (paid):** create a key at <https://console.anthropic.com/settings/keys>. Usage is billed to your Anthropic account (see [pricing](https://www.anthropic.com/pricing#api)).

---

## How to run it locally

All commands below are run in a terminal, inside this project folder.

### 1. Get the code

```bash
git clone https://github.com/brandonkohshin/pdf-extractor.git
```

```bash
cd pdf-extractor
```

### 2. Create a virtual environment (recommended)

A virtual environment keeps this project's packages separate from the rest of your computer.

**macOS / Linux:**

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

**Windows (PowerShell):**

```bash
python -m venv .venv
```

```bash
.venv\Scripts\Activate.ps1
```

You'll know it worked when you see `(.venv)` at the start of your terminal prompt.

### 3. Install the packages

```bash
pip install -r requirements.txt
```

### 4. Add your API key(s)

Copy the example settings file to a new file called `.env`:

**macOS / Linux:**

```bash
cp .env.example .env
```

**Windows (PowerShell):**

```bash
copy .env.example .env
```

Open `.env` in any text editor and fill in the key for the provider you'll use (you don't need both):

```
GEMINI_API_KEY=AIza...
GEMINI_MODEL=gemini-3.8-flash

ANTHROPIC_API_KEY=sk-ant-...
```

`GEMINI_MODEL` picks the Gemini model and defaults to `gemini-3.8-flash`. If you hit the free tier's daily limit, change it to `gemini-3.5-flash-lite`, which has higher free limits, and restart the app.

> 🔒 `.env` is listed in `.gitignore`, so your key won't be committed to Git. Never share this file.
>
> If you skip this step, the app lets you paste a key into the sidebar instead.

### 5. Start the app

```bash
streamlit run app.py
```

Your browser should open at <http://localhost:8501>. If it doesn't, open that address yourself.

To stop the app, go back to the terminal and press **Ctrl + C**.

---

## Using the app

1. Pick an **AI provider** in the sidebar: **Gemini (Free Tier)** (the default) or **Claude**.
2. Drag one or more PDF files into the upload box (or click **Browse files**).
3. Click **Extract data from N new file(s) with ...**. Each file takes a few seconds to a minute.
4. Review the results:
   - **Summary table**: one row per file. Red rows are mismatches or errors; yellow rows had no total.
   - **Details**: click a file to see its line items and an explanation of any mismatch.
5. Click **Download results as Excel (.xlsx)**.

Results are remembered for each provider. To compare the two models, switch the dropdown and extract the same files again.

The Excel file has two sheets:

| Sheet | Contents |
|---|---|
| **Summary** | One row per PDF: vendor, date, invoice #, currency, line-items sum, tax, fees, discount, expected total, printed total, difference, and the check result |
| **Line Items** | One row per item: file, vendor, date, description, quantity, unit price, amount |

### How the totals check works

```
expected total = sum of line items + tax + shipping/fees − discount
```

| Result | Meaning |
|---|---|
| **OK** | The expected total matches the printed total (within 1 cent). Also OK if the tax was already included in the item prices, which is common on receipts. |
| **MISMATCH** | The numbers don't add up. Check the original document, because there may be a missing item, a misprint, or a hard-to-read number. |
| **NO TOTAL** | No total amount could be found on the document. |
| **ERROR** | The file couldn't be processed (for example: corrupted, password-protected, or an API problem). The message explains why. |

The AI is told to copy numbers exactly as printed and never "fix" them to make the totals match, so a mismatch really means the document itself doesn't add up (or a number was unreadable; see the **Notes** column).

---

## Project structure

```
pdf-extractor/
├── app.py              # The Streamlit web page (upload, results, download)
├── extractor.py        # Sends each PDF to Gemini or Claude and checks the totals
├── excel_export.py     # Builds the formatted .xlsx file
├── requirements.txt    # Python packages to install
├── .env.example        # Template for your API keys and Gemini model (copy to .env)
└── README.md
```

**Want to change what gets extracted?** Edit the `Invoice` and `LineItem` classes in `extractor.py`. Add a field (for example `due_date: Optional[str]`) and both models will start filling it in. Then add a matching column in `app.py`.

**Want to change the model?** For Gemini, set `GEMINI_MODEL` in `.env`. For Claude, change `CLAUDE_MODEL` at the top of `extractor.py` (default `claude-opus-5-5`).

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `streamlit: command not found` | Your virtual environment isn't active. Run the `activate` command from step 2 again, or use `python -m streamlit run app.py`. |
| "Your Gemini/Anthropic API key was rejected" | Check the key in `.env`: no quotes, no spaces, and the full key. Restart the app after editing `.env`. |
| "Gemini rate limit reached" | The free tier has per-minute and daily limits. Wait a minute, upload fewer files at once, or set `GEMINI_MODEL=gemini-3.5-flash-lite` in `.env` and restart. |
| "Gemini model ... was not found" | Check the spelling of `GEMINI_MODEL` in `.env`, or delete that line to use the default. |
| "Rate limit reached" (Claude) | Wait a minute, or upload fewer files at a time. |
| "This PDF is too large" | The limit is about 14 MB per file for Gemini and 24 MB for Claude. Compress the PDF or split it into smaller files. |
| A file shows **ERROR** but others work | The PDF may be password-protected or damaged. Try re-saving or re-scanning it. |
| Results look wrong for one invoice | Open the **Details** for that file and read the AI's **Notes**. They usually point to smudged or cut-off text. You can also try the other provider. |

---

## Privacy note

The PDFs you upload are sent to the provider you pick (Google or Anthropic) for processing. On Gemini's free tier, Google may use your inputs to improve its products. Use Claude, or a paid Gemini key, for confidential documents. Nothing is saved to disk by this app; results live only in your browser session until you close it or click **Clear results**.
