from datetime import datetime, timezone
import math
from pathlib import Path

import httpx
import pytest
import respx

from whale_tracker.collectors.polymarket import CLOB_BASE, GAMMA_BASE, taker_fee_per_share
from whale_tracker.collectors.weather import (
    OPEN_METEO_URL,
    STATION_INFO_URL,
    bucket_bounds,
    bucket_label,
    bucket_probability,
    lead_sigma_f,
    model_mu_sigma,
    net_edge,
    parse_temperature_question,
    record_weather_signals,
    scan_weather_edges,
    settle_weather_signals,
    station_from_source,
    weather_track_record,
)
from whale_tracker.db import Database


@pytest.mark.parametrize(
    "q, expect",
    [
        ("Will the highest temperature in Houston be between 80-81°F on December 1?",
         {"metric": "high", "unit": "F", "comparison": "between", "lo": 80, "hi": 81, "city": "Houston", "month": 12, "day": 1}),
        ("Will the highest temperature in Houston be 84°F or higher on December 1?",
         {"comparison": "at_least", "lo": 84}),
        ("Will the lowest temperature in New York City be 37°F or below on December 1?",
         {"metric": "low", "comparison": "at_most", "hi": 37, "city": "New York City"}),
        ("Will the highest temperature in Amsterdam be 7°C on December 1?",
         {"unit": "C", "comparison": "exactly", "lo": 7}),
        ("Will the lowest temperature in Moscow be -3°C or below on January 4?",
         {"metric": "low", "unit": "C", "comparison": "at_most", "hi": -3, "month": 1, "day": 4}),
    ],
)
def test_parse_temperature_question(q: str, expect: dict) -> None:
    parsed = parse_temperature_question(q)
    assert parsed is not None
    for k, v in expect.items():
        assert parsed[k] == v, k


def test_parse_rejects_non_temperature_questions() -> None:
    assert parse_temperature_question("Will it rain in London on December 1?") is None
    assert parse_temperature_question("Will Bitcoin hit 100k?") is None


def test_bounds_labels_and_station() -> None:
    p = parse_temperature_question("Will the highest temperature in Houston be between 80-81°F on December 1?")
    assert bucket_bounds(p) == (79.5, 81.5) and bucket_label(p) == "80-81°F"
    hi = parse_temperature_question("Will the highest temperature in Houston be 84°F or higher on December 1?")
    assert bucket_bounds(hi) == (83.5, math.inf) and bucket_label(hi) == "84°F or higher"
    lo = parse_temperature_question("Will the lowest temperature in Paris be 2°C or below on December 1?")
    assert bucket_bounds(lo) == (-math.inf, 2.5)

    assert station_from_source("https://aviationweather.gov/api/data/metar?ids=KHOU&format=raw&hours=30") == "KHOU"
    assert station_from_source("https://www.wunderground.com/history/daily/gb/london/EGLC") == "EGLC"
    assert station_from_source("https://example.com/") is None
    assert station_from_source(None) is None


def test_probability_model() -> None:
    assert bucket_probability(70.0, 2.0, -math.inf, math.inf) == pytest.approx(1.0)
    assert bucket_probability(70.0, 2.0, 70.0, math.inf) == pytest.approx(0.5)
    assert bucket_probability(70.0, 2.0, 68.0, 72.0) == pytest.approx(0.6827, abs=1e-3)
    # Buckets of an exhaustive ladder sum to 1
    edges = [-math.inf, 65.5, 67.5, 69.5, 71.5, 73.5, math.inf]
    assert sum(bucket_probability(70.3, 2.4, a, b) for a, b in zip(edges, edges[1:])) == pytest.approx(1.0)

    assert lead_sigma_f(0) == 1.0 and lead_sigma_f(36) == pytest.approx(3.0) and lead_sigma_f(500) == 5.5
    mu, sigma = model_mu_sigma([20.0, 21.0, 22.0], "C", 48)
    assert mu == pytest.approx(21.0) and sigma == pytest.approx(3.5 / 1.8)
    _, wide = model_mu_sigma([60.0, 70.0], "F", 0)
    assert wide == pytest.approx(5.0)  # model disagreement beats the lead-time floor

    assert net_edge(0.6, 0.5) == pytest.approx(0.1 - taker_fee_per_share(0.5, 0.01))


