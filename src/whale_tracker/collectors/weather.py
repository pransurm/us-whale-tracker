"""Polymarket daily-temperature edge scanner, with a forward track record.

Model (adapted from github.com/windgeek/polymarket-weather, MIT; that bot was shut down after losing
money live, so these are signals to verify, not trades): the settlement temperature is treated as
``N(mu, sigma^2)`` where ``mu`` is the mean of the ECMWF, GFS and ICON daily high/low from Open-Meteo at
the market's settlement station, and ``sigma`` is the larger of a lead-time RMSE table and the spread
between those models. Each bucket's probability is compared with the real CLOB ask on both YES and NO
after the weather taker fee.

Settlement stations come from each market's resolution URL (aviationweather.gov METAR ``ids=``), and
their coordinates from aviationweather.gov station info, so no station table needs maintaining.
Buckets use whole-degree rounding (METAR reports whole degrees), so "between 80-81°F" is
[79.5, 81.5) and "84°F or higher" is [83.5, inf).
"""

from datetime import date, datetime, timedelta, timezone
import logging
import math
import re
import statistics
from typing import Any
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx

from whale_tracker.collectors.polymarket import (
    CATEGORY_FEE_COEFF,
    GAMMA_BASE,
    _extract_token_ids,
    _parse_json_list,
    fetch_clob_best_asks,
    taker_fee_per_share,
)
from whale_tracker.config import settings
from whale_tracker.db import Database

logger = logging.getLogger(__name__)

DAILY_TEMPERATURE_TAG_ID = "103040"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
ENSEMBLE_URL = "https://ensemble-api.open-meteo.com/v1/ensemble"
ENSEMBLE_MODELS = ("gfs025", "ecmwf_ifs025")  # 31 GFS (GEFS) + 51 ECMWF members
# Add-k smoothing so a bucket no member hits is never priced at exactly 0 (or 1)
ENSEMBLE_SMOOTH_K = 0.5
SIGNAL_TABLES = {"normal": "weather_signals", "ensemble": "weather_ensemble_signals"}
STATION_INFO_URL = "https://aviationweather.gov/api/data/stationinfo"
FORECAST_MODELS = ("ecmwf_ifs025", "gfs_seamless", "icon_seamless")
WEATHER_FEE_COEFF = CATEGORY_FEE_COEFF["weather"]
STAKE_USD = 100.0

# First error message per stage from the latest scan, so a run log can say why markets were skipped
ERRORS: dict[str, str] = {}

# Day-ahead 2 m daily high/low forecast RMSE in °F by lead time (NOAA/ECMWF verification)
SIGMA_F_BY_HOURS = ((0, 1.0), (12, 1.8), (24, 2.5), (48, 3.5), (72, 4.5), (96, 5.5))

MONTHS = {m: i for i, m in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august",
     "september", "october", "november", "december"), start=1)}


# --- parsing -----------------------------------------------------------------------------------------


def parse_temperature_question(question: str) -> dict[str, Any] | None:
    """Parse 'Will the highest temperature in Houston be between 80-81°F on December 1?'."""
    q = question.lower().replace("º", "°")
    metric = "low" if re.search(r"\b(lowest|low|minimum)\b", q) else "high" if re.search(r"\b(highest|high|maximum)\b", q) else None
    unit = "C" if re.search(r"-?\d+(?:\.\d+)?\s*°?\s*c\b", q) else "F"
    city_m = re.search(r"temperature in (.+?) be\b", q)
    date_m = re.search(r"\bon (" + "|".join(MONTHS) + r")\s+(\d{1,2})\b", q)
    if not metric or not date_m:
        return None

    between = re.search(r"between\s+(-?\d+(?:\.\d+)?)\s*°?\s*[fc]?\s*(?:-|–|—|to|and)\s*(-?\d+(?:\.\d+)?)", q)
    if between:
        a, b = sorted((float(between.group(1)), float(between.group(2))))
        comparison, lo, hi = "between", a, b
    else:
        num = re.search(r"be\s+(-?\d+(?:\.\d+)?)\s*°?\s*[fc]?", q)
        if not num:
            return None
        val = float(num.group(1))
        if any(k in q for k in ("or higher", "or above", "or more", "at least")):
            comparison = "at_least"
        elif any(k in q for k in ("or lower", "or below", "or less", "at most")):
            comparison = "at_most"
        else:
            comparison = "exactly"
        lo = hi = val

    return {
        "metric": metric,
        "unit": unit,
        "comparison": comparison,
        "lo": lo,
        "hi": hi,
        "city": city_m.group(1).strip().title() if city_m else "",
        "month": MONTHS[date_m.group(1)],
        "day": int(date_m.group(2)),
    }


