"""Per-sport "sharp" wallet grading and sharp-consensus signals for Polymarket sports markets.

A wallet is graded on its *resolved* positions in one sport (Data API v2 ``CLOSED`` + ``REDEEMABLE``,
so unredeemed losing tickets are counted), not on total P&L. Grades use a shrunk ROI, a t-stat on
per-bet returns and a luck-adjusted z (wins above what entry prices implied). Consensus fires when
several SHARP wallets in that sport are net long the same outcome of the same market.
"""

from datetime import datetime, timedelta, timezone
import logging
import math
import statistics
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import DATA_V2_BASE, GAMMA_BASE, fetch_trades_since
from whale_tracker.config import settings
from whale_tracker.db import Database, make_hash

logger = logging.getLogger(__name__)

RESOLVED_STATUSES = ("CLOSED", "REDEEMABLE")
SHRINK_PRIOR_BETS = 25
MIN_POSITION_COST_USD = 20.0

GRADE_SHARP = "SHARP"
GRADE_NO_EDGE = "NO_EDGE"
GRADE_UNPROVEN = "UNPROVEN"


def fetch_sport_codes(client: httpx.Client) -> set[str]:
    """League codes from Gamma /sports (e.g. nba, nfl, lal, cs2). Event slugs start with these."""
    resp = client.get(f"{GAMMA_BASE}/sports")
    resp.raise_for_status()
    return {str(s.get("sport") or "").lower() for s in resp.json() or [] if s.get("sport")}


def sport_of(event_slug: str | None, sport_codes: set[str]) -> str | None:
    prefix = str(event_slug or "").split("-", 1)[0].lower()
    return prefix if prefix in sport_codes else None


def fetch_resolved_positions(
    client: httpx.Client,
    wallet: str,
    max_pages_per_status: int = 5,
    page_size: int = 100,
) -> list[dict[str, Any]]:
    """All CLOSED and REDEEMABLE positions for a wallet (cursor-paginated, capped)."""
    out: list[dict[str, Any]] = []
    for status in RESOLVED_STATUSES:
        cursor: str | None = None
        for _ in range(max_pages_per_status):
            params: dict[str, Any] = {"user": wallet, "limit": page_size, "status": status}
            if cursor:
                params["cursor"] = cursor
            resp = client.get(f"{DATA_V2_BASE}/positions", params=params)
            resp.raise_for_status()
            body = resp.json()
            out.extend(body.get("data") or [])
            pag = body.get("pagination") or {}
            cursor = pag.get("next_cursor")
            if not pag.get("has_more") or not cursor:
                break
    return out


def _position_cost(p: dict[str, Any]) -> float:
    try:
        return float(p.get("avg_price") or 0) * float(p.get("total_size") or 0)
    except (TypeError, ValueError):
        return 0.0


def _position_pnl(p: dict[str, Any]) -> float:
    if p.get("total_pnl") is not None:
        return float(p["total_pnl"])
    return float(p.get("realized_pnl") or 0) + float(p.get("unrealized_pnl") or 0)


def win_record_p_value(entries: list[float], wins: int) -> float:
    """One-sided P(at least ``wins`` wins) if each bet won with probability equal to its entry price.

    Exact Poisson-binomial by dynamic programming; a low value means the wallet won more often than
    the prices it paid imply, which is what an informed (or insider) bettor looks like."""
    dist = [1.0]
    for p in entries:
        p = min(max(p, 0.0), 1.0)
        nxt = [0.0] * (len(dist) + 1)
        for k, mass in enumerate(dist):
            nxt[k] += mass * (1.0 - p)
            nxt[k + 1] += mass * p
        dist = nxt
    return round(min(1.0, max(0.0, sum(dist[wins:]))), 6) if wins <= len(entries) else 0.0


