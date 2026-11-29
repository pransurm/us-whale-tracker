from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from whale_tracker.collectors import btc5m, sniper
from whale_tracker.collectors.btc5m import COINBASE_CANDLES, decide, indicator_votes, rsi
from whale_tracker.collectors.insider_timing import late_large_bets, wallet_win_record
from whale_tracker.collectors.polymarket import CLOB_BASE, GAMMA_BASE, taker_fee_per_share
from whale_tracker.collectors.sharp_wallets import grade_bets, win_record_p_value
from whale_tracker.collectors.strategy_ledger import (
    backtest_stats,
    market_fee_coeff,
    record_strategy_signals,
    resolved_payout,
    settle_strategy_signals,
    strategy_track_record,
    taker_pnl,
)
from whale_tracker.collectors.weather import ensemble_probability, record_weather_signals, weather_track_record
from whale_tracker.db import Database
from whale_tracker.paper import paper_positions, paper_summary


def _db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "s.db")
    db.init_schema()
    return db


# --- weather ensemble --------------------------------------------------------------------------------


def test_ensemble_probability_counts_rounded_members_with_smoothing() -> None:
    members = [79.6, 80.4, 81.4, 81.6, 85.0]  # rounds to 80, 80, 81, 82, 85
    p = ensemble_probability(members, 79.5, 81.5)  # bucket 80-81
    assert p == pytest.approx((3 + 0.5) / (5 + 0.5 * 10))
    assert 0.0 < ensemble_probability(members, 99.5, 100.5) < 0.1  # no member: small, never 0
    assert ensemble_probability([], 0, 1) is None


def test_weather_models_go_to_separate_tables_and_paper_strategies(tmp_path: Path) -> None:
    db = _db(tmp_path)
    base = {
        "condition_id": "0xw", "side": "NO", "question": "q", "event_slug": "e", "city": "Houston", "station": "KHOU",
        "target_date": "2026-12-01", "metric": "high", "bucket": "80-81°F", "unit": "F", "lead_hours": 20.0,
        "model_mu": 75.0, "model_sigma": 2.0, "model_prob_yes": 0.05, "market_yes_ask": 0.3, "entry_ask": 0.72,
        "net_edge": 0.2, "depth_usd": 500.0,
    }
    assert record_weather_signals(db, [{**base, "model": "normal"}, {**base, "model": "ensemble", "model_prob_yes": 0.08}]) == 2
    assert weather_track_record(db, "normal")["signals"] == 1
    assert weather_track_record(db, "ensemble")["signals"] == 1
    assert sorted(p["strategy"] for p in paper_positions(db)) == ["weather-ensemble:range:no", "weather-normal:range:no"]


# --- insider timing ----------------------------------------------------------------------------------


def test_win_record_p_value_is_exact_poisson_binomial() -> None:
    assert win_record_p_value([0.5, 0.5], 2) == pytest.approx(0.25)
    assert win_record_p_value([0.5, 0.5], 0) == pytest.approx(1.0)
    assert win_record_p_value([0.2, 0.5], 1) == pytest.approx(1 - 0.8 * 0.5)
    # 10 wins out of 10 at 0.3 is wildly unlikely
    assert win_record_p_value([0.3] * 10, 10) < 1e-5


def test_grade_bets_and_wallet_record_carry_p_value() -> None:
    pos = [{"avg_price": 0.4, "total_size": 100, "current_price": 1, "total_pnl": 60} for _ in range(6)]
    assert grade_bets(pos)["p_value"] == pytest.approx(0.4 ** 6, rel=1e-3)
    rec = wallet_win_record(pos + [{"avg_price": 0.4, "total_size": 10, "current_price": 0}])  # $4 bet ignored
    assert (rec["n_resolved"], rec["wins"]) == (6, 6)


