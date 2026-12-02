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

from whale_tracker.config import settings
from whale_tracker.db import Database

STAKE_USD = 100.0
DEFAULT_BANKROLL = 10_000.0
# Entries this close to 0 or 1 mean the market had effectively resolved: no realistic fill
MIN_ENTRY, MAX_ENTRY = 0.03, 0.97
PAPER_TABLES = (
    "sharp_signal_outcomes",
    "weather_signals",
    "weather_ensemble_signals",
    "strategy_signals",
    "noise_desk_trades",
)


def effective_paper_reset_ts(db: Database) -> int:
    """Unix-seconds cutoff ignoring any paper trades opened before the latest reset."""
    stored = db.get_meta("paper_reset_ts")
    try:
        db_ts = int(stored) if stored is not None else 0
    except ValueError:
        db_ts = 0
    return max(int(settings.paper_reset_ts or 0), db_ts)


def reset_paper_ledger(db: Database, reset_ts: int | None = None) -> dict[str, int]:
    """Clear tracked paper positions back to 0 while preserving bar cache, backtests, and wallet grades."""
    db.init_schema()
    cutoff = int(reset_ts if reset_ts is not None else datetime.now(timezone.utc).timestamp())
    deleted: dict[str, int] = {}
    with db.connect() as conn:
        for table in PAPER_TABLES:
            cur = conn.execute(f"DELETE FROM {table}")
            deleted[table] = max(cur.rowcount or 0, 0)
    db.set_meta("paper_reset_ts", str(cutoff))
    return {"reset_ts": cutoff, **deleted}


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
                "kind": "binary",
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
                    "kind": "binary",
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
                "kind": "binary",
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
        for r in conn.execute("SELECT * FROM noise_desk_trades WHERE variant = 'base'"):
            st = str(r["status"] or "OPEN")
            pnl = r["pnl_usd"]
            res = "PENDING" if st == "OPEN" else ("WIN" if (pnl or 0) > 0 else "LOSS")
            mode = "override" if r["is_override"] else "agree"
            out.append({
                "kind": "futures",
                "strategy": f"noise-desk:{mode}",
                "family": "noise-desk",
                "market": f"{r['symbol']} {r['trade_date']} ({r['exit_reason'] or 'LIVE'})",
                "pick": r["side"],
                "entry": round(float(r["entry_price"]), 2),
                "stake": round(float(r["risk_pts"]) * 5.0, 2),
                "r_net": r["r_net"],
                "opened_ts": int(r["entry_ts"]),
                "closed_ts": int(r["exit_ts"]) if r["exit_ts"] is not None else None,
                "result": res,
                "pnl": pnl,
            })
    reset_ts = effective_paper_reset_ts(db)
    out = [p for p in out if not reset_ts or p["opened_ts"] >= reset_ts]
    for p in out:
        if p.get("kind", "binary") == "binary" and not (MIN_ENTRY <= p["entry"] <= MAX_ENTRY):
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
    binary_closed = [p for p in closed if p.get("kind", "binary") == "binary"]
    all_binary = bool(closed) and len(binary_closed) == len(closed)
    total_risked = sum(p["stake"] for p in closed)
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
        "avg_entry": round(sum(p["entry"] for p in binary_closed) / len(binary_closed), 3) if all_binary else None,
        # Break-even win rate at these entry prices (binary contracts only)
        "breakeven_rate": round(100.0 * sum(p["entry"] for p in binary_closed) / len(binary_closed), 1) if all_binary else None,
        "pnl": round(pnl, 2),
        "roi_pct": round(100.0 * pnl / total_risked, 2) if total_risked > 0 else None,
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
