"""Forward track record for sports sharp-consensus signals.

Each (market, outcome) consensus is recorded once, the first time it fires. Later scans fill in:
- ``signal_price``: the outcome's first 1-minute CLOB price at or after the signal fired (what a
  follower could realistically get; the sharps' own average price is kept separately)
- ``close_price`` / ``clv_cents``: the last price before ``gameStartTime`` minus the signal price,
  only for signals that fired pre-game (in-game signals have no meaningful closing line)
- ``result`` / ``pnl_per_100``: settlement from Gamma ``outcomePrices`` once the market closes, as a
  $100 taker buy at the signal price after the sports taker fee
"""

from datetime import datetime, timezone
import logging
import math
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import (
    CATEGORY_FEE_COEFF,
    CLOB_BASE,
    GAMMA_BASE,
    _extract_token_ids,
    _parse_json_list,
    taker_fee_per_share,
)
from whale_tracker.db import Database

logger = logging.getLogger(__name__)

SPORTS_FEE_COEFF = CATEGORY_FEE_COEFF["sports"]
STAKE_USD = 100.0
GAMMA_BATCH = 50


def _now_ts() -> int:
    return int(datetime.now(timezone.utc).timestamp())


def _parse_ts(val: Any) -> int | None:
    if not val:
        return None
    s = str(val).strip().replace("Z", "+00:00").replace(" ", "T")
    if len(s) >= 3 and s[-3] in "+-" and s[-2:].isdigit():
        s += ":00"
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def record_consensus_signals(db: Database, signals: list[dict[str, Any]], now_ts: int | None = None) -> int:
    """Insert new consensus signals; for ones already tracked, keep the peak wallet count and dollars."""
    now = now_ts or _now_ts()
    new = 0
    with db.connect() as conn:
        for s in signals:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO sharp_signal_outcomes (
                    condition_id, outcome, sport, title, first_seen_ts, first_wallets, max_wallets,
                    sharp_usd, sharp_avg_price
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    s["condition_id"], s["outcome"], s["sport"], s["title"], now,
                    s["sharp_wallets"], s["sharp_wallets"], s["sharp_usd"], s["avg_price"],
                ),
            )
            if cur.rowcount:
                new += 1
            else:
                conn.execute(
                    """
                    UPDATE sharp_signal_outcomes
                    SET max_wallets = MAX(max_wallets, ?), sharp_usd = MAX(sharp_usd, ?)
                    WHERE condition_id = ? AND outcome = ? AND result = 'PENDING'
                    """,
                    (s["sharp_wallets"], s["sharp_usd"], s["condition_id"], s["outcome"]),
                )
    return new


