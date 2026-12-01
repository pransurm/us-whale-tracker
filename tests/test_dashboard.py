from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from whale_tracker import dashboard
from whale_tracker.db import Database, make_hash


def test_dashboard_routes(tmp_path: Path, monkeypatch) -> None:
    test_db = Database(tmp_path / "dash.db")
    test_db.init_schema()
    monkeypatch.setattr(dashboard, "db", test_db)

    today = date.today().isoformat()
    test_db.insert_ignore(
        "insider_trades",
        [
            {
                "dedup_hash": make_hash("DASH1", "MSFT", "Satya"),
                "ticker": "MSFT",
                "insider_name": "Satya",
                "role": "CEO",
                "tx_date": today,
                "filing_date": today,
                "tx_code": "P",
                "shares": 500,
                "price": 420.0,
                "value_usd": 210000.0,
                "accession_no": "DASH1",
            }
        ],
    )
    test_db.insert_ignore(
        "polymarket_arbs",
        [
            {
                "dedup_hash": make_hash("PM_ARB_BIN", "cond1", 0.96),
                "arb_type": "BINARY_YES_NO",
                "event_slug": "test-event",
                "title": "Test Market?",
                "legs": 2,
                "gross_cost": 0.95,
                "taker_fee": 0.01,
                "net_cost": 0.96,
                "gross_edge_pct": 5.0,
                "net_edge_pct": 4.0,
                "max_usd_capacity": 1200.0,
                "execution_mode": "TAKER_OK",
            }
        ],
    )
    test_db.insert_ignore(
        "polymarket_whales",
        [
            {
                "dedup_hash": make_hash("PM_WHALE", "tx1"),
                "wallet": "0x1234567890abcdef",
                "wallet_tag": "SMART_WHALE",
                "wallet_pnl_usd": 45000.0,
                "wallet_positions": 12,
                "condition_id": "cond1",
                "title": "Test Market?",
                "outcome": "Yes",
                "side": "BUY",
                "price": 0.65,
                "notional_usd": 25000.0,
                "trade_ts": "2026-11-29T00:00:00Z",
            }
        ],
    )
    test_db.insert_ignore(
        "kalshi_whales",
        [
            {
                "dedup_hash": make_hash("KALSHI_WHALE", "kt1"),
                "ticker": "KXTEST-26",
                "trade_id": "kt1",
                "taker_side": "YES",
                "price": 0.55,
                "contracts": 40000,
                "notional_usd": 22000.0,
                "is_block_trade": 1,
                "trade_ts": "2026-11-29T00:00:00Z",
            }
        ],
    )
    test_db.insert_ignore(
        "cross_venue_arbs",
        [
            {
                "dedup_hash": make_hash("CROSS_ARB", "KXTEST-26"),
                "label": "Test Pair",
                "kalshi_ticker": "KXTEST-26",
                "poly_slug": "test-event",
                "direction": "BUY_POLY_YES__KALSHI_NO",
                "poly_yes_ask": 0.45,
                "kalshi_yes_ask": 0.52,
                "divergence_cents": 7.0,
                "gross_cost": 0.93,
                "total_fee": 0.02,
                "net_edge_pct": 5.0,
                "max_usd_capacity": 800.0,
                "signal_mode": "TAKER_ARB",
            }
        ],
    )
    test_db.insert_ignore(
        "cross_candidates",
        [
            {
                "dedup_hash": make_hash("CROSS_CAND", "KXTEST-26", "cond1"),
                "kalshi_ticker": "KXTEST-26",
                "kalshi_title": "Test Question",
                "poly_condition_id": "cond1",
                "poly_slug": "test-event",
                "poly_title": "Test Question",
                "similarity": 95.0,
            }
        ],
    )

    client = TestClient(dashboard.app)
    html_resp = client.get("/")
    assert html_resp.status_code == 200
    assert "Whale, Polymarket &amp; Kalshi Radar" in html_resp.text

    api_resp = client.get("/api/overview")
    assert api_resp.status_code == 200
    payload = api_resp.json()
    expected_keys = {
        "stocks",
        "pm_arbs",
        "pm_whales",
        "kalshi_whales",
        "cross_arbs",
        "cross_candidates",
    }
    assert set(payload.keys()) == expected_keys
    assert payload["stocks"][0]["ticker"] == "MSFT"
    assert len(payload["pm_arbs"]) == 1
    assert len(payload["pm_whales"]) == 1
    assert len(payload["kalshi_whales"]) == 1
    assert len(payload["cross_arbs"]) == 1
    assert len(payload["cross_candidates"]) == 1

    feeds_resp = client.get("/api/feeds")
    assert feeds_resp.status_code == 200
    feeds = feeds_resp.json()
    assert set(feeds.keys()) == {"insiders", "congress", "rvol", "uoa", "alerts", "sports_backtests", "counts"}
    assert feeds["counts"]["insider_trades"] == 1
    assert feeds["insiders"][0]["ticker"] == "MSFT"


