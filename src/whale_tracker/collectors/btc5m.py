"""BTC 5-minute Up/Down: an indicator vote on Coinbase 1-minute candles, scanned and backtested.

Polymarket lists one market per 5-minute window (``btc-updown-5m-<start unix>``) resolving Up when the
Chainlink BTC/USD price at the end is at or above the start. Coinbase BTC-USD (free, keyless) stands in
for that feed; the two track within a few dollars.

Votes at the window start, using only candles closed before it:
- RSI(14) above 55 votes Up, below 45 Down
- momentum: the sign of the majority of the 1, 5 and 15-minute returns
- VWAP deviation: last close above the 30-minute VWAP votes Up, below votes Down
- SMA crossover: SMA(5) above SMA(20) votes Up, below Down
A signal needs 2+ votes in one direction and more than the other direction.

These markets are dominated by fast bots, so expect no edge; the backtest exists to measure it.
Fee: 5-minute crypto markets carry the 0.05 taker rate (``fee = 0.05 * p * (1 - p)`` per share).
"""

from datetime import datetime, timezone
import logging
import statistics
import time
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import CLOB_BASE, GAMMA_BASE, _extract_token_ids, _parse_json_list, fetch_clob_best_asks
from whale_tracker.collectors.strategy_ledger import backtest_stats, market_fee_coeff, resolved_payout, taker_pnl

logger = logging.getLogger(__name__)

COINBASE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
ROUND_S = 300
BTC5M_FEE_COEFF = 0.05
SLUG = "btc-updown-5m-{}"


# --- data --------------------------------------------------------------------------------------------


