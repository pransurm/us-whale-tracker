from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from whale_tracker.collectors.sharp_record import sharp_track_record
from whale_tracker.collectors.sharp_wallets import compute_sharp_consensus
from whale_tracker.collectors.weather import weather_track_record
from whale_tracker.config import settings
from whale_tracker.dashboard_ui import DASHBOARD_HTML
from whale_tracker.db import Database
from whale_tracker.collectors.strategy_ledger import latest_backtests, strategy_track_record
from whale_tracker.paper import paper_summary
from whale_tracker.scoring import compute_confluence_scores

app = FastAPI(title="Whale, Polymarket & Kalshi Radar")
db = Database(settings.db_path)

COUNT_TABLES = (
    "insider_trades",
    "congress_trades",
    "volume_anomalies",
    "options_anomalies",
    "polymarket_arbs",
    "polymarket_whales",
    "kalshi_whales",
    "cross_venue_arbs",
    "cross_candidates",
    "sports_backtest_runs",
    "sent_alerts",
)


@app.get("/api/overview")
def get_overview() -> dict:
    db.init_schema()
    stock_scores = [
        {"ticker": s.ticker, "score": s.score, "reasons": s.reasons}
        for s in compute_confluence_scores(db, lookback_days=7)[:30]
    ]
    with db.connect() as conn:
        pm_arbs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM polymarket_arbs ORDER BY created_at DESC, net_edge_pct DESC LIMIT 30"
            ).fetchall()
        ]
        pm_whales = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM polymarket_whales ORDER BY created_at DESC, notional_usd DESC LIMIT 40"
            ).fetchall()
        ]
        kalshi_whales = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM kalshi_whales ORDER BY created_at DESC, is_block_trade DESC, notional_usd DESC LIMIT 40"
            ).fetchall()
        ]
        cross_arbs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM cross_venue_arbs ORDER BY created_at DESC, net_edge_pct DESC LIMIT 30"
            ).fetchall()
        ]
        cross_candidates = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM cross_candidates ORDER BY similarity DESC LIMIT 30"
            ).fetchall()
        ]
    return {
        "stocks": stock_scores,
        "pm_arbs": pm_arbs,
        "pm_whales": pm_whales,
        "kalshi_whales": kalshi_whales,
        "cross_arbs": cross_arbs,
        "cross_candidates": cross_candidates,
    }


@app.get("/api/feeds")
def get_feeds() -> dict:
    """Return detailed US Equity signal rows, sent alerts, and table counts for the UI."""
    db.init_schema()
    with db.connect() as conn:
        insiders = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM insider_trades ORDER BY filing_date DESC, value_usd DESC LIMIT 50"
            ).fetchall()
        ]
        congress = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM congress_trades ORDER BY disclosure_date DESC, amount_mid_usd DESC LIMIT 60"
            ).fetchall()
        ]
        rvol = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM volume_anomalies ORDER BY trade_date DESC, rvol DESC LIMIT 40"
            ).fetchall()
        ]
        uoa = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM options_anomalies ORDER BY scan_date DESC, est_premium_usd DESC LIMIT 50"
            ).fetchall()
        ]
        alerts = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM sent_alerts ORDER BY sent_at DESC LIMIT 30"
            ).fetchall()
        ]
        sports_backtests = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM sports_backtest_runs ORDER BY created_at DESC, maker_pnl DESC LIMIT 40"
            ).fetchall()
        ]
        counts = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in COUNT_TABLES
        }
    return {
        "insiders": insiders,
        "congress": congress,
        "rvol": rvol,
        "uoa": uoa,
        "alerts": alerts,
        "sports_backtests": sports_backtests,
        "counts": counts,
    }


@app.get("/api/sports")
def get_sports() -> dict:
    """Sports sharp consensus, its forward track record, sharp fills and reversion backtests."""
    db.init_schema()
    with db.connect() as conn:
        signals = [
            dict(r)
            for r in conn.execute("SELECT * FROM sharp_signal_outcomes ORDER BY first_seen_ts DESC LIMIT 40").fetchall()
        ]
        sharp_fills = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM sports_sharp_trades WHERE grade = 'SHARP' ORDER BY trade_ts DESC LIMIT 50"
            ).fetchall()
        ]
        reversion_runs = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM reversion_backtest_runs ORDER BY created_at DESC, taker_pnl DESC LIMIT 30"
            ).fetchall()
        ]
        grades = {
            r["grade"]: r["n"]
            for r in conn.execute(
                "SELECT grade, COUNT(*) AS n FROM wallet_sport_grades WHERE sport != '_none' GROUP BY grade"
            ).fetchall()
        }
    return {
        "consensus": compute_sharp_consensus(db, hours=24),
        "record": sharp_track_record(db),
        "signals": signals,
        "sharp_fills": sharp_fills,
        "reversion_runs": reversion_runs,
        "grades": grades,
    }


@app.get("/api/weather")
def get_weather() -> dict:
    """Daily-temperature edges (forecast vs ask) and their forward track record."""
    db.init_schema()
    with db.connect() as conn:
        signals = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM weather_signals ORDER BY first_seen_ts DESC, net_edge DESC LIMIT 60"
            ).fetchall()
        ]
        ensemble = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM weather_ensemble_signals ORDER BY first_seen_ts DESC, net_edge DESC LIMIT 60"
            ).fetchall()
        ]
    for row in signals:
        row["model"] = "normal"
    for row in ensemble:
        row["model"] = "ensemble"
    return {
        "signals": signals,
        "record": weather_track_record(db),
        "ensemble_signals": ensemble,
        "ensemble_record": weather_track_record(db, "ensemble"),
    }


@app.get("/api/strategies")
def get_strategies() -> dict:
    """Sniper, insider-timing and BTC 5m: forward record, recent signals, latest backtests, timing wallets."""
    db.init_schema()
    with db.connect() as conn:
        signals = [
            dict(r) for r in conn.execute("SELECT * FROM strategy_signals ORDER BY opened_ts DESC LIMIT 80").fetchall()
        ]
        wallets = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM wallet_timing WHERE late_large_bets > 0 ORDER BY p_value ASC, late_large_bets DESC LIMIT 40"
            ).fetchall()
        ]
    return {
        "record": strategy_track_record(db),
        "signals": signals,
        "backtests": latest_backtests(db),
        "timing_wallets": wallets,
    }


@app.get("/api/paper")
def get_paper() -> dict:
    """Paper-trading account across every signal strategy."""
    db.init_schema()
    return paper_summary(db)


@app.get("/api/noise-desk")
def get_noise_desk() -> dict:
    """Noise Desk MES snapshots, live/mock paper trades, and historical/OOS backtest runs."""
    import json as _json

    db.init_schema()
    with db.connect() as conn:
        snapshots = [
            dict(r)
            for r in conn.execute("SELECT * FROM noise_desk_snapshots ORDER BY variant ASC").fetchall()
        ]
        trades = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM noise_desk_trades ORDER BY entry_ts DESC LIMIT 80"
            ).fetchall()
        ]
        backtests = []
        for r in conn.execute(
            "SELECT * FROM noise_desk_backtest_runs ORDER BY created_at DESC, id DESC LIMIT 20"
        ).fetchall():
            d = dict(r)
            d["summary"] = _json.loads(d["summary"]) if d.get("summary") else {}
            backtests.append(d)
    return {"snapshots": snapshots, "trades": trades, "backtests": backtests}


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return DASHBOARD_HTML