def bucket_bounds(parsed: dict[str, Any]) -> tuple[float, float]:
    """Continuous [lower, upper) range in the market's unit that resolves YES, using whole-degree rounding."""
    lo, hi, comp = parsed["lo"], parsed["hi"], parsed["comparison"]
    if comp == "between":
        return lo - 0.5, hi + 0.5
    if comp == "exactly":
        return lo - 0.5, lo + 0.5
    if comp == "at_least":
        return lo - 0.5, math.inf
    return -math.inf, hi + 0.5


def bucket_label(parsed: dict[str, Any]) -> str:
    u = "°" + parsed["unit"]
    lo, hi = (f"{v:g}" for v in (parsed["lo"], parsed["hi"]))
    return {
        "between": f"{lo}-{hi}{u}",
        "exactly": f"{lo}{u}",
        "at_least": f"{lo}{u} or higher",
        "at_most": f"{hi}{u} or below",
    }[parsed["comparison"]]


def station_from_source(resolution_source: str | None) -> str | None:
    """ICAO code from 'https://aviationweather.gov/api/data/metar?ids=KHOU&...' or a '.../KHOU' path."""
    if not resolution_source:
        return None
    url = urlparse(resolution_source)
    ids = parse_qs(url.query).get("ids")
    if ids and re.fullmatch(r"[A-Za-z0-9]{4}", ids[0].split(",")[0]):
        return ids[0].split(",")[0].upper()
    last = url.path.rstrip("/").split("/")[-1]
    return last.upper() if re.fullmatch(r"[A-Za-z]{4}", last) else None


def target_date(parsed: dict[str, Any], end_date: str | None) -> date | None:
    try:
        ref = datetime.fromisoformat(str(end_date).replace("Z", "+00:00")).date() if end_date else date.today()
    except ValueError:
        ref = date.today()
    for year in (ref.year, ref.year - 1, ref.year + 1):
        try:
            d = date(year, parsed["month"], parsed["day"])
        except ValueError:
            return None
        if abs((d - ref).days) <= 7:
            return d
    return None


# --- model -------------------------------------------------------------------------------------------


def lead_sigma_f(lead_hours: float) -> float:
    pts = SIGMA_F_BY_HOURS
    if lead_hours <= pts[0][0]:
        return pts[0][1]
    for (h0, s0), (h1, s1) in zip(pts, pts[1:]):
        if lead_hours <= h1:
            return s0 + (s1 - s0) * (lead_hours - h0) / (h1 - h0)
    return pts[-1][1]


def bucket_probability(mu: float, sigma: float, lower: float, upper: float) -> float:
    def cdf(x: float) -> float:
        if x == math.inf:
            return 1.0
        if x == -math.inf:
            return 0.0
        return 0.5 * (1.0 + math.erf((x - mu) / (sigma * math.sqrt(2.0))))

    return max(0.0, min(1.0, cdf(upper) - cdf(lower)))


def fetch_station(client: httpx.Client, icao: str, cache: dict[str, dict[str, Any] | None]) -> dict[str, Any] | None:
    if icao not in cache:
        try:
            resp = client.get(STATION_INFO_URL, params={"ids": icao, "format": "json"})
            resp.raise_for_status()
            rows = resp.json() or []
            cache[icao] = {"lat": float(rows[0]["lat"]), "lon": float(rows[0]["lon"]), "name": rows[0].get("site", icao)} if rows else None
        except Exception as exc:
            logger.debug("Station lookup failed for %s: %s", icao, exc)
            ERRORS.setdefault("station", f"{type(exc).__name__}: {str(exc)[:160]}")
            cache[icao] = None
    return cache[icao]


