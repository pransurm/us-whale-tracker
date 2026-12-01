from datetime import datetime
import json
import logging
import time
from typing import Any

import httpx

from whale_tracker.db import make_hash

logger = logging.getLogger(__name__)

GAMMA_BASE = "https://gamma-api.polymarket.com"
CLOB_BASE = "https://clob.polymarket.com"
DATA_V2_BASE = "https://data-api.polymarket.com/v2"

CATEGORY_FEE_COEFF = {
    "geopolitics": 0.00,
    "economics": 0.01,
    "culture": 0.01,
    "weather": 0.01,
    "mentions": 0.01,
    "crypto": 0.01,
    "politics": 0.05,
    "sports": 0.05,
    "finance": 0.05,
    "tech": 0.05,
}


def taker_fee_per_share(price: float, coeff: float) -> float:
    return coeff * price * (1.0 - price)


def _parse_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except json.JSONDecodeError:
            return []
    return []


def _extract_token_ids(market: dict[str, Any]) -> list[str]:
    for key in ("clobTokenIds", "positionIds"):
        ids = _parse_json_list(market.get(key))
        if ids:
            return [str(x) for x in ids]
    return []


def market_fee_coeff(market: dict[str, Any], default: float = 0.05) -> float:
    """Taker fee coefficient from Gamma's per-market ``feeSchedule`` (falls back to ``default``)."""
    if market.get("feesEnabled") is False:
        return 0.0
    try:
        return float((market.get("feeSchedule") or {})["rate"])
    except (KeyError, TypeError, ValueError):
        return default


def _infer_fee_coeff(event: dict[str, Any]) -> float:
    tags = [str(t.get("slug", "")).lower() for t in event.get("tags", []) if isinstance(t, dict)]
    slug = str(event.get("slug") or "").lower()
    if any(k in slug or any(k in t for t in tags) for k in ("5m", "15m", "updown")):
        return 0.05
    # Check longest category keys first so "geopolitics" (0.00) beats "politics" (0.05).
    ordered = sorted(CATEGORY_FEE_COEFF.items(), key=lambda kv: len(kv[0]), reverse=True)
    for cat, coeff in ordered:
        if any(cat in t for t in tags):
            return coeff
    return 0.05


def fetch_clob_best_asks(client: httpx.Client, token_ids: list[str]) -> dict[str, tuple[float, float]]:
    """Batch fetch CLOB order books (up to 200 tokens/call) -> {token_id: (best_ask, ask_size)}."""
    results: dict[str, tuple[float, float]] = {}
    for i in range(0, len(token_ids), 200):
        chunk = token_ids[i : i + 200]
        payload = [{"token_id": tid} for tid in chunk]
        try:
            resp = client.post(f"{CLOB_BASE}/books", json=payload)
            resp.raise_for_status()
            for book in resp.json():
                tid = str(book.get("asset_id") or "")
                asks = book.get("asks") or []
                if not tid or not asks:
                    continue
                best = min(asks, key=lambda a: float(a["price"]))
                results[tid] = (float(best["price"]), float(best["size"]))
        except Exception as exc:
            logger.debug("CLOB /books batch failed: %s", exc)
    return results