# --- end-to-end scan with mocked APIs ----------------------------------------------------------------

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _market(cid: str, question: str, yes_tok: str, no_tok: str) -> dict:
    return {
        "conditionId": cid,
        "question": question,
        "slug": cid,
        "events": [{"slug": "highest-temperature-in-houston-on-december-1-2026"}],
        "resolutionSource": "https://aviationweather.gov/api/data/metar?ids=KHOU&format=raw",
        "endDate": "2026-12-01T12:00:00Z",
        "outcomes": '["Yes", "No"]',
        "clobTokenIds": f'["{yes_tok}", "{no_tok}"]',
    }


@respx.mock
def test_scan_weather_edges_end_to_end() -> None:
    markets = [
        # Forecast 70F, sigma ~3.9F at 57h: P(70-71) ~0.20 -> YES at 0.10 is an edge
        _market("c_mid", "Will the highest temperature in Houston be between 70-71°F on December 1?", "y1", "n1"),
        # P(84+) ~0 -> NO at 0.80 is an edge
        _market("c_tail", "Will the highest temperature in Houston be 84°F or higher on December 1?", "y2", "n2"),
        # Fairly priced -> no signal
        _market("c_fair", "Will the highest temperature in Houston be 72°F or higher on December 1?", "y3", "n3"),
        # Not parseable / no station -> skipped
        {**_market("c_bad", "Will it snow in Houston on December 1?", "y4", "n4")},
    ]
    respx.get(f"{GAMMA_BASE}/markets").mock(return_value=httpx.Response(200, json=markets))
    respx.get(STATION_INFO_URL).mock(
        return_value=httpx.Response(200, json=[{"icaoId": "KHOU", "lat": 29.6, "lon": -95.3, "site": "Houston/Hobby"}])
    )
    forecast = {
        "timezone": "America/Chicago",
        "daily": {
            "time": ["2026-11-29", "2026-11-30", "2026-12-01"],
            "temperature_2m_max_ecmwf_ifs025": [60, 62, 70.0],
            "temperature_2m_max_gfs_seamless": [60, 62, 70.5],
            "temperature_2m_max_icon_seamless": [60, 62, 69.5],
            "temperature_2m_min_ecmwf_ifs025": [50, 51, 55],
            "temperature_2m_min_gfs_seamless": [50, 51, 55],
            "temperature_2m_min_icon_seamless": [50, 51, 55],
        },
    }
    om = respx.get(OPEN_METEO_URL).mock(return_value=httpx.Response(200, json=forecast))

    def books(request: httpx.Request) -> httpx.Response:
        asks = {"y1": 0.10, "n1": 0.92, "y2": 0.25, "n2": 0.80, "y3": 0.32, "n3": 0.70}
        body = [{"asset_id": a["token_id"], "asks": [{"price": str(asks[a["token_id"]]), "size": "500"}]}
                for a in __import__("json").loads(request.content) if a["token_id"] in asks]
        return httpx.Response(200, json=body)

    respx.post(f"{CLOB_BASE}/books").mock(side_effect=books)

    signals, stats = scan_weather_edges(min_edge=0.05, min_depth_usd=25, now=NOW)
    assert stats["priced"] == 3 and stats["markets"] == 4 and stats["skipped"] == {"unparsed": 1}
    assert om.call_count == 1  # one forecast per station and unit
    by_cid = {s["condition_id"]: s for s in signals}
    assert set(by_cid) == {"c_mid", "c_tail"}
    assert by_cid["c_mid"]["side"] == "YES" and by_cid["c_mid"]["model_mu"] == pytest.approx(70.0)
    assert by_cid["c_tail"]["side"] == "NO" and by_cid["c_tail"]["entry_ask"] == 0.80
    assert by_cid["c_mid"]["station"] == "KHOU" and by_cid["c_mid"]["bucket"] == "70-71°F"
    assert 40 < by_cid["c_mid"]["lead_hours"] < 60
    assert all(s["net_edge"] >= 0.05 for s in signals)


