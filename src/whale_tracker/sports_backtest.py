from datetime import datetime, timezone
import logging
from pathlib import Path
import re
import statistics
from typing import Any

import httpx

from whale_tracker.collectors.polymarket import (
    CLOB_BASE,
    GAMMA_BASE,
    _extract_token_ids,
    _parse_json_list,
    taker_fee_per_share,
)
from whale_tracker.config import settings

logger = logging.getLogger(__name__)

GRID_ENTRY_PRICES = (0.25, 0.30, 0.35, 0.40)
GRID_HEDGE_PRICES = (0.35, 0.45, 0.55)
SUPPORTED_SPORTS = ("nba", "tennis", "cricket", "esports")
PMDATA_L2_URL = "https://api.pmdata.dev/v1/polymarket/l2/{year}/{month}/{day}/{slug}.parquet"


def _parse_iso_ts(val: str | None) -> int | None:
    if not val:
        return None
    s = str(val).strip().replace("Z", "+00:00").replace(" ", "T")
    # Normalize short "+00" / "-05" offsets from Gamma closedTime into "+00:00"
    s = re.sub(r"([+-]\d{2})$", r"\1:00", s)
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def _infer_fav_won(market: dict[str, Any], fav_idx: int) -> bool | None:
    prices = _parse_json_list(market.get("outcomePrices"))
    if len(prices) >= 2:
        try:
            p = float(prices[fav_idx])
            if p >= 0.99:
                return True
            if p <= 0.01:
                return False
        except (TypeError, ValueError):
            pass
    return None


def fetch_closed_sports_markets(
    client: httpx.Client,
    sport: str = "nba",
    max_markets: int = 80,
) -> list[dict[str, Any]]:
    """Fetch closed binary sports game markets from Gamma for a tag_slug."""
    tag = sport.lower().strip()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    markets: list[dict[str, Any]] = []
    seen_cids: set[str] = set()

    # Primary: Gamma /events with end_date_max <= now avoids future-dated early-closed props
    try:
        resp = client.get(
            f"{GAMMA_BASE}/events",
            params={
                "closed": "true",
                "tag_slug": tag,
                "end_date_max": now_iso,
                "limit": min(max(max_markets * 2, 40), 100),
                "order": "endDate",
                "ascending": "false",
            },
        )
        resp.raise_for_status()
        for ev in resp.json() or []:
            ev_mkts = ev.get("markets") or []
            moneylines = [m for m in ev_mkts if m.get("sportsMarketType") == "moneyline"]
            pool = moneylines if moneylines else [
                m for m in ev_mkts if m.get("sportsMarketType") not in {"exact_margin", "spreads", "totals"}
            ]
            for m in pool:
                cid = str(m.get("conditionId") or "")
                tids = _extract_token_ids(m)
                if len(tids) == 2 and cid not in seen_cids:
                    seen_cids.add(cid)
                    if not m.get("endDate") and ev.get("endDate"):
                        m["endDate"] = ev["endDate"]
                    markets.append(m)
                    if len(markets) >= max_markets:
                        return markets
    except Exception as exc:
        logger.debug("Gamma /events closed sports fetch failed for %s: %s", tag, exc)

    # Fallback: Gamma /markets directly
    if not markets:
        try:
            resp = client.get(
                f"{GAMMA_BASE}/markets",
                params={
                    "closed": "true",
                    "tag_slug": tag,
                    "end_date_max": now_iso,
                    "limit": min(max_markets, 100),
                    "order": "closedTime",
                    "ascending": "false",
                },
            )
            resp.raise_for_status()
            for m in resp.json() or []:
                cid = str(m.get("conditionId") or "")
                tids = _extract_token_ids(m)
                if len(tids) == 2 and cid not in seen_cids:
                    seen_cids.add(cid)
                    markets.append(m)
                    if len(markets) >= max_markets:
                        break
        except Exception as exc:
            logger.warning("Gamma /markets closed sports fetch failed for %s: %s", tag, exc)

    return markets