def fetch_candles(client: httpx.Client, start_ts: int, end_ts: int, throttle_s: float = 0.15) -> list[dict[str, float]]:
    """1-minute candles in [start_ts, end_ts), oldest first: {'t','o','h','l','c','v'} (300 per request)."""
    out: dict[int, dict[str, float]] = {}
    t = start_ts
    while t < end_ts:
        chunk_end = min(end_ts, t + 300 * 60)
        params = {
            "granularity": 60,
            "start": datetime.fromtimestamp(t, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(chunk_end, timezone.utc).isoformat(),
        }
        for attempt in range(3):
            try:
                resp = client.get(COINBASE_CANDLES, params=params)
                resp.raise_for_status()
                for row in resp.json() or []:
                    ts, low, high, open_, close, vol = row[:6]
                    if start_ts <= int(ts) < end_ts:
                        out[int(ts)] = {"t": int(ts), "o": float(open_), "h": float(high), "l": float(low), "c": float(close), "v": float(vol)}
                break
            except Exception as exc:
                logger.debug("Coinbase candles failed (attempt %d): %s", attempt + 1, exc)
                time.sleep(1.0 + attempt)
        t = chunk_end
        if throttle_s:
            time.sleep(throttle_s)
    return [out[k] for k in sorted(out)]


def fetch_round_events(client: httpx.Client, starts: list[int], batch: int = 40) -> dict[int, dict[str, Any]]:
    """Gamma market for each window start (batched ``slug`` params) -> {start_ts: market}."""
    out: dict[int, dict[str, Any]] = {}
    for i in range(0, len(starts), batch):
        chunk = starts[i : i + batch]
        try:
            resp = client.get(f"{GAMMA_BASE}/events", params=[("slug", SLUG.format(s)) for s in chunk] + [("limit", len(chunk))])
            resp.raise_for_status()
            for e in resp.json() or []:
                try:
                    start = int(str(e.get("slug", "")).rsplit("-", 1)[-1])
                except ValueError:
                    continue
                markets = e.get("markets") or []
                if markets:
                    out[start] = markets[0]
        except Exception as exc:
            logger.debug("Gamma events batch failed: %s", exc)
    return out


def price_at_open(client: httpx.Client, token_id: str, start_ts: int) -> float | None:
    """Up price at the window start: last print at/before start, else the first within 60 s after."""
    resp = client.get(
        f"{CLOB_BASE}/prices-history",
        params={"market": token_id, "startTs": start_ts - 600, "endTs": start_ts + 60, "fidelity": 1},
    )
    resp.raise_for_status()
    bars = sorted((int(b["t"]), float(b["p"])) for b in resp.json().get("history") or [] if "t" in b and "p" in b)
    before = [p for t, p in bars if t <= start_ts]
    if before:
        return before[-1]
    after = [p for t, p in bars if t > start_ts]
    return after[0] if after else None


# --- indicators --------------------------------------------------------------------------------------


def rsi(closes: list[float], n: int = 14) -> float | None:
    if len(closes) < n + 1:
        return None
    diffs = [b - a for a, b in zip(closes[-n - 1 : -1], closes[-n:])]
    gains = sum(d for d in diffs if d > 0) / n
    losses = -sum(d for d in diffs if d < 0) / n
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def indicator_votes(candles: list[dict[str, float]]) -> dict[str, int]:
    """+1 Up / -1 Down / 0 neutral per indicator, from candles that closed before the decision time."""
    closes = [c["c"] for c in candles]
    votes = {"rsi": 0, "momentum": 0, "vwap": 0, "sma": 0}
    if len(closes) < 21:
        return votes
    r = rsi(closes)
    if r is not None:
        votes["rsi"] = 1 if r > 55 else -1 if r < 45 else 0
    moms = [closes[-1] - closes[-1 - k] for k in (1, 5, 15)]
    s = sum((m > 0) - (m < 0) for m in moms)
    votes["momentum"] = 1 if s >= 2 else -1 if s <= -2 else 0
    last30 = candles[-30:]
    vol = sum(c["v"] for c in last30)
    if vol > 0:
        vwap = sum((c["h"] + c["l"] + c["c"]) / 3.0 * c["v"] for c in last30) / vol
        votes["vwap"] = 1 if closes[-1] > vwap else -1 if closes[-1] < vwap else 0
    sma5, sma20 = statistics.fmean(closes[-5:]), statistics.fmean(closes[-20:])
    votes["sma"] = 1 if sma5 > sma20 else -1 if sma5 < sma20 else 0
    return votes


def decide(votes: dict[str, int], min_agree: int = 2) -> str | None:
    up = sum(1 for v in votes.values() if v > 0)
    down = sum(1 for v in votes.values() if v < 0)
    if up >= min_agree and up > down:
        return "Up"
    if down >= min_agree and down > up:
        return "Down"
    return None


# --- live scan ---------------------------------------------------------------------------------------


def scan_btc5m(now_ts: int | None = None, max_elapsed_s: int = 90) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Signal for the window now opening: the current one if it began <= max_elapsed_s ago, else the next."""
    now = now_ts or int(time.time())
    cur = now - now % ROUND_S
    start = cur if now - cur <= max_elapsed_s else cur + ROUND_S
    stats: dict[str, Any] = {"round_start": start, "votes": None, "decision": None}
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        candles = fetch_candles(client, now - 45 * 60, now - now % 60, throttle_s=0)
        votes = indicator_votes(candles)
        side = decide(votes)
        stats.update(votes=votes, decision=side, candles=len(candles))
        if not side:
            return [], stats
        m = fetch_round_events(client, [start]).get(start)
        if not m:
            stats["error"] = "round market not found"
            return [], stats
        tids = _extract_token_ids(m)
        outcomes = [str(o) for o in _parse_json_list(m.get("outcomes"))]
        if len(tids) != 2 or side not in outcomes:
            return [], stats
        tid = tids[outcomes.index(side)]
        ask = fetch_clob_best_asks(client, [tid]).get(tid)
    if not ask:
        stats["error"] = "no ask"
        return [], stats
    return [{
        "strategy": f"btc5m:{side.lower()}",
        "family": "btc5m",
        "signal_key": str(start),
        "condition_id": str(m.get("conditionId") or ""),
        "token_id": tid,
        "market": str(m.get("question") or SLUG.format(start)),
        "pick": side,
        "entry": round(ask[0], 4),
        "fee_coeff": market_fee_coeff(m, BTC5M_FEE_COEFF),
        "end_ts": start + ROUND_S,
        "model_prob": None,
        "detail": {"votes": votes, "ask_size": ask[1]},
    }], stats


# --- backtest ----------------------------------------------------------------------------------------


def backtest_btc5m(
    days: float = 3.0,
    slippage: float = 0.01,
    min_agree: int = 2,
    end_ts: int | None = None,
    throttle_s: float = 0.03,
) -> dict[str, Any]:
    """Replay every window in the last ``days``: votes from Coinbase candles, entry at the Up/Down price at
    the window start plus ``slippage``, settled by the market's own resolution after the taker fee."""
    end = (end_ts or int(time.time())) - 2 * ROUND_S
    end -= end % ROUND_S
    first = end - int(days * 86400)
    starts = list(range(first, end, ROUND_S))
    trades: list[dict[str, Any]] = []
    counts = {"rounds": len(starts), "markets": 0, "signals": 0, "no_price": 0, "no_fill": 0, "unresolved": 0}
    base_up = 0
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        candles = fetch_candles(client, first - 60 * 60, end)
        by_ts = {c["t"]: i for i, c in enumerate(candles)}
        markets = fetch_round_events(client, starts)
        counts["markets"] = len(markets)
        for start in starts:
            m = markets.get(start)
            idx = by_ts.get(start - 60)  # last candle closed by the window start
            if not m or idx is None:
                continue
            if resolved_payout(m, "Up") == 1.0:
                base_up += 1
            side = decide(indicator_votes(candles[max(0, idx - 59) : idx + 1]), min_agree)
            if not side:
                continue
            counts["signals"] += 1
            tids = _extract_token_ids(m)
            outcomes = [str(o) for o in _parse_json_list(m.get("outcomes"))]
            if len(tids) != 2 or side not in outcomes:
                continue
            payout = resolved_payout(m, side)
            if payout is None or payout == 0.5:
                counts["unresolved"] += 1
                continue
            try:
                p_up = price_at_open(client, tids[outcomes.index("Up")] if "Up" in outcomes else tids[0], start)
            except Exception as exc:
                logger.debug("prices-history failed for %s: %s", start, exc)
                p_up = None
            if throttle_s:
                time.sleep(throttle_s)
            if p_up is None:
                counts["no_price"] += 1
                continue
            mid = p_up if side == "Up" else 1.0 - p_up
            entry = mid + slippage
            if not (0.03 <= entry <= 0.97):
                counts["no_fill"] += 1
                continue
            fee = BTC5M_FEE_COEFF
            trades.append({"start": start, "side": side, "entry": round(entry, 4), "fee_coeff": fee,
                           "won": payout == 1.0, "pnl": taker_pnl(entry, payout, fee)})
    resolved = sum(1 for s in starts if markets.get(s) and resolved_payout(markets[s], "Up") is not None)
    return {
        "params": {"days": days, "slippage": slippage, "min_agree": min_agree},
        "counts": counts,
        "base_rate_up_pct": round(100.0 * base_up / resolved, 2) if resolved else None,
        "all": backtest_stats(trades),
        "by_side": {s: backtest_stats([t for t in trades if t["side"] == s]) for s in ("Up", "Down")},
        "zero_slippage": backtest_stats([
            {**t, "entry": round(t["entry"] - slippage, 4),
             "pnl": taker_pnl(t["entry"] - slippage, 1.0 if t["won"] else 0.0, t["fee_coeff"])}
            for t in trades if t["entry"] - slippage >= 0.03
        ]),
    }