def _parse_forecast_body(body: dict[str, Any]) -> dict[str, Any]:
    daily = body.get("daily") or {}
    days: dict[date, dict[str, list[float]]] = {}
    for i, d in enumerate(daily.get("time") or []):
        highs = [(daily.get(f"temperature_2m_max_{m}") or [None] * (i + 1))[i] for m in FORECAST_MODELS]
        lows = [(daily.get(f"temperature_2m_min_{m}") or [None] * (i + 1))[i] for m in FORECAST_MODELS]
        days[date.fromisoformat(d)] = {
            "high": [float(v) for v in highs if v is not None],
            "low": [float(v) for v in lows if v is not None],
        }
    return {"tz": body.get("timezone") or "UTC", "days": days}


def _forecast_key(lat: float, lon: float, unit: str) -> tuple:
    return (round(lat, 3), round(lon, 3), unit)


def prefetch_forecasts(
    points: set[tuple[float, float, str]],
    cache: dict[tuple, dict[str, Any] | None],
    batch: int = 50,
    attempts: int = 3,
    backoff_s: float = 3.0,
) -> None:
    """Fetch many stations per Open-Meteo request (comma-separated coordinates), with retries.

    Some networks (GitHub Actions runners among them) see slow TLS handshakes to Open-Meteo, so this
    uses few requests, a long connect timeout and retries instead of one short request per station.
    """
    import time

    by_unit: dict[str, list[tuple[float, float]]] = {}
    for lat, lon, unit in points:
        if _forecast_key(lat, lon, unit) not in cache:
            by_unit.setdefault(unit, []).append((lat, lon))
    with httpx.Client(timeout=httpx.Timeout(45.0, connect=30.0)) as client:
        for unit, coords in by_unit.items():
            for i in range(0, len(coords), batch):
                chunk = coords[i : i + batch]
                params = {
                    "latitude": ",".join(f"{la:.4f}" for la, _ in chunk),
                    "longitude": ",".join(f"{lo:.4f}" for _, lo in chunk),
                    "daily": "temperature_2m_max,temperature_2m_min",
                    "models": ",".join(FORECAST_MODELS),
                    "timezone": "auto",
                    "forecast_days": 5,
                    "temperature_unit": "fahrenheit" if unit == "F" else "celsius",
                }
                for attempt in range(attempts):
                    try:
                        resp = client.get(OPEN_METEO_URL, params=params)
                        resp.raise_for_status()
                        bodies = resp.json()
                        bodies = bodies if isinstance(bodies, list) else [bodies]
                        for (la, lo), body in zip(chunk, bodies):
                            cache[_forecast_key(la, lo, unit)] = _parse_forecast_body(body)
                        break
                    except Exception as exc:
                        logger.debug("Open-Meteo batch failed (attempt %d): %s", attempt + 1, exc)
                        if attempt + 1 == attempts:
                            ERRORS.setdefault("forecast", f"{type(exc).__name__}: {str(exc)[:160]}")
                            for la, lo in chunk:
                                cache[_forecast_key(la, lo, unit)] = None
                        else:
                            time.sleep(backoff_s * (attempt + 1))


def fetch_forecast(
    client: httpx.Client, lat: float, lon: float, unit: str, cache: dict[tuple, dict[str, Any] | None]
) -> dict[str, Any] | None:
    """{'tz': ..., 'days': {date: {'high': [per-model], 'low': [per-model]}}} in the market's unit."""
    key = _forecast_key(lat, lon, unit)
    if key not in cache:
        prefetch_forecasts({(lat, lon, unit)}, cache)
    return cache.get(key)


