"""Tests for Noise Desk (MES 5m ORB x Noise Area) integration and repository audit fixes."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from typer.testing import CliRunner

from whale_tracker import cli, dashboard
from whale_tracker.alerts.telegram import format_noise_desk_html
from whale_tracker.collectors import market_uoa, noise_desk, polymarket
from whale_tracker.db import Database
from whale_tracker.paper import paper_summary
from whale_tracker.site_export import export_site

NY_TZ = ZoneInfo("America/New_York")
runner = CliRunner()

# First 9 closed trades from the Node reference engine (backtest/trades-A.csv, June 2016)
_EXPECTED_NODE_FIRST_9 = [
    ("2016-06-22", "LONG", False, "STOP", -1.088, -46.24, 8.50, False),
    ("2016-06-23", "LONG", True, "NOISE EXIT", -0.524, -11.24, 4.29, False),
    ("2016-06-24", "SHORT", True, "BELL", -0.675, -64.99, 19.26, False),
    ("2016-06-27", "SHORT", False, "NOISE EXIT", 0.245, 13.76, 11.25, False),
    ("2016-06-27", "SHORT", False, "NOISE EXIT", -0.189, -17.49, 18.50, False),
    ("2016-06-27", "SHORT", False, "BELL", -0.174, -18.74, 21.50, False),
    ("2016-06-28", "LONG", False, "NOISE EXIT", -0.580, -22.49, 7.75, False),
    ("2016-06-28", "LONG", False, "BELL", 0.161, 11.26, 14.00, False),
    ("2016-06-29", "LONG", False, "BELL", 1.167, 43.76, 7.50, False),
]


def _bar_ms(day: str, hh: int, mm: int) -> int:
    dt = datetime.strptime(f"{day} {hh:02d}:{mm:02d}", "%Y-%m-%d %H:%M").replace(tzinfo=NY_TZ)
    return int(dt.timestamp() * 1000)


def _make_rth_day_bars(day: str, base: float = 6000.0, or_range: float = 8.0, drift: float = 0.0) -> list[dict]:
    """Generate 78 RTH 5-minute bars (09:30..15:55 NY) with controllable OR and drift."""
    bars = []
    # 09:30 opening range bar
    bars.append({
        "t": _bar_ms(day, 9, 30),
        "o": base,
        "h": base + or_range / 2.0,
        "l": base - or_range / 2.0,
        "c": base + (0.25 if drift >= 0 else -0.25),
        "v": 1000.0,
    })
    prev_c = bars[0]["c"]
    for i in range(1, 78):
        mins = 9 * 60 + 30 + i * 5
        hh, mm = divmod(mins, 60)
        o = prev_c
        c = o + drift
        hi = max(o, c) + 0.5
        lo = min(o, c) - 0.5
        bars.append({"t": _bar_ms(day, hh, mm), "o": o, "h": hi, "l": lo, "c": c, "v": 1000.0})
        prev_c = c
    return bars


def test_nyse_calendar_holidays_and_early_closes() -> None:
    holidays, early = noise_desk.nyse_calendar(2025, 2028)
    assert "2026-11-26" in holidays  # Thanksgiving 2026
    assert "2026-12-25" in holidays
    assert "2027-12-24" in holidays  # Observed Christmas (Dec 25 is Sat -> Dec 24 Fri holiday)
    assert "2026-11-27" in early  # Day after Thanksgiving
    assert "2026-12-24" in early  # Christmas Eve weekday (Thu)


def test_sanitize_mes_bars_fixes_single_bar_glitch_and_preserves_real_moves() -> None:
    t1 = _bar_ms("2026-10-30", 14, 50)
    t2 = _bar_ms("2026-10-30", 15, 0)
    t3 = _bar_ms("2026-10-30", 15, 5)

    # Yahoo tick glitch: MES spikes +195.25 on open while SPY is calm
    mes = [
        {"t": t1, "o": 7557.0, "h": 7560.0, "l": 7556.0, "c": 7559.0, "v": 1200.0},
        {"t": t2, "o": 7754.25, "h": 7754.25, "l": 7571.0, "c": 7572.0, "v": 1500.0},
        {"t": t3, "o": 7572.25, "h": 7575.0, "l": 7571.0, "c": 7574.0, "v": 1100.0},
    ]
    spy_calm = [
        {"t": t1, "o": 750.7, "h": 751.0, "l": 750.6, "c": 750.84, "v": 10000.0},
        {"t": t2, "o": 751.8, "h": 752.1, "l": 751.6, "c": 752.04, "v": 10000.0},
        {"t": t3, "o": 752.0, "h": 752.2, "l": 751.7, "c": 751.74, "v": 10000.0},
    ]
    cleaned = noise_desk.sanitize_mes_bars(mes, spy_calm)
    assert cleaned[1]["sanitized"] == 1
    assert cleaned[1]["o"] == 7559.0
    assert cleaned[1]["h"] == 7572.0
    assert cleaned[1]["l"] == 7559.0

    # Real correlated shock (both MES & SPY gap +1%) must NOT be altered
    mes_real = [
        {"t": t1, "o": 7500.0, "h": 7502.0, "l": 7499.0, "c": 7500.0, "v": 2000.0},
        {"t": t2, "o": 7580.0, "h": 7585.0, "l": 7505.0, "c": 7510.0, "v": 9000.0},
    ]
    spy_real = [
        {"t": t1, "o": 750.0, "h": 750.2, "l": 749.8, "c": 750.0, "v": 50000.0},
        {"t": t2, "o": 758.0, "h": 758.5, "l": 750.5, "c": 751.0, "v": 90000.0},
    ]
    kept = noise_desk.sanitize_mes_bars(mes_real, spy_real)
    assert kept[1]["sanitized"] == 0
    assert kept[1]["o"] == 7580.0
    assert kept[1]["h"] == 7585.0


def test_simulate_noise_desk_seed_parity_first_9_trades() -> None:
    seed_bars = noise_desk.load_seed_bars()
    assert len(seed_bars) > 3000
    news_days = noise_desk.load_news_days()

    sim = noise_desk.simulate_noise_desk(
        seed_bars[:3000],
        vm=1.0,
        use_override=True,
        news_days=news_days,
        symbol="MES=F",
    )
    closed = [t for t in sim["trades"] if t["status"] == "CLOSED"]
    assert len(closed) >= 9
    for got, exp in zip(closed[:9], _EXPECTED_NODE_FIRST_9):
        exp_date, exp_side, exp_ov, exp_exit, exp_r, exp_usd, exp_risk, exp_news = exp
        assert got["trade_date"] == exp_date
        assert got["side"] == exp_side
        assert bool(got["is_override"]) is exp_ov
        assert got["exit_reason"] == exp_exit
        assert got["r_net"] == pytest.approx(exp_r, abs=0.002)
        assert got["pnl_usd"] == pytest.approx(exp_usd, abs=0.02)
        assert got["risk_pts"] == pytest.approx(exp_risk, abs=0.02)
        assert bool(got["news_day"]) is exp_news


def test_simulate_noise_desk_synthetic_override_and_breakeven() -> None:
    # Build 15 prior days with modest OR (8 pts -> ~4 pt VWAP stop) + tight noise band
    trading_days = [
        "2026-10-05", "2026-10-06", "2026-10-07", "2026-10-08", "2026-10-09",
        "2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15", "2026-10-16",
        "2026-10-19", "2026-10-20", "2026-10-21", "2026-10-22", "2026-10-23",
    ]
    bars: list[dict] = []
    for d in trading_days:
        bars.extend(_make_rth_day_bars(d, base=6000.0, or_range=6.0, drift=0.0))

    # Test day: OR bearish (6004..5996, bias SHORT -> close 5999.0),
    # hold inside band until the 09:55 bar (10:00 close check) closes above upper (override LONG -> entry @ 10:00 open),
    # then rally +4R to arm +3R BE and retrace on 10:05 to fill the armed scratch stop.
    td = "2026-10-26"
    bars.append({"t": _bar_ms(td, 9, 30), "o": 6002.0, "h": 6004.0, "l": 5996.0, "c": 5999.0, "v": 1000.0})
    for mins in range(9 * 60 + 35, 9 * 60 + 55, 5):
        hh, mm = divmod(mins, 60)
        bars.append({"t": _bar_ms(td, hh, mm), "o": 5999.5, "h": 6001.0, "l": 5998.5, "c": 6000.0, "v": 1000.0})
    # 09:55 bar (closes at 10:00 check) closes above upper band & VWAP -> LONG override signal
    bars.append({"t": _bar_ms(td, 9, 55), "o": 6000.0, "h": 6012.0, "l": 5999.5, "c": 6011.0, "v": 1000.0})
    # 10:00 entry fills at open=6011.0 (VWAP ~6002 => risk ~9 pts => +3R = ~6038). Spike to +4R!
    bars.append({"t": _bar_ms(td, 10, 0), "o": 6011.0, "h": 6055.0, "l": 6010.5, "c": 6045.0, "v": 1000.0})
    # 10:05 drop back through entry-0.25 -> armed BE stop fills
    bars.append({"t": _bar_ms(td, 10, 5), "o": 6043.0, "h": 6044.0, "l": 6008.0, "c": 6015.0, "v": 1000.0})
    # Rest of session quiet
    for mins in range(10 * 60 + 10, 16 * 60, 5):
        hh, mm = divmod(mins, 60)
        bars.append({"t": _bar_ms(td, hh, mm), "o": 6015.0, "h": 6016.0, "l": 6014.0, "c": 6015.0, "v": 1000.0})

    sim_ov = noise_desk.simulate_noise_desk(bars, use_override=True, symbol="MES=F")
    sim_ag = noise_desk.simulate_noise_desk(bars, use_override=False, symbol="MES=F")
    td_ov = [t for t in sim_ov["trades"] if t["trade_date"] == td]
    td_ag = [t for t in sim_ag["trades"] if t["trade_date"] == td]
    assert len(td_ov) >= 1
    assert td_ov[0]["is_override"] is True
    assert td_ov[0]["side"] == "LONG"
    assert td_ov[0]["be_armed"] == 1
    assert td_ov[0]["exit_reason"] == "STOP"
    # BE scratch exits near entry - 1 tick (-0.25 pts -> -$2.49 total after $1.24 fee)
    assert td_ov[0]["exit_price"] == pytest.approx(6010.75, abs=0.25)
    assert len(td_ag) == 0  # agree-only must skip opposite-bias override

    metrics = noise_desk.compute_backtest_metrics(td_ov, total_days=1, start_date=td, end_date=td)
    assert metrics["trades"] == len(td_ov)
    # Armed BE scratch must NOT bust the $10 challenge on scratch alone
    assert metrics["challenge_zero_doubles"] == 1


def test_backtest_scan_paper_api_export_and_cli(tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / "nd.db")
    db.init_schema()

    # Build 20 clean synthetic RTH days with last bar on "today"
    days = [
        "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06",
        "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13",
        "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20",
        "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30",
    ]
    synth: list[dict] = []
    for idx, d in enumerate(days):
        drift = 0.35 if idx >= 15 else 0.0
        synth.extend(_make_rth_day_bars(d, base=6000.0, or_range=6.0, drift=drift))
    db.insert_ignore(
        "market_bars_5m",
        [
            {
                "symbol": "MES=F",
                "ts_ms": b["t"],
                "open": b["o"],
                "high": b["h"],
                "low": b["l"],
                "close": b["c"],
                "volume": b["v"],
                "sanitized": 0,
            }
            for b in synth
        ],
    )

    runs = noise_desk.backtest_noise_desk(db, days=None, variant="all", use_seed=False, fetch=False)
    assert len(runs) == 3
    assert {r["variant"] for r in runs} == {"base", "agree", "vm15"}

    alerts, meta = noise_desk.scan_noise_desk(
        db,
        fetch=False,
        now=datetime(2026, 11, 30, 21, 5, tzinfo=NY_TZ),
    )
    assert meta["bars"] >= len(synth)
    assert set(meta["snapshots"].keys()) == {"base", "agree", "vm15"}

    # Verify paper trading rolls up ONLY variant='base' as kind='futures'
    paper = paper_summary(db)
    nd_strats = [s for s in paper["strategies"] if s["strategy"].startswith("noise-desk:")]
    assert len(nd_strats) >= 1
    assert all(s["no_fill"] == 0 and s["breakeven_rate"] is None for s in nd_strats)
    nd_trades = [p for p in (paper["recent_closed"] + paper["open_positions"]) if p["strategy"].startswith("noise-desk:")]
    assert len(nd_trades) >= 1
    assert all(p["kind"] == "futures" for p in nd_trades)
    with db.connect() as conn:
        base_count = conn.execute("SELECT COUNT(*) FROM noise_desk_trades WHERE variant = 'base'").fetchone()[0]
    assert sum(s["positions"] for s in nd_strats) == base_count

    # Telegram formatting check
    if meta["snapshots"].get("base"):
        html = format_noise_desk_html(
            {
                "kind": "SIGNAL",
                "line": "BUY NOW MES=F",
                "time_ny": "2026-11-30 10:00",
                "panel": meta["snapshots"]["base"],
            }
        )
        assert "NOISE DESK [SIGNAL]" in html
        assert "BUY NOW MES=F" in html

    # Dashboard /api/noise-desk and static site export
    monkeypatch.setattr(dashboard, "db", db)
    from fastapi.testclient import TestClient

    client = TestClient(dashboard.app)
    resp = client.get("/api/noise-desk")
    assert resp.status_code == 200
    payload = resp.json()
    assert len(payload["backtests"]) == 3
    assert len(payload["snapshots"]) == 3

    out_dir = tmp_path / "site"
    export_site(db, out_dir=out_dir)
    assert (out_dir / "api" / "noise-desk.json").exists()
    exported = json.loads((out_dir / "api" / "noise-desk.json").read_text())
    assert len(exported["backtests"]) == 3

    # CLI test with mocked DB & no-fetch
    monkeypatch.setattr(cli, "_get_db", lambda: db)
    res_bt = runner.invoke(cli.app, ["backtest-noise-desk", "--no-seed", "--no-fetch"])
    assert res_bt.exit_code == 0
    assert "Noise Desk Backtest" in res_bt.stdout

    monkeypatch.setattr(noise_desk, "fetch_and_store_mes_bars", lambda *a, **kw: {"fetched": 0, "sanitized": 0})
    res_scan = runner.invoke(cli.app, ["scan", "--noise-desk-only", "--dry-run"])
    assert res_scan.exit_code == 0
    assert "Noise Desk" in res_scan.stdout


def test_audit_fixes_intraday_rvol_fees_and_offline_sports_guard(tmp_path: Path, monkeypatch) -> None:
    # 1. Intraday RVOL normalization: 11:30 NY (120/390 elapsed) -> 0.8x daily vol scales to 2.6x RVOL
    idx = pd.to_datetime([f"2026-11-{d:02d}" for d in range(10, 21)] + ["2026-12-01"])
    vols = [1000] * 11 + [800]
    closes = [100.0] * 11 + [105.0]
    df = pd.DataFrame({"Close": closes, "Volume": vols}, index=idx)
    monkeypatch.setattr(market_uoa.yf, "download", lambda **kw: df)
    rvol_rows = market_uoa.scan_volume_anomalies(["NVDA"], now=datetime(2026, 12, 1, 11, 30, tzinfo=NY_TZ))
    assert len(rvol_rows) == 1
    assert rvol_rows[0]["rvol"] == pytest.approx(2.6, abs=0.05)

    # 2. Polymarket fee helpers: 5m crypto -> 0.05; geopolitics (0.00) beats politics (0.05)
    assert polymarket.market_fee_coeff({"feesEnabled": False}) == 0.0
    assert polymarket._infer_fee_coeff({"tags": [{"slug": "crypto"}], "slug": "btc-updown-5m-999"}) == pytest.approx(0.05)
    assert polymarket._infer_fee_coeff({"tags": [{"slug": "crypto"}], "slug": "btc-100k"}) == pytest.approx(0.01)
    assert polymarket._infer_fee_coeff({"tags": [{"slug": "geopolitics"}], "slug": "geo-1"}) == pytest.approx(0.0)
    assert polymarket._infer_fee_coeff({"tags": [{"slug": "politics"}], "slug": "pol-1"}) == pytest.approx(0.05)

    # 3. Offline backtest-sports guard: 0 scanned markets must NOT persist a bogus 0-row run
    db = Database(tmp_path / "sports_guard.db")
    db.init_schema()
    monkeypatch.setattr(cli, "_get_db", lambda: db)
    monkeypatch.setattr(
        cli,
        "run_sports_backtest",
        lambda **kw: [
            {
                "sport": "all",
                "markets_scanned": 0,
                "qualified_favorites": 0,
                "trades_triggered": 0,
                "double_touch_rate": 0.0,
                "entry_price": 0.35,
                "hedge_price": 0.45,
                "maker_pnl": 0.0,
                "taker_pnl": 0.0,
            }
        ],
    )
    res = runner.invoke(cli.app, ["backtest-sports"])
    assert res.exit_code == 0
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM sports_backtest_runs").fetchall()
    assert rows == []


def test_reset_paper_ledger_and_cutoff(tmp_path: Path, monkeypatch) -> None:
    from whale_tracker.paper import reset_paper_ledger

    db = Database(tmp_path / "reset.db")
    db.init_schema()

    days = [
        "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06",
        "2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13",
        "2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20",
        "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-27", "2026-11-30",
    ]
    synth = []
    for idx, d in enumerate(days):
        synth.extend(_make_rth_day_bars(d, base=6000.0, or_range=6.0, drift=0.35 if idx >= 15 else 0.0))
    db.insert_ignore(
        "market_bars_5m",
        [
            {"symbol": "MES=F", "ts_ms": b["t"], "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"], "volume": b["v"], "sanitized": 0}
            for b in synth
        ],
    )
    noise_desk.backtest_noise_desk(db, days=None, variant="base", use_seed=False, fetch=False)
    noise_desk.scan_noise_desk(db, fetch=False, now=datetime(2026, 11, 30, 16, 5, tzinfo=NY_TZ))
    db.insert_ignore(
        "strategy_signals",
        [
            {
                "strategy": "sniper:95-97", "family": "sniper", "signal_key": "k1",
                "condition_id": "c1", "market": "M1", "pick": "Yes", "entry": 0.96,
                "opened_ts": int(_bar_ms("2026-11-30", 10, 0) // 1000), "result": "WIN", "pnl_per_100": 4.17,
            }
        ],
    )
    before = paper_summary(db)
    assert before["total"]["positions"] >= 2

    # Reset paper ledger as of Dec 1 -> clears all trades to 0 and restores $10,000 capital
    cutoff = int(_bar_ms("2026-12-01", 9, 0) // 1000)
    monkeypatch.setattr(cli, "_get_db", lambda: db)
    res = runner.invoke(cli.app, ["reset-paper", "--at", str(cutoff)])
    assert res.exit_code == 0
    assert "Paper ledger reset" in res.stdout

    after = paper_summary(db)
    assert after["bankroll"] == 10_000.0
    assert after["equity"] == 10_000.0
    assert after["cash"] == 10_000.0
    assert after["total"]["positions"] == 0
    assert after["total"]["open"] == 0
    assert after["total"]["closed"] == 0
    assert after["total"]["pnl"] == 0.0

    # Backtest history & warmup bars stay preserved, and re-scanning before cutoff does not re-import old Noise Desk trades
    noise_desk.scan_noise_desk(db, fetch=False, now=datetime(2026, 11, 30, 16, 5, tzinfo=NY_TZ))
    after_rescan = paper_summary(db)
    assert after_rescan["total"]["positions"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM noise_desk_backtest_runs").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM noise_desk_snapshots").fetchone()[0] == 3