def scan_polymarket_arbitrage(
    max_events: int = 80,
    min_liquidity_usd: float = 5_000.0,
    min_net_edge_pct: float = 0.5,
) -> list[dict[str, Any]]:
    """Scan active binary & NegRisk multi-outcome events for < $1.00 ask-sum arbs."""
    arbs: list[dict[str, Any]] = []
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        resp = client.get(
            f"{GAMMA_BASE}/events",
            params={
                "active": "true",
                "closed": "false",
                "limit": max_events,
                "order": "volume24hr",
                "ascending": "false",
            },
        )
        resp.raise_for_status()
        events = resp.json()

        token_set: set[str] = set()
        qualified: list[dict[str, Any]] = []
        for ev in events:
            if float(ev.get("liquidity") or 0) < min_liquidity_usd:
                continue
            markets = [m for m in (ev.get("markets") or []) if m.get("active") and not m.get("closed")]
            if not markets:
                continue
            for m in markets:
                tids = _extract_token_ids(m)
                if len(tids) >= 2:
                    token_set.update(tids[:2])
            qualified.append(ev)

        best_asks = fetch_clob_best_asks(client, list(token_set))

        for ev in qualified:
            slug = str(ev.get("slug") or "")
            title = str(ev.get("title") or slug)
            coeff = _infer_fee_coeff(ev)
            markets = [m for m in (ev.get("markets") or []) if m.get("active") and not m.get("closed")]

            # 1. Binary YES + NO arb
            for m in markets:
                m_coeff = market_fee_coeff(m, default=coeff)
                tids = _extract_token_ids(m)
                if len(tids) < 2 or tids[0] not in best_asks or tids[1] not in best_asks:
                    continue
                yes_p, yes_sz = best_asks[tids[0]]
                no_p, no_sz = best_asks[tids[1]]
                gross_cost = yes_p + no_p
                fee_cost = taker_fee_per_share(yes_p, m_coeff) + taker_fee_per_share(no_p, m_coeff)
                net_cost = gross_cost + fee_cost
                gross_edge = (1.0 - gross_cost) * 100
                net_edge = (1.0 - net_cost) * 100
                max_shares = min(yes_sz, no_sz)

                if gross_edge >= min_net_edge_pct and max_shares >= 25:
                    arbs.append(
                        {
                            "dedup_hash": make_hash("PM_ARB_BIN", m.get("conditionId"), round(net_cost, 3)),
                            "arb_type": "BINARY_YES_NO",
                            "event_slug": slug,
                            "title": str(m.get("question") or title),
                            "legs": 2,
                            "gross_cost": round(gross_cost, 4),
                            "taker_fee": round(fee_cost, 4),
                            "net_cost": round(net_cost, 4),
                            "gross_edge_pct": round(gross_edge, 2),
                            "net_edge_pct": round(net_edge, 2),
                            "max_usd_capacity": round(max_shares * gross_cost, 2),
                            "execution_mode": "TAKER_OK" if net_edge >= min_net_edge_pct else "MAKER_ONLY",
                        }
                    )

            # 2. NegRisk multi-outcome arb (all YES asks sum < 1.00)
            if ev.get("negRisk") and len(markets) >= 3:
                yes_legs: list[tuple[float, float]] = []
                valid_all = True
                for m in markets:
                    tids = _extract_token_ids(m)
                    if not tids or tids[0] not in best_asks:
                        valid_all = False
                        break
                    yes_legs.append(best_asks[tids[0]])

                if valid_all:
                    gross_cost = sum(p for p, _ in yes_legs)
                    fee_cost = sum(taker_fee_per_share(p, coeff) for p, _ in yes_legs)
                    net_cost = gross_cost + fee_cost
                    gross_edge = (1.0 - gross_cost) * 100
                    net_edge = (1.0 - net_cost) * 100
                    max_shares = min(sz for _, sz in yes_legs)

                    if gross_edge >= min_net_edge_pct and max_shares >= 25:
                        arbs.append(
                            {
                                "dedup_hash": make_hash("PM_ARB_NEGRISK", slug, round(net_cost, 3)),
                                "arb_type": "NEGRISK_ALL_YES",
                                "event_slug": slug,
                                "title": title,
                                "legs": len(yes_legs),
                                "gross_cost": round(gross_cost, 4),
                                "taker_fee": round(fee_cost, 4),
                                "net_cost": round(net_cost, 4),
                                "gross_edge_pct": round(gross_edge, 2),
                                "net_edge_pct": round(net_edge, 2),
                                "max_usd_capacity": round(max_shares * gross_cost, 2),
                                "execution_mode": "TAKER_OK" if net_edge >= min_net_edge_pct else "MAKER_ONLY",
                            }
                        )

    return sorted(arbs, key=lambda x: x["net_edge_pct"], reverse=True)


def profile_wallet_v2(client: httpx.Client, wallet: str) -> dict[str, Any]:
    """Check wallet's open positions via Data API v2 to flag SMART_WHALE or FRESH_WALLET."""
    try:
        resp = client.get(f"{DATA_V2_BASE}/positions", params={"user": wallet, "limit": 50})
        resp.raise_for_status()
        positions = resp.json().get("data") or []
        if not positions:
            return {"position_count": 0, "realized_pnl": 0.0, "tag": "FRESH_WALLET"}

        total_pnl = 0.0
        for p in positions:
            if p.get("total_pnl") is not None:
                total_pnl += float(p["total_pnl"])
            else:
                realized = float(p.get("realized_pnl") or 0)
                unrealized = float(p.get("unrealized_pnl") or p.get("cash_pnl") or 0)
                total_pnl += realized + unrealized
        tag = "SMART_WHALE" if total_pnl >= 10_000 else ("FRESH_WALLET" if len(positions) <= 3 else "STANDARD")
        return {"position_count": len(positions), "realized_pnl": round(total_pnl, 2), "tag": tag}
    except Exception:
        return {"position_count": -1, "realized_pnl": 0.0, "tag": "UNKNOWN"}


