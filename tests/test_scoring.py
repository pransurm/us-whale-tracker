from datetime import date, timedelta
from pathlib import Path

from whale_tracker.db import Database, make_hash
from whale_tracker.scoring import (
    compute_confluence_scores,
    is_high_conviction_cross_arb,
    is_high_conviction_kalshi_whale,
    is_high_conviction_pm_arb,
    is_high_conviction_pm_whale,
)


def test_scoring_all_signals_and_clusters(tmp_path: Path) -> None:
    db = Database(tmp_path / "scoring.db")
    db.init_schema()

    today = date.today().isoformat()
    ten_days_ago = (date.today() - timedelta(days=10)).isoformat()
    stale_20d = (date.today() - timedelta(days=20)).isoformat()

    # NVDA: 2 distinct insiders (+30 +25), 2 distinct congress members (+20 +15), RVOL (+20), UOA (+35) => 145
    db.insert_ignore(
        "insider_trades",
        [
            {
                "dedup_hash": make_hash("1", "NVDA", "Alice"),
                "ticker": "NVDA",
                "insider_name": "Alice",
                "role": "Director",
                "tx_date": today,
                "filing_date": today,
                "tx_code": "P",
                "shares": 1000,
                "price": 150.0,
                "value_usd": 150000.0,
                "accession_no": "1",
            },
            {
                "dedup_hash": make_hash("2", "NVDA", "Bob"),
                "ticker": "NVDA",
                "insider_name": "Bob",
                "role": "CFO",
                "tx_date": today,
                "filing_date": today,
                "tx_code": "P",
                "shares": 1000,
                "price": 120.0,
                "value_usd": 120000.0,
                "accession_no": "2",
            },
            # Small buy below $100k threshold should not count
            {
                "dedup_hash": make_hash("3", "TINY", "Small"),
                "ticker": "TINY",
                "insider_name": "Small",
                "role": "VP",
                "tx_date": today,
                "filing_date": today,
                "tx_code": "P",
                "shares": 100,
                "price": 100.0,
                "value_usd": 10000.0,
                "accession_no": "3",
            },
        ],
    )

    db.insert_ignore(
        "congress_trades",
        [
            {
                "dedup_hash": make_hash("NVDA", "Rep One", ten_days_ago),
                "ticker": "NVDA",
                "member": "Rep One",
                "chamber": "House",
                "tx_type": "purchase",
                "amount_range": "$15,001 - $50,000",
                "amount_mid_usd": 32500.5,
                "tx_date": ten_days_ago,
                "disclosure_date": ten_days_ago,
                "perf_pct": None,
            },
            {
                "dedup_hash": make_hash("NVDA", "Sen Two", today),
                "ticker": "NVDA",
                "member": "Sen Two",
                "chamber": "Senate",
                "tx_type": "purchase",
                "amount_range": "$50,001 - $100,000",
                "amount_mid_usd": 75000.5,
                "tx_date": today,
                "disclosure_date": today,
                "perf_pct": None,
            },
            # Stale congress (>14d) should be ignored
            {
                "dedup_hash": make_hash("OLD", "Rep Old", stale_20d),
                "ticker": "OLD",
                "member": "Rep Old",
                "chamber": "House",
                "tx_type": "purchase",
                "amount_range": "$15,001 - $50,000",
                "amount_mid_usd": 32500.5,
                "tx_date": stale_20d,
                "disclosure_date": stale_20d,
                "perf_pct": None,
            },
        ],
    )

    db.insert_ignore(
        "volume_anomalies",
        [
            {
                "dedup_hash": make_hash("NVDA", today, "RVOL"),
                "ticker": "NVDA",
                "trade_date": today,
                "close_price": 145.0,
                "pct_change": 4.5,
                "volume": 90_000_000,
                "avg_vol_20d": 35_000_000,
                "rvol": 2.57,
            },
            {
                "dedup_hash": make_hash("AAPL", today, "RVOL"),
                "ticker": "AAPL",
                "trade_date": today,
                "close_price": 230.0,
                "pct_change": 2.1,
                "volume": 80_000_000,
                "avg_vol_20d": 35_000_000,
                "rvol": 2.29,
            },
        ],
    )

    db.insert_ignore(
        "options_anomalies",
        [
            {
                "dedup_hash": make_hash(today, "NVDA261218C00150000"),
                "ticker": "NVDA",
                "scan_date": today,
                "contract_symbol": "NVDA261218C00150000",
                "option_type": "CALL",
                "expiry": "2026-12-18",
                "strike": 150.0,
                "volume": 2500,
                "open_interest": 500,
                "vol_oi_ratio": 5.0,
                "est_premium_usd": 125_000.0,
                "implied_volatility": 0.45,
            }
        ],
    )

    scores = compute_confluence_scores(db, lookback_days=7)
    by_ticker = {s.ticker: s for s in scores}

    assert "NVDA" in by_ticker
    assert by_ticker["NVDA"].score == 30 + 25 + 20 + 15 + 20 + 35
    assert by_ticker["AAPL"].score == 20
    assert "TINY" not in by_ticker
    assert "OLD" not in by_ticker
    assert scores[0].ticker == "NVDA"


def test_prediction_market_high_conviction_filters() -> None:
    assert is_high_conviction_pm_arb({"execution_mode": "TAKER_OK", "net_edge_pct": 1.2, "max_usd_capacity": 600}) is True
    assert is_high_conviction_pm_arb({"execution_mode": "MAKER_ONLY", "net_edge_pct": 2.0, "max_usd_capacity": 1000}) is False
    assert is_high_conviction_pm_arb({"execution_mode": "TAKER_OK", "net_edge_pct": 0.9, "max_usd_capacity": 1000}) is False

    assert is_high_conviction_pm_whale({"wallet_tag": "SMART_WHALE", "notional_usd": 15000}) is True
    assert is_high_conviction_pm_whale({"wallet_tag": "FRESH_WALLET", "notional_usd": 20000}) is True
    assert is_high_conviction_pm_whale({"wallet_tag": "STANDARD", "notional_usd": 50000}) is False

    assert is_high_conviction_kalshi_whale({"is_block_trade": 1, "notional_usd": 5000}) is True
    assert is_high_conviction_kalshi_whale({"is_block_trade": 0, "notional_usd": 16000}) is True
    assert is_high_conviction_kalshi_whale({"is_block_trade": 0, "notional_usd": 12000}) is False

    assert is_high_conviction_cross_arb({"signal_mode": "TAKER_ARB", "net_edge_pct": 0.5, "divergence_cents": 1.0}) is True
    assert is_high_conviction_cross_arb({"signal_mode": "LEAD_LAG_SIGNAL", "net_edge_pct": -1.0, "divergence_cents": 4.5}) is True
    assert is_high_conviction_cross_arb({"signal_mode": "MAKER_ARB", "net_edge_pct": 0.2, "divergence_cents": 2.0}) is False
