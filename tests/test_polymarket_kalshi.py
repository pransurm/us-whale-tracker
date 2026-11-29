import json
import math
from pathlib import Path

import httpx
import respx

from whale_tracker.collectors.cross_arb import (
    discover_candidate_pairs,
    evaluate_verified_cross_pairs,
)
from whale_tracker.collectors.kalshi import (
    KALSHI_BASE,
    kalshi_taker_fee_per_share,
    parse_kalshi_implied_asks,
)
from whale_tracker.collectors.polymarket import (
    CLOB_BASE,
    GAMMA_BASE,
    _infer_fee_coeff,
    scan_polymarket_arbitrage,
    taker_fee_per_share,
)


def test_parse_kalshi_implied_asks_reciprocal_math() -> None:
    ob_fp = {
        "yes_dollars": [["0.40", "100"], ["0.45", "250"]],
        "no_dollars": [["0.50", "80"], ["0.53", "300"]],
    }
    parsed = parse_kalshi_implied_asks(ob_fp)
    assert parsed["yes_bid"] == (0.45, 250.0)
    assert parsed["no_bid"] == (0.53, 300.0)
    assert parsed["yes_ask"] == (0.47, 300.0)  # 1.00 - 0.53, size from best NO bid
    assert parsed["no_ask"] == (0.55, 250.0)  # 1.00 - 0.45, size from best YES bid


def test_parse_kalshi_implied_asks_empty_sides() -> None:
    parsed = parse_kalshi_implied_asks({"yes_dollars": [], "no_dollars": [["0.60", "50"]]})
    assert parsed["yes_bid"] is None
    assert parsed["no_ask"] is None
    assert parsed["yes_ask"] == (0.4, 50.0)


def test_kalshi_taker_fee_rounding() -> None:
    # 0.07 * 0.5 * 0.5 = 0.0175 exact
    assert kalshi_taker_fee_per_share(0.5) == 0.0175
    # 0.07 * 0.33 * 0.67 = 0.015477 -> ceil to $0.0001 => 0.0155
    assert kalshi_taker_fee_per_share(0.33) == 0.0155
    # multiplier=0.5: 0.5 * 0.07 * 0.33 * 0.67 = 0.0077385 -> 0.0078
    assert kalshi_taker_fee_per_share(0.33, multiplier=0.5) == 0.0078
    # edge price 0 or 1 -> 0
    assert kalshi_taker_fee_per_share(0.0) == 0.0
    assert kalshi_taker_fee_per_share(1.0) == 0.0


def test_polymarket_category_fees() -> None:
    assert _infer_fee_coeff({"tags": [{"slug": "geopolitics"}]}) == 0.00
    assert _infer_fee_coeff({"tags": [{"slug": "economics-2026"}]}) == 0.01
    assert _infer_fee_coeff({"tags": [{"slug": "weather"}]}) == 0.01
    assert _infer_fee_coeff({"tags": [{"slug": "crypto"}]}) == 0.01
    assert _infer_fee_coeff({"tags": [{"slug": "us-politics"}]}) == 0.05
    assert _infer_fee_coeff({"tags": [{"slug": "sports"}]}) == 0.05
    assert _infer_fee_coeff({"tags": []}) == 0.05

    assert math.isclose(taker_fee_per_share(0.5, 0.05), 0.0125, rel_tol=1e-9)
    assert math.isclose(taker_fee_per_share(0.5, 0.01), 0.0025, rel_tol=1e-9)
    assert taker_fee_per_share(0.5, 0.00) == 0.0