def grade_bets(
    positions: list[dict[str, Any]],
    min_bets: int | None = None,
    min_shrunk_roi: float | None = None,
    min_t: float | None = None,
) -> dict[str, Any]:
    """Grade one wallet's resolved positions in a single sport."""
    min_bets = settings.sharp_min_bets if min_bets is None else min_bets
    min_shrunk_roi = settings.sharp_min_shrunk_roi if min_shrunk_roi is None else min_shrunk_roi
    min_t = settings.sharp_min_t if min_t is None else min_t

    costs: list[float] = []
    pnls: list[float] = []
    returns: list[float] = []
    wins = 0.0
    entries: list[float] = []
    implied = 0.0
    implied_var = 0.0
    n_resolved = 0

    for p in positions:
        cost = _position_cost(p)
        if cost < MIN_POSITION_COST_USD:
            continue
        pnl = _position_pnl(p)
        costs.append(cost)
        pnls.append(pnl)
        returns.append(max(-1.0, pnl / cost))

        # Luck-adjusted z only on bets whose outcome is known (final price pinned at 0 or 1)
        try:
            final = float(p.get("current_price"))
            entry = float(p.get("avg_price") or 0)
        except (TypeError, ValueError):
            continue
        if 0.0 < entry < 1.0 and (final >= 0.99 or final <= 0.01):
            n_resolved += 1
            wins += 1.0 if final >= 0.99 else 0.0
            implied += entry
            entries.append(entry)
            implied_var += entry * (1.0 - entry)

    n = len(returns)
    sum_cost = sum(costs)
    sum_pnl = sum(pnls)
    roi = sum_pnl / sum_cost if sum_cost > 0 else 0.0
    shrunk_roi = roi * n / (n + SHRINK_PRIOR_BETS) if n else 0.0

    t_stat = 0.0
    if n >= 2:
        sd = statistics.stdev(returns)
        if sd > 0:
            t_stat = statistics.fmean(returns) / (sd / math.sqrt(n))
    luck_z = (wins - implied) / math.sqrt(implied_var) if implied_var > 0 else 0.0

    if n < min_bets:
        grade = GRADE_UNPROVEN
    elif shrunk_roi >= min_shrunk_roi and t_stat >= min_t:
        grade = GRADE_SHARP
    else:
        grade = GRADE_NO_EDGE

    return {
        "n_bets": n,
        "n_resolved": n_resolved,
        "cost_usd": round(sum_cost, 2),
        "pnl_usd": round(sum_pnl, 2),
        "roi": round(roi, 4),
        "shrunk_roi": round(shrunk_roi, 4),
        "t_stat": round(t_stat, 3),
        "luck_z": round(luck_z, 3),
        "p_value": win_record_p_value(entries, int(wins)) if entries else 1.0,
        "grade": grade,
    }


def grade_wallet_by_sport(positions: list[dict[str, Any]], sport_codes: set[str]) -> dict[str, dict[str, Any]]:
    by_sport: dict[str, list[dict[str, Any]]] = {}
    for p in positions:
        sp = sport_of(p.get("event_slug"), sport_codes)
        if sp:
            by_sport.setdefault(sp, []).append(p)
    return {sp: grade_bets(rows) for sp, rows in by_sport.items()}


def _cached_grades(db: Database, wallet: str, ttl_hours: float) -> dict[str, dict[str, Any]] | None:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=ttl_hours)).strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM wallet_sport_grades WHERE wallet = ? AND graded_at >= ?",
            (wallet, cutoff),
        ).fetchall()
    if not rows:
        return None
    return {r["sport"]: dict(r) for r in rows}


def _store_grades(db: Database, wallet: str, grades: dict[str, dict[str, Any]]) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        conn.execute("DELETE FROM wallet_sport_grades WHERE wallet = ?", (wallet,))
        conn.executemany(
            """
            INSERT INTO wallet_sport_grades (
                wallet, sport, n_bets, n_resolved, cost_usd, pnl_usd, roi, shrunk_roi, t_stat, luck_z, p_value, grade, graded_at
            ) VALUES (
                :wallet, :sport, :n_bets, :n_resolved, :cost_usd, :pnl_usd, :roi, :shrunk_roi, :t_stat, :luck_z, :p_value, :grade, :graded_at
            )
            """,
            [{"wallet": wallet, "sport": sp, "graded_at": now, "p_value": None, **g} for sp, g in grades.items()],
        )


