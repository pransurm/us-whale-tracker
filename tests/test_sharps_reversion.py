from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx

from whale_tracker.collectors.polymarket import CLOB_BASE, DATA_V2_BASE, GAMMA_BASE, taker_fee_per_share
from whale_tracker.collectors.sharp_wallets import (
    GRADE_NO_EDGE,
    GRADE_SHARP,
    GRADE_UNPROVEN,
    compute_sharp_consensus,
    fetch_resolved_positions,
    grade_bets,
    scan_sports_sharps,
    sport_of,
)
from whale_tracker.db import Database, make_hash
from whale_tracker.sports_backtest import run_reversion_backtest, simulate_shock_reversion


def _pos(pnl: float, won: bool, slug: str = "nba-lal-bos-2026-11-01", cost: float = 100.0) -> dict:
    return {
        "event_slug": slug,
        "avg_price": 0.5,
        "total_size": cost / 0.5,
        "total_pnl": pnl,
        "current_price": 1.0 if won else 0.0,
    }


def _sharp_record(n: int = 30, slug: str = "nba-lal-bos-2026-11-01") -> list[dict]:
    # 2/3 wins at +60%, 1/3 losses at -40% -> mean return +26.7%, t ~ 3
    return [_pos(60.0, True, slug) if i % 3 else _pos(-40.0, False, slug) for i in range(n)]


# --- grading -----------------------------------------------------------------------------------------


def test_grade_bets_sharp_unproven_and_no_edge() -> None:
    sharp = grade_bets(_sharp_record(30), min_bets=25, min_shrunk_roi=0.03, min_t=2.0)
    assert sharp["grade"] == GRADE_SHARP
    assert sharp["n_bets"] == 30
    assert sharp["roi"] == pytest.approx(0.2667, abs=1e-4)
    assert sharp["shrunk_roi"] == pytest.approx(0.2667 * 30 / 55, abs=1e-3)
    assert sharp["t_stat"] >= 2.0
    assert sharp["luck_z"] > 0  # won 20/30 at 0.50 entries

    assert grade_bets(_sharp_record(10), min_bets=25)["grade"] == GRADE_UNPROVEN

    coin = [_pos(50.0, True) if i % 2 else _pos(-50.0, False) for i in range(40)]
    flat = grade_bets(coin, min_bets=25, min_shrunk_roi=0.03, min_t=2.0)
    assert flat["grade"] == GRADE_NO_EDGE
    assert flat["roi"] == 0.0


def test_grade_bets_counts_unredeemed_losses_and_skips_dust() -> None:
    winners_only = _sharp_record(30)[1::3] * 2  # every bet a winner
    with_losses = winners_only + [_pos(-100.0, False) for _ in range(20)]
    assert grade_bets(with_losses)["roi"] < grade_bets(winners_only)["roi"]

    dust = [_pos(5.0, True, cost=10.0) for _ in range(50)]  # below $20 cost floor
    assert grade_bets(dust)["n_bets"] == 0


def test_sport_of_uses_slug_prefix() -> None:
    codes = {"nba", "cs2", "lal"}
    assert sport_of("nba-phi-hou-2026-11-28", codes) == "nba"
    assert sport_of("cs2-nip-mibr-2026-11-29", codes) == "cs2"
    assert sport_of("presidential-election-winner-2028", codes) is None
    assert sport_of(None, codes) is None


@respx.mock
def test_fetch_resolved_positions_paginates_both_statuses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        status = request.url.params["status"]
        if status == "CLOSED" and "cursor" not in request.url.params:
            return httpx.Response(
                200, json={"data": [{"id": "c1"}], "pagination": {"has_more": True, "next_cursor": "abc"}}
            )
        if status == "CLOSED":
            assert request.url.params["cursor"] == "abc"
            return httpx.Response(200, json={"data": [{"id": "c2"}], "pagination": {"has_more": False}})
        return httpx.Response(200, json={"data": [{"id": "r1"}], "pagination": {"has_more": False}})

    route = respx.get(f"{DATA_V2_BASE}/positions").mock(side_effect=handler)
    with httpx.Client() as client:
        rows = fetch_resolved_positions(client, "0xabc")
    assert [r["id"] for r in rows] == ["c1", "c2", "r1"]
    assert route.call_count == 3


# --- live-scan wiring (mocked) -----------------------------------------------------------------------