@respx.mock
def test_polymarket_binary_maker_vs_taker_and_negrisk() -> None:
    events_payload = [
        # 1) Geopolitics binary arb: 0% fee => TAKER_OK (0.45 + 0.50 = 0.95 => 5% net)
        {
            "slug": "geo-event",
            "title": "Geopolitics Event",
            "liquidity": 20000,
            "negRisk": False,
            "tags": [{"slug": "geopolitics"}],
            "markets": [
                {
                    "conditionId": "cond_geo",
                    "question": "Will geo happen?",
                    "active": True,
                    "closed": False,
                    "clobTokenIds": json.dumps(["tok_g_yes", "tok_g_no"]),
                }
            ],
        },
        # 2) Politics binary arb: 0.48 + 0.50 = 0.98 (gross 2%), fee = 0.05*0.48*0.52 + 0.05*0.25 = 0.02498 => net < 0 => MAKER_ONLY
        {
            "slug": "pol-event",
            "title": "Politics Event",
            "liquidity": 20000,
            "negRisk": False,
            "tags": [{"slug": "politics"}],
            "markets": [
                {
                    "conditionId": "cond_pol",
                    "question": "Will pol happen?",
                    "active": True,
                    "closed": False,
                    "clobTokenIds": json.dumps(["tok_p_yes", "tok_p_no"]),
                }
            ],
        },
        # 3) NegRisk 3-outcome event (economics coeff=0.01): YES asks 0.30 + 0.30 + 0.32 = 0.92 => TAKER_OK
        {
            "slug": "fed-negrisk",
            "title": "Fed Decision Multi-Outcome",
            "liquidity": 50000,
            "negRisk": True,
            "tags": [{"slug": "economics"}],
            "markets": [
                {"conditionId": "nr1", "question": "Cut 25", "active": True, "closed": False, "clobTokenIds": '["nr1_y","nr1_n"]'},
                {"conditionId": "nr2", "question": "Hold", "active": True, "closed": False, "clobTokenIds": '["nr2_y","nr2_n"]'},
                {"conditionId": "nr3", "question": "Hike 25", "active": True, "closed": False, "clobTokenIds": '["nr3_y","nr3_n"]'},
            ],
        },
    ]

    books_payload = [
        {"asset_id": "tok_g_yes", "asks": [{"price": "0.45", "size": "1000"}]},
        {"asset_id": "tok_g_no", "asks": [{"price": "0.50", "size": "800"}]},
        {"asset_id": "tok_p_yes", "asks": [{"price": "0.48", "size": "500"}]},
        {"asset_id": "tok_p_no", "asks": [{"price": "0.50", "size": "500"}]},
        {"asset_id": "nr1_y", "asks": [{"price": "0.30", "size": "200"}]},
        {"asset_id": "nr1_n", "asks": [{"price": "0.75", "size": "200"}]},
        {"asset_id": "nr2_y", "asks": [{"price": "0.30", "size": "200"}]},
        {"asset_id": "nr2_n", "asks": [{"price": "0.75", "size": "200"}]},
        {"asset_id": "nr3_y", "asks": [{"price": "0.32", "size": "150"}]},
        {"asset_id": "nr3_n", "asks": [{"price": "0.72", "size": "150"}]},
    ]

    respx.get(f"{GAMMA_BASE}/events").mock(return_value=httpx.Response(200, json=events_payload))
    respx.post(f"{CLOB_BASE}/books").mock(return_value=httpx.Response(200, json=books_payload))

    arbs = scan_polymarket_arbitrage(min_liquidity_usd=5000.0, min_net_edge_pct=0.5)
    by_slug = {(a["event_slug"], a["arb_type"]): a for a in arbs}

    geo = by_slug[("geo-event", "BINARY_YES_NO")]
    assert geo["execution_mode"] == "TAKER_OK"
    assert geo["net_edge_pct"] == 5.0
    assert geo["max_usd_capacity"] == 760.0  # min(1000, 800) * 0.95

    pol = by_slug[("pol-event", "BINARY_YES_NO")]
    assert pol["execution_mode"] == "MAKER_ONLY"
    assert pol["gross_edge_pct"] == 2.0
    assert pol["net_edge_pct"] < 0.0

    nr = by_slug[("fed-negrisk", "NEGRISK_ALL_YES")]
    assert nr["legs"] == 3
    assert nr["execution_mode"] == "TAKER_OK"
    assert nr["gross_cost"] == 0.92
    assert nr["net_edge_pct"] > 7.0


