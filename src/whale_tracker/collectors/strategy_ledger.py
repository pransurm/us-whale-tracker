"""Shared forward track record for the newer paper strategies (sniper, insider-late, btc5m).

Each signal is a flat $100 taker buy of one outcome at ``entry``, settled from Gamma ``outcomePrices``
once the market closes, after that market's taker fee ``fee_coeff * p * (1 - p)`` per share.
Nothing here places orders.
"""

from datetime import datetime, timezone
import json
import logging
import statistics
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import _parse_json_list, taker_fee_per_share
from whale_tracker.collectors.sharp_record import fetch_markets_by_condition
from whale_tracker.db import Database

logger = logging.getLogger(__name__)

STAKE_USD = 100.0
COLS = (
    "strategy", "family", "signal_key", "condition_id", "token_id", "market", "pick", "entry",
    "fee_coeff", "opened_ts", "end_ts", "model_prob", "detail",
)


def market_fee_coeff(market: dict[str, Any], default: float = 0.05) -> float:
    """Taker fee coefficient from Gamma's per-market ``feeSchedule`` (falls back to the 0.05 default)."""
    if market.get("feesEnabled") is False:
        return 0.0
    try:
        return float((market.get("feeSchedule") or {})["rate"])
    except (KeyError, TypeError, ValueError):
        return default


def taker_pnl(entry: float, payout: float, fee_coeff: float, stake: float = STAKE_USD) -> float:
    """P&L of buying ``stake`` dollars at ``entry`` that pays ``payout`` per share (1 win, 0 loss)."""
    shares = stake / entry
    return round(shares * payout - stake - shares * taker_fee_per_share(entry, fee_coeff), 2)


def record_strategy_signals(db: Database, signals: list[dict[str, Any]], now_ts: int | None = None) -> int:
    """Insert first sightings only; a signal is keyed by (strategy, signal_key)."""
    now = now_ts or int(datetime.now(timezone.utc).timestamp())
    new = 0
    with db.connect() as conn:
        for s in signals:
            row = {c: s.get(c) for c in COLS}
            row["opened_ts"] = row["opened_ts"] or now
            if isinstance(row["detail"], (dict, list)):
                row["detail"] = json.dumps(row["detail"], sort_keys=True)
            cur = conn.execute(
                f"INSERT OR IGNORE INTO strategy_signals ({', '.join(COLS)}) VALUES ({', '.join(':' + c for c in COLS)})",
                row,
            )
            new += cur.rowcount or 0
    return new


def resolved_payout(market: dict[str, Any], pick: str) -> float | None:
    """1.0 / 0.0 / 0.5 (void) for ``pick`` once the market has closed cleanly, else None."""
    if not market or not market.get("closed"):
        return None
    outcomes = [str(o).strip().lower() for o in _parse_json_list(market.get("outcomes"))]
    prices = _parse_json_list(market.get("outcomePrices"))
    try:
        idx = outcomes.index(pick.strip().lower())
        final = float(prices[idx])
    except (ValueError, IndexError, TypeError):
        return None
    if final >= 0.99:
        return 1.0
    if final <= 0.01:
        return 0.0
    if abs(final - 0.5) < 0.01 and all(abs(float(p) - 0.5) < 0.01 for p in prices):
        return 0.5
    return None


def settle_strategy_signals(db: Database, client: httpx.Client | None = None) -> int:
    with db.connect() as conn:
        pending = [dict(r) for r in conn.execute("SELECT * FROM strategy_signals WHERE result = 'PENDING'")]
    if not pending:
        return 0
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0))
    try:
        markets = fetch_markets_by_condition(client, sorted({r["condition_id"] for r in pending}))
    finally:
        if own:
            client.close()
    now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    updates = []
    for r in pending:
        payout = resolved_payout(markets.get(r["condition_id"]) or {}, r["pick"])
        if payout is None:
            continue
        result = "VOID" if payout == 0.5 else "WIN" if payout == 1.0 else "LOSS"
        updates.append({
            "strategy": r["strategy"], "signal_key": r["signal_key"], "result": result,
            "pnl": taker_pnl(r["entry"], payout, r["fee_coeff"]),
            "bm": None if r["model_prob"] is None or result == "VOID" else round((r["model_prob"] - payout) ** 2, 4),
            "bk": None if result == "VOID" else round((r["entry"] - payout) ** 2, 4),
            "at": now_s,
        })
    with db.connect() as conn:
        conn.executemany(
            """UPDATE strategy_signals SET result = :result, pnl_per_100 = :pnl, brier_model = :bm,
               brier_market = :bk, resolved_at = :at WHERE strategy = :strategy AND signal_key = :signal_key""",
            updates,
        )
    return len(updates)


