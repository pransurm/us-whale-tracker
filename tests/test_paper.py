from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from whale_tracker import dashboard
from whale_tracker.db import Database
from whale_tracker.paper import paper_positions, paper_summary, weather_bucket_kind


def test_weather_bucket_kind() -> None:
    assert weather_bucket_kind("7°C") == "exact"
    assert weather_bucket_kind("-3°C") == "exact"
    assert weather_bucket_kind("50-51°F") == "range"
    assert weather_bucket_kind("84°F or higher") == "tail"
    assert weather_bucket_kind("-3°C or below") == "tail"


def _seed(db: Database) -> None:
    with db.connect() as conn:
        conn.executemany(
            """INSERT INTO sharp_signal_outcomes (condition_id, outcome, sport, title, first_seen_ts, first_wallets,
               max_wallets, sharp_usd, sharp_avg_price, signal_price, result, pnl_per_100, resolved_at)
               VALUES (?, ?, ?, ?, ?, 3, 3, 5000, 0.5, ?, ?, ?, ?)""",
            [
                ("s1", "A", "nba", "A vs B", 100, 0.50, "WIN", 95.0, "2026-11-29 10:00:00"),
                ("s2", "C", "nba", "C vs D", 200, 0.60, "LOSS", -102.0, "2026-11-29 12:00:00"),
                ("s3", "E", "cs2", "E vs F", 300, None, "PENDING", None, None),
                ("s4", "G", "cs2", "G vs H", 50, 0.995, "WIN", 0.3, "2026-11-29 09:00:00"),  # unfillable
            ],
        )
        conn.executemany(
            """INSERT INTO weather_signals (condition_id, side, question, event_slug, city, station, target_date, metric,
               bucket, unit, lead_hours, model_mu, model_sigma, model_prob_yes, market_yes_ask, entry_ask, net_edge,
               last_edge, depth_usd, first_seen_ts, result, pnl_per_100, resolved_at)
               VALUES (?, ?, 'q', 'e', 'Houston', 'KHOU', '2026-12-01', 'high', ?, 'F', 50, 70, 3, 0.2, 0.4, ?, 0.1, 0.1, 50, ?, ?, ?, ?)""",
            [
                ("w1", "NO", "70-71°F", 0.60, 150, "LOSS", -100.24, "2026-11-29 11:00:00"),
                ("w2", "NO", "7°C", 0.43, 250, "PENDING", None, None),
            ],
        )


def test_paper_summary_by_strategy(tmp_path: Path) -> None:
    db = Database(tmp_path / "p.db")
    db.init_schema()
    _seed(db)

    positions = paper_positions(db)
    assert [p["strategy"] for p in positions] == ["sharps:cs2", "sharps:nba", "weather-normal:range:no", "sharps:nba", "weather-normal:exact:no", "sharps:cs2"]
    assert positions[0]["result"] == "NO_FILL"
    assert positions[-1]["entry"] == 0.5  # no signal price yet -> sharps' average

    s = paper_summary(db, bankroll=1_000)
    tot = s["total"]
    assert (tot["positions"], tot["open"], tot["closed"], tot["wins"], tot["losses"]) == (5, 2, 3, 1, 2)
    assert tot["pnl"] == pytest.approx(95.0 - 102.0 - 100.24)
    assert s["equity"] == pytest.approx(1_000 + tot["pnl"])
    assert s["cash"] == pytest.approx(s["equity"] - 200)
    cs2 = next(r for r in s["strategies"] if r["strategy"] == "sharps:cs2")
    assert cs2["no_fill"] == 1 and cs2["positions"] == 1 and cs2["closed"] == 0
    # Closes in time order: +95 (10:00), -100.24 (11:00), -102 (12:00) -> drawdown from peak 95
    assert tot["max_drawdown"] == pytest.approx(202.24)
    assert [round(c["equity"], 2) for c in s["curve"]] == [1095.0, 994.76, 892.76]

    nba = next(r for r in s["strategies"] if r["strategy"] == "sharps:nba")
    assert (nba["wins"], nba["losses"], nba["win_rate"], nba["breakeven_rate"]) == (1, 1, 50.0, 55.0)
    assert {f["strategy"] for f in s["families"]} == {"sharps", "weather-normal"}
    assert len(s["open_positions"]) == 2 and len(s["recent_closed"]) == 3


def test_paper_api_and_tab(tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / "p.db")
    db.init_schema()
    monkeypatch.setattr(dashboard, "db", db)
    client = TestClient(dashboard.app)
    assert "Paper Trading" in client.get("/").text
    empty = client.get("/api/paper").json()
    assert empty["equity"] == 10_000 and empty["strategies"] == []
    _seed(db)
    full = client.get("/api/paper").json()
    assert full["total"]["closed"] == 3


def test_paper_summary_without_btc5m_view(tmp_path: Path) -> None:
    from whale_tracker.collectors.strategy_ledger import record_strategy_signals

    db = Database(tmp_path / "v.db")
    db.init_schema()
    _seed(db)
    sig = {"family": "btc5m", "condition_id": "0xb", "token_id": "t", "market": "BTC", "pick": "Up", "entry": 0.5,
           "fee_coeff": 0.05, "end_ts": None, "model_prob": None, "detail": None}
    record_strategy_signals(db, [{**sig, "strategy": "btc5m:up", "signal_key": "1"}])
    with db.connect() as conn:
        conn.execute("UPDATE strategy_signals SET result = 'LOSS', pnl_per_100 = -101.25, resolved_at = '2026-11-29 13:00:00'")
    full = paper_summary(db, bankroll=1_000)
    without = full["views"]["without_btc5m"]
    assert "btc5m" in {f["strategy"] for f in full["families"]}
    assert "btc5m" not in {f["strategy"] for f in without["families"]} and "views" not in without
    assert without["total"]["pnl"] == pytest.approx(full["total"]["pnl"] + 101.25)
    assert without["equity"] == pytest.approx(full["equity"] + 101.25)
