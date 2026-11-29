import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from rapidfuzz import fuzz

from whale_tracker.collectors.kalshi import fetch_kalshi_batch_orderbooks, kalshi_taker_fee_per_share
from whale_tracker.collectors.polymarket import (
    GAMMA_BASE,
    _extract_token_ids,
    fetch_clob_best_asks,
    taker_fee_per_share as poly_taker_fee_per_share,
)
from whale_tracker.db import make_hash

logger = logging.getLogger(__name__)


def _parse_iso_ts(val: str | None) -> float | None:
    if not val:
        return None
    try:
        return datetime.fromisoformat(val.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def discover_candidate_pairs(
    poly_markets: list[dict[str, Any]],
    kalshi_markets: list[dict[str, Any]],
    min_score: float = 78.0,
    max_date_diff_hours: float = 48.0,
) -> list[dict[str, Any]]:
    """Auto-discover likely matching markets across Polymarket and Kalshi for manual rule verification."""
    candidates: list[dict[str, Any]] = []
    for km in kalshi_markets[:250]:
        k_title = str(km.get("title") or "").strip()
        k_ticker = str(km.get("ticker") or "")
        k_ts = _parse_iso_ts(km.get("close_time") or km.get("expiration_time"))
        if not k_title or not k_ticker:
            continue

        best_match: tuple[float, dict[str, Any]] | None = None
        for pm in poly_markets:
            p_title = str(pm.get("question") or pm.get("title") or "").strip()
            if not p_title:
                continue
            p_ts = _parse_iso_ts(pm.get("endDate") or pm.get("end_date_iso"))
            if k_ts and p_ts and abs(k_ts - p_ts) > max_date_diff_hours * 3600:
                continue

            score = fuzz.token_set_ratio(k_title.lower(), p_title.lower())
            if score >= min_score and (best_match is None or score > best_match[0]):
                best_match = (score, pm)

        if best_match:
            score, pm = best_match
            candidates.append(
                {
                    "dedup_hash": make_hash("CROSS_CAND", k_ticker, pm.get("conditionId")),
                    "kalshi_ticker": k_ticker,
                    "kalshi_title": k_title,
                    "poly_condition_id": str(pm.get("conditionId") or ""),
                    "poly_slug": str(pm.get("slug") or ""),
                    "poly_title": str(pm.get("question") or pm.get("title") or ""),
                    "similarity": round(score, 1),
                }
            )
    return sorted(candidates, key=lambda x: x["similarity"], reverse=True)


def evaluate_verified_cross_pairs(
    pairs_path: Path,
    min_edge_pct: float = 0.5,
    min_divergence_cents: float = 4.0,
) -> list[dict[str, Any]]:
    """Compute net cross-venue arbitrage & lead/lag divergence on human-verified pairs."""
    if not pairs_path.exists():
        return []
    pairs = json.loads(pairs_path.read_text(encoding="utf-8"))
    if not pairs:
        return []

    k_tickers = [p["kalshi_ticker"] for p in pairs if p.get("kalshi_ticker")]
    k_books = fetch_kalshi_batch_orderbooks(k_tickers)
    if not k_books:
        return []

    results: list[dict[str, Any]] = []
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        poly_tokens: list[str] = []
        pair_tokens: dict[str, tuple[str, str]] = {}
        for p in pairs:
            kt = p.get("kalshi_ticker")
            if not kt or kt not in k_books:
                continue
            yes_tid, no_tid = p.get("poly_yes_token"), p.get("poly_no_token")
            if not (yes_tid and no_tid) and p.get("poly_slug"):
                try:
                    r = client.get(f"{GAMMA_BASE}/markets", params={"slug": p["poly_slug"]})
                    market_obj = r.json()[0] if r.status_code == 200 and r.json() else None
                    if market_obj is None:
                        ev_r = client.get(f"{GAMMA_BASE}/events", params={"slug": p["poly_slug"]})
                        if ev_r.status_code == 200 and ev_r.json():
                            ev_mkts = ev_r.json()[0].get("markets") or []
                            if len(ev_mkts) == 1:
                                market_obj = ev_mkts[0]
                    if market_obj:
                        tids = _extract_token_ids(market_obj)
                        if len(tids) >= 2:
                            yes_tid, no_tid = tids[0], tids[1]
                except Exception as exc:
                    logger.debug("Gamma lookup failed for %s: %s", p.get("poly_slug"), exc)
            if yes_tid and no_tid:
                pair_tokens[kt] = (yes_tid, no_tid)
                poly_tokens.extend([yes_tid, no_tid])

        p_asks = fetch_clob_best_asks(client, poly_tokens)

    for p in pairs:
        kt = p["kalshi_ticker"]
        kb = k_books.get(kt)
        ptids = pair_tokens.get(kt)
        if not kb or not ptids:
            continue

        p_yes = p_asks.get(ptids[0])
        p_no = p_asks.get(ptids[1])
        k_yes = kb.get("yes_ask")
        k_no = kb.get("no_ask")
        if not (p_yes and p_no and k_yes and k_no):
            continue

        poly_coeff = float(p.get("poly_fee_coeff", 0.05))
        if p.get("invert_yes_no"):
            k_yes, k_no = k_no, k_yes

        # Direction A: Buy Poly YES + Buy Kalshi NO
        cost_a = p_yes[0] + k_no[0]
        fee_a = poly_taker_fee_per_share(p_yes[0], poly_coeff) + kalshi_taker_fee_per_share(k_no[0])
        net_a = (1.0 - (cost_a + fee_a)) * 100
        gross_a = (1.0 - cost_a) * 100
        cap_a = min(p_yes[1], k_no[1]) * cost_a

        # Direction B: Buy Kalshi YES + Buy Poly NO
        cost_b = k_yes[0] + p_no[0]
        fee_b = kalshi_taker_fee_per_share(k_yes[0]) + poly_taker_fee_per_share(p_no[0], poly_coeff)
        net_b = (1.0 - (cost_b + fee_b)) * 100
        gross_b = (1.0 - cost_b) * 100
        cap_b = min(k_yes[1], p_no[1]) * cost_b

        if net_a >= net_b:
            direction, gross_cost, fee_cost, gross_edge, net_edge, cap = (
                "BUY_POLY_YES__KALSHI_NO", cost_a, fee_a, gross_a, net_a, cap_a
            )
        else:
            direction, gross_cost, fee_cost, gross_edge, net_edge, cap = (
                "BUY_KALSHI_YES__POLY_NO", cost_b, fee_b, gross_b, net_b, cap_b
            )

        divergence_cents = round(abs(p_yes[0] - k_yes[0]) * 100, 2)
        if gross_edge >= min_edge_pct or divergence_cents >= min_divergence_cents:
            mode = (
                "TAKER_ARB"
                if net_edge >= min_edge_pct
                else ("MAKER_ARB" if gross_edge >= min_edge_pct else "LEAD_LAG_SIGNAL")
            )
            results.append(
                {
                    "dedup_hash": make_hash("CROSS_ARB", kt, direction, round(gross_cost, 3)),
                    "label": str(p.get("label") or kt),
                    "kalshi_ticker": kt,
                    "poly_slug": str(p.get("poly_slug") or ""),
                    "direction": direction,
                    "poly_yes_ask": p_yes[0],
                    "kalshi_yes_ask": k_yes[0],
                    "divergence_cents": divergence_cents,
                    "gross_cost": round(gross_cost, 4),
                    "total_fee": round(fee_cost, 4),
                    "net_edge_pct": round(net_edge, 2),
                    "max_usd_capacity": round(cap, 2),
                    "signal_mode": mode,
                }
            )

    return sorted(results, key=lambda x: (x["net_edge_pct"], x["divergence_cents"]), reverse=True)
