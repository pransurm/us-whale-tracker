from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from whale_tracker.config import settings
from whale_tracker.db import Database


@dataclass
class TickerScore:
    ticker: str
    score: int = 0
    reasons: list[str] = field(default_factory=list)


def is_high_conviction_pm_arb(arb: dict[str, Any]) -> bool:
    return (
        arb.get("execution_mode") == "TAKER_OK"
        and float(arb.get("net_edge_pct") or 0) >= 1.0
        and float(arb.get("max_usd_capacity") or 0) >= 500.0
    )


def is_high_conviction_pm_whale(whale: dict[str, Any]) -> bool:
    return (
        whale.get("wallet_tag") in {"SMART_WHALE", "FRESH_WALLET"}
        and float(whale.get("notional_usd") or 0) >= 15_000.0
    )


def is_high_conviction_kalshi_whale(whale: dict[str, Any]) -> bool:
    return bool(whale.get("is_block_trade")) or float(whale.get("notional_usd") or 0) >= 15_000.0


def is_high_conviction_cross_arb(arb: dict[str, Any]) -> bool:
    mode = arb.get("signal_mode")
    if mode == "TAKER_ARB" and float(arb.get("net_edge_pct") or 0) >= 0.5:
        return True
    if mode == "LEAD_LAG_SIGNAL" and float(arb.get("divergence_cents") or 0) >= 4.0:
        return True
    return False


def compute_confluence_scores(db: Database, lookback_days: int = 7) -> list[TickerScore]:
    cutoff_7d = (date.today() - timedelta(days=lookback_days)).isoformat()
    cutoff_14d = (date.today() - timedelta(days=14)).isoformat()
    scores: dict[str, TickerScore] = {}

    def get(sym: str) -> TickerScore:
        if sym not in scores:
            scores[sym] = TickerScore(ticker=sym)
        return scores[sym]

    with db.connect() as conn:
        insiders = conn.execute(
            """
            SELECT ticker, COUNT(DISTINCT insider_name) AS cnt, SUM(value_usd) AS total_usd
            FROM insider_trades
            WHERE filing_date >= ? AND UPPER(tx_code) = 'P' AND value_usd >= ?
            GROUP BY ticker
            """,
            (cutoff_7d, settings.insider_min_usd),
        ).fetchall()
        for row in insiders:
            ts = get(row["ticker"])
            ts.score += 30
            ts.reasons.append(f"Insider Buy: ${row['total_usd']:,.0f} ({row['cnt']} insider(s))")
            if row["cnt"] >= 2:
                ts.score += 25
                ts.reasons.append("Cluster Buy Bonus (2+ insiders)")

        congress = conn.execute(
            """
            SELECT ticker, COUNT(DISTINCT member) AS cnt, MAX(disclosure_date) AS latest_disc
            FROM congress_trades
            WHERE disclosure_date >= ? AND amount_mid_usd >= 15000
            GROUP BY ticker
            """,
            (cutoff_14d,),
        ).fetchall()
        for row in congress:
            ts = get(row["ticker"])
            ts.score += 20
            ts.reasons.append(f"Congress Buy: {row['cnt']} member(s) (latest filed {row['latest_disc']})")
            if row["cnt"] >= 2:
                ts.score += 15
                ts.reasons.append("Multi-Member Congress Bonus")

        rvols = conn.execute(
            """
            SELECT ticker, MAX(rvol) AS max_rvol, close_price, pct_change
            FROM volume_anomalies
            WHERE trade_date >= ? AND rvol >= ?
            GROUP BY ticker
            """,
            (cutoff_7d, settings.rvol_threshold),
        ).fetchall()
        for row in rvols:
            ts = get(row["ticker"])
            ts.score += 20
            ts.reasons.append(
                f"Volume Spike: {row['max_rvol']}x RVOL (${row['close_price']} / {row['pct_change']:+.1f}%)"
            )

        uoas = conn.execute(
            """
            SELECT ticker, option_type, expiry, strike, MAX(est_premium_usd) AS top_prem, MAX(vol_oi_ratio) AS top_ratio
            FROM options_anomalies
            WHERE scan_date >= ? AND volume >= ? AND vol_oi_ratio >= ? AND est_premium_usd >= ?
            GROUP BY ticker
            """,
            (
                cutoff_7d,
                settings.uoa_min_volume,
                settings.uoa_min_vol_oi,
                settings.uoa_min_premium_usd,
            ),
        ).fetchall()
        for row in uoas:
            ts = get(row["ticker"])
            ts.score += 35
            ts.reasons.append(
                f"Options UOA: {row['option_type']} ${row['strike']} {row['expiry']} "
                f"(Vol/OI {row['top_ratio']}x, ~${row['top_prem']:,.0f})"
            )

    return sorted(scores.values(), key=lambda x: x.score, reverse=True)
