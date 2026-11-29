from pathlib import Path

import httpx
import pytest
import respx

from whale_tracker.collectors.polymarket import CLOB_BASE, GAMMA_BASE, taker_fee_per_share
from whale_tracker.sports_backtest import (
    download_pmdata_l2_parquet,
    run_sports_backtest,
    simulate_swing_hedge,
)


def _make_bars(prices: list[float], start_ts: int = 1795800000) -> list[dict[str, float]]:
    return [{"t": start_ts + i * 60, "p": p} for i, p in enumerate(prices)]


def test_simulate_swing_hedge_double_touch() -> None:
    # First 2 bars (10% of 20) median = 0.72 -> pre-game favorite
    # Dips to 0.35 -> enters 100 / 0.35 shares; later rallies to 0.60 (opp=0.40 <= 0.45)
    prices = [0.70, 0.74, 0.65, 0.50, 0.35, 0.42, 0.52, 0.60] + [0.80] * 12
    bars = _make_bars(prices)
    res = simulate_swing_hedge(bars, entry_price=0.35, hedge_price=0.45, stake_usd=100.0, fav_won=True)

    assert res["qualified"] is True
    assert res["triggered"] is True
    assert res["double_touch"] is True
    assert res["entry_fill"] == 0.35
    assert res["hedge_fill"] == 0.4

    shares = 100.0 / 0.35
    expected_maker = round(shares * (1.0 - 0.35 - 0.40), 2)
    fee = shares * (taker_fee_per_share(0.35, 0.05) + taker_fee_per_share(0.40, 0.05))
    expected_taker = round(expected_maker - fee, 2)
    assert res["maker_pnl"] == expected_maker
    assert res["taker_pnl"] == expected_taker
    assert res["taker_pnl"] < res["maker_pnl"]


def test_simulate_swing_hedge_single_touch_win_and_loss() -> None:
    # Favorite dips to 0.30 and never rallies >= 0.55
    prices = [0.72, 0.72, 0.60, 0.45, 0.30, 0.25, 0.20, 0.10] + [0.05] * 12
    bars = _make_bars(prices)

    loss_res = simulate_swing_hedge(bars, entry_price=0.35, hedge_price=0.45, stake_usd=100.0, fav_won=False)
    assert loss_res["triggered"] is True
    assert loss_res["double_touch"] is False
    assert loss_res["maker_pnl"] == -100.0
    assert loss_res["taker_pnl"] < -100.0

    win_res = simulate_swing_hedge(bars, entry_price=0.35, hedge_price=0.45, stake_usd=100.0, fav_won=True)
    assert win_res["double_touch"] is False
    assert win_res["maker_pnl"] == pytest.approx(round((100.0 / 0.30) * 0.70, 2), abs=0.02)


def test_simulate_swing_hedge_skips_non_favorites() -> None:
    coinflip = _make_bars([0.50, 0.51] + [0.30, 0.70] * 9)
    heavy_fav = _make_bars([0.92, 0.90] + [0.30, 0.70] * 9)

    assert simulate_swing_hedge(coinflip)["qualified"] is False
    assert simulate_swing_hedge(heavy_fav)["qualified"] is False


@respx.mock
def test_run_sports_backtest_grid_search_and_l2_mocked(tmp_path: Path, monkeypatch) -> None:
    from whale_tracker.config import settings

    monkeypatch.setattr(settings, "pmdata_api_key", "")
    monkeypatch.setattr(settings, "l2_cache_dir", tmp_path / "l2")

    events_payload = [
        {
            "slug": "nba-lal-bos-2026-11-28",
            "endDate": "2026-11-28T05:00:00Z",
            "markets": [
                {
                    "conditionId": "cond_nba_1",
                    "slug": "nba-lal-bos-2026-11-28",
                    "question": "Lakers vs. Celtics",
                    "sportsMarketType": "moneyline",
                    "closedTime": "2026-11-28 04:30:00+00",
                    "endDate": "2026-11-28T05:00:00Z",
                    "outcomePrices": '["1", "0"]',
                    "clobTokenIds": '["tok_fav", "tok_opp"]',
                }
            ],
        }
    ]

    fav_prices = [0.70, 0.72, 0.60, 0.35, 0.45, 0.62, 0.80, 0.95, 0.99, 0.99, 1.0, 1.0]
    opp_prices = [round(1.0 - p, 4) for p in fav_prices]
    start_ts = 1795830000
    fav_hist = {"history": [{"t": start_ts + i * 60, "p": p} for i, p in enumerate(fav_prices)]}
    opp_hist = {"history": [{"t": start_ts + i * 60, "p": p} for i, p in enumerate(opp_prices)]}

    def handle_hist(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("market") == "tok_fav":
            return httpx.Response(200, json=fav_hist)
        return httpx.Response(200, json=opp_hist)

    respx.get(f"{GAMMA_BASE}/events").mock(return_value=httpx.Response(200, json=events_payload))
    respx.get(f"{CLOB_BASE}/prices-history").mock(side_effect=handle_hist)

    runs = run_sports_backtest(sport="nba", max_markets=10, grid_search=True)
    assert len(runs) == 12  # 4 entry x 3 hedge
    assert all(r["sport"] == "nba" and r["markets_scanned"] == 1 for r in runs)
    dt_runs = [r for r in runs if r["entry_price"] == 0.35 and r["hedge_price"] == 0.45]
    assert len(dt_runs) == 1
    assert dt_runs[0]["trades_triggered"] == 1
    assert dt_runs[0]["double_touch_rate"] == 100.0
    assert dt_runs[0]["maker_pnl"] > dt_runs[0]["taker_pnl"] > 0

    # Test optional PMData L2 download
    respx.get("https://api.pmdata.dev/v1/polymarket/l2/2026/11/28/nba-lal-bos-2026-11-28.parquet").mock(
        return_value=httpx.Response(200, content=b"PAR1MOCK")
    )
    with httpx.Client() as client:
        pq_path = download_pmdata_l2_parquet(
            client,
            slug="nba-lal-bos-2026-11-28",
            date_str="2026-11-28T05:00:00Z",
            cache_dir=tmp_path / "l2",
            api_key="demo_pmdata_key",
        )
    assert pq_path is not None and pq_path.read_bytes() == b"PAR1MOCK"