def fetch_markets_by_condition(client: httpx.Client, condition_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Gamma markets keyed by conditionId. Gamma hides closed markets unless closed=true, so ask both ways."""
    out: dict[str, dict[str, Any]] = {}
    for i in range(0, len(condition_ids), GAMMA_BATCH):
        batch = condition_ids[i : i + GAMMA_BATCH]
        for closed in ("false", "true"):
            params = [("condition_ids", c) for c in batch] + [("closed", closed), ("limit", 500)]
            resp = client.get(f"{GAMMA_BASE}/markets", params=params)
            resp.raise_for_status()
            for m in resp.json() or []:
                if m.get("conditionId"):
                    out[str(m["conditionId"])] = m
    return out


def _price_near(client: httpx.Client, token_id: str, ts: int, after: bool) -> float | None:
    """First 1-minute price at/after ts (after=True) or last price at/before ts (after=False)."""
    start, end = (ts, ts + 3600) if after else (ts - 3600, ts)
    resp = client.get(
        f"{CLOB_BASE}/prices-history",
        params={"market": token_id, "startTs": start, "endTs": end, "fidelity": 1},
    )
    resp.raise_for_status()
    bars = sorted(
        ((int(b["t"]), float(b["p"])) for b in resp.json().get("history") or [] if "t" in b and "p" in b),
        key=lambda x: x[0],
    )
    if after:
        return next((p for t, p in bars if t >= ts), None)
    before = [p for t, p in bars if t <= ts]
    return before[-1] if before else None


def settle_pnl(entry_price: float, final_price: float, stake_usd: float = STAKE_USD) -> float:
    """P&L of a taker buy of stake_usd at entry_price that settles at final_price (1 win, 0 loss, 0.5 void)."""
    shares = stake_usd / entry_price
    fee = shares * taker_fee_per_share(entry_price, SPORTS_FEE_COEFF)
    return round(shares * final_price - stake_usd - fee, 2)


def update_signal_outcomes(db: Database, client: httpx.Client | None = None, now_ts: int | None = None) -> dict[str, int]:
    """Fill signal price, closing-line value and settlement for PENDING signals."""
    now = now_ts or _now_ts()
    with db.connect() as conn:
        pending = [dict(r) for r in conn.execute("SELECT * FROM sharp_signal_outcomes WHERE result = 'PENDING'")]
    stats = {"pending": len(pending), "priced": 0, "clv": 0, "settled": 0}
    if not pending:
        return stats

    own_client = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0))
    try:
        markets = fetch_markets_by_condition(client, sorted({r["condition_id"] for r in pending}))
        updates: list[dict[str, Any]] = []
        for r in pending:
            m = markets.get(r["condition_id"])
            if not m:
                continue
            outcomes = [str(o).strip().lower() for o in _parse_json_list(m.get("outcomes"))]
            tids = _extract_token_ids(m)
            try:
                idx = outcomes.index(r["outcome"].strip().lower())
            except ValueError:
                logger.debug("Outcome %s not in market %s", r["outcome"], r["condition_id"])
                continue
            if idx >= len(tids):
                continue

            upd = dict(r)
            upd["token_id"] = tids[idx]
            gs = _parse_ts(m.get("gameStartTime"))
            upd["game_start_ts"] = gs
            upd["in_game"] = int(bool(gs and r["first_seen_ts"] >= gs))

            try:
                if upd["signal_price"] is None:
                    upd["signal_price"] = _price_near(client, upd["token_id"], r["first_seen_ts"], after=True)
                    stats["priced"] += upd["signal_price"] is not None
                if upd["close_price"] is None and gs and not upd["in_game"] and now >= gs:
                    upd["close_price"] = _price_near(client, upd["token_id"], gs, after=False)
                    if upd["close_price"] is not None and upd["signal_price"] is not None:
                        upd["clv_cents"] = round((upd["close_price"] - upd["signal_price"]) * 100.0, 2)
                        stats["clv"] += 1
            except Exception as exc:
                logger.debug("Price lookup failed for %s: %s", r["condition_id"], exc)

            prices = _parse_json_list(m.get("outcomePrices"))
            if m.get("closed") and idx < len(prices):
                try:
                    final = float(prices[idx])
                except (TypeError, ValueError):
                    final = None
                entry = upd["signal_price"] or r["sharp_avg_price"]
                if final is not None and 0.0 < entry < 1.0:
                    upd["result"] = "WIN" if final >= 0.99 else ("LOSS" if final <= 0.01 else "VOID")
                    upd["pnl_per_100"] = settle_pnl(entry, final)
                    upd["resolved_at"] = datetime.fromtimestamp(now, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    stats["settled"] += 1
            updates.append(upd)

        with db.connect() as conn:
            conn.executemany(
                """
                UPDATE sharp_signal_outcomes SET
                    token_id = :token_id, game_start_ts = :game_start_ts, in_game = :in_game,
                    signal_price = :signal_price, close_price = :close_price, clv_cents = :clv_cents,
                    result = :result, pnl_per_100 = :pnl_per_100, resolved_at = :resolved_at
                WHERE condition_id = :condition_id AND outcome = :outcome
                """,
                updates,
            )
    finally:
        if own_client:
            client.close()
    return stats


def _summarize(rows: list[dict[str, Any]], label: str) -> dict[str, Any]:
    settled = [r for r in rows if r["result"] in ("WIN", "LOSS")]
    wins = sum(1 for r in settled if r["result"] == "WIN")
    entries = [r["signal_price"] or r["sharp_avg_price"] for r in settled]
    implied = sum(entries)
    var = sum(e * (1.0 - e) for e in entries)
    pnl = sum(r["pnl_per_100"] or 0.0 for r in rows if r["result"] in ("WIN", "LOSS", "VOID"))
    n_paid = sum(1 for r in rows if r["result"] in ("WIN", "LOSS", "VOID"))
    clvs = [r["clv_cents"] for r in rows if r["clv_cents"] is not None]
    return {
        "group": label,
        "signals": len(rows),
        "pending": sum(1 for r in rows if r["result"] == "PENDING"),
        "wins": wins,
        "losses": len(settled) - wins,
        "voids": sum(1 for r in rows if r["result"] == "VOID"),
        "hit_rate": round(100.0 * wins / len(settled), 1) if settled else 0.0,
        "avg_entry": round(implied / len(entries), 3) if entries else 0.0,
        "luck_z": round((wins - implied) / math.sqrt(var), 2) if var > 0 else 0.0,
        "roi_pct": round(100.0 * pnl / (STAKE_USD * n_paid), 2) if n_paid else 0.0,
        "pnl_usd": round(pnl, 2),
        "avg_clv_cents": round(sum(clvs) / len(clvs), 2) if clvs else None,
        "clv_n": len(clvs),
    }


def sharp_track_record(db: Database) -> list[dict[str, Any]]:
    """Overall row first, then one row per sport (most signals first)."""
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM sharp_signal_outcomes")]
    if not rows:
        return []
    by_sport: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        by_sport.setdefault(r["sport"], []).append(r)
    per_sport = sorted((_summarize(v, k) for k, v in by_sport.items()), key=lambda s: -s["signals"])
    return [_summarize(rows, "ALL")] + per_sport
