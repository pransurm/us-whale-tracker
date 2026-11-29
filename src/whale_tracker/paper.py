"""Paper-trading ledger across signal strategies.

Every tracked signal becomes a flat ``$100`` paper position at the price a follower could have taken
(sharp consensus: first CLOB price after the signal, else the sharps' average; weather: the ask when
first seen), settled from the market's resolution after the taker fee. Nothing here places orders.

Strategies:
- ``sharps:<sport>``: sports sharp consensus (3+ graded wallets on the same side)
- ``weather-normal:<bucket>:<side>`` / ``weather-ensemble:<bucket>:<side>``: temperature edges from the
  normal model and the GFS+ECMWF ensemble-count model, where bucket is ``exact`` (one degree), ``range``
  (two-degree band) or ``tail`` (``or higher`` / ``or below``)
- ``sniper:<band>``: outcomes asked at 0.95+ shortly before close, held to settlement
- ``insider-late:<all|lowp>``: copy large fills placed in the last hour before a market's end;
  ``lowp`` only when the wallet's win record has binomial p < 0.05 against its entry prices
- ``btc5m:<up|down>``: BTC 5-minute Up/Down when 2+ Coinbase 1-minute indicators agree
"""

from datetime import datetime, timezone
from typing import Any

from whale_tracker.db import Database

STAKE_USD = 100.0
DEFAULT_BANKROLL = 10_000.0
# Entries this close to 0 or 1 mean the market had effectively resolved: no realistic fill
MIN_ENTRY, MAX_ENTRY = 0.03, 0.97