# --- track record ------------------------------------------------------------------------------------


def _signal(cid: str, side: str, ask: float, p_yes: float) -> dict:
    return {
        "condition_id": cid, "side": side, "question": "q", "event_slug": "e", "city": "Houston", "station": "KHOU",
        "target_date": "2026-12-01", "metric": "high", "bucket": "70-71°F", "unit": "F", "lead_hours": 50.0,
        "model_mu": 70.0, "model_sigma": 3.0, "model_prob_yes": p_yes, "market_yes_ask": ask if side == "YES" else 1 - ask,
        "entry_ask": ask, "net_edge": 0.1, "depth_usd": 100.0,
    }


@respx.mock
def test_record_settle_and_track_record(tmp_path: Path) -> None:
    db = Database(tmp_path / "w.db")
    db.init_schema()
    assert record_weather_signals(db, [_signal("a", "YES", 0.20, 0.35), _signal("b", "NO", 0.80, 0.05)], now_ts=1) == 2
    assert record_weather_signals(db, [_signal("a", "YES", 0.20, 0.35)], now_ts=2) == 0

    closed = [
        {"conditionId": "a", "outcomePrices": '["1", "0"]'},  # YES won -> our YES wins
        {"conditionId": "b", "outcomePrices": '["1", "0"]'},  # YES won -> our NO loses
    ]
    respx.get(f"{GAMMA_BASE}/markets").mock(return_value=httpx.Response(200, json=closed))
    with httpx.Client() as client:
        assert settle_weather_signals(db, client=client) == 2

    rec = weather_track_record(db)
    assert (rec["wins"], rec["losses"], rec["pending"]) == (1, 1, 0)
    win = 100 / 0.20 - 100 - (100 / 0.20) * taker_fee_per_share(0.20, 0.01)
    loss = -100 - (100 / 0.80) * taker_fee_per_share(0.80, 0.01)
    assert rec["pnl_usd"] == pytest.approx(round(win, 2) + round(loss, 2), abs=0.02)
    # Brier: model said 0.35 and 0.05 for YES; market said 0.20 and 0.20; both resolved YES
    assert rec["brier_model"] == pytest.approx(((0.65 ** 2) + (0.95 ** 2)) / 2, abs=1e-3)
    assert rec["brier_market"] == pytest.approx(((0.80 ** 2) + (0.80 ** 2)) / 2, abs=1e-3)


@respx.mock
def test_prefetch_forecasts_batches_stations_and_retries() -> None:
    from whale_tracker.collectors.weather import prefetch_forecasts

    def body(tz: str, hi: float) -> dict:
        return {"timezone": tz, "daily": {"time": ["2026-12-01"], **{
            f"temperature_2m_{k}_{m}": [hi if k == "max" else hi - 10]
            for k in ("max", "min") for m in ("ecmwf_ifs025", "gfs_seamless", "icon_seamless")}}}

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectTimeout("handshake timed out")
        assert request.url.params["latitude"].count(",") == 1  # both stations in one request
        return httpx.Response(200, json=[body("America/Chicago", 70.0), body("America/New_York", 50.0)])

    respx.get(OPEN_METEO_URL).mock(side_effect=handler)
    cache: dict = {}
    prefetch_forecasts({(29.6, -95.3, "F"), (40.8, -73.9, "F")}, cache, backoff_s=0)
    assert calls["n"] == 2
    highs = sorted(v["days"][__import__("datetime").date(2026, 12, 1)]["high"][0] for v in cache.values())
    assert highs == [50.0, 70.0]
