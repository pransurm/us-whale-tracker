import logging
import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
import yfinance as yf

from whale_tracker.config import settings
from whale_tracker.db import make_hash

logger = logging.getLogger(__name__)
NY_TZ = ZoneInfo("America/New_York")


def _intraday_session_fraction(trade_date: str, now: datetime | None = None) -> float:
    """Elapsed RTH fraction (min 15/390) when scanning today's active NY session; 1.0 otherwise."""
    ny_now = (now or datetime.now(NY_TZ)).astimezone(NY_TZ)
    if ny_now.date().isoformat() != trade_date or ny_now.weekday() > 4:
        return 1.0
    mins = ny_now.hour * 60 + ny_now.minute
    if 570 <= mins < 960:
        return max((mins - 570) / 390.0, 15.0 / 390.0)
    return 1.0


def scan_volume_anomalies(tickers: list[str], now: datetime | None = None) -> list[dict[str, Any]]:
    """Stage 1: Batch-download 1mo daily OHLCV and flag RVOL spikes (time-of-day normalized intraday)."""
    if not tickers:
        return []

    data = yf.download(
        tickers=tickers,
        period="1mo",
        interval="1d",
        group_by="ticker",
        threads=True,
        progress=False,
        auto_adjust=True,
    )
    if data is None or data.empty:
        return []

    rows: list[dict[str, Any]] = []
    is_multi = isinstance(data.columns, pd.MultiIndex)

    for sym in tickers:
        try:
            if is_multi:
                if sym not in data.columns.get_level_values(0):
                    continue
                df = data[sym]
            else:
                df = data

            df = df.dropna(subset=["Close", "Volume"])
            if len(df) < 10:
                continue

            latest = df.iloc[-1]
            prev = df.iloc[-2]
            avg_vol = float(df["Volume"].iloc[:-1].tail(20).mean())
            if avg_vol <= 0:
                continue

            vol = int(latest["Volume"])
            trade_date = str(df.index[-1].date())
            expected_vol = avg_vol * _intraday_session_fraction(trade_date, now=now)
            rvol = round(vol / expected_vol, 2)
            if rvol < settings.rvol_threshold:
                continue

            close = round(float(latest["Close"]), 2)
            prev_close = float(prev["Close"])
            pct_chg = round(((close - prev_close) / prev_close) * 100, 2) if prev_close > 0 else 0.0

            rows.append(
                {
                    "dedup_hash": make_hash(sym, trade_date, "RVOL"),
                    "ticker": sym,
                    "trade_date": trade_date,
                    "close_price": close,
                    "pct_change": pct_chg,
                    "volume": vol,
                    "avg_vol_20d": round(avg_vol, 0),
                    "rvol": rvol,
                }
            )
        except Exception as exc:
            logger.debug("Stage 1 error on %s: %s", sym, exc)

    return rows


def scan_options_uoa(candidate_tickers: list[str], max_expiries: int = 4) -> list[dict[str, Any]]:
    """Stage 2: Pull options chains only for candidate tickers and flag whale Vol/OI spikes."""
    today_str = date.today().isoformat()
    rows: list[dict[str, Any]] = []

    for sym in candidate_tickers[: settings.max_stage2_tickers]:
        try:
            tk = yf.Ticker(sym)
            expiries = list(tk.options or [])[:max_expiries]
            for exp in expiries:
                chain = tk.option_chain(exp)
                for opt_type, df in (("CALL", chain.calls), ("PUT", chain.puts)):
                    if df is None or df.empty:
                        continue
                    work = df.copy()
                    work["volume"] = pd.to_numeric(work["volume"], errors="coerce").fillna(0)
                    work["openInterest"] = pd.to_numeric(work["openInterest"], errors="coerce").fillna(0)
                    work["mid"] = (
                        pd.to_numeric(work["bid"], errors="coerce").fillna(0)
                        + pd.to_numeric(work["ask"], errors="coerce").fillna(0)
                    ) / 2.0
                    work["mid"] = work["mid"].where(
                        work["mid"] > 0, pd.to_numeric(work["lastPrice"], errors="coerce").fillna(0)
                    )
                    work["vol_oi"] = work["volume"] / work["openInterest"].clip(lower=1)
                    work["est_prem"] = work["volume"] * work["mid"] * 100.0

                    hits = work[
                        (work["volume"] >= settings.uoa_min_volume)
                        & (work["vol_oi"] >= settings.uoa_min_vol_oi)
                        & (work["est_prem"] >= settings.uoa_min_premium_usd)
                    ]

                    for _, r in hits.iterrows():
                        contract = str(r["contractSymbol"])
                        rows.append(
                            {
                                "dedup_hash": make_hash(today_str, contract),
                                "ticker": sym,
                                "scan_date": today_str,
                                "contract_symbol": contract,
                                "option_type": opt_type,
                                "expiry": exp,
                                "strike": float(r["strike"]),
                                "volume": int(r["volume"]),
                                "open_interest": int(r["openInterest"]),
                                "vol_oi_ratio": round(float(r["vol_oi"]), 2),
                                "est_premium_usd": round(float(r["est_prem"]), 2),
                                "implied_volatility": round(float(r.get("impliedVolatility") or 0), 4),
                            }
                        )
            time.sleep(0.35)
        except Exception as exc:
            logger.debug("Stage 2 UOA error on %s: %s", sym, exc)

    return rows