def _ts(val: Any) -> int | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return int(val)
    try:
        return int(datetime.fromisoformat(str(val).replace(" ", "T")).replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        return None


def weather_bucket_kind(bucket: str) -> str:
    b = bucket.lower()
    if "or higher" in b or "or below" in b:
        return "tail"
    if "-" in b.lstrip("-"):
        return "range"
    return "exact"


def paper_positions(db: Database) -> list[dict[str, Any]]:
    """All paper positions, oldest first."""
    out: list[dict[str, Any]] = []
    with db.connect() as conn:
        for r in conn.execute("SELECT * FROM sharp_signal_outcomes"):
            entry = r["signal_price"] or r["sharp_avg_price"]
            out.append({
                "strategy": f"sharps:{r['sport']}",
                "family": "sharps",
                "market": r["title"],
                "pick": r["outcome"],
                "entry": round(float(entry), 4),
                "stake": STAKE_USD,
                "opened_ts": int(r["first_seen_ts"]),
                "closed_ts": _ts(r["resolved_at"]),
                "result": r["result"],
                "pnl": r["pnl_per_100"],
            })
        for table, model in (("weather_signals", "normal"), ("weather_ensemble_signals", "ensemble")):
            for r in conn.execute(f"SELECT * FROM {table}"):
                out.append({
                    "strategy": f"weather-{model}:{weather_bucket_kind(r['bucket'])}:{r['side'].lower()}",
                    "family": f"weather-{model}",
                    "market": f"{r['city']} {r['metric']} {r['target_date']}: {r['bucket']}",
                    "pick": r["side"],
                    "entry": round(float(r["entry_ask"]), 4),
                    "stake": STAKE_USD,
                    "opened_ts": int(r["first_seen_ts"]),
                    "closed_ts": _ts(r["resolved_at"]),
                    "result": r["result"],
                    "pnl": r["pnl_per_100"],
                })
        for r in conn.execute("SELECT * FROM strategy_signals"):
            out.append({
                "strategy": r["strategy"],
                "family": r["family"],
                "market": r["market"],
                "pick": r["pick"],
                "entry": round(float(r["entry"]), 4),
                "stake": STAKE_USD,
                "opened_ts": int(r["opened_ts"]),
                "closed_ts": _ts(r["resolved_at"]),
                "result": r["result"],
                "pnl": r["pnl_per_100"],
            })
    for p in out:
        if not (MIN_ENTRY <= p["entry"] <= MAX_ENTRY):
            p["result"], p["pnl"] = "NO_FILL", None
    return sorted(out, key=lambda p: (p["opened_ts"], p["market"]))


def _stats(label: str, positions: list[dict[str, Any]]) -> dict[str, Any]:
    no_fill = sum(1 for p in positions if p["result"] == "NO_FILL")
    closed = sorted((p for p in positions if p["result"] != "PENDING" and p["pnl"] is not None), key=lambda p: p["closed_ts"] or 0)
    open_ = [p for p in positions if p["result"] == "PENDING"]
    positions = [p for p in positions if p["result"] != "NO_FILL"]
    wins = sum(1 for p in closed if p["result"] == "WIN")
    losses = sum(1 for p in closed if p["result"] == "LOSS")
    pnl = sum(p["pnl"] for p in closed)
    peak = run = max_dd = 0.0
    for p in closed:
        run += p["pnl"]
        peak = max(peak, run)
        max_dd = max(max_dd, peak - run)
    decided = wins + losses
    return {
        "strategy": label,
        "positions": len(positions),
        "no_fill": no_fill,
        "open": len(open_),
        "open_stake": round(sum(p["stake"] for p in open_), 2),
        "closed": len(closed),
        "wins": wins,
        "losses": losses,
        "win_rate": round(100.0 * wins / decided, 1) if decided else None,
        "worst_loss": round(min((p["pnl"] for p in closed), default=0.0), 2),
        "avg_entry": round(sum(p["entry"] for p in closed) / len(closed), 3) if closed else None,
        # Break-even win rate at these entry prices (ignoring fees), to compare with win_rate
        "breakeven_rate": round(100.0 * sum(p["entry"] for p in closed) / len(closed), 1) if closed else None,
        "pnl": round(pnl, 2),
        "roi_pct": round(100.0 * pnl / (STAKE_USD * len(closed)), 2) if closed else None,
        "max_drawdown": round(max_dd, 2),
    }


def paper_summary(
    db: Database, bankroll: float = DEFAULT_BANKROLL, exclude_families: tuple[str, ...] = (), views: bool = True
) -> dict[str, Any]:
    """Paper account summary. ``exclude_families`` drops whole strategy families (e.g. ``btc5m``).

    With ``views``, the result also carries ``views['without_btc5m']``: the same summary without the BTC
    5-minute strategy, precomputed so the static dashboard can switch to it without a server."""
    positions = [p for p in paper_positions(db) if p["family"] not in exclude_families]
    by_strategy: dict[str, list[dict[str, Any]]] = {}
    by_family: dict[str, list[dict[str, Any]]] = {}
    for p in positions:
        by_strategy.setdefault(p["strategy"], []).append(p)
        by_family.setdefault(p["family"], []).append(p)

    total = _stats("all", positions)
    closed = sorted((p for p in positions if p["result"] != "PENDING" and p["pnl"] is not None), key=lambda p: p["closed_ts"] or 0)
    equity, curve = bankroll, []
    for p in closed:
        equity += p["pnl"]
        curve.append({"ts": p["closed_ts"], "equity": round(equity, 2)})

    return {
        "bankroll": bankroll,
        "equity": round(bankroll + total["pnl"], 2),
        "cash": round(bankroll + total["pnl"] - total["open_stake"], 2),
        "total": total,
        "families": [_stats(k, v) for k, v in sorted(by_family.items())],
        "strategies": sorted(
            (_stats(k, v) for k, v in by_strategy.items()), key=lambda s: (-(s["closed"]), -s["positions"])
        ),
        "curve": curve,
        "open_positions": [p for p in reversed(positions) if p["result"] == "PENDING"][:40],
        "recent_closed": [p for p in reversed(closed) if p["result"] != "NO_FILL"][:25],
        **({"views": {"without_btc5m": paper_summary(db, bankroll, ("btc5m",), views=False)}} if views else {}),
    }