def _parse_ensemble_body(body: dict[str, Any]) -> dict[str, Any]:
    daily = body.get("daily") or {}
    days: dict[date, dict[str, list[float]]] = {}
    for i, d in enumerate(daily.get("time") or []):
        out: dict[str, list[float]] = {"high": [], "low": []}
        for key, vals in daily.items():
            metric = "high" if key.startswith("temperature_2m_max") else "low" if key.startswith("temperature_2m_min") else None
            if metric and isinstance(vals, list) and i < len(vals) and vals[i] is not None:
                out[metric].append(float(vals[i]))
        days[date.fromisoformat(d)] = out
    return {"tz": body.get("timezone") or "UTC", "days": days}


def prefetch_ensembles(
    points: set[tuple[float, float, str]],
    cache: dict[tuple, dict[str, Any] | None],
    batch: int = 25,
    attempts: int = 3,
    backoff_s: float = 3.0,
) -> None:
    """Ensemble members for many stations per request, same long-timeout/retry pattern as prefetch_forecasts."""
    import time

    by_unit: dict[str, list[tuple[float, float]]] = {}
    for lat, lon, unit in points:
        if _forecast_key(lat, lon, unit) not in cache:
            by_unit.setdefault(unit, []).append((lat, lon))
    with httpx.Client(timeout=httpx.Timeout(60.0, connect=30.0)) as client:
        for unit, coords in by_unit.items():
            for i in range(0, len(coords), batch):
                chunk = coords[i : i + batch]
                params = {
                    "latitude": ",".join(f"{la:.4f}" for la, _ in chunk),
                    "longitude": ",".join(f"{lo:.4f}" for _, lo in chunk),
                    "daily": "temperature_2m_max,temperature_2m_min",
                    "models": ",".join(ENSEMBLE_MODELS),
                    "timezone": "auto",
                    "forecast_days": 5,
                    "temperature_unit": "fahrenheit" if unit == "F" else "celsius",
                }
                for attempt in range(attempts):
                    try:
                        resp = client.get(ENSEMBLE_URL, params=params)
                        resp.raise_for_status()
                        bodies = resp.json()
                        bodies = bodies if isinstance(bodies, list) else [bodies]
                        for (la, lo), body in zip(chunk, bodies):
                            cache[_forecast_key(la, lo, unit)] = _parse_ensemble_body(body)
                        break
                    except Exception as exc:
                        logger.debug("Open-Meteo ensemble batch failed (attempt %d): %s", attempt + 1, exc)
                        if attempt + 1 == attempts:
                            ERRORS.setdefault("ensemble", f"{type(exc).__name__}: {str(exc)[:160]}")
                            for la, lo in chunk:
                                cache[_forecast_key(la, lo, unit)] = None
                        else:
                            time.sleep(backoff_s * (attempt + 1))


def ensemble_probability(members: list[float], lower: float, upper: float, n_buckets: int = 10) -> float | None:
    """Share of members whose whole-degree-rounded value lands in [lower, upper), add-k smoothed.

    Settlement reports whole degrees, so a member at 80.4 counts as 80. ``n_buckets`` is the number of
    outcomes the smoothing mass is spread over (a temperature event has about ten buckets)."""
    if not members:
        return None
    hits = sum(1 for v in members if lower <= math.floor(v + 0.5) < upper)
    k = ENSEMBLE_SMOOTH_K
    return (hits + k) / (len(members) + k * n_buckets)


def model_mu_sigma(values: list[float], unit: str, lead_hours: float) -> tuple[float, float] | None:
    if not values:
        return None
    mu = statistics.fmean(values)
    sigma_lead = lead_sigma_f(lead_hours) / (1.8 if unit == "C" else 1.0)
    spread = statistics.pstdev(values) if len(values) > 1 else 0.0
    return mu, max(sigma_lead, spread)


def net_edge(prob: float, ask: float) -> float:
    """Expected profit per share of buying at ask, after the weather taker fee."""
    return prob - ask - taker_fee_per_share(ask, WEATHER_FEE_COEFF)


# --- scan --------------------------------------------------------------------------------------------