@respx.mock
def test_cross_arb_both_directions_and_lead_lag(tmp_path: Path) -> None:
    pairs_file = tmp_path / "cross_pairs.json"
    pairs_file.write_text(
        json.dumps(
            [
                {
                    "label": "Dir A Pair",
                    "kalshi_ticker": "KX-A",
                    "poly_slug": "poly-a",
                    "poly_yes_token": "pa_y",
                    "poly_no_token": "pa_n",
                    "poly_fee_coeff": 0.01,
                    "invert_yes_no": False,
                },
                {
                    "label": "Dir B Pair",
                    "kalshi_ticker": "KX-B",
                    "poly_slug": "poly-b",
                    "poly_yes_token": "pb_y",
                    "poly_no_token": "pb_n",
                    "poly_fee_coeff": 0.01,
                    "invert_yes_no": False,
                },
                {
                    "label": "Lead Lag Pair",
                    "kalshi_ticker": "KX-LL",
                    "poly_slug": "poly-ll",
                    "poly_yes_token": "pll_y",
                    "poly_no_token": "pll_n",
                    "poly_fee_coeff": 0.05,
                    "invert_yes_no": False,
                },
            ]
        ),
        encoding="utf-8",
    )

    # Kalshi orderbooks:
    # KX-A: no_bid=0.45 -> yes_ask=0.55; yes_bid=0.55 -> no_ask=0.45 (Dir A: Poly YES 0.40 + Kalshi NO 0.45 = 0.85)
    # KX-B: no_bid=0.60 -> yes_ask=0.40; yes_bid=0.35 -> no_ask=0.65 (Dir B: Kalshi YES 0.40 + Poly NO 0.45 = 0.85)
    # KX-LL: no_bid=0.50 -> yes_ask=0.50; yes_bid=0.44 -> no_ask=0.56 (Poly YES 0.56, Poly NO 0.52 => gross > 1.00, div 6c)
    kalshi_books = {
        "orderbooks": [
            {"ticker": "KX-A", "orderbook_fp": {"yes_dollars": [["0.55", "100"]], "no_dollars": [["0.45", "120"]]}},
            {"ticker": "KX-B", "orderbook_fp": {"yes_dollars": [["0.35", "100"]], "no_dollars": [["0.60", "150"]]}},
            {"ticker": "KX-LL", "orderbook_fp": {"yes_dollars": [["0.44", "100"]], "no_dollars": [["0.50", "100"]]}},
        ]
    }
    poly_books = [
        {"asset_id": "pa_y", "asks": [{"price": "0.40", "size": "200"}]},
        {"asset_id": "pa_n", "asks": [{"price": "0.62", "size": "200"}]},
        {"asset_id": "pb_y", "asks": [{"price": "0.58", "size": "200"}]},
        {"asset_id": "pb_n", "asks": [{"price": "0.45", "size": "200"}]},
        {"asset_id": "pll_y", "asks": [{"price": "0.56", "size": "200"}]},
        {"asset_id": "pll_n", "asks": [{"price": "0.52", "size": "200"}]},
    ]

    respx.get(f"{KALSHI_BASE}/markets/orderbooks").mock(return_value=httpx.Response(200, json=kalshi_books))
    respx.post(f"{CLOB_BASE}/books").mock(return_value=httpx.Response(200, json=poly_books))

    results = evaluate_verified_cross_pairs(pairs_file, min_edge_pct=0.5, min_divergence_cents=4.0)
    by_kt = {r["kalshi_ticker"]: r for r in results}

    assert by_kt["KX-A"]["direction"] == "BUY_POLY_YES__KALSHI_NO"
    assert by_kt["KX-A"]["signal_mode"] == "TAKER_ARB"
    assert by_kt["KX-A"]["net_edge_pct"] > 10.0

    assert by_kt["KX-B"]["direction"] == "BUY_KALSHI_YES__POLY_NO"
    assert by_kt["KX-B"]["signal_mode"] == "TAKER_ARB"
    assert by_kt["KX-B"]["net_edge_pct"] > 10.0

    assert by_kt["KX-LL"]["signal_mode"] == "LEAD_LAG_SIGNAL"
    assert by_kt["KX-LL"]["divergence_cents"] == 6.0


