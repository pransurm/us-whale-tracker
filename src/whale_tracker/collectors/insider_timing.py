"""Insider-timing signals: large late bets and wallets whose wins beat their entry prices.

Ideas from github.com/suislanchez/polymarket-insider-detector (read only, not run):

- **Late-large bet**: a taker BUY of at least ``min_usd`` placed within ``window_min`` minutes before the
  market's scheduled end (Gamma ``endDate``), at a price that is still uncertain (0.05-0.95). Note that
  for sports markets ``endDate`` is usually near game start, so "late" there means just before kickoff.
- **Win-record p-value**: one-sided Poisson-binomial probability of winning at least as often as the
  wallet did if each resolved bet won with probability equal to its entry price
  (``sharp_wallets.win_record_p_value``). Computed across all categories, cached in ``wallet_timing``.

Each flagged bet becomes a paper signal ``insider-late:all``; those from a wallet with p < 0.05 over 10+
resolved bets are also recorded as ``insider-late:lowp``, so the two can be compared. Wallets whose
history hits the Data API page cap (500 per status) are marked ``truncated`` and never count as low-p:
the kept pages over-represent unredeemed winners, which drags the p-value toward zero.

Shared USDC funding sources (wallet clustering) are not implemented: free public Polygon RPCs cap
``eth_getLogs`` block ranges far below what tracing first deposits needs, so it would need a paid
indexer. That is left out on purpose to keep the tracker at $0.
"""

from datetime import datetime, timedelta, timezone
import logging
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import fetch_trades_since, trade_ts
from whale_tracker.collectors.sharp_record import fetch_markets_by_condition
from whale_tracker.collectors.strategy_ledger import market_fee_coeff
from whale_tracker.collectors.sharp_wallets import (
    MIN_POSITION_COST_USD,
    _position_cost,
    fetch_resolved_positions,
    win_record_p_value,
)
from whale_tracker.db import Database

logger = logging.getLogger(__name__)

LATE_WINDOW_MIN = 60.0
LATE_MIN_USD = 5_000.0
LOW_P = 0.05
LOW_P_MIN_RESOLVED = 10
FOLLOW_SLIPPAGE = 0.01  # a follower buys a tick or so above the insider's fill