def trade_ts(trade: dict[str, Any]) -> int:
    """Trade timestamp as epoch seconds; accepts epoch numbers or ISO-8601 strings."""
    val = trade.get("timestamp")
    try:
        return int(float(val))
    except (TypeError, ValueError):
        pass
    try:
        return int(datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return 0


def fetch_trades_since(
    client: httpx.Client,
    min_usd: float,
    since_ts: int,
    page_size: int = 500,
    max_pages: int = 20,
) -> list[dict[str, Any]]:
    """Taker fills >= min_usd (server-side CASH filter), newest first, paging back to since_ts.

    The feed has no time filter, so this follows the cursor until the oldest trade on a page is older
    than ``since_ts`` (or ``max_pages`` is hit), which means nothing between scans is skipped.
    """
    out: list[dict[str, Any]] = []
    cursor: str | None = None
    for _ in range(max_pages):
        params: dict[str, Any] = {
            "limit": page_size, "taker_only": "true", "filter_type": "CASH", "filter_amount": min_usd,
        }
        if cursor:
            params["cursor"] = cursor
        resp = client.get(f"{DATA_V2_BASE}/trades", params=params)
        resp.raise_for_status()
        body = resp.json()
        page = body.get("data") or []
        out.extend(t for t in page if trade_ts(t) >= since_ts)
        pag = body.get("pagination") or {}
        cursor = pag.get("next_cursor")
        if not page or trade_ts(page[-1]) < since_ts or not pag.get("has_more") or not cursor:
            break
    else:
        logger.warning("Trade feed paging hit %d pages before reaching ts %d; older trades skipped", max_pages, since_ts)
    return out


def scan_polymarket_whales(
    min_trade_usd: float = 10_000.0,
    since_ts: int | None = None,
    client: httpx.Client | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Poll Polymarket Data API v2 global trades feed and profile large taker fills."""
    whales: list[dict[str, Any]] = []
    wallet_cache: dict[str, dict[str, Any]] = {}

    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0))
    try:
        since = since_ts if since_ts is not None else int(time.time()) - 3600
        trades = (
            [t for t in prefetched_trades if trade_ts(t) >= since]
            if prefetched_trades is not None
            else fetch_trades_since(client, min_trade_usd, since)
        )

        for t in trades:
            price = float(t.get("price") or 0)
            size = float(t.get("size") or 0)
            notional = round(price * size, 2)
            if notional < min_trade_usd:
                continue

            wallet = str(t.get("proxy_wallet") or "").lower()
            if wallet and wallet not in wallet_cache:
                wallet_cache[wallet] = profile_wallet_v2(client, wallet)
            prof = wallet_cache.get(wallet, {"position_count": -1, "realized_pnl": 0.0, "tag": "UNKNOWN"})

            tx_hash = str(t.get("transaction_hash") or t.get("timestamp") or "")
            whales.append(
                {
                    "dedup_hash": make_hash("PM_WHALE", tx_hash, wallet, t.get("token_id"), notional),
                    "wallet": wallet,
                    "wallet_tag": prof["tag"],
                    "wallet_pnl_usd": prof["realized_pnl"],
                    "wallet_positions": prof["position_count"],
                    "condition_id": str(t.get("condition_id") or ""),
                    "title": str(t.get("title") or t.get("market_slug") or t.get("slug") or "Unknown Market"),
                    "outcome": str(t.get("outcome") or ""),
                    "side": str(t.get("side") or "").upper(),
                    "price": round(price, 4),
                    "notional_usd": notional,
                    "trade_ts": str(t.get("timestamp") or ""),
                }
            )
    finally:
        if own:
            client.close()

    return sorted(whales, key=lambda x: x["notional_usd"], reverse=True)