def fetch_clob_price_history(
    client: httpx.Client,
    token_id: str,
    end_ts: int,
    lookback_hours: int = 12,
    fidelity: int = 1,
) -> list[dict[str, float]]:
    """Fetch 1-minute historical midpoint bars from Polymarket CLOB /prices-history."""
    start_ts = max(0, end_ts - lookback_hours * 3600)
    resp = client.get(
        f"{CLOB_BASE}/prices-history",
        params={
            "market": token_id,
            "startTs": start_ts,
            "endTs": end_ts,
            "fidelity": fidelity,
        },
    )
    resp.raise_for_status()
    raw = resp.json().get("history") or []
    bars: list[dict[str, float]] = []
    for item in raw:
        try:
            t = int(item["t"])
            p = float(item["p"])
            if 0.0 <= p <= 1.0:
                bars.append({"t": t, "p": p})
        except (KeyError, TypeError, ValueError):
            continue
    bars.sort(key=lambda b: b["t"])
    return bars


def download_pmdata_l2_parquet(
    client: httpx.Client,
    slug: str,
    date_str: str,
    cache_dir: Path | None = None,
    api_key: str | None = None,
) -> Path | None:
    """Download optional PMData L2 Parquet file into data/l2_cache/ when PMDATA_API_KEY is set."""
    key = api_key if api_key is not None else settings.pmdata_api_key
    if not key or not slug or len(date_str) < 10:
        return None
    target_dir = cache_dir or settings.l2_cache_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    out_path = target_dir / f"{slug}.parquet"
    if out_path.exists():
        return out_path

    year, month, day = date_str[:4], date_str[5:7], date_str[8:10]
    url = PMDATA_L2_URL.format(year=year, month=month, day=day, slug=slug)
    try:
        resp = client.get(url, headers={"Authorization": f"Bearer {key}"})
        resp.raise_for_status()
        out_path.write_bytes(resp.content)
        return out_path
    except Exception as exc:
        logger.debug("PMData L2 download skipped for %s: %s", slug, exc)
        return None