def fetch_temperature_markets(client: httpx.Client, max_markets: int = 500) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for offset in range(0, max_markets, 100):
        resp = client.get(
            f"{GAMMA_BASE}/markets",
            params={
                "active": "true", "closed": "false", "archived": "false", "tag_id": DAILY_TEMPERATURE_TAG_ID,
                "limit": 100, "offset": offset, "order": "id", "ascending": "false",
            },
        )
        resp.raise_for_status()
        page = resp.json() or []
        out.extend(page)
        if len(page) < 100:
            break
    return out


def scan_weather_edges(
    min_edge: float | None = None,
    min_depth_usd: float | None = None,
    max_lead_hours: float = 96.0,
    now: datetime | None = None,
    ensemble: bool = True,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return (signals, stats). A signal is the better of YES/NO when its net edge >= min_edge.

    Each market is priced by two models, tagged ``model``: ``normal`` (mean of three deterministic
    models with a lead-time sigma) and ``ensemble`` (share of GFS+ECMWF ensemble members in the bucket).

    ``stats`` counts markets seen, priced and skipped per reason, plus the first error per stage."""
    min_edge = settings.weather_min_edge if min_edge is None else min_edge
    min_depth = settings.weather_min_depth_usd if min_depth_usd is None else min_depth_usd
    now = now or datetime.now(timezone.utc)
    station_cache: dict[str, dict[str, Any] | None] = {}
    forecast_cache: dict[tuple, dict[str, Any] | None] = {}
    candidates: list[dict[str, Any]] = []
    skips: dict[str, int] = {}
    ERRORS.clear()

    def skip(reason: str) -> None:
        skips[reason] = skips.get(reason, 0) + 1

    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
        markets = fetch_temperature_markets(client)
        points: set[tuple[float, float, str]] = set()
        for m in markets:
            parsed_m = parse_temperature_question(str(m.get("question") or ""))
            icao_m = station_from_source(m.get("resolutionSource"))
            if parsed_m and icao_m:
                st_m = fetch_station(client, icao_m, station_cache)
                if st_m:
                    points.add((st_m["lat"], st_m["lon"], parsed_m["unit"]))
        prefetch_forecasts(points, forecast_cache)
        ensemble_cache: dict[tuple, dict[str, Any] | None] = {}
        if ensemble:
            try:
                prefetch_ensembles(points, ensemble_cache)
            except Exception as exc:  # never lose the normal model because the ensemble host failed
                ERRORS.setdefault("ensemble", f"{type(exc).__name__}: {str(exc)[:160]}")

        for m in markets:
            try:
                parsed = parse_temperature_question(str(m.get("question") or ""))
                icao = station_from_source(m.get("resolutionSource"))
                tids = _extract_token_ids(m)
                outcomes = [str(o).lower() for o in _parse_json_list(m.get("outcomes"))]
                if not parsed or len(tids) != 2 or outcomes[:2] != ["yes", "no"]:
                    skip("unparsed")
                    continue
                if not icao:
                    skip("no_station")
                    continue
                day = target_date(parsed, m.get("endDate"))
                if not day:
                    skip("no_date")
                    continue
                st = fetch_station(client, icao, station_cache)
                if not st:
                    skip("station_lookup")
                    continue
                fc = fetch_forecast(client, st["lat"], st["lon"], parsed["unit"], forecast_cache)
                if not fc:
                    skip("forecast_fetch")
                    continue
                if day not in fc["days"]:
                    skip("date_not_in_forecast")
                    continue
                # Lead time to the hour the extreme usually occurs: ~15:00 local for highs, ~06:00 for lows
                peak = datetime(day.year, day.month, day.day, 15 if parsed["metric"] == "high" else 6, tzinfo=ZoneInfo(fc["tz"]))
                lead = (peak - now).total_seconds() / 3600.0
                if lead < 2.0 or lead > max_lead_hours:
                    skip("lead_time")  # intraday observations dominate, or too far out for a daily forecast
                    continue
                ms = model_mu_sigma(fc["days"][day][parsed["metric"]], parsed["unit"], lead)
                if not ms:
                    skip("no_model_values")
                    continue
                lower, upper = bucket_bounds(parsed)
                base = {"m": m, "parsed": parsed, "icao": icao, "station": st["name"], "day": day, "lead": lead, "tids": tids}
                candidates.append({
                    **base, "model": "normal", "mu": ms[0], "sigma": ms[1],
                    "prob": bucket_probability(ms[0], ms[1], lower, upper),
                })
                ens = ensemble_cache.get(_forecast_key(st["lat"], st["lon"], parsed["unit"]))
                members = ((ens or {}).get("days", {}).get(day) or {}).get(parsed["metric"]) or []
                p_ens = ensemble_probability(members, lower, upper)
                if p_ens is not None:
                    candidates.append({
                        **base, "model": "ensemble", "mu": statistics.fmean(members),
                        "sigma": statistics.pstdev(members) if len(members) > 1 else 0.0, "prob": p_ens,
                        "members": len(members),
                    })
            except Exception as exc:
                logger.debug("Skipping weather market %s: %s", m.get("slug", "?"), exc)
                skip("error")
                ERRORS.setdefault("market", f"{type(exc).__name__}: {str(exc)[:160]}")

        books = fetch_clob_best_asks(client, sorted({t for c in candidates for t in c["tids"]}))

    signals: list[dict[str, Any]] = []
    for c in candidates:
        yes_ask = books.get(c["tids"][0])
        no_ask = books.get(c["tids"][1])
        options = []
        if yes_ask:
            options.append(("YES", c["prob"], yes_ask))
        if no_ask:
            options.append(("NO", 1.0 - c["prob"], no_ask))
        best = max(options, key=lambda o: net_edge(o[1], o[2][0]), default=None)
        if not best:
            continue
        side, p_side, (ask, size) = best
        edge = net_edge(p_side, ask)
        depth = ask * size
        if edge < min_edge or depth < min_depth or not (0.0 < ask < 1.0):
            continue
        m, parsed = c["m"], c["parsed"]
        signals.append({
            "model": c["model"],
            "members": c.get("members"),
            "condition_id": str(m.get("conditionId") or ""),
            "side": side,
            "question": str(m.get("question") or ""),
            "event_slug": str(((m.get("events") or [{}])[0] or {}).get("slug") or m.get("slug") or ""),
            "city": parsed["city"],
            "station": c["icao"],
            "target_date": c["day"].isoformat(),
            "metric": parsed["metric"],
            "bucket": bucket_label(parsed),
            "unit": parsed["unit"],
            "lead_hours": round(c["lead"], 1),
            "model_mu": round(c["mu"], 2),
            "model_sigma": round(c["sigma"], 2),
            "model_prob_yes": round(c["prob"], 4),
            "market_yes_ask": round(yes_ask[0], 4) if yes_ask else None,
            "entry_ask": round(ask, 4),
            "net_edge": round(edge, 4),
            "depth_usd": round(depth, 2),
        })
    stats = {
        "markets": len(markets),
        "priced": sum(1 for c in candidates if c["model"] == "normal"),
        "priced_ensemble": sum(1 for c in candidates if c["model"] == "ensemble"),
        "skipped": skips,
        "errors": dict(ERRORS),
    }
    return sorted(signals, key=lambda s: s["net_edge"], reverse=True), stats


# --- forward track record ----------------------------------------------------------------------------


def record_weather_signals(db: Database, signals: list[dict[str, Any]], now_ts: int | None = None) -> int:
    """Insert first sightings into each model's table; later sightings only refresh the latest edge."""
    now = now_ts or int(datetime.now(timezone.utc).timestamp())
    cols = (
        "condition_id", "side", "question", "event_slug", "city", "station", "target_date", "metric", "bucket",
        "unit", "lead_hours", "model_mu", "model_sigma", "model_prob_yes", "market_yes_ask", "entry_ask",
        "net_edge", "depth_usd",
    )
    new = 0
    with db.connect() as conn:
        for s in signals:
            table = SIGNAL_TABLES[s.get("model") or "normal"]
            cur = conn.execute(
                f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}, first_seen_ts, last_edge) "
                f"VALUES ({', '.join('?' for _ in cols)}, ?, ?)",
                (*[s[c] for c in cols], now, s["net_edge"]),
            )
            if cur.rowcount:
                new += 1
            else:
                conn.execute(
                    f"UPDATE {table} SET last_edge = ? WHERE condition_id = ? AND side = ? AND result = 'PENDING'",
                    (s["net_edge"], s["condition_id"], s["side"]),
                )
    return new


