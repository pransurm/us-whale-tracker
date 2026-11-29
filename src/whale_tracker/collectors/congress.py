import re
from typing import Any

import httpx

from whale_tracker.config import settings
from whale_tracker.db import make_hash

BARGO_BASE_URL = "https://www.bargo.ai/free-apis/congress/v1"


def parse_amount_midpoint(amount_range: str | None) -> float:
    if not amount_range:
        return 0.0
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", amount_range)]
    if not nums:
        return 0.0
    return sum(nums[:2]) / min(len(nums), 2)


def fetch_congress_purchases(limit: int = 100) -> list[dict[str, Any]]:
    """Fetch newest congressional purchases from Bargo's free STOCK Act REST API."""
    headers = {"Accept": "application/json"}
    if settings.bargo_api_key:
        headers["X-Api-Key"] = settings.bargo_api_key

    params = {"type": "purchase", "limit": min(limit, 250 if settings.bargo_api_key else 100)}
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0), headers=headers) as client:
        resp = client.get(f"{BARGO_BASE_URL}/trades", params=params)
        resp.raise_for_status()
        payload = resp.json()

    rows: list[dict[str, Any]] = []
    for item in payload.get("trades", []):
        ticker = str(item.get("ticker") or "").upper().strip()
        cleaned = ticker.replace(".", "").replace("-", "")
        if not ticker or not cleaned.isalpha():
            continue

        amount_range = item.get("amount_range") or ""
        mid_usd = parse_amount_midpoint(amount_range)
        if mid_usd <= 0 and item.get("amount_low") is not None and item.get("amount_high") is not None:
            mid_usd = (float(item["amount_low"]) + float(item["amount_high"])) / 2.0

        member = str(item.get("member") or "Unknown").strip()
        tx_date = str(item.get("transaction_date") or "")[:10]
        disc_date = str(item.get("disclosure_date") or "")[:10]

        rows.append(
            {
                "dedup_hash": make_hash(ticker, member, tx_date, disc_date, amount_range, "purchase"),
                "ticker": ticker,
                "member": member,
                "chamber": str(item.get("chamber") or ""),
                "tx_type": "purchase",
                "amount_range": amount_range,
                "amount_mid_usd": mid_usd,
                "tx_date": tx_date,
                "disclosure_date": disc_date,
                "perf_pct": item.get("perf_pct"),
            }
        )
    return rows