def test_late_large_bets_window_and_filters() -> None:
    end = int(datetime(2026, 12, 1, 18, tzinfo=timezone.utc).timestamp())
    markets = {"0xa": {"endDate": "2026-12-01T18:00:00Z"}}
    t = {"side": "BUY", "price": 0.4, "size": 20_000, "condition_id": "0xa"}
    trades = [
        {**t, "timestamp": end - 30 * 60},          # flagged: 30 min before end, $8k
        {**t, "timestamp": end - 3 * 3600},         # too early
        {**t, "timestamp": end + 60},               # after end
        {**t, "timestamp": end - 60, "price": 0.98},  # already decided
        {**t, "timestamp": end - 60, "side": "SELL"},
        {**t, "timestamp": end - 60, "size": 100},  # too small
    ]
    out = late_large_bets(trades, markets)
    assert len(out) == 1 and out[0]["_minutes_to_end"] == 30.0 and out[0]["_notional"] == 8000.0


def test_db_migration_adds_p_value_to_existing_grades_table(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE wallet_sport_grades (wallet TEXT, sport TEXT, graded_at TEXT, PRIMARY KEY (wallet, sport))")
    Database(path).init_schema()
    with sqlite3.connect(path) as conn:
        assert "p_value" in {r[1] for r in conn.execute("PRAGMA table_info(wallet_sport_grades)")}


# --- ledger ------------------------------------------------------------------------------------------


def test_resolved_payout_fee_and_pnl() -> None:
    m = {"closed": True, "outcomes": '["Up", "Down"]', "outcomePrices": '["1", "0"]'}
    assert resolved_payout(m, "Up") == 1.0 and resolved_payout(m, "down") == 0.0
    assert resolved_payout({**m, "closed": False}, "Up") is None
    assert resolved_payout({**m, "outcomePrices": '["0.5", "0.5"]'}, "Up") == 0.5
    assert market_fee_coeff({"feeSchedule": {"rate": 0.05}}) == 0.05
    assert market_fee_coeff({"feesEnabled": False}) == 0.0
    assert market_fee_coeff({}) == 0.05
    shares = 100 / 0.96
    assert taker_pnl(0.96, 1.0, 0.05) == pytest.approx(round(shares - 100 - shares * taker_fee_per_share(0.96, 0.05), 2))


def _sig(strategy: str, key: str, cid: str, pick: str, entry: float) -> dict:
    return {"strategy": strategy, "family": strategy.split(":")[0], "signal_key": key, "condition_id": cid,
            "token_id": "t", "market": f"market {cid}", "pick": pick, "entry": entry, "fee_coeff": 0.05,
            "end_ts": None, "model_prob": None, "detail": {"x": 1}}


@respx.mock
def test_record_settle_and_paper_flow(tmp_path: Path) -> None:
    db = _db(tmp_path)
    sigs = [_sig("sniper:95-97", "0xa|Yes", "0xa", "Yes", 0.96), _sig("btc5m:up", "1", "0xb", "Up", 0.52),
            _sig("insider-late:all", "0xc|No", "0xc", "No", 0.4)]
    assert record_strategy_signals(db, sigs, now_ts=1_000) == 3
    assert record_strategy_signals(db, sigs, now_ts=2_000) == 0  # first sighting only

    def gamma(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("closed") != "true":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[
            {"conditionId": "0xa", "closed": True, "outcomes": '["Yes", "No"]', "outcomePrices": '["0", "1"]'},
            {"conditionId": "0xb", "closed": True, "outcomes": '["Up", "Down"]', "outcomePrices": '["1", "0"]'},
        ])

    respx.get(f"{GAMMA_BASE}/markets").mock(side_effect=gamma)
    assert settle_strategy_signals(db) == 2
    rec = {r["strategy"]: r for r in strategy_track_record(db)}
    assert (rec["sniper:95-97"]["losses"], rec["btc5m:up"]["wins"], rec["insider-late:all"]["pending"]) == (1, 1, 1)
    s = paper_summary(db)
    assert {f["strategy"] for f in s["families"]} == {"sniper", "btc5m", "insider-late"}
    sn = next(r for r in s["strategies"] if r["strategy"] == "sniper:95-97")
    assert sn["worst_loss"] == pytest.approx(-100 - (100 / 0.96) * taker_fee_per_share(0.96, 0.05), abs=0.01)


def test_backtest_stats_reports_skew() -> None:
    trades = [{"entry": 0.96, "fee_coeff": 0.05, "won": True, "pnl": taker_pnl(0.96, 1, 0.05)} for _ in range(20)]
    trades.append({"entry": 0.96, "fee_coeff": 0.05, "won": False, "pnl": taker_pnl(0.96, 0, 0.05)})
    st = backtest_stats(trades)
    assert st["trades"] == 21 and st["wins"] == 20
    assert st["wins_to_cover_loss"] > 20  # one loss costs more than all 20 wins made
    assert st["roi_pct"] < 0
    assert backtest_stats([])["trades"] == 0


# --- sniper ------------------------------------------------------------------------------------------


def test_sniper_trade_picks_the_favourite_side() -> None:
    m = {"question": "q", "closed": True, "outcomes": '["Yes", "No"]', "outcomePrices": '["0", "1"]',
         "feeSchedule": {"rate": 0.05}}
    t = sniper.sniper_trade(m, 0.03, slippage=0.005)  # NO priced 0.97
    assert t["pick"] == "No" and t["won"] and t["entry"] == 0.975 and t["band"] == "97-99"
    assert sniper.sniper_trade(m, 0.5, slippage=0.0) is None


@respx.mock
def test_scan_sniper_records_asks_in_band() -> None:
    respx.get(f"{GAMMA_BASE}/markets").mock(return_value=httpx.Response(200, json=[
        {"conditionId": "0xs", "question": "Will X?", "outcomes": '["Yes", "No"]', "clobTokenIds": '["y", "n"]',
         "endDate": "2026-12-01T18:00:00Z", "feeSchedule": {"rate": 0.01}},
    ]))
    respx.post(f"{CLOB_BASE}/books").mock(return_value=httpx.Response(200, json=[
        {"asset_id": "y", "asks": [{"price": "0.96", "size": "500"}]},
        {"asset_id": "n", "asks": [{"price": "0.05", "size": "500"}]},
    ]))
    sigs, st = sniper.scan_sniper()
    assert st["tokens"] == 2 and len(sigs) == 1
    assert (sigs[0]["strategy"], sigs[0]["pick"], sigs[0]["fee_coeff"]) == ("sniper:95-97", "Yes", 0.01)


@respx.mock
def test_backtest_sniper_end_to_end() -> None:
    respx.get(f"{GAMMA_BASE}/markets").mock(return_value=httpx.Response(200, json=[
        {"conditionId": "0x1", "question": "A", "closed": True, "outcomes": '["Yes", "No"]', "outcomePrices": '["1", "0"]',
         "clobTokenIds": '["a1", "a2"]', "closedTime": "2026-11-20 12:00:00+00", "feeSchedule": {"rate": 0.05}},
        {"conditionId": "0x2", "question": "B", "closed": True, "outcomes": '["Yes", "No"]', "outcomePrices": '["0", "1"]',
         "clobTokenIds": '["b1", "b2"]', "closedTime": "2026-11-20 12:00:00+00", "feeSchedule": {"rate": 0.05}},
    ]))

    def hist(request: httpx.Request) -> httpx.Response:
        p = 0.96 if request.url.params["market"] == "a1" else 0.955
        return httpx.Response(200, json={"history": [{"t": int(request.url.params["endTs"]) - 30, "p": p}]})

    respx.get(f"{CLOB_BASE}/prices-history").mock(side_effect=hist)
    res = sniper.backtest_sniper(days=14, max_markets=10, throttle_s=0, now=datetime(2026, 11, 30, tzinfo=timezone.utc))
    assert res["all"]["trades"] == 2 and res["all"]["wins"] == 1
    assert res["worst"][0]["market"] == "B"


# --- btc 5m ------------------------------------------------------------------------------------------


def _candles(closes: list[float], start: int = 0) -> list[dict]:
    return [{"t": start + 60 * i, "o": c, "h": c + 1, "l": c - 1, "c": c, "v": 1.0} for i, c in enumerate(closes)]


def test_indicators_vote_with_trend() -> None:
    up = _candles([100 + i for i in range(40)])
    v = indicator_votes(up)
    assert v == {"rsi": 1, "momentum": 1, "vwap": 1, "sma": 1} and decide(v) == "Up"
    down = _candles([200 - i for i in range(40)])
    assert decide(indicator_votes(down)) == "Down"
    assert decide({"rsi": 1, "momentum": -1, "vwap": 0, "sma": 0}) is None
    assert decide({"rsi": 1, "momentum": 1, "vwap": -1, "sma": 0}) == "Up"
    assert rsi([1.0] * 20) == 50.0
    assert indicator_votes(up[:10]) == {"rsi": 0, "momentum": 0, "vwap": 0, "sma": 0}


@respx.mock
def test_backtest_btc5m_end_to_end() -> None:
    end_ts = 1_800_000_000
    end = end_ts - 600 - (end_ts - 600) % 300
    first = end - 3600  # 12 rounds
    closes = [100 + 0.5 * i for i in range((end - first) // 60 + 61)]
    rows = [[c["t"], c["l"], c["h"], c["o"], c["c"], c["v"]] for c in _candles(closes, start=first - 3600)]
    respx.get(COINBASE_CANDLES).mock(return_value=httpx.Response(200, json=rows))

    def events(request: httpx.Request) -> httpx.Response:
        out = []
        for slug in request.url.params.get_list("slug"):
            start = int(slug.rsplit("-", 1)[-1])
            won_up = (start // 300) % 2 == 0
            out.append({"slug": slug, "markets": [{
                "conditionId": f"0x{start}", "closed": True, "outcomes": '["Up", "Down"]',
                "outcomePrices": '["1", "0"]' if won_up else '["0", "1"]', "clobTokenIds": f'["u{start}", "d{start}"]',
            }]})
        return httpx.Response(200, json=out)

    respx.get(f"{GAMMA_BASE}/events").mock(side_effect=events)
    respx.get(f"{CLOB_BASE}/prices-history").mock(
        side_effect=lambda r: httpx.Response(200, json={"history": [{"t": int(r.url.params["endTs"]) - 90, "p": 0.5}]})
    )
    res = btc5m.backtest_btc5m(days=1 / 24, end_ts=end_ts, throttle_s=0)
    assert res["counts"]["rounds"] == 12 and res["counts"]["markets"] == 12
    assert res["all"]["trades"] == 12 and res["by_side"]["Up"]["trades"] == 12  # steady uptrend: always Up
    assert res["all"]["wins"] == 6 and res["base_rate_up_pct"] == 50.0
    assert res["all"]["breakeven_rate"] > 51.0  # 0.51 entry plus the 5% fee share
    assert res["all"]["roi_pct"] < 0


# --- dashboard ---------------------------------------------------------------------------------------


def test_strategies_api(tmp_path: Path, monkeypatch) -> None:
    from whale_tracker import dashboard

    db = _db(tmp_path)
    record_strategy_signals(db, [_sig("insider-late:all", "0xc|No", "0xc", "No", 0.4)])
    monkeypatch.setattr(dashboard, "db", db)
    client = TestClient(dashboard.app)
    body = client.get("/api/strategies").json()
    assert set(body) == {"record", "signals", "backtests", "timing_wallets"}
    assert body["signals"][0]["strategy"] == "insider-late:all" and json.loads(body["signals"][0]["detail"]) == {"x": 1}
    wx = client.get("/api/weather").json()
    assert {"signals", "record", "ensemble_signals", "ensemble_record"} <= set(wx)
    html = client.get("/").text
    assert "Strategy backtests" in html and "Late large bets" in html and "/api/strategies" in html


@respx.mock
def test_wallet_timing_marks_capped_history_truncated(tmp_path: Path) -> None:
    from whale_tracker.collectors.insider_timing import get_wallet_timing
    from whale_tracker.collectors.polymarket import DATA_V2_BASE

    db = _db(tmp_path)
    win = {"avg_price": 0.5, "total_size": 100, "current_price": 1}
    respx.get(f"{DATA_V2_BASE}/positions").mock(return_value=httpx.Response(
        200, json={"data": [win] * 100, "pagination": {"has_more": True, "next_cursor": "c"}}))
    with httpx.Client() as client:
        rec = get_wallet_timing(db, client, "0xw")
    assert rec["truncated"] == 1 and rec["n_resolved"] == 1000 and rec["p_value"] < 1e-6
    assert get_wallet_timing(db, None, "0xw")["truncated"] == 1  # served from cache