def get_wallet_grades(
    db: Database,
    client: httpx.Client,
    wallet: str,
    sport_codes: set[str],
    ttl_hours: float | None = None,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Return (grades by sport, fetched_fresh). Uses the SQLite cache when it is younger than ttl_hours."""
    ttl = settings.sharp_grade_ttl_hours if ttl_hours is None else ttl_hours
    cached = _cached_grades(db, wallet, ttl)
    if cached is not None:
        return cached, False
    grades = grade_wallet_by_sport(fetch_resolved_positions(client, wallet), sport_codes)
    # Record an empty marker so wallets with no sports history are not re-fetched every run
    _store_grades(db, wallet, grades or {"_none": grade_bets([])})
    return grades, True


def fetch_sports_trades(
    client: httpx.Client,
    sport_codes: set[str],
    min_trade_usd: float,
    since_ts: int | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Taker fills >= min_trade_usd on sports markets since since_ts (default: last hour), all pages."""
    since = since_ts if since_ts is not None else int(datetime.now(timezone.utc).timestamp()) - 3600
    raw = (
        [t for t in prefetched_trades if int(float(t.get("timestamp") or 0)) >= since]
        if prefetched_trades is not None
        else fetch_trades_since(client, min_trade_usd, since)
    )
    out: list[dict[str, Any]] = []
    for t in raw:
        sp = sport_of(t.get("event_slug") or t.get("slug"), sport_codes)
        try:
            notional = float(t.get("price") or 0) * float(t.get("size") or 0)
        except (TypeError, ValueError):
            continue
        if sp and notional >= min_trade_usd:
            out.append({**t, "_sport": sp, "_notional": round(notional, 2)})
    return out


def scan_sports_sharps(
    db: Database,
    min_trade_usd: float | None = None,
    max_new_wallets: int | None = None,
    since_ts: int | None = None,
    client: httpx.Client | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Grade the wallets behind recent sports fills and return trade rows tagged with their sport grade."""
    min_usd = settings.sharp_min_trade_usd if min_trade_usd is None else min_trade_usd
    max_new = settings.sharp_max_new_wallets if max_new_wallets is None else max_new_wallets
    rows: list[dict[str, Any]] = []
    fresh_fetches = 0

    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0))
    try:
        sport_codes = fetch_sport_codes(client)
        trades = fetch_sports_trades(client, sport_codes, min_usd, since_ts, prefetched_trades=prefetched_trades)
        grades_by_wallet: dict[str, dict[str, dict[str, Any]] | None] = {}

        for t in sorted(trades, key=lambda x: x["_notional"], reverse=True):
            wallet = str(t.get("proxy_wallet") or "").lower()
            if not wallet:
                continue
            if wallet not in grades_by_wallet:
                cached = _cached_grades(db, wallet, settings.sharp_grade_ttl_hours)
                if cached is not None:
                    grades_by_wallet[wallet] = cached
                elif fresh_fetches < max_new:
                    try:
                        grades_by_wallet[wallet], _ = get_wallet_grades(db, client, wallet, sport_codes)
                    except Exception as exc:
                        logger.debug("Grading wallet %s failed: %s", wallet, exc)
                        grades_by_wallet[wallet] = None
                    fresh_fetches += 1
                else:
                    grades_by_wallet[wallet] = None
            grades = grades_by_wallet[wallet]
            if grades is None:
                continue

            sp = t["_sport"]
            g = grades.get(sp) or grade_bets([])
            tx = str(t.get("transaction_hash") or t.get("timestamp") or "")
            rows.append(
                {
                    "dedup_hash": make_hash("SHARP", tx, wallet, t.get("token_id"), t["_notional"]),
                    "wallet": wallet,
                    "sport": sp,
                    "grade": g["grade"],
                    "n_bets": int(g["n_bets"]),
                    "shrunk_roi": float(g["shrunk_roi"]),
                    "t_stat": float(g["t_stat"]),
                    "condition_id": str(t.get("condition_id") or ""),
                    "event_slug": str(t.get("event_slug") or ""),
                    "title": str(t.get("title") or t.get("slug") or "Unknown Market"),
                    "outcome": str(t.get("outcome") or ""),
                    "side": str(t.get("side") or "").upper(),
                    "price": round(float(t.get("price") or 0), 4),
                    "notional_usd": t["_notional"],
                    "trade_ts": int(t.get("timestamp") or 0),
                }
            )
    finally:
        if own:
            client.close()

    logger.debug("Sharp scan: %d trades, %d fresh wallet grades", len(trades), fresh_fetches)
    return rows


def compute_sharp_consensus(
    db: Database,
    hours: float = 24.0,
    min_wallets: int | None = None,
    min_usd: float | None = None,
    max_opposing_share: float = 0.25,
) -> list[dict[str, Any]]:
    """Markets where >= min_wallets SHARP wallets are net long the same outcome, with little sharp money opposite."""
    min_w = settings.sharp_consensus_min_wallets if min_wallets is None else min_wallets
    min_u = settings.sharp_consensus_min_usd if min_usd is None else min_usd
    since_ts = int((datetime.now(timezone.utc) - timedelta(hours=hours)).timestamp())

    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT wallet, sport, condition_id, title, outcome, side, price, notional_usd, trade_ts
            FROM sports_sharp_trades
            WHERE grade = ? AND trade_ts >= ?
            """,
            (GRADE_SHARP, since_ts),
        ).fetchall()

    # Net each sharp wallet's dollars per (market, outcome): buys add, sells subtract
    net: dict[tuple[str, str, str], float] = {}
    info: dict[tuple[str, str], dict[str, Any]] = {}
    for r in rows:
        key = (r["condition_id"], r["outcome"], r["wallet"])
        signed = r["notional_usd"] if r["side"] == "BUY" else -r["notional_usd"]
        net[key] = net.get(key, 0.0) + signed
        mk = (r["condition_id"], r["outcome"])
        cur = info.setdefault(
            mk, {"sport": r["sport"], "title": r["title"], "last_ts": 0, "px_usd": 0.0, "px_w": 0.0}
        )
        cur["last_ts"] = max(cur["last_ts"], r["trade_ts"])
        if r["side"] == "BUY":
            cur["px_usd"] += r["price"] * r["notional_usd"]
            cur["px_w"] += r["notional_usd"]

    long_by_outcome: dict[tuple[str, str], dict[str, float]] = {}
    for (cid, outcome, wallet), usd in net.items():
        if usd > 0:
            long_by_outcome.setdefault((cid, outcome), {})[wallet] = usd

    signals: list[dict[str, Any]] = []
    for (cid, outcome), wallets in long_by_outcome.items():
        long_usd = sum(wallets.values())
        opposing = {
            w: usd
            for (c2, o2), ws in long_by_outcome.items()
            if c2 == cid and o2 != outcome
            for w, usd in ws.items()
        }
        opp_usd = sum(opposing.values())
        if len(wallets) < min_w or long_usd < min_u or opp_usd > max_opposing_share * long_usd:
            continue
        meta = info[(cid, outcome)]
        signals.append(
            {
                "condition_id": cid,
                "sport": meta["sport"],
                "title": meta["title"],
                "outcome": outcome,
                "sharp_wallets": len(wallets),
                "sharp_usd": round(long_usd, 2),
                "opposing_usd": round(opp_usd, 2),
                "avg_price": round(meta["px_usd"] / meta["px_w"], 4) if meta["px_w"] else 0.0,
                "last_ts": meta["last_ts"],
            }
        )
    return sorted(signals, key=lambda s: (s["sharp_wallets"], s["sharp_usd"]), reverse=True)
