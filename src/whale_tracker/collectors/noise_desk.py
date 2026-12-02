"""Noise Desk (MES1! 5m Opening Range x 14-day Noise Area) live scanner, sanitizer, and backtester.

Bridges `us-whale-tracker`'s free `yfinance` data feed (`MES=F` + `SPY` cross-check) with the exact rules
from `noise-desk.pine`:
- First 5m RTH candle (09:30-09:35 NY) sets directional bias and initial agree stop.
- 14-session rolling sigma per 5m slot forms upper/lower noise bands around open / prior RTH close.
- Half-hour checks (10:00..15:30 ET; 10:00..12:30 on NYSE early closes), max 5 trades/day, flat by 15:55.
- Target 10R, breakeven move at +3R, fee cap (10% agree, 20% momentum override) at 0.75 pt RT cost.
- Persists sanitized 5m bars in SQLite (`market_bars_5m`) beyond Yahoo's 60-day rolling limit.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import gzip
import json
import logging
import math
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from whale_tracker.config import settings
from whale_tracker.db import Database

logger = logging.getLogger(__name__)

NY_TZ = ZoneInfo("America/New_York")
MT = 0.25
POINT_VALUE = 5.0
ROUND_TRIP_FEE_USD = 1.24  # $0.62 per side on 1 MES; 1 tick slippage/side is modeled on fills
COST_PTS = 0.75

VARIANTS: dict[str, dict[str, Any]] = {
    "base": {"vm": 1.0, "use_override": True, "label": "Noise Desk Base (vm=1.0, override)"},
    "agree": {"vm": 1.0, "use_override": False, "label": "Noise Desk Agree-Only (vm=1.0)"},
    "vm15": {"vm": 1.5, "use_override": True, "label": "Noise Desk Wide Band (vm=1.5, override)"},
}


# --- NYSE calendar (2016..2035) ----------------------------------------------------------------------


def _easter_utc(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    el = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * el) // 451
    month = (h + el - 7 * m + 114) // 31
    day = ((h + el - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def _observed(year: int, month: int, day: int) -> date:
    d = date(year, month, day)
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def nyse_calendar(start_year: int = 2016, end_year: int = 2035) -> tuple[set[str], set[str]]:
    """Return (holidays, early_close_days) as YYYY-MM-DD sets in New York time."""
    holidays: set[str] = {"2018-12-05", "2025-01-09"}
    early: set[str] = set()
    for y in range(start_year, end_year + 1):
        if date(y, 1, 1).weekday() != 5:
            holidays.add(_observed(y, 1, 1).isoformat())
        holidays.add(_nth_weekday(y, 1, 0, 3).isoformat())  # MLK Day
        holidays.add(_nth_weekday(y, 2, 0, 3).isoformat())  # Presidents' Day
        holidays.add((_easter_utc(y) - timedelta(days=2)).isoformat())  # Good Friday
        holidays.add(_last_weekday(y, 5, 0).isoformat())  # Memorial Day
        if y >= 2022:
            holidays.add(_observed(y, 6, 19).isoformat())  # Juneteenth
        holidays.add(_observed(y, 7, 4).isoformat())  # Independence Day
        holidays.add(_nth_weekday(y, 9, 0, 1).isoformat())  # Labor Day
        tg = _nth_weekday(y, 11, 3, 4)
        holidays.add(tg.isoformat())  # Thanksgiving
        early.add((tg + timedelta(days=1)).isoformat())  # Day after Thanksgiving
        holidays.add(_observed(y, 12, 25).isoformat())  # Christmas
        j3, j4 = date(y, 7, 3), date(y, 7, 4)
        if 0 <= j3.weekday() <= 3 and j4.weekday() not in (0, 6):
            early.add(j3.isoformat())
        d24 = date(y, 12, 24)
        if 0 <= d24.weekday() <= 3:
            early.add(d24.isoformat())
    return holidays, early


def load_news_days(path: Path | None = None) -> set[str]:
    """Load BLS CPI / Jobs + Fed FOMC release dates if present."""
    p = path or settings.news_days_path
    if not p.exists():
        return set()
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        out: set[str] = set()
        for k in ("cpi", "jobs", "fomc"):
            val = str(raw.get(k) or "")
            out.update(x.strip() for x in val.split(",") if x.strip())
        return out
    except Exception as exc:
        logger.debug("Could not load news days %s: %s", p, exc)
        return set()


# --- yfinance fetcher & cross-asset sanitizer --------------------------------------------------------


def _round_tick(val: float) -> float:
    return round(float(val) * 4.0) / 4.0


def _df_to_rth_bars(
    df: pd.DataFrame | None,
    symbol: str,
    round_to_tick: bool = True,
    holidays: set[str] | None = None,
    now_ms: int | None = None,
    completed_only: bool = True,
) -> list[dict[str, Any]]:
    if df is None or df.empty:
        return []
    work = df
    if isinstance(work.columns, pd.MultiIndex):
        lvl1 = work.columns.get_level_values(1)
        lvl0 = work.columns.get_level_values(0)
        if symbol in lvl1:
            work = work.xs(symbol, axis=1, level=1)
        elif symbol in lvl0:
            work = work.xs(symbol, axis=1, level=0)
    if holidays is None:
        holidays, _ = nyse_calendar()

    out: dict[int, dict[str, Any]] = {}
    for ts, row in work.iterrows():
        try:
            dt = ts.tz_localize(timezone.utc) if ts.tzinfo is None else ts
            ny = dt.astimezone(NY_TZ)
        except Exception:
            continue
        mins = ny.hour * 60 + ny.minute
        day_s = ny.date().isoformat()
        if ny.weekday() > 4 or mins < 570 or mins >= 960 or day_s in holidays:
            continue
        ts_ms = int(dt.timestamp() * 1000)
        if completed_only and now_ms is not None and ts_ms + 300_000 > now_ms:
            continue
        o, h, l, c = (float(row[k]) for k in ("Open", "High", "Low", "Close"))
        v = float(row.get("Volume") or 0.0)
        if any(math.isnan(x) or x <= 0 for x in (o, h, l, c)):
            continue
        if round_to_tick:
            o, h, l, c = _round_tick(o), _round_tick(h), _round_tick(l), _round_tick(c)
        out[ts_ms] = {"t": ts_ms, "o": o, "h": max(h, o, c), "l": min(l, o, c), "c": c, "v": max(0.0, v)}
    return [out[k] for k in sorted(out)]


def sanitize_mes_bars(
    mes_bars: list[dict[str, Any]],
    spy_bars: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Repair single-bar Yahoo Finance futures tick spikes (like 2026-10-30 15:00 +195pt glitch).

    A bar is flagged only when an intraday open or wick jumps anomalously (>0.4% open gap or >0.5% wick)
    while `SPY` at the exact timestamp did not move similarly (or without `SPY`, when the bar's open
    gaps >25 pts from the previous bar's close while its close remains near the previous close).
    """
    if not mes_bars:
        return []
    spy_map = {b["t"]: b for b in (spy_bars or [])}
    out: list[dict[str, Any]] = []
    for i, raw in enumerate(mes_bars):
        b = dict(raw)
        b.setdefault("sanitized", 0)
        if i > 0:
            prev = out[-1]
            d_prev = datetime.fromtimestamp(prev["t"] / 1000.0, NY_TZ).date()
            d_cur = datetime.fromtimestamp(b["t"] / 1000.0, NY_TZ).date()
            if d_prev == d_cur:
                pc = prev["c"]
                open_jump = abs(b["o"] - pc) / pc if pc > 0 else 0.0
                close_jump = abs(b["c"] - pc) / pc if pc > 0 else 0.0
                wick_jump = max(b["h"] - max(b["o"], b["c"]), min(b["o"], b["c"]) - b["l"]) / pc if pc > 0 else 0.0

                spy = spy_map.get(b["t"])
                spy_prev = spy_map.get(prev["t"])
                spy_calm = True
                if spy and spy_prev and spy_prev["c"] > 0:
                    spy_move = abs(spy["o"] - spy_prev["c"]) / spy_prev["c"]
                    spy_rng = (spy["h"] - spy["l"]) / spy["o"] if spy["o"] > 0 else 0.0
                    spy_calm = spy_move < 0.0035 and spy_rng < 0.004

                bad_open = open_jump > 0.004 and close_jump < 0.004 and spy_calm
                bad_wick = wick_jump > 0.005 and close_jump < 0.004 and spy_calm
                if bad_open or bad_wick:
                    if bad_open:
                        b["o"] = _round_tick(pc)
                    b["h"] = _round_tick(max(b["o"], b["c"]))
                    b["l"] = _round_tick(min(b["o"], b["c"]))
                    b["sanitized"] = 1
        out.append(b)
    return out