def simulate_swing_hedge(
    bars: list[dict[str, float]],
    entry_price: float = 0.35,
    hedge_price: float = 0.45,
    stake_usd: float = 100.0,
    opp_bars: list[dict[str, float]] | None = None,
    fav_won: bool | None = None,
    taker_fee_coeff: float = 0.05,
) -> dict[str, Any]:
    """Simulate a pre-game favorite swing-hedge ('Green-Up') on 1-minute midpoint bars."""
    if len(bars) < 10:
        return {"qualified": False, "triggered": False, "double_touch": False, "maker_pnl": 0.0, "taker_pnl": 0.0}

    prefix_n = max(1, len(bars) // 10)
    pregame_median = statistics.median(b["p"] for b in bars[:prefix_n])
    if not (0.62 <= pregame_median <= 0.85):
        return {
            "qualified": False,
            "pregame_median": round(pregame_median, 4),
            "triggered": False,
            "double_touch": False,
            "maker_pnl": 0.0,
            "taker_pnl": 0.0,
        }

    opp_by_ts = {b["t"]: b["p"] for b in (opp_bars or [])}
    entry_idx: int | None = None
    fill_entry = 0.0

    for idx in range(prefix_n, len(bars)):
        p = bars[idx]["p"]
        if 0.0 < p <= entry_price:
            entry_idx = idx
            fill_entry = p
            break

    if entry_idx is None:
        return {
            "qualified": True,
            "pregame_median": round(pregame_median, 4),
            "triggered": False,
            "double_touch": False,
            "maker_pnl": 0.0,
            "taker_pnl": 0.0,
        }

    shares = stake_usd / fill_entry
    hedged = False
    fill_hedge = 0.0

    for idx in range(entry_idx + 1, len(bars)):
        bar = bars[idx]
        opp_p = opp_by_ts.get(bar["t"], 1.0 - bar["p"])
        if 0.0 < opp_p <= hedge_price:
            hedged = True
            fill_hedge = opp_p
            break

    fee_entry = shares * taker_fee_per_share(fill_entry, taker_fee_coeff)
    if hedged:
        fee_hedge = shares * taker_fee_per_share(fill_hedge, taker_fee_coeff)
        maker_pnl = shares * (1.0 - fill_entry - fill_hedge)
        taker_pnl = maker_pnl - fee_entry - fee_hedge
    else:
        won = fav_won if fav_won is not None else (bars[-1]["p"] >= 0.90)
        payout = shares if won else 0.0
        maker_pnl = payout - shares * fill_entry
        taker_pnl = maker_pnl - fee_entry

    return {
        "qualified": True,
        "pregame_median": round(pregame_median, 4),
        "triggered": True,
        "double_touch": hedged,
        "entry_fill": round(fill_entry, 4),
        "hedge_fill": round(fill_hedge, 4) if hedged else None,
        "maker_pnl": round(maker_pnl, 2),
        "taker_pnl": round(taker_pnl, 2),
    }


def _prepare_market_series(
    client: httpx.Client,
    market: dict[str, Any],
) -> tuple[list[dict[str, float]], list[dict[str, float]] | None, bool | None] | None:
    tids = _extract_token_ids(market)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    end_ts = _parse_iso_ts(market.get("closedTime") or market.get("endDate") or market.get("end_date_iso"))
    if end_ts and end_ts > now_ts:
        end_ts = now_ts
    if len(tids) < 2 or not end_ts:
        return None

    bars_0 = fetch_clob_price_history(client, tids[0], end_ts=end_ts, lookback_hours=12, fidelity=1)
    if len(bars_0) < 10:
        return None

    prefix_n = max(1, len(bars_0) // 10)
    med_0 = statistics.median(b["p"] for b in bars_0[:prefix_n])
    if 0.62 <= med_0 <= 0.85:
        fav_idx, fav_bars = 0, bars_0
        opp_bars = fetch_clob_price_history(client, tids[1], end_ts=end_ts, lookback_hours=12, fidelity=1)
        return fav_bars, opp_bars or None, _infer_fav_won(market, fav_idx)

    if 0.15 <= med_0 <= 0.38:
        fav_idx = 1
        bars_1 = fetch_clob_price_history(client, tids[1], end_ts=end_ts, lookback_hours=12, fidelity=1)
        if len(bars_1) >= 10:
            return bars_1, bars_0, _infer_fav_won(market, fav_idx)

    return None


def run_sports_backtest(
    sport: str = "nba",
    max_markets: int = 80,
    entry_price: float = 0.35,
    hedge_price: float = 0.45,
    grid_search: bool = False,
    stake_usd: float = 100.0,
) -> list[dict[str, Any]]:
    """Run Polymarket sports swing-hedge backtest and return summary run row(s)."""
    sport_norm = sport.lower().strip()
    prepared: list[tuple[list[dict[str, float]], list[dict[str, float]] | None, bool | None]] = []
    markets_scanned = 0

    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        markets = fetch_closed_sports_markets(client, sport=sport_norm, max_markets=max_markets)
        markets_scanned = len(markets)
        for m in markets:
            try:
                series = _prepare_market_series(client, m)
                if series is not None:
                    prepared.append(series)
                if settings.pmdata_api_key and m.get("slug") and m.get("endDate"):
                    download_pmdata_l2_parquet(client, str(m["slug"]), str(m["endDate"]))
            except Exception as exc:
                logger.debug("Skipping sports market %s: %s", m.get("slug", "?"), exc)

    param_grid = (
        [(e, h) for e in GRID_ENTRY_PRICES for h in GRID_HEDGE_PRICES]
        if grid_search
        else [(entry_price, hedge_price)]
    )

    summaries: list[dict[str, Any]] = []
    for e_p, h_p in param_grid:
        triggered = 0
        double_touches = 0
        maker_total = 0.0
        taker_total = 0.0

        for fav_bars, opp_bars, fav_won in prepared:
            res = simulate_swing_hedge(
                fav_bars,
                entry_price=e_p,
                hedge_price=h_p,
                stake_usd=stake_usd,
                opp_bars=opp_bars,
                fav_won=fav_won,
                taker_fee_coeff=0.05,
            )
            if not res["qualified"] or not res["triggered"]:
                continue
            triggered += 1
            if res["double_touch"]:
                double_touches += 1
            maker_total += res["maker_pnl"]
            taker_total += res["taker_pnl"]

        dt_rate = round((double_touches / triggered) * 100.0, 2) if triggered > 0 else 0.0
        summaries.append(
            {
                "sport": sport_norm,
                "markets_scanned": markets_scanned,
                "qualified_favorites": len(prepared),
                "trades_triggered": triggered,
                "double_touch_rate": dt_rate,
                "entry_price": e_p,
                "hedge_price": h_p,
                "maker_pnl": round(maker_total, 2),
                "taker_pnl": round(taker_total, 2),
            }
        )

    return sorted(summaries, key=lambda r: (r["maker_pnl"], r["double_touch_rate"]), reverse=True)


# --- In-game shock mean-reversion ------------------------------------------------------------------

GRID_REVERSION_Z = (2.5, 3.0, 4.0)
GRID_REVERSION_HOLD = (5, 15, 30)
MIN_SIGMA = 0.005  # floor so flat stretches of 1-minute bars don't turn tiny ticks into huge z-scores


def simulate_shock_reversion(
    bars: list[dict[str, float]],
    window_bars: int = 10,
    z_entry: float = 3.0,
    min_move: float = 0.03,
    hold_bars: int = 15,
    revert_frac: float = 0.5,
    stake_usd: float = 100.0,
    price_band: tuple[float, float] = (0.10, 0.90),
    taker_fee_coeff: float = 0.05,
    taker_slippage: float = 0.01,
) -> list[dict[str, Any]]:
    """Fade sudden in-game price shocks on 1-minute bars of one outcome token.

    A shock is a 1-bar move whose z-score against the previous ``window_bars`` moves is >= ``z_entry``
    and whose size is >= ``min_move``. A spike up is faded by holding the other outcome (price 1 - p);
    a drop is faded by holding this outcome. Exit when price reverts ``revert_frac`` of the shock,
    after ``hold_bars`` bars, or at the last bar (settlement). One position at a time.

    Maker P&L fills both legs at the bar price with no fee (an optimistic bound: real resting orders
    may not fill at the spike). Taker P&L pays the category fee and ``taker_slippage`` on each traded
    leg; a settlement exit pays neither.
    """
    trades: list[dict[str, Any]] = []
    if len(bars) < window_bars + 2:
        return trades

    prices = [b["p"] for b in bars]
    deltas = [0.0] + [prices[i] - prices[i - 1] for i in range(1, len(prices))]
    lo, hi = price_band
    i = window_bars + 1

    while i < len(prices):
        d = deltas[i]
        p = prices[i]
        hist = deltas[i - window_bars : i]
        sigma = max(statistics.pstdev(hist), MIN_SIGMA)
        z = (d - statistics.fmean(hist)) / sigma

        if abs(z) < z_entry or abs(d) < min_move or not (lo <= p <= hi):
            i += 1
            continue

        long_token0 = d < 0  # drop -> buy this outcome; spike -> buy the other outcome

        def q(idx: int) -> float:
            return prices[idx] if long_token0 else 1.0 - prices[idx]

        q_entry = q(i)
        if q_entry <= 0.0:
            i += 1
            continue
        target = q_entry + revert_frac * abs(d)

        exit_idx = min(i + hold_bars, len(prices) - 1)
        reason = "timeout" if i + hold_bars <= len(prices) - 1 else "settlement"
        for j in range(i + 1, exit_idx + 1):
            if q(j) >= target:
                exit_idx, reason = j, "revert"
                break
        q_exit = q(exit_idx)

        shares = stake_usd / q_entry
        maker_pnl = shares * (q_exit - q_entry)
        entry_cost = taker_fee_per_share(q_entry, taker_fee_coeff) + taker_slippage
        exit_cost = 0.0 if reason == "settlement" else taker_fee_per_share(q_exit, taker_fee_coeff) + taker_slippage
        taker_pnl = maker_pnl - shares * (entry_cost + exit_cost)

        trades.append(
            {
                "entry_idx": i,
                "exit_idx": exit_idx,
                "direction": "FADE_DROP" if long_token0 else "FADE_SPIKE",
                "shock": round(d, 4),
                "z": round(z, 2),
                "entry": round(q_entry, 4),
                "exit": round(q_exit, 4),
                "exit_reason": reason,
                "maker_pnl": round(maker_pnl, 2),
                "taker_pnl": round(taker_pnl, 2),
            }
        )
        i = exit_idx + 1

    return trades


def _in_game_bars(client: httpx.Client, market: dict[str, Any]) -> list[dict[str, float]] | None:
    """1-minute bars of outcome token 0 from gameStartTime to market close."""
    tids = _extract_token_ids(market)
    start_ts = _parse_iso_ts(market.get("gameStartTime"))
    end_ts = _parse_iso_ts(market.get("closedTime") or market.get("umaEndDate"))
    now_ts = int(datetime.now(timezone.utc).timestamp())
    if len(tids) < 2 or not start_ts or not end_ts:
        return None
    end_ts = min(end_ts, now_ts)
    if end_ts <= start_ts:
        return None
    lookback_hours = int((end_ts - start_ts) // 3600) + 1
    bars = fetch_clob_price_history(client, tids[0], end_ts=end_ts, lookback_hours=lookback_hours, fidelity=1)
    return [b for b in bars if b["t"] >= start_ts] or None


def _summarize_reversion(
    sport: str,
    markets_scanned: int,
    series: list[list[dict[str, float]]],
    z_entry: float,
    window_bars: int,
    hold_bars: int,
    stake_usd: float,
) -> dict[str, Any]:
    trades = [
        t
        for bars in series
        for t in simulate_shock_reversion(
            bars, window_bars=window_bars, z_entry=z_entry, hold_bars=hold_bars, stake_usd=stake_usd
        )
    ]
    taker = [t["taker_pnl"] for t in trades]
    t_stat = 0.0
    if len(taker) >= 2 and statistics.stdev(taker) > 0:
        t_stat = statistics.fmean(taker) / (statistics.stdev(taker) / len(taker) ** 0.5)
    wins = sum(1 for t in trades if t["taker_pnl"] > 0)
    return {
        "sport": sport,
        "markets_scanned": markets_scanned,
        "in_game_markets": len(series),
        "z_entry": z_entry,
        "window_bars": window_bars,
        "hold_bars": hold_bars,
        "trades": len(trades),
        "win_rate": round(100.0 * wins / len(trades), 2) if trades else 0.0,
        "maker_pnl": round(sum(t["maker_pnl"] for t in trades), 2),
        "taker_pnl": round(sum(taker), 2),
        "t_stat": round(t_stat, 3),
        "reverts": sum(1 for t in trades if t["exit_reason"] == "revert"),
    }


def run_reversion_backtest(
    sport: str = "nba",
    max_markets: int = 40,
    z_entry: float = 3.0,
    window_bars: int = 10,
    hold_bars: int = 15,
    grid_search: bool = False,
    stake_usd: float = 100.0,
) -> list[dict[str, Any]]:
    """Backtest fading in-game price shocks on closed Polymarket sports moneylines."""
    sport_norm = sport.lower().strip()
    series: list[list[dict[str, float]]] = []

    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        markets = fetch_closed_sports_markets(client, sport=sport_norm, max_markets=max_markets)
        for m in markets:
            try:
                bars = _in_game_bars(client, m)
                if bars and len(bars) >= window_bars + 5:
                    series.append(bars)
            except Exception as exc:
                logger.debug("Skipping reversion market %s: %s", m.get("slug", "?"), exc)

    grid = (
        [(z, h) for z in GRID_REVERSION_Z for h in GRID_REVERSION_HOLD]
        if grid_search
        else [(z_entry, hold_bars)]
    )
    runs = [
        _summarize_reversion(sport_norm, len(markets), series, z, window_bars, h, stake_usd) for z, h in grid
    ]
    return sorted(runs, key=lambda r: r["taker_pnl"], reverse=True)