def settle_weather_signals(db: Database, client: httpx.Client | None = None) -> int:
    """Settle PENDING signals of both models whose markets have closed, from Gamma outcomePrices."""
    with db.connect() as conn:
        pending = [
            {**dict(r), "_table": table}
            for table in SIGNAL_TABLES.values()
            for r in conn.execute(f"SELECT * FROM {table} WHERE result = 'PENDING'")
        ]
    if not pending:
        return 0
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0))
    settled = 0
    try:
        cids = sorted({r["condition_id"] for r in pending})
        closed: dict[str, dict[str, Any]] = {}
        for i in range(0, len(cids), 50):
            params = [("condition_ids", c) for c in cids[i : i + 50]] + [("closed", "true"), ("limit", 500)]
            resp = client.get(f"{GAMMA_BASE}/markets", params=params)
            resp.raise_for_status()
            for m in resp.json() or []:
                closed[str(m.get("conditionId"))] = m
        now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        updates = []
        for r in pending:
            m = closed.get(r["condition_id"])
            prices = _parse_json_list((m or {}).get("outcomePrices"))
            if not m or len(prices) < 2:
                continue
            yes_final = float(prices[0])
            if 0.01 < yes_final < 0.99:
                continue  # not cleanly resolved yet
            yes_won = yes_final >= 0.99
            side_won = yes_won if r["side"] == "YES" else not yes_won
            ask = r["entry_ask"]
            shares = STAKE_USD / ask
            pnl = shares * (1.0 if side_won else 0.0) - STAKE_USD - shares * taker_fee_per_share(ask, WEATHER_FEE_COEFF)
            outcome = 1.0 if yes_won else 0.0
            mkt = r["market_yes_ask"] if r["market_yes_ask"] is not None else (1.0 - ask if r["side"] == "NO" else ask)
            updates.append({
                "_table": r["_table"],
                "condition_id": r["condition_id"], "side": r["side"],
                "result": "WIN" if side_won else "LOSS",
                "pnl_per_100": round(pnl, 2),
                "brier_model": round((r["model_prob_yes"] - outcome) ** 2, 4),
                "brier_market": round((mkt - outcome) ** 2, 4),
                "resolved_at": now_s,
            })
        with db.connect() as conn:
            for table in SIGNAL_TABLES.values():
                conn.executemany(
                    f"""UPDATE {table} SET result = :result, pnl_per_100 = :pnl_per_100, brier_model = :brier_model,
                       brier_market = :brier_market, resolved_at = :resolved_at
                       WHERE condition_id = :condition_id AND side = :side""",
                    [{k: v for k, v in u.items() if k != "_table"} for u in updates if u["_table"] == table],
                )
        settled = len(updates)
    finally:
        if own:
            client.close()
    return settled


def weather_track_record(db: Database, model: str = "normal") -> dict[str, Any]:
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {SIGNAL_TABLES[model]}")]
    done = [r for r in rows if r["result"] in ("WIN", "LOSS")]
    wins = sum(1 for r in done if r["result"] == "WIN")
    n = len(done)
    return {
        "signals": len(rows),
        "pending": len(rows) - n,
        "wins": wins,
        "losses": n - wins,
        "hit_rate": round(100.0 * wins / n, 1) if n else 0.0,
        "avg_entry": round(statistics.fmean(r["entry_ask"] for r in done), 3) if n else 0.0,
        "roi_pct": round(100.0 * sum(r["pnl_per_100"] for r in done) / (STAKE_USD * n), 2) if n else 0.0,
        "pnl_usd": round(sum(r["pnl_per_100"] for r in done), 2),
        "brier_model": round(statistics.fmean(r["brier_model"] for r in done), 4) if n else None,
        "brier_market": round(statistics.fmean(r["brier_market"] for r in done), 4) if n else None,
    }