def fetch_and_store_mes_bars(
    db: Database,
    symbol: str | None = None,
    period: str = "60d",
    now_ms: int | None = None,
) -> dict[str, int]:
    """Fetch RTH 5m bars for `MES=F` + `SPY`, sanitize glitches, and persist in `market_bars_5m`."""
    sym = symbol or settings.noise_desk_symbol
    effective_now = now_ms if now_ms is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
    holidays, _ = nyse_calendar()

    mes_df = yf.download(sym, period=period, interval="5m", progress=False, auto_adjust=True)
    spy_df = yf.download("SPY", period=period, interval="5m", progress=False, auto_adjust=True)

    mes_raw = _df_to_rth_bars(mes_df, sym, round_to_tick=True, holidays=holidays, now_ms=effective_now)
    spy_raw = _df_to_rth_bars(spy_df, "SPY", round_to_tick=False, holidays=holidays, now_ms=effective_now)
    clean = sanitize_mes_bars(mes_raw, spy_raw)

    sanitized_cnt = sum(1 for b in clean if b.get("sanitized"))
    if clean:
        with db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO market_bars_5m (symbol, ts_ms, open, high, low, close, volume, sanitized)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol, ts_ms) DO UPDATE SET
                    open = excluded.open, high = excluded.high, low = excluded.low,
                    close = excluded.close, volume = excluded.volume, sanitized = excluded.sanitized
                """,
                [(sym, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], b["sanitized"]) for b in clean],
            )
    return {"fetched": len(clean), "sanitized": sanitized_cnt}


def load_stored_bars(db: Database, symbol: str | None = None) -> list[dict[str, Any]]:
    sym = symbol or settings.noise_desk_symbol
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT ts_ms, open, high, low, close, volume, sanitized FROM market_bars_5m WHERE symbol = ? ORDER BY ts_ms ASC",
            (sym,),
        ).fetchall()
    return [
        {"t": r["ts_ms"], "o": r["open"], "h": r["high"], "l": r["low"], "c": r["close"], "v": r["volume"], "sanitized": r["sanitized"]}
        for r in rows
    ]


def load_seed_bars(seed_path: Path | None = None) -> list[dict[str, Any]]:
    p = seed_path or settings.es_seed_path
    if not p.exists():
        return []
    opener = gzip.open if p.suffix == ".gz" else open
    with opener(p, "rt", encoding="utf-8") as f:
        return json.load(f)


def build_bar_series(
    db: Database,
    symbol: str | None = None,
    use_seed: bool = True,
    days: int | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Return (bars, dataset_label). Stitches 10y ES seed (< 2026-10-21) with live sanitized MES=F."""
    stored = load_stored_bars(db, symbol=symbol)
    if not use_seed:
        bars = stored
        label = f"yfinance {symbol or settings.noise_desk_symbol}"
    else:
        seed = load_seed_bars()
        if seed and stored:
            # Stitch cleanly at 2026-10-21 so overlapping Sep-Oct uses gap-free 1m-resampled ES seed,
            # while post-Oct-20 uses live yfinance MES=F bars.
            cutoff_ms = int(datetime(2026, 10, 21, 0, 0, tzinfo=NY_TZ).timestamp() * 1000)
            tail = [b for b in stored if b["t"] >= cutoff_ms]
            if tail:
                bars = [b for b in seed if b["t"] < cutoff_ms] + tail
                label = "ES 10y seed + yfinance MES=F"
            else:
                bars = seed
                label = "ES 10y seed"
        elif seed:
            bars = seed
            label = "ES 10y seed"
        else:
            bars = stored
            label = f"yfinance {symbol or settings.noise_desk_symbol}"

    if days is not None and bars:
        last_ts = bars[-1]["t"]
        # Keep 22 extra calendar days (~15 sessions) for 14-day sigma warm-up, then trim trades later if needed
        min_ts = last_ts - (days + 25) * 86_400_000
        bars = [b for b in bars if b["t"] >= min_ts]
    return bars, label


