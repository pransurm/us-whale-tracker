import logging
import math
from typing import Any

from edgar import get_current_filings, set_identity
import pandas as pd

from whale_tracker.config import settings
from whale_tracker.db import make_hash

logger = logging.getLogger(__name__)


def _to_float(val: Any) -> float:
    num = pd.to_numeric(val, errors="coerce")
    if pd.isna(num):
        return 0.0
    out = float(num)
    return 0.0 if math.isnan(out) else out


def fetch_recent_insider_buys(limit: int = 80) -> list[dict[str, Any]]:
    """Fetch today's SEC Form 4 filings and keep open-market purchases (Code P)."""
    set_identity(settings.sec_identity or "WhaleTracker dev@example.com")
    filings = get_current_filings(form="4").head(limit)

    rows: list[dict[str, Any]] = []
    for filing in filings:
        try:
            form4 = filing.obj()
            df = form4.to_dataframe()
            if df is None or df.empty:
                continue

            cols = {str(c).lower(): c for c in df.columns}
            code_col = cols.get("code") or cols.get("transaction_code")
            shares_col = cols.get("shares") or cols.get("quantity")
            price_col = cols.get("price") or cols.get("price_per_share")
            value_col = cols.get("value")
            date_col = cols.get("date") or cols.get("transaction_date")
            ticker_col = cols.get("ticker") or cols.get("issuer_ticker")
            insider_col = cols.get("insider") or cols.get("reporting_owner") or cols.get("owner")
            position_col = cols.get("position") or cols.get("role")

            if not (code_col and shares_col and price_col):
                continue

            buys = df[df[code_col].astype(str).str.upper().str.strip() == "P"]
            if buys.empty:
                continue

            fallback_ticker = str(getattr(form4, "issuer_ticker", "") or "").upper().strip()
            fallback_insider = str(getattr(form4, "reporting_owner_name", "") or "").strip()
            fallback_role = str(getattr(form4, "position", "") or "").strip()
            filing_date = str(getattr(filing, "filing_date", ""))
            accession_no = str(getattr(filing, "accession_no", ""))

            for _, tx in buys.iterrows():
                ticker_val = tx[ticker_col] if ticker_col else fallback_ticker
                ticker = str(ticker_val or fallback_ticker or "").upper().strip()
                if not ticker or ticker in {"NONE", "N/A", "NAN"}:
                    continue

                insider_val = tx[insider_col] if insider_col else fallback_insider
                insider = str(insider_val or fallback_insider or "Unknown").strip()
                if insider.upper() in {"NONE", "NAN", ""}:
                    insider = "Unknown"

                role_val = tx[position_col] if position_col else fallback_role
                role = str(role_val or fallback_role or "").strip()
                if role.upper() in {"NONE", "NAN"}:
                    role = ""

                shares = _to_float(tx[shares_col])
                price = _to_float(tx[price_col])
                value_usd = round(shares * price, 2)
                if value_usd <= 0 and value_col:
                    value_usd = round(_to_float(tx[value_col]), 2)

                if value_usd < settings.insider_min_usd:
                    continue

                raw_date = tx[date_col] if date_col else filing_date
                tx_date = str(raw_date or filing_date)
                rows.append(
                    {
                        "dedup_hash": make_hash(accession_no, ticker, insider, tx_date[:10], shares, price),
                        "ticker": ticker,
                        "insider_name": insider,
                        "role": role,
                        "tx_date": tx_date[:10],
                        "filing_date": filing_date[:10],
                        "tx_code": "P",
                        "shares": shares,
                        "price": price,
                        "value_usd": value_usd,
                        "accession_no": accession_no,
                    }
                )
        except Exception as exc:
            logger.debug("Skipping Form 4 %s: %s", getattr(filing, "accession_no", "?"), exc)

    return rows