def strategy_track_record(db: Database) -> list[dict[str, Any]]:
    """Per-strategy settled record, with Brier of the model vs the entry price where a model exists."""
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM strategy_signals")]
    by: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by.setdefault(r["strategy"], []).append(r)
    out = []
    for strat, rs in sorted(by.items()):
        done = [r for r in rs if r["result"] in ("WIN", "LOSS")]
        bm = [r["brier_model"] for r in done if r["brier_model"] is not None]
        out.append({
            "strategy": strat,
            "signals": len(rs),
            "pending": sum(1 for r in rs if r["result"] == "PENDING"),
            "wins": sum(1 for r in done if r["result"] == "WIN"),
            "losses": sum(1 for r in done if r["result"] == "LOSS"),
            "pnl_usd": round(sum(r["pnl_per_100"] or 0 for r in done), 2),
            "brier_model": round(statistics.fmean(bm), 4) if bm else None,
            "brier_market": round(statistics.fmean(r["brier_market"] for r in done), 4) if done else None,
        })
    return out


def backtest_stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Summary of backtest trades with ``entry``, ``won`` (bool) and ``pnl`` (per $100)."""
    import math

    n = len(trades)
    if not n:
        return {"trades": 0, "wins": 0, "win_rate": None, "breakeven_rate": None, "pnl": 0.0, "roi_pct": None,
                "t_stat": None, "worst_loss": None, "avg_win": None, "wins_to_cover_loss": None}
    pnls = [t["pnl"] for t in trades]
    wins = sum(1 for t in trades if t["won"])
    win_pnls = [p for t, p in zip(trades, pnls) if t["won"]]
    sd = statistics.stdev(pnls) if n > 1 else 0.0
    mean = statistics.fmean(pnls)
    avg_win = statistics.fmean(win_pnls) if win_pnls else None
    worst = min(pnls)
    # Break-even win rate after fees: the average entry plus the average fee share of the stake
    fee_share = statistics.fmean(
        taker_fee_per_share(t["entry"], t.get("fee_coeff", 0.0)) for t in trades
    )
    return {
        "trades": n,
        "wins": wins,
        "win_rate": round(100.0 * wins / n, 2),
        "breakeven_rate": round(100.0 * (statistics.fmean(t["entry"] for t in trades) + fee_share), 2),
        "pnl": round(sum(pnls), 2),
        "roi_pct": round(100.0 * mean / STAKE_USD, 3),
        "t_stat": round(mean / (sd / math.sqrt(n)), 2) if sd > 0 else None,
        "worst_loss": round(worst, 2),
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "wins_to_cover_loss": round(-worst / avg_win, 1) if avg_win and worst < 0 else None,
    }


def store_backtest_run(db: Database, strategy: str, params: dict[str, Any], stats: dict[str, Any]) -> None:
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO strategy_backtest_runs (strategy, params, trades, win_rate, breakeven_rate, roi_pct, t_stat, summary)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (strategy, json.dumps(params, sort_keys=True), stats["trades"], stats["win_rate"], stats["breakeven_rate"],
             stats["roi_pct"], stats["t_stat"], json.dumps(stats, sort_keys=True)),
        )


def latest_backtests(db: Database) -> list[dict[str, Any]]:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT * FROM strategy_backtest_runs WHERE id IN (SELECT MAX(id) FROM strategy_backtest_runs GROUP BY strategy)
               ORDER BY strategy"""
        ).fetchall()
    return [{**dict(r), "summary": json.loads(r["summary"]), "params": json.loads(r["params"])} for r in rows]