# --- Noise Desk core simulation (exact parity with noise-desk.pine) ---------------------------------


def _hm(mins: int) -> str:
    return f"{mins // 60:02d}:{mins % 60:02d}"


def _fmt_num(x: float | None, decimals: int = 2) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "NaN"
    if decimals == 2:
        return f"{_round_tick(x):.2f}"
    s = f"{x:.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if s == "-0" else s


def simulate_noise_desk(
    bars: list[dict[str, Any]],
    *,
    vm: float = 1.0,
    lookback: int = 14,
    target_r: float = 10.0,
    flat_ticks: int = 1,
    be_r: float = 3.0,
    cost_pts: float = COST_PTS,
    max_cost_share: float = 0.10,
    over_cost: float = 0.20,
    max_trades: int = 5,
    use_override: bool = True,
    skip_news: bool = False,
    news_days: set[str] | None = None,
    holidays: set[str] | None = None,
    early_dates: set[str] | None = None,
    early_hour: int = 13,
    start_bal: float = 10.0,
    risk_frac: float = 0.10,
    start_ts_ms: int = 0,
    symbol: str = "MES=F",
) -> dict[str, Any]:
    """Run exact Noise Desk strategy & broker emulator bar-by-bar."""
    if holidays is None or early_dates is None:
        h_def, e_def = nyse_calendar()
        holidays = holidays if holidays is not None else h_def
        early_dates = early_dates if early_dates is not None else e_def
    news_days = news_days or set()

    # Noise history: lookback x 78 slots
    hist: list[list[float | None]] = [[None] * 78 for _ in range(30)]
    today_slots: list[float | None] = [None] * 78
    row_ptr = 0
    filled = 0
    day_open: float | None = None
    prev_close: float | None = None
    last_rth_close: float | None = None

    vw_pv = 0.0
    vw_v = 0.0

    bias = 0
    or_hi: float | None = None
    or_lo: float | None = None

    risk_log: list[float] = []
    be_exit_log: list[bool] = []
    trades: list[dict[str, Any]] = []

    pos = 0
    open_trade: dict[str, Any] | None = None
    resting_exit: dict[str, Any] | None = None

    trades_today = 0
    be_armed = False
    be_shown = False
    entry_px: float | None = None
    risk_pts: float | None = None
    stop_lvl: float | None = None
    tgt_lvl: float | None = None
    direction = 0
    status = "WAITING FOR 9:35"
    exit_req = ""
    last_note = ""
    closed_seen = 0
    was_rth = False

    bal = start_bal
    counted = 0
    doubles = 0
    bust = False

    latest_panel: dict[str, Any] | None = None
    latest_events: list[dict[str, Any]] = []

    def sigma_at(slot: int) -> float | None:
        if slot < 0:
            return None
        s = 0.0
        n = 0
        for r in range(lookback):
            v = hist[r][slot]
            if v is not None:
                s += v
                n += 1
        return s / n if n > 0 else None

    def close_position(px: float, comment: str, limit: bool, bar_t: int, bar_idx: int) -> None:
        nonlocal pos, open_trade, resting_exit
        assert open_trade is not None
        fp = px if limit else px - open_trade["dir"] * MT
        trades.append({
            **open_trade,
            "exit_price": _round_tick(fp),
            "exit_ts": bar_t,
            "exit_idx": bar_idx,
            "exit_reason": comment,
        })
        pos = 0
        open_trade = None
        resting_exit = None

    def run_resting_bracket(b: dict[str, Any], bar_idx: int) -> None:
        if not pos or resting_exit is None:
            return
        d = pos
        sl = _round_tick(resting_exit["stop"])
        tp = _round_tick(resting_exit["limit"])
        if (b["o"] - sl) * d <= 0:
            close_position(b["o"], resting_exit["cl"], False, b["t"], bar_idx)
            return
        if (b["o"] - tp) * d >= 0:
            close_position(b["o"], resting_exit["cp"], True, b["t"], bar_idx)
            return
        path = (b["h"], b["l"], b["c"]) if (b["h"] - b["o"]) < (b["o"] - b["l"]) else (b["l"], b["h"], b["c"])
        for p in path:
            if (p - sl) * d <= 0:
                close_position(sl, resting_exit["cl"], False, b["t"], bar_idx)
                return
            if (p - tp) * d >= 0:
                close_position(tp, resting_exit["cp"], True, b["t"], bar_idx)
                return

    for bi, b in enumerate(bars):
        run_resting_bracket(b, bi)
        seen_pos = pos
        seen_closed = len(trades)
        mkt_orders: list[dict[str, Any]] = []
        next_exit: dict[str, Any] | None = None
        bar_events: list[dict[str, Any]] = []

        ny_open = datetime.fromtimestamp(b["t"] / 1000.0, NY_TZ)
        ny_close = datetime.fromtimestamp((b["t"] + 300_000) / 1000.0, NY_TZ)
        tod = ny_open.hour * 60 + ny_open.minute
        close_t = tod + 5
        day_str = ny_open.date().isoformat()
        now_hm = ny_close.strftime("%H:%M")
        time_ny_str = ny_close.strftime("%Y-%m-%d %H:%M")

        is_early = day_str in early_dates
        rth_end = early_hour * 60 if is_early else 960
        last_chk = rth_end - 30
        in_rth = (570 <= tod < rth_end) and (day_str not in holidays)
        first = in_rth and tod == 570
        k = (tod - 570) // 5 if in_rth else -1
        is_check = in_rth and (close_t % 30 == 0) and (600 <= close_t <= last_chk)
        bell_bar = in_rth and (close_t >= rth_end - 5)

        if not in_rth:
            next_chk = "10:00" if (tod < 570 and day_str not in holidays) else "10:00 next session"
        elif close_t < 600:
            next_chk = "10:00"
        elif close_t >= last_chk:
            next_chk = "done for today"
        else:
            next_chk = _hm(((close_t // 30) + 1) * 30)

        news_day = day_str in news_days

        if first:
            if today_slots[0] is not None:
                hist[row_ptr] = list(today_slots)
                row_ptr = (row_ptr + 1) % lookback
                filled = min(filled + 1, lookback)
            today_slots = [None] * 78
            day_open = b["o"]
            prev_close = last_rth_close

            # Reset daily session VWAP and first candle
            vw_pv = 0.0
            vw_v = 0.0
            diff = b["c"] - b["o"]
            bias = 1 if diff > flat_ticks * MT else (-1 if -diff > flat_ticks * MT else 0)
            or_hi = b["h"]
            or_lo = b["l"]
            trades_today = 0
            last_note = f"OVERNIGHT {last_note}" if last_note.startswith("CLOSED LATE") else ""
            status = "FIRST CANDLE"

        if in_rth and day_open is not None and 0 <= k < 78:
            today_slots[k] = abs(b["c"] / day_open - 1.0)
        if in_rth:
            last_rth_close = b["c"]

        vol_bar = b["v"] if b["v"] > 0 else 1.0
        hlc3 = (b["h"] + b["l"] + b["c"]) / 3.0
        vw_pv += hlc3 * vol_bar
        vw_v += vol_bar
        vwap_v = vw_pv / vw_v if vw_v > 0 else b["c"]

        warm = filled >= lookback
        sigma = sigma_at(k) if in_rth else None
        ref_hi = day_open if prev_close is None else max(day_open, prev_close) if day_open is not None else None
        ref_lo = day_open if prev_close is None else min(day_open, prev_close) if day_open is not None else None
        upper = ref_hi * (1.0 + vm * sigma) if (in_rth and sigma is not None and ref_hi is not None) else None
        lower = ref_lo * (1.0 - vm * sigma) if (in_rth and sigma is not None and ref_lo is not None) else None

        flat = seen_pos == 0
        fill_stat = ""
        fill_line = ""
        phone = ""

        # Trades closed since previous bar
        if seen_closed > closed_seen:
            for i in range(closed_seen, seen_closed):
                be_exit_log.append(be_armed)
                if exit_req == "":
                    tr = trades[i]
                    fill_stat = "TARGET HIT" if "TARGET" in tr["exit_reason"] else ("STOPPED AT BREAKEVEN" if be_armed else "STOPPED OUT")
                    fill_r = (tr["exit_price"] - tr["entry_price"]) * direction / risk_pts if risk_pts else 0.0
                    status = fill_stat
                    last_note = f"{fill_stat} {now_hm}"
                    fill_line = f"TRADE CLOSED {symbol} {fill_stat} {_fmt_num(fill_r)}R"
                    bar_events.append({
                        "kind": "EXIT_TARGET" if fill_stat == "TARGET HIT" else ("EXIT_BREAKEVEN" if be_armed else "EXIT_STOP"),
                        "side": "LONG" if direction == 1 else "SHORT",
                        "line": fill_line,
                        "time_ny": time_ny_str,
                        "ts_ms": b["t"] + 300_000,
                    })
            closed_seen = seen_closed
            exit_req = ""

        if flat and (is_check or first):
            direction = 0
            entry_px = None
            risk_pts = None
            stop_lvl = None
            tgt_lvl = None
            be_armed = False

        # Half-hour checks: entries
        entered = False
        if is_check and flat:
            if trades_today >= max_trades:
                status = "MAX TRADES - DONE"
            elif not warm:
                status = f"WARMING UP {filled}/{lookback}"
            elif news_day and skip_news:
                status = "NEWS DAY - NO TRADE"
            elif bias == 0 and not use_override:
                status = "FLAT FIRST CANDLE - NO TRADE"
            elif upper is not None and lower is not None:
                broke_up = b["c"] > upper
                broke_dn = b["c"] < lower
                agree_l = bias == 1 and broke_up
                agree_s = bias == -1 and broke_dn
                over_l = use_override and broke_up and not agree_l
                over_s = use_override and broke_dn and not agree_s
                if agree_l or agree_s or over_l or over_s:
                    d = 1 if (agree_l or over_l) else -1
                    is_ov = over_l or over_s
                    e_px = b["c"]
                    s_px = (min(upper, vwap_v) if d == 1 else max(lower, vwap_v)) if is_ov else (or_lo if d == 1 else or_hi)
                    assert s_px is not None
                    r_pts = abs(e_px - s_px)
                    fee_cap = over_cost if is_ov else max_cost_share
                    if r_pts <= 0 or (d == 1 and s_px >= e_px) or (d == -1 and s_px <= e_px):
                        status = "STOP ON WRONG SIDE - NO TRADE"
                    elif cost_pts / r_pts > fee_cap:
                        status = f"FEES {round(cost_pts / r_pts * 100)}% OF 1R - SKIP"
                    else:
                        direction = d
                        entry_px = e_px
                        risk_pts = r_pts
                        stop_lvl = s_px
                        tgt_lvl = e_px + d * target_r * r_pts
                        be_armed = False
                        trades_today += 1
                        status = f"{'MOMENTUM ' if is_ov else ''}{'LONG' if d == 1 else 'SHORT'} SIGNAL @ {now_hm}"
                        entered = True
                        risk_log.append(r_pts)
                        comment = ("MOMENTUM " if is_ov else "") + ("LONG" if d == 1 else "SHORT")
                        mkt_orders.append({
                            "kind": "entry",
                            "dir": d,
                            "comment": comment,
                            "is_override": is_ov,
                            "risk_pts": r_pts,
                            "stop": s_px,
                            "target": tgt_lvl,
                            "fee_pct": round(cost_pts / r_pts * 100.0, 2),
                            "news_day": news_day,
                            "trade_date": day_str,
                        })
                        next_exit = {"stop": stop_lvl, "limit": tgt_lvl, "cl": "STOP", "cp": "TARGET 10R"}
                elif broke_up or broke_dn:
                    status = "PAPERS DISAGREE - NO TRADE"
                else:
                    status = "INSIDE NOISE - WAIT"

            if last_note != "":
                status = f"{status} | LAST {last_note}"
                if entered:
                    last_note = ""

            if entered:
                side_w = "BUY NOW" if direction == 1 else "SELL NOW"
                phone = (
                    f"{side_w} {symbol} stop {_fmt_num(stop_lvl)} target {_fmt_num(tgt_lvl)} "
                    f"risk {_fmt_num(risk_pts)} pts ${_fmt_num((risk_pts or 0) * POINT_VALUE)}/contract ({now_hm} check)"
                )
                bar_events.append({
                    "kind": "SIGNAL",
                    "side": "LONG" if direction == 1 else "SHORT",
                    "line": phone,
                    "time_ny": time_ny_str,
                    "ts_ms": b["t"] + 300_000,
                })

        # Managing an open trade (positions from start of bar)
        in_pos = seen_pos != 0
        if in_pos and entry_px is not None and risk_pts is not None:
            side_lbl = "LONG" if direction == 1 else "SHORT"
            hit_be = (not be_armed) and (
                (direction == 1 and b["h"] >= entry_px + be_r * risk_pts)
                or (direction == -1 and b["l"] <= entry_px - be_r * risk_pts)
            )
            trail = (max(upper, vwap_v) if direction == 1 else min(lower, vwap_v)) if (upper is not None and lower is not None) else None
            assert open_trade is not None
            if not in_rth or first:
                exit_req = "CLOSED LATE - MISSED BELL"
                mkt_orders.append({"kind": "close", "comment": "LATE"})
            elif is_check and trail is not None and ((direction == 1 and b["c"] < trail) or (direction == -1 and b["c"] > trail)) and bi > open_trade["entry_idx"]:
                exit_req = "NOISE EXIT"
                mkt_orders.append({"kind": "close", "comment": "NOISE EXIT"})
            elif bell_bar:
                exit_req = "CLOSED AT BELL"
                mkt_orders.append({"kind": "close", "comment": "BELL"})
            elif hit_be and (b["c"] - entry_px) * direction <= 0:
                exit_req = "STOPPED AT BREAKEVEN"
                be_armed = True
                mkt_orders.append({"kind": "close", "comment": "STOP"})

            if exit_req != "":
                status = exit_req
                last_note = f"{exit_req} {now_hm}"
                phone = f"CLOSE NOW {side_lbl} {symbol} {exit_req}"
                bar_events.append({
                    "kind": "EXIT",
                    "side": side_lbl,
                    "line": phone,
                    "time_ny": time_ny_str,
                    "ts_ms": b["t"] + 300_000,
                })
            elif hit_be:
                be_armed = True
                be_shown = is_check
                stop_lvl = entry_px
                status = "BREAKEVEN ARMED"
                phone = f"MOVE STOP TO {_fmt_num(entry_px)} {side_lbl} {symbol}"
                bar_events.append({
                    "kind": "BREAKEVEN",
                    "side": side_lbl,
                    "line": phone,
                    "time_ny": time_ny_str,
                    "ts_ms": b["t"] + 300_000,
                })
            elif is_check:
                if status == "BREAKEVEN ARMED" and not be_shown:
                    be_shown = True
                else:
                    status = "IN TRADE - HOLD"
                open_r_val = (b["c"] - entry_px) * direction / risk_pts
                phone = f"HOLD {side_lbl} {symbol} {_fmt_num(open_r_val)}R stop {_fmt_num(stop_lvl)}"

        if was_rth and not in_rth and flat and fill_stat == "":
            status = "SESSION CLOSED"
        was_rth = in_rth

        # Keep resting exit active on open position
        if pos > 0 or pos < 0:
            next_exit = {"stop": stop_lvl, "limit": tgt_lvl, "cl": "STOP", "cp": "TARGET 10R"}

        # Process orders created on close
        for m in mkt_orders:
            if m["kind"] == "entry" and pos == 0:
                d = m["dir"]
                fp = _round_tick(b["c"] + d * MT)
                pos = d
                open_trade = {
                    "trade_key": f"{b['t']}:{d}",
                    "trade_date": m["trade_date"],
                    "dir": d,
                    "side": "LONG" if d == 1 else "SHORT",
                    "comment": m["comment"],
                    "is_override": m["is_override"],
                    "entry_ts": b["t"],
                    "entry_idx": bi,
                    "entry_price": fp,
                    "stop_price": _round_tick(m["stop"]),
                    "target_price": _round_tick(m["target"]),
                    "risk_pts": m["risk_pts"],
                    "fee_pct": m["fee_pct"],
                    "news_day": m["news_day"],
                }
            elif m["kind"] == "close" and pos != 0:
                close_position(b["c"], m["comment"], False, b["t"], bi)

        if pos != 0 and next_exit is not None:
            resting_exit = next_exit

        # Update $10 challenge ledger on newly closed trades
        if len(trades) > counted:
            for i in range(counted, len(trades)):
                tr = trades[i]
                if tr["entry_ts"] >= start_ts_ms and not bust and i < len(risk_log):
                    pts = (tr["exit_price"] - tr["entry_price"]) * tr["dir"]
                    r_net = (pts - cost_pts) / risk_log[i]
                    bal = bal * (1.0 + risk_frac * r_net)
                    is_be = be_exit_log[i] if i < len(be_exit_log) else False
                    be_scratch = is_be and pts >= -2.0 * MT - 1e-6
                    if r_net < 0 and pts < 0 and not be_scratch:
                        bust = True
                    while bal >= start_bal * (2.0 ** (doubles + 1)):
                        doubles += 1
            counted = len(trades)

        if phone == "" and fill_line != "":
            phone = fill_line
        elif fill_line != "" and not entered:
            phone = f"{fill_line} {phone}"

        # Snapshot panel on last bar
        if bi == len(bars) - 1:
            holding = (seen_pos != 0) and exit_req == ""
            closing = direction != 0 and (status.startswith("NOISE EXIT") or status.startswith("CLOSED "))
            if closing:
                ticket_str = f"CLOSE {'LONG' if direction == 1 else 'SHORT'}  entry {_fmt_num(entry_px)}"
            elif (holding or "SIGNAL" in status) and entry_px is not None:
                ticket_str = f"{'BUY' if direction == 1 else 'SELL'} {_fmt_num(entry_px)}  stop {_fmt_num(stop_lvl)}  tgt {_fmt_num(tgt_lvl)}"
            else:
                ticket_str = "-"
            risk_str = "-" if risk_pts is None else f"{_fmt_num(risk_pts)} pts  fees {round(cost_pts / risk_pts * 100)}% of 1R"
            open_r_str = "-"
            if holding and entry_px is not None and risk_pts:
                open_r_str = f"{_fmt_num((b['c'] - entry_px) * direction / risk_pts)}R{'  BE armed' if be_armed else ''}"
            latest_panel = {
                "symbol": symbol,
                "time_ny": time_ny_str,
                "bias": "LONG" if bias == 1 else ("SHORT" if bias == -1 else "FLAT"),
                "or_high": _round_tick(or_hi) if or_hi is not None else None,
                "or_low": _round_tick(or_lo) if or_lo is not None else None,
                "sigma_pct": round(sigma * 100.0, 3) if sigma is not None else None,
                "upper": _round_tick(upper) if upper is not None else None,
                "lower": _round_tick(lower) if lower is not None else None,
                "vwap": _round_tick(vwap_v) if in_rth else None,
                "price": b["c"],
                "next_check": f"{next_chk}{'  early close ' + _hm(rth_end) if (is_early and in_rth) else ''}",
                "news_day": 1 if news_day else 0,
                "status": status,
                "ticket": ticket_str,
                "risk_fees": risk_str,
                "open_r": open_r_str,
                "challenge": f"${_fmt_num(bal)}  doubles {doubles}{'  OVER' if bust else ''}",
                "alert_line": phone or None,
            }
            latest_events = bar_events

    # Annotate trades with R-multiple, dollar PnL, and whether BE was armed
    enriched_trades: list[dict[str, Any]] = []
    for i, tr in enumerate(trades):
        pts = (tr["exit_price"] - tr["entry_price"]) * tr["dir"]
        risk = risk_log[i] if i < len(risk_log) else tr["risk_pts"]
        r_net = (pts - ROUND_TRIP_FEE_USD / POINT_VALUE) / risk
        pnl_usd = round(pts * POINT_VALUE - ROUND_TRIP_FEE_USD, 2)
        is_be = be_exit_log[i] if i < len(be_exit_log) else False
        enriched_trades.append({
            **tr,
            "be_armed": 1 if is_be else 0,
            "status": "CLOSED",
            "r_net": round(r_net, 3),
            "pnl_usd": pnl_usd,
        })

    if open_trade is not None:
        enriched_trades.append({
            **open_trade,
            "be_armed": 1 if be_armed else 0,
            "status": "OPEN",
            "exit_ts": None,
            "exit_price": None,
            "exit_reason": None,
            "r_net": None,
            "pnl_usd": None,
        })

    return {
        "trades": enriched_trades,
        "panel": latest_panel,
        "latest_events": latest_events,
        "challenge": {"balance": round(bal, 2), "doubles": doubles, "over": bust},
    }


# --- backtest metrics & persistence ------------------------------------------------------------------


def compute_backtest_metrics(
    closed_trades: list[dict[str, Any]],
    total_days: int = 0,
    start_date: str = "",
    end_date: str = "",
) -> dict[str, Any]:
    """Compute portfolio & $10 challenge stats matching backtest/run.js (with exact BE-scratch handling)."""
    closed = [t for t in closed_trades if t.get("status") == "CLOSED"]
    n = len(closed)
    if not n:
        return {
            "start_date": start_date, "end_date": end_date, "days": total_days, "trades": 0,
            "win_rate": None, "net_r": 0.0, "avg_r": None, "profit_factor": None,
            "max_dd_r": 0.0, "pnl_usd": 0.0, "max_dd_usd": 0.0, "target_10r_hits": 0,
            "challenge_starts": 0, "challenge_zero_doubles": 0, "challenge_one_plus": 0,
            "yearly": {}, "exits": {},
        }

    cum_r = peak_r = dd_r = 0.0
    cum_u = peak_u = dd_u = 0.0
    wins = 0
    gw = gl = 0.0
    exits: dict[str, int] = {}
    yearly: dict[str, dict[str, Any]] = {}

    for t in closed:
        r = float(t["r_net"])
        u = float(t["pnl_usd"])
        cum_r += r
        peak_r = max(peak_r, cum_r)
        dd_r = max(dd_r, peak_r - cum_r)
        cum_u += u
        peak_u = max(peak_u, cum_u)
        dd_u = max(dd_u, peak_u - cum_u)
        if r > 0:
            wins += 1
            gw += r
        else:
            gl -= r
        ex_k = str(t.get("exit_reason") or "OTHER")
        exits[ex_k] = exits.get(ex_k, 0) + 1
        yr = str(t["trade_date"])[:4]
        ys = yearly.setdefault(yr, {"trades": 0, "wins": 0, "net_r": 0.0, "pnl_usd": 0.0})
        ys["trades"] += 1
        ys["wins"] += 1 if r > 0 else 0
        ys["net_r"] = round(ys["net_r"] + r, 2)
        ys["pnl_usd"] = round(ys["pnl_usd"] + u, 2)

    # $10 challenge simulation starting on every unique trade day
    starts: list[str] = []
    first_idx_by_day: dict[str, int] = {}
    for idx, t in enumerate(closed):
        d = str(t["trade_date"])
        if d not in first_idx_by_day:
            first_idx_by_day[d] = idx
            starts.append(d)

    zero_dbl = one_plus = ten_dbl = 0
    for d0 in starts:
        bal = 10.0
        dbl = 0
        for t in closed[first_idx_by_day[d0] :]:
            r_net = float(t["r_net"])
            pts = (float(t["exit_price"]) - float(t["entry_price"])) * int(t["dir"])
            bal *= 1.0 + 0.10 * r_net
            while bal >= 10.0 * (2.0 ** (dbl + 1)):
                dbl += 1
            be_scratch = bool(t.get("be_armed")) and pts >= -2.0 * MT - 1e-6
            if r_net < 0 and pts < 0 and not be_scratch:
                break
        if dbl == 0:
            zero_dbl += 1
        else:
            one_plus += 1
        if dbl >= 10:
            ten_dbl += 1

    return {
        "start_date": start_date or str(closed[0]["trade_date"]),
        "end_date": end_date or str(closed[-1]["trade_date"]),
        "days": total_days,
        "trades": n,
        "win_rate": round(100.0 * wins / n, 1),
        "net_r": round(cum_r, 2),
        "avg_r": round(cum_r / n, 3),
        "profit_factor": round(gw / gl, 2) if gl > 0 else None,
        "max_dd_r": round(dd_r, 1),
        "pnl_usd": round(cum_u, 2),
        "max_dd_usd": round(dd_u, 2),
        "target_10r_hits": exits.get("TARGET 10R", 0),
        "challenge_starts": len(starts),
        "challenge_zero_doubles": zero_dbl,
        "challenge_one_plus": one_plus,
        "challenge_ten_doubles": ten_dbl,
        "yearly": yearly,
        "exits": exits,
    }


def store_noise_desk_trades(db: Database, variant: str, symbol: str, trades: list[dict[str, Any]]) -> int:
    """Upsert paper/mock trades for a Noise Desk variant into SQLite."""
    if not trades:
        return 0
    rows = [
        {
            "variant": variant,
            "trade_key": t["trade_key"],
            "symbol": symbol,
            "trade_date": t["trade_date"],
            "side": t["side"],
            "is_override": 1 if t["is_override"] else 0,
            "entry_ts": int(t["entry_ts"] // 1000),
            "entry_price": t["entry_price"],
            "stop_price": t["stop_price"],
            "target_price": t["target_price"],
            "risk_pts": round(float(t["risk_pts"]), 2),
            "fee_pct": float(t["fee_pct"]),
            "be_armed": int(t["be_armed"]),
            "status": t["status"],
            "exit_ts": int(t["exit_ts"] // 1000) if t.get("exit_ts") else None,
            "exit_price": t.get("exit_price"),
            "exit_reason": t.get("exit_reason"),
            "r_net": t.get("r_net"),
            "pnl_usd": t.get("pnl_usd"),
            "news_day": 1 if t.get("news_day") else 0,
            "detail": json.dumps({"comment": t.get("comment")}),
        }
        for t in trades
    ]
    with db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO noise_desk_trades (
                variant, trade_key, symbol, trade_date, side, is_override, entry_ts, entry_price,
                stop_price, target_price, risk_pts, fee_pct, be_armed, status, exit_ts, exit_price,
                exit_reason, r_net, pnl_usd, news_day, detail, updated_at
            ) VALUES (
                :variant, :trade_key, :symbol, :trade_date, :side, :is_override, :entry_ts, :entry_price,
                :stop_price, :target_price, :risk_pts, :fee_pct, :be_armed, :status, :exit_ts, :exit_price,
                :exit_reason, :r_net, :pnl_usd, :news_day, :detail, datetime('now')
            )
            ON CONFLICT(variant, trade_key) DO UPDATE SET
                be_armed = excluded.be_armed, status = excluded.status, exit_ts = excluded.exit_ts,
                exit_price = excluded.exit_price, exit_reason = excluded.exit_reason,
                r_net = excluded.r_net, pnl_usd = excluded.pnl_usd, updated_at = datetime('now')
            """,
            rows,
        )
    return len(rows)


def store_noise_desk_snapshot(db: Database, variant: str, panel: dict[str, Any]) -> None:
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO noise_desk_snapshots (
                variant, symbol, time_ny, bias, or_high, or_low, sigma_pct, upper, lower, vwap,
                price, next_check, news_day, status, ticket, risk_fees, open_r, challenge, alert_line, updated_at
            ) VALUES (
                :variant, :symbol, :time_ny, :bias, :or_high, :or_low, :sigma_pct, :upper, :lower, :vwap,
                :price, :next_check, :news_day, :status, :ticket, :risk_fees, :open_r, :challenge, :alert_line, datetime('now')
            )
            ON CONFLICT(variant) DO UPDATE SET
                symbol = excluded.symbol, time_ny = excluded.time_ny, bias = excluded.bias,
                or_high = excluded.or_high, or_low = excluded.or_low, sigma_pct = excluded.sigma_pct,
                upper = excluded.upper, lower = excluded.lower, vwap = excluded.vwap, price = excluded.price,
                next_check = excluded.next_check, news_day = excluded.news_day, status = excluded.status,
                ticket = excluded.ticket, risk_fees = excluded.risk_fees, open_r = excluded.open_r,
                challenge = excluded.challenge, alert_line = excluded.alert_line, updated_at = datetime('now')
            """,
            {"variant": variant, **panel},
        )


def backtest_noise_desk(
    db: Database,
    days: int | None = None,
    variant: str = "all",
    use_seed: bool = True,
    fetch: bool = True,
    symbol: str | None = None,
) -> list[dict[str, Any]]:
    """Backtest Noise Desk across real historical + live yfinance data and store summaries + trades."""
    sym = symbol or settings.noise_desk_symbol
    if fetch:
        try:
            fetch_and_store_mes_bars(db, symbol=sym, period="60d")
        except Exception as exc:
            logger.warning("yfinance MES=F fetch failed during backtest (using cached/seed): %s", exc)

    bars, dataset = build_bar_series(db, symbol=sym, use_seed=use_seed, days=days)
    if not bars:
        return []

    news_days = load_news_days()
    all_days = sorted({datetime.fromtimestamp(b["t"] / 1000.0, NY_TZ).date().isoformat() for b in bars})
    trim_start_ms = 0
    if days is not None and len(all_days) > 0:
        cutoff_day = (datetime.fromtimestamp(bars[-1]["t"] / 1000.0, NY_TZ) - timedelta(days=days)).date().isoformat()
        trim_start_ms = int(datetime.fromisoformat(cutoff_day).replace(tzinfo=NY_TZ).timestamp() * 1000)
        eval_days = [d for d in all_days if d >= cutoff_day]
    else:
        eval_days = all_days

    selected = list(VARIANTS) if variant == "all" else [variant]
    results: list[dict[str, Any]] = []
    for var_name in selected:
        cfg = VARIANTS[var_name]
        sim = simulate_noise_desk(
            bars,
            vm=cfg["vm"],
            use_override=cfg["use_override"],
            news_days=news_days,
            symbol=sym,
        )
        trades = [t for t in sim["trades"] if t["entry_ts"] >= trim_start_ms]
        metrics = compute_backtest_metrics(
            trades,
            total_days=len(eval_days),
            start_date=eval_days[0] if eval_days else "",
            end_date=eval_days[-1] if eval_days else "",
        )
        row = {"variant": var_name, "dataset": dataset, **metrics}
        results.append(row)

        with db.connect() as conn:
            conn.execute(
                """
                INSERT INTO noise_desk_backtest_runs (
                    variant, dataset, start_date, end_date, days, trades, win_rate, net_r, avg_r,
                    profit_factor, max_dd_r, pnl_usd, max_dd_usd, target_10r_hits,
                    challenge_starts, challenge_zero_doubles, challenge_one_plus, summary
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    var_name, dataset, metrics["start_date"], metrics["end_date"], metrics["days"],
                    metrics["trades"], metrics["win_rate"], metrics["net_r"], metrics["avg_r"],
                    metrics["profit_factor"], metrics["max_dd_r"], metrics["pnl_usd"], metrics["max_dd_usd"],
                    metrics["target_10r_hits"], metrics["challenge_starts"], metrics["challenge_zero_doubles"],
                    metrics["challenge_one_plus"], json.dumps(metrics, sort_keys=True),
                ),
            )
    return results


def scan_noise_desk(
    db: Database,
    fetch: bool = True,
    symbol: str | None = None,
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Fetch fresh 5m bars, update live Noise Desk mock paper trades + snapshots, and return fresh alerts."""
    sym = symbol or settings.noise_desk_symbol
    now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    now_ms = int(now_dt.timestamp() * 1000)

    fetch_stats = {"fetched": 0, "sanitized": 0}
    if fetch:
        stored_before = load_stored_bars(db, symbol=sym)
        period = "60d" if len(stored_before) < 25 * 78 else "5d"
        fetch_stats = fetch_and_store_mes_bars(db, symbol=sym, period=period, now_ms=now_ms)

    # Use last 45 calendar days for warm-up + recent live paper ledger (fast ~20ms)
    bars, dataset = build_bar_series(db, symbol=sym, use_seed=True, days=45)
    if not bars:
        return [], {"bars": 0, **fetch_stats, "dataset": dataset, "snapshots": {}}

    news_days = load_news_days()
    ny_today = now_dt.astimezone(NY_TZ).date().isoformat()
    snapshots: dict[str, Any] = {}
    alerts: list[dict[str, Any]] = []
    stored_trades = 0

    from whale_tracker.paper import effective_paper_reset_ts

    reset_ms = effective_paper_reset_ts(db) * 1000

    for var_name, cfg in VARIANTS.items():
        sim = simulate_noise_desk(
            bars,
            vm=cfg["vm"],
            use_override=cfg["use_override"],
            news_days=news_days,
            symbol=sym,
        )
        trades_to_store = [t for t in sim["trades"] if not reset_ms or int(t["entry_ts"]) >= reset_ms]
        stored_trades += store_noise_desk_trades(db, var_name, sym, trades_to_store)
        if sim["panel"]:
            store_noise_desk_snapshot(db, var_name, sim["panel"])
            snapshots[var_name] = sim["panel"]
        if var_name == "base":
            for evt in sim["latest_events"]:
                age_min = (now_ms - evt["ts_ms"]) / 60_000.0
                if evt["time_ny"].startswith(ny_today) and 0 <= age_min <= 40:
                    alerts.append({**evt, "variant": var_name, "panel": sim["panel"]})

    return alerts, {
        "bars": len(bars),
        "trades_synced": stored_trades,
        "dataset": dataset,
        **fetch_stats,
        "snapshots": snapshots,
    }
