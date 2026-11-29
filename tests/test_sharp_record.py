from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest
import respx

from whale_tracker.collectors.polymarket import CLOB_BASE, GAMMA_BASE, taker_fee_per_share
from whale_tracker.collectors.sharp_record import (
    record_consensus_signals,
    settle_pnl,
    sharp_track_record,
    update_signal_outcomes,
)
from whale_tracker.db import Database

GAME_START = 1_795_900_000
PRE_GAME_SIGNAL = GAME_START - 3_600
IN_GAME_SIGNAL = GAME_START + 1_200


def _signal(cid: str, outcome: str, wallets: int = 3, usd: float = 5_000.0, px: float = 0.50, sport: str = "nba") -> dict:
    return {
        "condition_id": cid, "outcome": outcome, "sport": sport, "title": f"{cid} game",
        "sharp_wallets": wallets, "sharp_usd": usd, "avg_price": px,
    }


def _market(cid: str, closed: bool, prices: list[str], outcomes: tuple[str, str] = ("Lakers", "Celtics")) -> dict:
    return {
        "conditionId": cid,
        "outcomes": f'["{outcomes[0]}", "{outcomes[1]}"]',
        "clobTokenIds": f'["{cid}_t0", "{cid}_t1"]',
        "outcomePrices": f'["{prices[0]}", "{prices[1]}"]',
        "gameStartTime": datetime.fromtimestamp(GAME_START, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00"),
        "closed": closed,
    }


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    d = Database(tmp_path / "t.db")
    d.init_schema()
    return d


def test_settle_pnl_win_loss_void() -> None:
    shares = 100.0 / 0.40
    fee = shares * taker_fee_per_share(0.40, 0.05)
    assert settle_pnl(0.40, 1.0) == pytest.approx(round(shares - 100.0 - fee, 2))
    assert settle_pnl(0.40, 0.0) == pytest.approx(round(-100.0 - fee, 2))
    assert settle_pnl(0.40, 0.5) == pytest.approx(round(shares * 0.5 - 100.0 - fee, 2))


def test_record_consensus_signals_keeps_first_seen_and_peak(db: Database) -> None:
    assert record_consensus_signals(db, [_signal("c1", "Lakers", wallets=3, usd=4_000)], now_ts=100) == 1
    assert record_consensus_signals(db, [_signal("c1", "Lakers", wallets=5, usd=9_000)], now_ts=200) == 0
    assert record_consensus_signals(db, [_signal("c1", "Lakers", wallets=4, usd=6_000)], now_ts=300) == 0
    with db.connect() as conn:
        r = dict(conn.execute("SELECT * FROM sharp_signal_outcomes").fetchone())
    assert r["first_seen_ts"] == 100 and r["first_wallets"] == 3
    assert r["max_wallets"] == 5 and r["sharp_usd"] == 9_000
    assert r["result"] == "PENDING"


@respx.mock
def test_update_signal_outcomes_prices_clv_and_settles(db: Database) -> None:
    record_consensus_signals(db, [_signal("pre", "Lakers", px=0.48)], now_ts=PRE_GAME_SIGNAL)
    record_consensus_signals(db, [_signal("live", "celtics", px=0.30)], now_ts=IN_GAME_SIGNAL)  # case-insensitive
    record_consensus_signals(db, [_signal("open", "Lakers", px=0.60)], now_ts=PRE_GAME_SIGNAL)

    def markets(request: httpx.Request) -> httpx.Response:
        closed = request.url.params["closed"] == "true"
        rows = [_market("pre", True, ["1", "0"]), _market("live", True, ["1", "0"])] if closed else [
            _market("open", False, ["0.62", "0.38"])
        ]
        return httpx.Response(200, json=rows)

    def history(request: httpx.Request) -> httpx.Response:
        tok = request.url.params["market"]
        start = int(request.url.params["startTs"])
        price = {"pre_t0": 0.50, "live_t1": 0.33, "open_t0": 0.61}[tok]
        # "pre" drifts from 0.50 at the signal to 0.56 by tip-off (+6c closing-line value)
        path = [price if i < 30 or tok != "pre_t0" else 0.56 for i in range(61)]
        return httpx.Response(200, json={"history": [{"t": start + 60 * i, "p": p} for i, p in enumerate(path)]})

    respx.get(f"{GAMMA_BASE}/markets").mock(side_effect=markets)
    respx.get(f"{CLOB_BASE}/prices-history").mock(side_effect=history)

    with httpx.Client() as client:
        stats = update_signal_outcomes(db, client=client, now_ts=GAME_START + 20_000)
    assert stats == {"pending": 3, "priced": 3, "clv": 2, "settled": 2}

    with db.connect() as conn:
        rows = {r["condition_id"]: dict(r) for r in conn.execute("SELECT * FROM sharp_signal_outcomes")}

    pre = rows["pre"]
    assert pre["in_game"] == 0 and pre["signal_price"] == 0.50 and pre["close_price"] == 0.56
    assert pre["clv_cents"] == pytest.approx(6.0)
    assert pre["result"] == "WIN" and pre["pnl_per_100"] == settle_pnl(0.50, 1.0)

    live = rows["live"]
    assert live["in_game"] == 1 and live["close_price"] is None and live["clv_cents"] is None
    assert live["result"] == "LOSS" and live["pnl_per_100"] == settle_pnl(0.33, 0.0)

    still_open = rows["open"]
    assert still_open["result"] == "PENDING" and still_open["clv_cents"] == pytest.approx(0.0)

    # Settled rows are not re-fetched on the next pass
    with httpx.Client() as client:
        assert update_signal_outcomes(db, client=client, now_ts=GAME_START + 30_000)["pending"] == 1

    rec = sharp_track_record(db)
    overall = rec[0]
    assert overall["group"] == "ALL" and overall["signals"] == 3 and overall["pending"] == 1
    assert (overall["wins"], overall["losses"]) == (1, 1)
    assert overall["pnl_usd"] == pytest.approx(settle_pnl(0.50, 1.0) + settle_pnl(0.33, 0.0))
    assert overall["avg_clv_cents"] == pytest.approx(3.0) and overall["clv_n"] == 2
    assert rec[1]["group"] == "nba"


def test_update_signal_outcomes_no_pending_makes_no_calls(db: Database) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(f"{GAMMA_BASE}/markets")
        assert update_signal_outcomes(db)["pending"] == 0
        assert route.call_count == 0
    assert sharp_track_record(db) == []