@respx.mock
def test_scan_sports_sharps_grades_caches_and_ignores_non_sports(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.db")
    db.init_schema()
    now = int(datetime.now(timezone.utc).timestamp())

    respx.get(f"{GAMMA_BASE}/sports").mock(return_value=httpx.Response(200, json=[{"sport": "nba"}, {"sport": "cs2"}]))
    trades = {
        "data": [
            {"proxy_wallet": "0xSHARP", "event_slug": "nba-phi-hou-2026-11-29", "condition_id": "c1", "outcome": "76ers",
             "side": "BUY", "price": 0.40, "size": 5000, "timestamp": now, "transaction_hash": "0x1", "title": "76ers vs. Rockets"},
            {"proxy_wallet": "0xNEWBIE", "event_slug": "nba-phi-hou-2026-11-29", "condition_id": "c1", "outcome": "Rockets",
             "side": "BUY", "price": 0.60, "size": 2000, "timestamp": now, "transaction_hash": "0x2", "title": "76ers vs. Rockets"},
            {"proxy_wallet": "0xPOL", "event_slug": "presidential-election-winner-2028", "condition_id": "c9", "outcome": "Yes",
             "side": "BUY", "price": 0.30, "size": 9000, "timestamp": now, "transaction_hash": "0x3", "title": "Election"},
        ],
        "pagination": {"has_more": False},
    }
    trades_route = respx.get(f"{DATA_V2_BASE}/trades").mock(return_value=httpx.Response(200, json=trades))

    def positions(request: httpx.Request) -> httpx.Response:
        wallet = request.url.params["user"]
        data = _sharp_record(30) if wallet == "0xsharp" else _sharp_record(5)
        if request.url.params["status"] == "REDEEMABLE":
            data = []
        return httpx.Response(200, json={"data": data, "pagination": {"has_more": False}})

    pos_route = respx.get(f"{DATA_V2_BASE}/positions").mock(side_effect=positions)

    rows = scan_sports_sharps(db, min_trade_usd=500, max_new_wallets=10)
    assert trades_route.calls[0].request.url.params["filter_type"] == "CASH"
    by_wallet = {r["wallet"]: r for r in rows}
    assert set(by_wallet) == {"0xsharp", "0xnewbie"}  # election trade dropped
    assert by_wallet["0xsharp"]["grade"] == GRADE_SHARP and by_wallet["0xsharp"]["sport"] == "nba"
    assert by_wallet["0xnewbie"]["grade"] == GRADE_UNPROVEN
    assert by_wallet["0xsharp"]["notional_usd"] == 2000.0

    calls_after_first = pos_route.call_count
    scan_sports_sharps(db, min_trade_usd=500, max_new_wallets=10)
    assert pos_route.call_count == calls_after_first  # grades served from SQLite cache


@respx.mock
def test_scan_sports_sharps_respects_new_wallet_cap(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.db")
    db.init_schema()
    respx.get(f"{GAMMA_BASE}/sports").mock(return_value=httpx.Response(200, json=[{"sport": "nba"}]))
    trades = [
        {"proxy_wallet": f"0x{i}", "event_slug": "nba-a-b-2026-11-29", "condition_id": "c", "outcome": "A",
         "side": "BUY", "price": 0.5, "size": 2000 + i, "timestamp": 1, "transaction_hash": f"h{i}"}
        for i in range(5)
    ]
    respx.get(f"{DATA_V2_BASE}/trades").mock(return_value=httpx.Response(200, json={"data": trades}))
    respx.get(f"{DATA_V2_BASE}/positions").mock(
        return_value=httpx.Response(200, json={"data": [], "pagination": {"has_more": False}})
    )
    rows = scan_sports_sharps(db, min_trade_usd=500, max_new_wallets=2, since_ts=0)
    assert len(rows) == 2


# --- consensus ---------------------------------------------------------------------------------------


def _sharp_trade(wallet: str, outcome: str, side: str, usd: float, ts: int, grade: str = GRADE_SHARP) -> dict:
    return {
        "dedup_hash": make_hash(wallet, outcome, side, usd, ts),
        "wallet": wallet, "sport": "nba", "grade": grade, "n_bets": 40, "shrunk_roi": 0.1, "t_stat": 2.5,
        "condition_id": "cond1", "event_slug": "nba-x-y", "title": "X vs. Y", "outcome": outcome,
        "side": side, "price": 0.45, "notional_usd": usd, "trade_ts": ts,
    }


def test_compute_sharp_consensus_nets_sells_and_filters_opposition(tmp_path: Path) -> None:
    db = Database(tmp_path / "t.db")
    db.init_schema()
    now = int(datetime.now(timezone.utc).timestamp())
    db.insert_ignore(
        "sports_sharp_trades",
        [
            _sharp_trade("w1", "X", "BUY", 1500, now),
            _sharp_trade("w2", "X", "BUY", 1000, now),
            _sharp_trade("w3", "X", "BUY", 800, now),
            _sharp_trade("w4", "X", "BUY", 900, now),
            _sharp_trade("w4", "X", "SELL", 1200, now),  # w4 nets short -> not counted
            _sharp_trade("w5", "X", "BUY", 99_000, now, grade=GRADE_NO_EDGE),  # not a sharp
            _sharp_trade("w6", "X", "BUY", 5000, now - 3 * 86400),  # outside 24h
        ],
    )
    sig = compute_sharp_consensus(db, hours=24, min_wallets=3, min_usd=2000)
    assert len(sig) == 1
    assert sig[0]["outcome"] == "X" and sig[0]["sharp_wallets"] == 3 and sig[0]["sharp_usd"] == 3300.0

    # Heavy sharp money on the other side kills the signal
    db.insert_ignore("sports_sharp_trades", [_sharp_trade("w7", "Y", "BUY", 2000, now)])
    assert compute_sharp_consensus(db, hours=24, min_wallets=3, min_usd=2000) == []


# --- shock reversion ---------------------------------------------------------------------------------


def _bars(prices: list[float], start: int = 1795830000) -> list[dict[str, float]]:
    return [{"t": start + i * 60, "p": p} for i, p in enumerate(prices)]


def _noise(n: int, base: float = 0.55) -> list[float]:
    return [round(base + 0.005 * (i % 2), 4) for i in range(n)]


def test_shock_reversion_fades_spike_and_exits_on_revert() -> None:
    prices = _noise(16) + [0.635, 0.59] + _noise(6, base=0.59)
    trades = simulate_shock_reversion(_bars(prices), window_bars=10, z_entry=3.0, hold_bars=15, stake_usd=100.0)
    assert len(trades) == 1
    t = trades[0]
    assert t["direction"] == "FADE_SPIKE" and t["exit_reason"] == "revert"
    assert t["entry"] == pytest.approx(0.365) and t["exit"] == pytest.approx(0.41)

    shares = 100.0 / 0.365
    assert t["maker_pnl"] == pytest.approx(round(shares * 0.045, 2), abs=0.01)
    costs = taker_fee_per_share(0.365, 0.05) + taker_fee_per_share(0.41, 0.05) + 0.02
    assert t["taker_pnl"] == pytest.approx(round(shares * (0.045 - costs), 2), abs=0.01)
    assert t["taker_pnl"] < t["maker_pnl"]


def test_shock_reversion_fades_drop_and_settles_without_exit_fee() -> None:
    prices = _noise(16) + [0.47, 0.46, 0.45]  # drop, no revert, series ends -> settlement
    trades = simulate_shock_reversion(_bars(prices), hold_bars=15)
    assert len(trades) == 1
    t = trades[0]
    assert t["direction"] == "FADE_DROP" and t["exit_reason"] == "settlement"
    shares = 100.0 / t["entry"]
    entry_cost = taker_fee_per_share(t["entry"], 0.05) + 0.01
    assert t["taker_pnl"] == pytest.approx(round(t["maker_pnl"] - shares * entry_cost, 2), abs=0.01)


def test_shock_reversion_skips_moves_outside_price_band_and_small_moves() -> None:
    near_resolved = _noise(16, base=0.86) + [0.95] + [0.95] * 5
    assert simulate_shock_reversion(_bars(near_resolved)) == []
    assert simulate_shock_reversion(_bars(_noise(40))) == []
    assert simulate_shock_reversion(_bars([0.5] * 5)) == []


def test_shock_reversion_timeout_exit() -> None:
    prices = _noise(16) + [0.635] + [0.63] * 20
    trades = simulate_shock_reversion(_bars(prices), hold_bars=5)
    assert len(trades) == 1 and trades[0]["exit_reason"] == "timeout"
    assert trades[0]["exit_idx"] - trades[0]["entry_idx"] == 5


@respx.mock
def test_run_reversion_backtest_uses_in_game_bars_only() -> None:
    start_ts = 1795830000
    game_start = datetime.fromtimestamp(start_ts + 30 * 60, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00")
    closed = datetime.fromtimestamp(start_ts + 90 * 60, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00")
    events = [
        {
            "slug": "nba-a-b",
            "markets": [
                {
                    "conditionId": "cond_a",
                    "slug": "nba-a-b",
                    "sportsMarketType": "moneyline",
                    "gameStartTime": game_start,
                    "closedTime": closed,
                    "clobTokenIds": '["tok_a", "tok_b"]',
                }
            ],
        }
    ]
    # A pre-game shock at bar 20 must be ignored; the in-game shock at bar 46 is traded
    prices = _noise(20) + [0.65] + _noise(25) + [0.635, 0.59] + _noise(40, base=0.59)
    hist = {"history": [{"t": start_ts + i * 60, "p": p} for i, p in enumerate(prices)]}
    respx.get(f"{GAMMA_BASE}/events").mock(return_value=httpx.Response(200, json=events))
    respx.get(f"{CLOB_BASE}/prices-history").mock(return_value=httpx.Response(200, json=hist))

    runs = run_reversion_backtest(sport="nba", max_markets=5, grid_search=True)
    assert len(runs) == 9
    assert all(r["markets_scanned"] == 1 and r["in_game_markets"] == 1 for r in runs)
    base = next(r for r in runs if r["z_entry"] == 3.0 and r["hold_bars"] == 15)
    assert base["trades"] == 1 and base["reverts"] == 1
    assert base["maker_pnl"] > base["taker_pnl"]