def test_dashboard_tabs_and_sports_api(tmp_path: Path, monkeypatch) -> None:
    import time

    from whale_tracker.collectors.sharp_record import record_consensus_signals

    test_db = Database(tmp_path / "dash_sports.db")
    test_db.init_schema()
    monkeypatch.setattr(dashboard, "db", test_db)
    now = int(time.time())
    test_db.insert_ignore(
        "sports_sharp_trades",
        [
            {
                "dedup_hash": make_hash("DASH_SHARP", w),
                "wallet": w, "sport": "nba", "grade": "SHARP", "n_bets": 40, "shrunk_roi": 0.08, "t_stat": 2.6,
                "condition_id": "c1", "event_slug": "nba-a-b", "title": "A vs. B", "outcome": "A",
                "side": "BUY", "price": 0.55, "notional_usd": 1_000.0, "trade_ts": now,
            }
            for w in ("w1", "w2", "w3")
        ],
    )
    record_consensus_signals(
        test_db,
        [{"condition_id": "c1", "outcome": "A", "sport": "nba", "title": "A vs. B",
          "sharp_wallets": 3, "sharp_usd": 3_000.0, "avg_price": 0.55}],
    )

    client = TestClient(dashboard.app)
    html = client.get("/").text
    for tab in (
        "Radar Overview", "US Stock Whales", "US Equity Feeds", "Polymarket Arbs", "Polymarket Whales",
        "Kalshi Whales", "Poly x Kalshi Arb", "Sports Backtest", "Sports Sharps", "Weather Edge",
        "Noise Desk (MES)",
    ):
        assert tab in html
    nd_resp = client.get("/api/noise-desk")
    assert nd_resp.status_code == 200
    nd_body = nd_resp.json()
    assert "backtests" in nd_body
    assert "trades" in nd_body
    assert "snapshots" in nd_body

    resp = client.get("/api/sports")
    assert resp.status_code == 200
    sports = resp.json()
    assert set(sports) == {"consensus", "record", "signals", "sharp_fills", "reversion_runs", "grades"}
    assert sports["consensus"][0]["sharp_wallets"] == 3
    assert len(sports["sharp_fills"]) == 3
    assert sports["signals"][0]["result"] == "PENDING"
    assert sports["record"][0]["group"] == "ALL"

    wx = client.get("/api/weather")
    assert wx.status_code == 200
    assert set(wx.json()) == {"signals", "record", "ensemble_signals", "ensemble_record"}
    assert wx.json()["record"]["signals"] == 0


def test_export_site_writes_static_snapshot(tmp_path) -> None:
    import json

    from whale_tracker.site_export import ENDPOINTS, export_site

    db = Database(tmp_path / "site.db")
    db.init_schema()
    sizes = export_site(db, tmp_path / "site")
    html = (tmp_path / "site" / "index.html").read_text()
    assert "fetch('.' + u + '.json'" in html and ".map(u => fetch(u))" not in html
    for name in ENDPOINTS:
        assert isinstance(json.loads((tmp_path / "site" / "api" / f"{name}.json").read_text()), dict)
    assert set(json.loads((tmp_path / "site" / "api" / "overview.json").read_text())) >= {"stocks", "pm_arbs"}
    assert "index.html" in sizes


def test_export_site_encrypts_with_passcode(tmp_path) -> None:
    import base64
    import json

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    from whale_tracker.site_export import derive_key, export_site

    db = Database(tmp_path / "lock.db")
    db.init_schema()
    export_site(db, tmp_path / "site", code="test-code")
    box = json.loads((tmp_path / "site" / "api" / "paper.json").read_text())
    assert box["enc"] == "v1" and "total" not in box
    key = derive_key("test-code", base64.b64decode(box["salt"]))
    plain = AESGCM(key).decrypt(base64.b64decode(box["iv"]), base64.b64decode(box["ct"]), None)
    assert "total" in json.loads(plain)
    html = (tmp_path / "site" / "index.html").read_text()
    assert "lockedFetch('.' + u + '.json')" in html and 'id="lock"' in html
    assert "test-code" not in html


def test_export_site_cli_refuses_without_code(tmp_path, monkeypatch) -> None:
    from typer.testing import CliRunner

    from whale_tracker import cli
    from whale_tracker.config import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "c.db")
    monkeypatch.delenv("DASHBOARD_CODE", raising=False)
    res = CliRunner().invoke(cli.app, ["export-site", "--out", str(tmp_path / "s"), "--require-code"])
    assert res.exit_code == 1 and not (tmp_path / "s").exists()
