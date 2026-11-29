from decimal import Decimal, ROUND_CEILING
import logging
from typing import Any

import httpx

from whale_tracker.db import make_hash

logger = logging.getLogger(__name__)
KALSHI_BASE = "https://external-api.kalshi.com/trade-api/v2"


def kalshi_taker_fee_per_share(price: float, multiplier: float = 1.0) -> float:
    """Kalshi July 2026 general taker fee per 1 contract, rounded up to $0.0001."""
    p = Decimal(str(price))
    m = Decimal(str(multiplier))
    raw = m * Decimal("0.07") * p * (Decimal("1") - p)
    return float(raw.quantize(Decimal("0.0001"), rounding=ROUND_CEILING))


def parse_kalshi_implied_asks(ob_fp: dict[str, Any]) -> dict[str, tuple[float, float] | None]:
    """Convert Kalshi bids-only orderbook_fp into executable YES and NO best asks."""
    yes_bids = ob_fp.get("yes_dollars") or []
    no_bids = ob_fp.get("no_dollars") or []

    best_yes_bid = (float(yes_bids[-1][0]), float(yes_bids[-1][1])) if yes_bids else None
    best_no_bid = (float(no_bids[-1][0]), float(no_bids[-1][1])) if no_bids else None

    best_yes_ask = (round(1.0 - best_no_bid[0], 4), best_no_bid[1]) if best_no_bid else None
    best_no_ask = (round(1.0 - best_yes_bid[0], 4), best_yes_bid[1]) if best_yes_bid else None

    return {
        "yes_bid": best_yes_bid,
        "no_bid": best_no_bid,
        "yes_ask": best_yes_ask,
        "no_ask": best_no_ask,
    }


def fetch_kalshi_open_markets(max_pages: int = 3, page_limit: int = 200) -> list[dict[str, Any]]:
    """Paginate open Kalshi binary markets sorted client-side by 24h volume."""
    markets: list[dict[str, Any]] = []
    cursor = ""
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        for _ in range(max_pages):
            params: dict[str, Any] = {"status": "open", "limit": page_limit, "mve_filter": "exclude"}
            if cursor:
                params["cursor"] = cursor
            resp = client.get(f"{KALSHI_BASE}/markets", params=params)
            resp.raise_for_status()
            payload = resp.json()
            batch = payload.get("markets") or []
            markets.extend(batch)
            cursor = payload.get("cursor") or ""
            if not cursor or not batch:
                break

    markets.sort(key=lambda m: float(m.get("volume_24h_fp") or m.get("volume_fp") or 0), reverse=True)
    return markets


def fetch_kalshi_batch_orderbooks(tickers: list[str]) -> dict[str, dict[str, tuple[float, float] | None]]:
    """Batch fetch up to 100 Kalshi order books per request via GET /markets/orderbooks."""
    books: dict[str, dict[str, tuple[float, float] | None]] = {}
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        for i in range(0, len(tickers), 100):
            chunk = tickers[i : i + 100]
            try:
                resp = client.get(
                    f"{KALSHI_BASE}/markets/orderbooks",
                    params=[("tickers", tk) for tk in chunk],
                )
                resp.raise_for_status()
                for entry in resp.json().get("orderbooks") or []:
                    tk = str(entry.get("ticker") or "")
                    if tk:
                        books[tk] = parse_kalshi_implied_asks(entry.get("orderbook_fp") or {})
            except Exception as exc:
                logger.debug("Kalshi batch orderbook failed: %s", exc)
    return books


def scan_kalshi_whales(min_notional_usd: float = 10_000.0, limit: int = 500) -> list[dict[str, Any]]:
    """Fetch recent Kalshi trades + institutional block prints (is_block_trade=true)."""
    whales: list[dict[str, Any]] = []
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        any_ok = False
        last_exc: Exception | None = None
        for block_only in (True, False):
            params: dict[str, Any] = {"limit": limit}
            if block_only:
                params["is_block_trade"] = "true"
            try:
                resp = client.get(f"{KALSHI_BASE}/markets/trades", params=params)
                resp.raise_for_status()
                any_ok = True
            except Exception as exc:
                last_exc = exc
                logger.warning("Kalshi trades query (is_block_trade=%s) failed: %s", block_only, exc)
                continue

            for t in resp.json().get("trades") or []:
                count = float(t.get("count_fp") or 0)
                taker_side = str(t.get("taker_side") or t.get("taker_outcome_side") or "yes").lower()
                raw_price = t.get("yes_price_dollars") if taker_side == "yes" else t.get("no_price_dollars")
                price = float(raw_price or 0)
                notional = round(count * price, 2)
                is_block = bool(t.get("is_block_trade"))

                if not is_block and notional < min_notional_usd:
                    continue

                trade_id = str(t.get("trade_id") or "")
                ticker = str(t.get("ticker") or "")
                whales.append(
                    {
                        "dedup_hash": make_hash("KALSHI_WHALE", trade_id or f"{ticker}:{t.get('created_time')}:{count}"),
                        "ticker": ticker,
                        "trade_id": trade_id,
                        "taker_side": taker_side.upper(),
                        "price": round(price, 4),
                        "contracts": round(count, 2),
                        "notional_usd": notional,
                        "is_block_trade": 1 if is_block else 0,
                        "trade_ts": str(t.get("created_time") or ""),
                    }
                )

        if not any_ok and last_exc is not None:
            raise last_exc

    seen: set[str] = set()
    unique = []
    for row in sorted(whales, key=lambda x: (x["is_block_trade"], x["notional_usd"]), reverse=True):
        if row["dedup_hash"] not in seen:
            seen.add(row["dedup_hash"])
            unique.append(row)
    return unique