def _iso_ts(val: Any) -> int | None:
    if not val:
        return None
    try:
        return int(datetime.fromisoformat(str(val).replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def wallet_win_record(positions: list[dict[str, Any]]) -> dict[str, Any]:
    entries: list[float] = []
    wins = 0
    for p in positions:
        if _position_cost(p) < MIN_POSITION_COST_USD:
            continue
        try:
            final = float(p.get("current_price"))
            entry = float(p.get("avg_price") or 0)
        except (TypeError, ValueError):
            continue
        if 0.0 < entry < 1.0 and (final >= 0.99 or final <= 0.01):
            entries.append(entry)
            wins += 1 if final >= 0.99 else 0
    return {
        "n_resolved": len(entries),
        "wins": wins,
        "expected_wins": round(sum(entries), 3),
        "p_value": win_record_p_value(entries, wins) if entries else 1.0,
    }


def get_wallet_timing(
    db: Database, client: httpx.Client | None, wallet: str, ttl_hours: float = 24.0
) -> dict[str, Any] | None:
    """Cached win record for a wallet; fetches positions only when ``client`` is given and the cache is stale."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=ttl_hours)).strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM wallet_timing WHERE wallet = ? AND graded_at >= ?", (wallet, cutoff)).fetchone()
    if row:
        return dict(row)
    if client is None:
        return None
    pages, size = 5, 100
    positions = fetch_resolved_positions(client, wallet, max_pages_per_status=pages, page_size=size)
    rec = wallet_win_record(positions)
    # Hitting the page cap on a status keeps only part of the history, and the parts are not random
    # (open REDEEMABLE winners vs sold CLOSED ones), so such a p-value is not trusted for ``lowp``.
    # (Any one status reaching the cap means the combined list holds at least that many.)
    rec["truncated"] = int(len(positions) >= pages * size)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO wallet_timing (wallet, n_resolved, wins, expected_wins, p_value, truncated, graded_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(wallet) DO UPDATE SET n_resolved = excluded.n_resolved, wins = excluded.wins,
               expected_wins = excluded.expected_wins, p_value = excluded.p_value, truncated = excluded.truncated,
               graded_at = excluded.graded_at""",
            (wallet, rec["n_resolved"], rec["wins"], rec["expected_wins"], rec["p_value"], rec["truncated"], now),
        )
    return {"wallet": wallet, **rec}


def late_large_bets(
    trades: list[dict[str, Any]], markets: dict[str, dict[str, Any]], window_min: float = LATE_WINDOW_MIN,
    min_usd: float = LATE_MIN_USD,
) -> list[dict[str, Any]]:
    """BUY fills >= min_usd placed 0..window_min minutes before the market's endDate, at 0.05-0.95."""
    out = []
    for t in trades:
        if str(t.get("side") or "").upper() != "BUY":
            continue
        try:
            price, size = float(t.get("price") or 0), float(t.get("size") or 0)
        except (TypeError, ValueError):
            continue
        notional = price * size
        m = markets.get(str(t.get("condition_id") or ""))
        end = _iso_ts((m or {}).get("endDate"))
        if notional < min_usd or not (0.05 <= price <= 0.95) or end is None:
            continue
        minutes = (end - trade_ts(t)) / 60.0
        if 0.0 <= minutes <= window_min:
            out.append({**t, "_notional": round(notional, 2), "_minutes_to_end": round(minutes, 1), "_market": m, "_end_ts": end})
    return out


def scan_insider_timing(
    db: Database,
    since_ts: int | None = None,
    min_usd: float = LATE_MIN_USD,
    window_min: float = LATE_WINDOW_MIN,
    max_new_wallets: int = 3,
    client: httpx.Client | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return (paper signals, stats) for late-large bets since ``since_ts`` (default: last hour)."""
    since = since_ts if since_ts is not None else int(datetime.now(timezone.utc).timestamp()) - 3600
    signals: list[dict[str, Any]] = []
    stats: dict[str, Any] = {"trades": 0, "late_large": 0, "wallets_graded": 0, "low_p": 0, "max_ts": None}
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0))
    try:
        trades = (
            [t for t in prefetched_trades if trade_ts(t) >= since]
            if prefetched_trades is not None
            else fetch_trades_since(client, min_usd, since)
        )
        stats["trades"] = len(trades)
        stats["max_ts"] = max((trade_ts(t) for t in trades), default=None)
        cids = sorted({str(t.get("condition_id")) for t in trades if t.get("condition_id")})
        markets = fetch_markets_by_condition(client, cids) if cids else {}
        flagged = late_large_bets(trades, markets, window_min=window_min, min_usd=min_usd)
        stats["late_large"] = len(flagged)
        fresh = 0
        for t in sorted(flagged, key=lambda x: x["_notional"], reverse=True):
            wallet = str(t.get("proxy_wallet") or "").lower()
            rec = get_wallet_timing(db, None, wallet)
            if rec is None and fresh < max_new_wallets:
                try:
                    rec = get_wallet_timing(db, client, wallet)
                except Exception as exc:
                    logger.debug("Wallet timing fetch failed for %s: %s", wallet, exc)
                fresh += 1
            m = t["_market"]
            fee = market_fee_coeff(m)
            entry = round(min(0.99, float(t["price"]) + FOLLOW_SLIPPAGE), 4)
            base = {
                "family": "insider-late",
                "signal_key": f"{t.get('condition_id')}|{t.get('outcome')}",
                "condition_id": str(t.get("condition_id")),
                "token_id": str(t.get("token_id") or ""),
                "market": str(t.get("title") or m.get("question") or ""),
                "pick": str(t.get("outcome") or ""),
                "entry": entry,
                "fee_coeff": fee,
                "end_ts": t["_end_ts"],
                "model_prob": None,
                "detail": {
                    "wallet": wallet, "notional_usd": t["_notional"], "minutes_to_end": t["_minutes_to_end"],
                    "fill_price": float(t["price"]),
                    "p_value": (rec or {}).get("p_value"), "n_resolved": (rec or {}).get("n_resolved"),
                    "truncated": (rec or {}).get("truncated"),
                },
            }
            signals.append({**base, "strategy": "insider-late:all"})
            if rec and rec["p_value"] < LOW_P and rec["n_resolved"] >= LOW_P_MIN_RESOLVED and not rec.get("truncated"):
                signals.append({**base, "strategy": "insider-late:lowp"})
                stats["low_p"] += 1
            with db.connect() as conn:
                conn.execute("UPDATE wallet_timing SET late_large_bets = late_large_bets + 1 WHERE wallet = ?", (wallet,))
        stats["wallets_graded"] = fresh
    finally:
        if own:
            client.close()
    return signals, stats
