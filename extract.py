"""
Extract structured line items from a filing PDF.

The model's ONLY job here is transcription: find numbers in a table and put them
in labelled slots. It does not compute anything. That restriction is what makes
the output checkable — schema.validate() then verifies the transcription against
the statement's own internal arithmetic (does the balance sheet balance? does
gross profit equal revenue minus COGS?).

If validation fails, we re-prompt with the specific failures. A statement that
does not foot is a statement we read wrong, and telling the model exactly which
identity broke is far more effective than asking it to "try again".

Run:  python -m psxwatch.extract <ticker>
"""

from __future__ import annotations

import base64
import json
import os
import sys
from pathlib import Path

from anthropic import Anthropic

from .ingest import db
from .schema import Financials, validate

client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
MODEL = "claude-sonnet-5"

EXTRACT_SYS = """You transcribe Pakistani interim and annual financial statements \
into structured data. You are a transcriber, not an analyst.

ABSOLUTE RULES:

1. TRANSCRIBE ONLY. Do not compute, derive, infer, or estimate any value. If a \
line item is not printed in the statement, return 0 and note it in \
extraction_notes. Never calculate a missing number from other numbers.

2. UNITS. Pakistani statements are usually in PKR '000 (Rupees in thousands) but \
sometimes in millions. Find the units header. Convert everything to PKR MILLIONS. \
State the conversion you applied in extraction_notes. Getting this wrong by 1000x \
is the most common and most damaging extraction error.

3. COLUMNS. Interim statements print multiple columns — typically \
"Quarter ended" and "Half year ended", each with current and prior year. Take \
the CUMULATIVE period-to-date column (half year, nine months) for the current \
year into the main fields, and the SAME cumulative period of the PRIOR year into \
prior_* fields. Do not mix a quarter column with a half-year column. Do not put \
the current year in both slots.

4. BALANCE SHEET COMPARATIVES. The prior_* balance sheet fields take the \
comparative column, which is the previous financial year-end (usually June 30 or \
December 31), NOT the same date last year.

5. SIGNS. capex and dividend_paid are POSITIVE numbers representing outflows. \
ocf and net_borrowing keep their reported sign — negative OCF stays negative, \
net repayment of borrowing is negative.

6. CONSOLIDATED vs UNCONSOLIDATED. If both are present, take UNCONSOLIDATED and \
set basis accordingly. Note it.

7. UNCERTAINTY. If you are unsure which figure belongs in a field, put 0 and \
explain in extraction_notes. A blank field is recoverable; a wrong field \
silently corrupts every downstream ratio.

Output ONLY a JSON object matching the requested schema. No prose, no fences."""

FIELDS = [
    "period_label", "period_end", "months_in_period", "basis", "audited",
    "revenue", "cogs", "gross_profit", "admin_expenses", "selling_marketing",
    "other_expenses", "other_income", "finance_cost", "pbt", "tax",
    "net_income", "eps",
    "prior_revenue", "prior_cogs", "prior_gross_profit", "prior_finance_cost",
    "prior_pbt", "prior_tax", "prior_net_income",
    "cash", "inventory", "stores_spares", "trade_receivables",
    "current_assets", "total_assets", "intangibles",
    "trade_payables", "short_term_borrowings", "current_maturity_lt",
    "current_liabilities", "long_term_financing", "lease_liabilities",
    "total_liabilities", "equity",
    "prior_inventory", "prior_trade_receivables", "prior_trade_payables",
    "prior_current_assets", "prior_current_liabilities",
    "prior_total_assets", "prior_equity",
    "ocf", "capex", "net_borrowing", "dividend_paid", "treasury_purchased",
    "shares_outstanding",
    "extraction_notes",
]


def _call(pdf_b64: str, extra: str = "") -> dict:
    msg = client.messages.create(
        model=MODEL,
        max_tokens=4000,
        system=EXTRACT_SYS,
        messages=[{
            "role": "user",
            "content": [
                {"type": "document",
                 "source": {"type": "base64",
                            "media_type": "application/pdf",
                            "data": pdf_b64}},
                {"type": "text",
                 "text": f"""Transcribe this filing into a JSON object with exactly \
these keys:

{json.dumps(FIELDS, indent=1)}

All monetary values in PKR MILLIONS. shares_outstanding in MILLIONS of shares.
extraction_notes is an array of strings recording units conversion, which columns \
you used, and anything you were unsure about.
{extra}"""},
            ],
        }],
    )
    raw = "".join(b.text for b in msg.content if b.type == "text")
    raw = raw.replace("```json", "").replace("```", "").strip()
    return json.loads(raw)


def extract(pdf_path: str, ticker: str, price: float = 0.0,
            max_retries: int = 2) -> tuple[Financials, list[str]]:
    pdf_b64 = base64.b64encode(Path(pdf_path).read_bytes()).decode()

    extra = ""
    for attempt in range(max_retries + 1):
        try:
            data = _call(pdf_b64, extra)
        except json.JSONDecodeError:
            extra = "\nYour previous reply was not valid JSON. Return only JSON."
            continue

        notes = data.pop("extraction_notes", [])
        f = Financials(ticker=ticker, source_url=pdf_path, price=price,
                       extraction_notes=list(notes))
        for k, v in data.items():
            if hasattr(f, k) and v is not None:
                setattr(f, k, v)

        problems = validate(f)
        if not problems:
            return f, []

        if attempt < max_retries:
            print(f"  validation failed (attempt {attempt+1}), re-prompting:")
            for p in problems:
                print(f"    - {p}")
            # Telling the model exactly which identity broke is far more
            # effective than a generic retry.
            extra = (
                "\n\nYour previous transcription FAILED these arithmetic "
                "consistency checks against the statement's own figures:\n"
                + "\n".join(f"  - {p}" for p in problems)
                + "\n\nA real financial statement always foots. Each failure above "
                "means you read at least one figure from the wrong row, wrong "
                "column, or with the wrong units multiplier. Re-read the relevant "
                "table carefully and correct it."
            )
        else:
            return f, problems

    return Financials(ticker=ticker), ["extraction failed after retries"]


def run(ticker: str) -> None:
    con = db()
    row = con.execute(
        "SELECT id, title, local_path FROM announcements "
        "WHERE ticker = ? AND category = 'financial_results' "
        "AND local_path != '' AND processed = 0 "
        "ORDER BY posted DESC LIMIT 1", (ticker,)
    ).fetchone()
    if not row:
        print(f"No unprocessed filing for {ticker}")
        return
    aid, title, path = row
    print(f"Extracting: {ticker} — {title}")

    f, problems = extract(path, ticker)
    if problems:
        print("UNRESOLVED validation problems — do not publish this analysis:")
        for p in problems:
            print("  !", p)
    else:
        print("  validation passed")
    for n in f.extraction_notes:
        print("  note:", n)

    Path("extracted").mkdir(exist_ok=True)
    out = Path("extracted") / f"{ticker}_{aid}.json"
    out.write_text(json.dumps(f.to_dict(), indent=2))
    con.execute("UPDATE announcements SET processed = 1 WHERE id = ?", (aid,))
    con.commit()
    con.close()
    print(f"  -> {out}")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else "AGP")
