from pathlib import Path

from whale_tracker.db import Database, make_hash


EXPECTED_TABLES = {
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
}


def test_init_schema_wal_and_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "test.db"
    db = Database(db_path)
    db.init_schema()

    with db.connect() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        assert str(mode).lower() == "wal"

        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        }
        assert EXPECTED_TABLES.issubset(tables)


def test_make_hash_normalizes_and_is_deterministic() -> None:
    h1 = make_hash(" aapl ", "John Doe", 100)
    h2 = make_hash("AAPL", "john doe", "100")
    h3 = make_hash("MSFT", "John Doe", 100)
    assert h1 == h2
    assert len(h1) == 24
    assert h1 != h3


def test_insert_ignore_deduplication(tmp_path: Path) -> None:
    db = Database(tmp_path / "dedup.db")
    db.init_schema()

    row = {
        "dedup_hash": make_hash("ACC1", "NVDA", "CEO"),
        "ticker": "NVDA",
        "insider_name": "Jensen Huang",
        "role": "CEO",
        "tx_date": "2026-11-28",
        "filing_date": "2026-11-28",
        "tx_code": "P",
        "shares": 1000.0,
        "price": 140.0,
        "value_usd": 140000.0,
        "accession_no": "ACC1",
    }

    inserted_first = db.insert_ignore("insider_trades", [row])
    inserted_second = db.insert_ignore("insider_trades", [row])
    assert inserted_first == 1
    assert inserted_second == 0
    assert db.insert_ignore("insider_trades", []) == 0


def test_sent_alerts_tracking(tmp_path: Path) -> None:
    db = Database(tmp_path / "alerts.db")
    db.init_schema()

    key = "STOCK:NVDA:2026-11-29:85"
    assert db.has_sent_alert(key) is False
    db.record_sent_alert(key, "NVDA", 85, "Insider + UOA")
    assert db.has_sent_alert(key) is True
    # Recording duplicate alert_key should not fail
    db.record_sent_alert(key, "NVDA", 85, "Insider + UOA")