@respx.mock
def test_cross_arb_invert_yes_no_and_maker_arb(tmp_path: Path) -> None:
    pairs_file = tmp_path / "cross_pairs_inv.json"
    pairs_file.write_text(
        json.dumps(
            [
                {
                    "label": "Inverted Pair",
                    "kalshi_ticker": "KX-INV",
                    "poly_slug": "poly-inv",
                    "poly_fee_coeff": 0.05,
                    "invert_yes_no": True,
                }
            ]
        ),
        encoding="utf-8",
    )

    gamma_markets = [
        {"slug": "poly-inv", "clobTokenIds": json.dumps(["inv_y", "inv_n"])}
    ]
    # Kalshi raw yes_ask=0.53 (from no_bid=0.47), no_ask=0.49 (from yes_bid=0.51)
    # Inverted => k_yes = 0.49, k_no = 0.53
    # Poly YES=0.49, NO=0.55 -> Dir A: Poly YES 0.49 + k_no 0.53 = 1.02; Dir B: k_yes 0.49 + Poly NO 0.55 = 1.04
    # Wait: let Kalshi raw yes_bid=0.51 -> no_ask=0.49, no_bid=0.45 -> yes_ask=0.55
    # Inverted => k_yes = 0.49, k_no = 0.55. Poly YES 0.48, NO 0.50 => Dir B: 0.49 + 0.50 = 0.99 (gross 1.0% >= 0.5%, fees > 0.5% => MAKER_ARB)
    kalshi_books = {
        "orderbooks": [
            {"ticker": "KX-INV", "orderbook_fp": {"yes_dollars": [["0.51", "100"]], "no_dollars": [["0.45", "100"]]}}
        ]
    }
    poly_books = [
        {"asset_id": "inv_y", "asks": [{"price": "0.48", "size": "200"}]},
        {"asset_id": "inv_n", "asks": [{"price": "0.50", "size": "200"}]},
    ]

    respx.get(f"{GAMMA_BASE}/markets").mock(return_value=httpx.Response(200, json=gamma_markets))
    respx.get(f"{KALSHI_BASE}/markets/orderbooks").mock(return_value=httpx.Response(200, json=kalshi_books))
    respx.post(f"{CLOB_BASE}/books").mock(return_value=httpx.Response(200, json=poly_books))

    results = evaluate_verified_cross_pairs(pairs_file, min_edge_pct=0.5, min_divergence_cents=4.0)
    assert len(results) == 1
    assert results[0]["direction"] == "BUY_KALSHI_YES__POLY_NO"
    assert results[0]["kalshi_yes_ask"] == 0.49
    assert results[0]["signal_mode"] == "MAKER_ARB"


def test_discover_candidate_pairs_fuzzy_and_date_filter() -> None:
    poly = [
        {
            "conditionId": "c1",
            "slug": "fed-cut-dec-2026",
            "question": "Will the Federal Reserve cut interest rates in December 2026?",
            "endDate": "2026-12-18T19:00:00Z",
        },
        {
            "conditionId": "c2",
            "slug": "fed-cut-jan-2027",
            "question": "Will the Federal Reserve cut interest rates in December 2026?",
            "endDate": "2027-02-01T19:00:00Z",
        },
    ]
    kalshi = [
        {
            "ticker": "KXFED-26DEC",
            "title": "Federal Reserve cut interest rates December 2026?",
            "close_time": "2026-12-18T20:00:00Z",
        },
        {
            "ticker": "KXUNRELATED",
            "title": "Snowfall in Miami above 10 inches?",
            "close_time": "2026-12-18T20:00:00Z",
        },
    ]
    cands = discover_candidate_pairs(poly, kalshi, min_score=78.0, max_date_diff_hours=48.0)
    assert len(cands) == 1
    assert cands[0]["kalshi_ticker"] == "KXFED-26DEC"
    assert cands[0]["poly_condition_id"] == "c1"
    assert cands[0]["similarity"] >= 78.0
