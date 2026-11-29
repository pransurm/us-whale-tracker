"""Resolution sniper: buy an outcome asked at 0.95+ shortly before close and hold it to settlement.

Each win earns a few cents per dollar; each loss costs nearly the whole stake, so one upset erases
dozens of wins (negative skew). The backtest reports the worst loss and how many average wins it takes
to cover it, next to the win rate and the after-fee break-even rate.

Live scan: open markets whose ``endDate`` is between 6 hours ago (in play / awaiting resolution) and
``hours_ahead`` from now, priced from the real CLOB ask. Only asks of 0.95-0.97 are recorded, because
the paper ledger treats fills above 0.97 as NO_FILL.

Backtest: closed markets from Gamma (``closed=true``) plus CLOB ``/prices-history`` for the first
outcome token. The price ``lead_min`` minutes before ``closedTime`` decides the trade (the other
outcome's price is taken as 1 - p), plus ``slippage`` because a history mid is not an ask.
"""

from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import CLOB_BASE, GAMMA_BASE, _extract_token_ids, _parse_json_list, fetch_clob_best_asks
from whale_tracker.collectors.strategy_ledger import backtest_stats, market_fee_coeff, resolved_payout, taker_pnl

logger = logging.getLogger(__name__)

LIVE_MIN, LIVE_MAX = 0.95, 0.97
BANDS = ((0.95, 0.97), (0.97, 0.99))
MIN_DEPTH_USD = 100.0


def _parse_ts(val: Any) -> int | None:
    if not val:
        return None
    s = str(val).replace(" ", "T").replace("Z", "+00:00")
    if s.endswith("+00"):
        s += ":00"
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def band_label(price: float) -> str:
    for lo, hi in BANDS:
        if lo <= price < hi:
            return f"{round(lo * 100)}-{round(hi * 100)}"
    return "other"


def _gamma_markets(client: httpx.Client, params: dict[str, Any], max_markets: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for offset in range(0, max_markets, 100):
        resp = client.get(f"{GAMMA_BASE}/markets", params={**params, "limit": 100, "offset": offset})
        resp.raise_for_status()
        page = resp.json() or []
        out.extend(page)
        if len(page) < 100:
            break
    return out[:max_markets]


def scan_sniper(hours_ahead: float = 3.0, max_markets: int = 500, now: datetime | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    now = now or datetime.now(timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        markets = _gamma_markets(client, {
            "active": "true", "closed": "false", "archived": "false",
            "end_date_min": (now - timedelta(hours=6)).strftime(fmt),
            "end_date_max": (now + timedelta(hours=hours_ahead)).strftime(fmt),
            "order": "volumeNum", "ascending": "false",
        }, max_markets)
        tokens: list[tuple[dict[str, Any], str, str]] = []
        for m in markets:
            tids = _extract_token_ids(m)
            outcomes = [str(o) for o in _parse_json_list(m.get("outcomes"))]
            if len(tids) == len(outcomes) and m.get("conditionId"):
                tokens.extend((m, t, o) for t, o in zip(tids, outcomes))
        books = fetch_clob_best_asks(client, [t for _, t, _ in tokens])
    signals = []
    for m, tid, outcome in tokens:
        ask = books.get(tid)
        if not ask:
            continue
        price, size = ask
        if not (LIVE_MIN <= price <= LIVE_MAX) or price * size < MIN_DEPTH_USD:
            continue
        signals.append({
            "strategy": f"sniper:{band_label(price)}",
            "family": "sniper",
            "signal_key": f"{m['conditionId']}|{outcome}",
            "condition_id": str(m["conditionId"]),
            "token_id": tid,
            "market": str(m.get("question") or ""),
            "pick": outcome,
            "entry": round(price, 4),
            "fee_coeff": market_fee_coeff(m),
            "end_ts": _parse_ts(m.get("endDate")),
            "model_prob": None,
            "detail": {"depth_usd": round(price * size, 2), "end_date": m.get("endDate")},
        })
    return signals, {"markets": len(markets), "tokens": len(tokens), "priced": len(books), "signals": len(signals)}


def _price_at(client: httpx.Client, token_id: str, ts: int, lookback_s: int = 3 * 3600) -> float | None:
    resp = client.get(
        f"{CLOB_BASE}/prices-history",
        params={"market": token_id, "startTs": ts - lookback_s, "endTs": ts, "fidelity": 1},
    )
    resp.raise_for_status()
    bars = sorted((int(b["t"]), float(b["p"])) for b in resp.json().get("history") or [] if "t" in b and "p" in b)
    before = [p for t, p in bars if t <= ts]
    return before[-1] if before else None


def sniper_trade(market: dict[str, Any], first_price: float, slippage: float, lo: float = 0.95, hi: float = 0.99) -> dict[str, Any] | None:
    """The sniper trade on a closed binary market given the first outcome's price before close."""
    outcomes = [str(o) for o in _parse_json_list(market.get("outcomes"))]
    if len(outcomes) != 2:
        return None
    for outcome, p in ((outcomes[0], first_price), (outcomes[1], 1.0 - first_price)):
        if lo <= p < hi:
            payout = resolved_payout(market, outcome)
            if payout is None or payout == 0.5:
                return None
            entry = min(0.999, p + slippage)
            fee = market_fee_coeff(market)
            return {
                "market": market.get("question"), "pick": outcome, "signal_price": round(p, 4), "entry": round(entry, 4),
                "fee_coeff": fee, "won": payout == 1.0, "pnl": taker_pnl(entry, payout, fee), "band": band_label(p),
            }
    return None


def backtest_sniper(
    days: int = 14,
    max_markets: int = 600,
    lead_min: int = 60,
    slippage: float = 0.005,
    min_volume: float = 10_000.0,
    throttle_s: float = 0.05,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    trades: list[dict[str, Any]] = []
    checked = errors = 0
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        markets = _gamma_markets(client, {
            "closed": "true", "end_date_min": (now - timedelta(days=days)).strftime(fmt),
            "end_date_max": now.strftime(fmt), "volume_num_min": min_volume,
            "order": "volumeNum", "ascending": "false",
        }, max_markets)
        for m in markets:
            tids = _extract_token_ids(m)
            close = _parse_ts(m.get("closedTime")) or _parse_ts(m.get("endDate"))
            if len(tids) != 2 or not close:
                continue
            try:
                p = _price_at(client, tids[0], close - lead_min * 60)
                checked += 1
            except Exception as exc:
                logger.debug("prices-history failed for %s: %s", m.get("slug"), exc)
                errors += 1
                continue
            if p is not None:
                t = sniper_trade(m, p, slippage)
                if t:
                    trades.append(t)
            if throttle_s:
                time.sleep(throttle_s)
    by_band = {b: backtest_stats([t for t in trades if t["band"] == b]) for b in sorted({t["band"] for t in trades})}
    losses = sorted((t for t in trades if not t["won"]), key=lambda t: t["pnl"])
    return {
        "params": {"days": days, "max_markets": max_markets, "lead_min": lead_min, "slippage": slippage, "min_volume": min_volume},
        "markets": len(markets), "priced": checked, "errors": errors,
        "all": backtest_stats(trades), "by_band": by_band,
        "worst": losses[:5],
    }
