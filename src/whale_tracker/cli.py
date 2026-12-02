from datetime import date, datetime, timedelta, timezone
import logging
from pathlib import Path
import sys
from typing import Any

import httpx
from rich.console import Console
from rich.table import Table
import typer
import uvicorn

from whale_tracker.alerts.telegram import (
    format_alert_html,
    format_cross_arb_html,
    format_kalshi_whale_html,
    format_noise_desk_html,
    format_pm_arb_html,
    format_pm_whale_html,
    format_sharp_consensus_html,
    format_weather_edge_html,
    send_telegram_message,
)
from whale_tracker.collectors.congress import BARGO_BASE_URL, fetch_congress_purchases
from whale_tracker.collectors.cross_arb import discover_candidate_pairs, evaluate_verified_cross_pairs
from whale_tracker.collectors.edgar_form4 import fetch_recent_insider_buys
from whale_tracker.collectors.kalshi import KALSHI_BASE, fetch_kalshi_open_markets, scan_kalshi_whales
from whale_tracker.collectors.market_uoa import scan_options_uoa, scan_volume_anomalies
from whale_tracker.collectors.noise_desk import (
    backtest_noise_desk,
    scan_noise_desk,
)
from whale_tracker.collectors.polymarket import (
    DATA_V2_BASE,
    GAMMA_BASE,
    fetch_trades_since,
    scan_polymarket_arbitrage,
    scan_polymarket_whales,
    trade_ts,
)
from whale_tracker.collectors.sharp_record import (
    record_consensus_signals,
    sharp_track_record,
    update_signal_outcomes,
)
from whale_tracker.collectors.sharp_wallets import compute_sharp_consensus, scan_sports_sharps
from whale_tracker.collectors.weather import (
    record_weather_signals,
    scan_weather_edges,
    settle_weather_signals,
    weather_track_record,
)
from whale_tracker.collectors.btc5m import backtest_btc5m, scan_btc5m
from whale_tracker.collectors.insider_timing import scan_insider_timing
from whale_tracker.collectors.sniper import backtest_sniper, scan_sniper
from whale_tracker.collectors.strategy_ledger import (
    latest_backtests,
    record_strategy_signals,
    settle_strategy_signals,
    store_backtest_run,
    strategy_track_record,
)
from whale_tracker.config import settings
from whale_tracker.db import Database
from whale_tracker.scoring import (
    compute_confluence_scores,
    is_high_conviction_cross_arb,
    is_high_conviction_kalshi_whale,
    is_high_conviction_pm_arb,
    is_high_conviction_pm_whale,
)
from whale_tracker.sports_backtest import run_reversion_backtest, run_sports_backtest
from whale_tracker.paper import paper_summary, reset_paper_ledger
from whale_tracker.sync import SyncError, sync_from_github

logger = logging.getLogger(__name__)
app = typer.Typer(help="us-whale-tracker: $0 US Stocks + Polymarket + Kalshi Scanner")
console = Console()


def _get_db() -> Database:
    return Database(settings.db_path)


def _load_universe(path: Path) -> list[str]:
    if not path.exists():
        return []
    tickers: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        sym = line.split("#", 1)[0].strip().upper()
        if sym and sym not in tickers:
            tickers.append(sym)
    return tickers


def _dispatch_alert(
    db: Database,
    alert_key: str,
    ticker: str,
    score: int,
    summary: str,
    html_text: str,
    dry_run: bool,
) -> None:
    if db.has_sent_alert(alert_key):
        return
    has_telegram = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    if dry_run or not has_telegram:
        console.print(f"[yellow][DRY-RUN ALERT][/yellow] {alert_key} -> {summary}")
        return
    try:
        if send_telegram_message(html_text):
            db.record_sent_alert(alert_key, ticker, score, summary)
            console.print(f"[green][TELEGRAM SENT][/green] {alert_key}")
    except Exception as exc:
        console.print(f"[red][TELEGRAM ERROR][/red] {alert_key}: {exc}")


def _render_report_tables(db: Database, days: int = 7) -> None:
    cutoff = (date.today() - timedelta(days=days)).isoformat()

    # 1. Stock Confluence
    scores = compute_confluence_scores(db, lookback_days=days)
    t_stocks = Table(title=f"US Stock Confluence (Last {days}d)")
    t_stocks.add_column("Ticker", style="bold cyan")
    t_stocks.add_column("Score", justify="right", style="bold green")
    t_stocks.add_column("Signals")
    for s in scores[:25]:
        t_stocks.add_row(s.ticker, str(s.score), " | ".join(s.reasons))
    console.print(t_stocks)

    with db.connect() as conn:
        pm_arbs = conn.execute(
            "SELECT * FROM polymarket_arbs WHERE created_at >= ? ORDER BY net_edge_pct DESC LIMIT 20",
            (cutoff,),
        ).fetchall()
        pm_whales = conn.execute(
            "SELECT * FROM polymarket_whales WHERE created_at >= ? ORDER BY notional_usd DESC LIMIT 20",
            (cutoff,),
        ).fetchall()
        kalshi_whales = conn.execute(
            "SELECT * FROM kalshi_whales WHERE created_at >= ? ORDER BY is_block_trade DESC, notional_usd DESC LIMIT 20",
            (cutoff,),
        ).fetchall()
        cross_arbs = conn.execute(
            "SELECT * FROM cross_venue_arbs WHERE created_at >= ? ORDER BY net_edge_pct DESC LIMIT 20",
            (cutoff,),
        ).fetchall()
        cross_cands = conn.execute(
            "SELECT * FROM cross_candidates ORDER BY similarity DESC LIMIT 20",
        ).fetchall()
        sports_runs = conn.execute(
            "SELECT * FROM sports_backtest_runs WHERE created_at >= ? ORDER BY created_at DESC, maker_pnl DESC LIMIT 20",
            (cutoff,),
        ).fetchall()

    t_pm_arb = Table(title=f"Polymarket Arbitrage (Last {days}d)")
    t_pm_arb.add_column("Mode")
    t_pm_arb.add_column("Type")
    t_pm_arb.add_column("Title", max_width=48)
    t_pm_arb.add_column("Net Cost", justify="right")
    t_pm_arb.add_column("Net Edge %", justify="right")
    t_pm_arb.add_column("Depth $", justify="right")
    for r in pm_arbs:
        t_pm_arb.add_row(
            r["execution_mode"],
            r["arb_type"],
            r["title"],
            f"${r['net_cost']:.4f}",
            f"{r['net_edge_pct']:.2f}%",
            f"${r['max_usd_capacity']:,.0f}",
        )
    console.print(t_pm_arb)

    t_pm_w = Table(title=f"Polymarket Whales (Last {days}d)")
    t_pm_w.add_column("Tag")
    t_pm_w.add_column("Market", max_width=45)
    t_pm_w.add_column("Side/Outcome")
    t_pm_w.add_column("Price", justify="right")
    t_pm_w.add_column("Notional $", justify="right")
    for r in pm_whales:
        t_pm_w.add_row(
            r["wallet_tag"],
            r["title"],
            f"{r['side']} {r['outcome']}",
            f"${r['price']:.3f}",
            f"${r['notional_usd']:,.0f}",
        )
    console.print(t_pm_w)

    t_k = Table(title=f"Kalshi Institutional Blocks & Whales (Last {days}d)")
    t_k.add_column("Type")
    t_k.add_column("Ticker")
    t_k.add_column("Side")
    t_k.add_column("Price", justify="right")
    t_k.add_column("Contracts", justify="right")
    t_k.add_column("Notional $", justify="right")
    for r in kalshi_whales:
        t_k.add_row(
            "BLOCK" if r["is_block_trade"] else "WHALE",
            r["ticker"],
            r["taker_side"],
            f"${r['price']:.3f}",
            f"{r['contracts']:,.0f}",
            f"${r['notional_usd']:,.0f}",
        )
    console.print(t_k)

    t_x = Table(title=f"Cross-Venue Arbitrage (Last {days}d)")
    t_x.add_column("Mode")
    t_x.add_column("Label", max_width=36)
    t_x.add_column("Direction")
    t_x.add_column("Div (c)", justify="right")
    t_x.add_column("Net Edge %", justify="right")
    t_x.add_column("Depth $", justify="right")
    for r in cross_arbs:
        t_x.add_row(
            r["signal_mode"],
            r["label"],
            r["direction"],
            f"{r['divergence_cents']:.1f}c",
            f"{r['net_edge_pct']:.2f}%",
            f"${r['max_usd_capacity']:,.0f}",
        )
    console.print(t_x)

    if cross_cands:
        t_c = Table(title="Discovered Candidate Pairs (Top 20)")
        t_c.add_column("Sim %", justify="right")
        t_c.add_column("Kalshi Ticker")
        t_c.add_column("Kalshi Title", max_width=38)
        t_c.add_column("Polymarket Title", max_width=38)
        for r in cross_cands:
            t_c.add_row(
                f"{r['similarity']:.1f}%",
                r["kalshi_ticker"],
                r["kalshi_title"],
                r["poly_title"],
            )
        console.print(t_c)

    t_sb = Table(title=f"Sports Swing-Hedge Backtests (Last {days}d)")
    t_sb.add_column("Sport", style="bold cyan")
    t_sb.add_column("Scanned", justify="right")
    t_sb.add_column("Triggered", justify="right")
    t_sb.add_column("Double-Touch %", justify="right")
    t_sb.add_column("Entry / Hedge", justify="right")
    t_sb.add_column("Maker PnL", justify="right")
    t_sb.add_column("Taker PnL", justify="right")
    for r in sports_runs:
        t_sb.add_row(
            r["sport"].upper(),
            str(r["markets_scanned"]),
            str(r["trades_triggered"]),
            f"{r['double_touch_rate']:.1f}%",
            f"${r['entry_price']:.2f} / ${r['hedge_price']:.2f}",
            f"${r['maker_pnl']:+,.2f}",
            f"${r['taker_pnl']:+,.2f}",
        )
    console.print(t_sb)

    _render_sports_extension_tables(db, days=days)


def _render_sports_extension_tables(db: Database, days: int = 7) -> None:
    signals = compute_sharp_consensus(db, hours=24)
    t_sc = Table(title="Sports Sharp Consensus (Last 24h)")
    t_sc.add_column("Sport", style="bold cyan")
    t_sc.add_column("Market")
    t_sc.add_column("Outcome", style="bold")
    t_sc.add_column("Sharps", justify="right", style="bold green")
    t_sc.add_column("Sharp $", justify="right")
    t_sc.add_column("Avg Px", justify="right")
    t_sc.add_column("Opp $", justify="right")
    for s in signals[:15]:
        t_sc.add_row(
            s["sport"].upper(),
            s["title"][:48],
            s["outcome"],
            str(s["sharp_wallets"]),
            f"${s['sharp_usd']:,.0f}",
            f"${s['avg_price']:.3f}",
            f"${s['opposing_usd']:,.0f}",
        )
    console.print(t_sc)
    _render_sharp_record_table(db)
    _render_weather_tables(db)
    _render_strategy_tables(db)
    _render_noise_desk_tables(db)
    _render_paper(db, 10_000.0)

    since_ts = int((datetime.now(timezone.utc) - timedelta(days=days)).timestamp())
    with db.connect() as conn:
        sharp_trades = conn.execute(
            """
            SELECT sport, title, outcome, side, price, notional_usd, n_bets, shrunk_roi, t_stat
            FROM sports_sharp_trades WHERE grade = 'SHARP' AND trade_ts >= ?
            ORDER BY trade_ts DESC LIMIT 15
            """,
            (since_ts,),
        ).fetchall()
        rev_runs = conn.execute(
            "SELECT * FROM reversion_backtest_runs WHERE created_at >= ? ORDER BY created_at DESC, taker_pnl DESC LIMIT 12",
            ((date.today() - timedelta(days=days)).isoformat(),),
        ).fetchall()

    t_st = Table(title=f"Sports SHARP Wallet Fills (Last {days}d)")
    t_st.add_column("Sport", style="bold cyan")
    t_st.add_column("Market")
    t_st.add_column("Side/Outcome")
    t_st.add_column("Price", justify="right")
    t_st.add_column("Notional $", justify="right", style="bold")
    t_st.add_column("Bets", justify="right")
    t_st.add_column("Shrunk ROI", justify="right")
    t_st.add_column("t", justify="right")
    for r in sharp_trades:
        t_st.add_row(
            r["sport"].upper(),
            r["title"][:44],
            f"{r['side']} {r['outcome']}",
            f"{r['price']:.3f}",
            f"${r['notional_usd']:,.0f}",
            str(r["n_bets"]),
            f"{r['shrunk_roi'] * 100:+.1f}%",
            f"{r['t_stat']:+.2f}",
        )
    console.print(t_st)

    t_rv = Table(title=f"Sports Shock-Reversion Backtests (Last {days}d)")
    t_rv.add_column("Sport", style="bold cyan")
    t_rv.add_column("In-Game Mkts", justify="right")
    t_rv.add_column("z / Window / Hold", justify="right")
    t_rv.add_column("Trades", justify="right")
    t_rv.add_column("Win %", justify="right")
    t_rv.add_column("Maker PnL", justify="right")
    t_rv.add_column("Taker PnL", justify="right")
    t_rv.add_column("t", justify="right")
    for r in rev_runs:
        t_rv.add_row(
            r["sport"].upper(),
            str(r["in_game_markets"]),
            f"{r['z_entry']:.1f} / {r['window_bars']} / {r['hold_bars']}",
            str(r["trades"]),
            f"{r['win_rate']:.1f}%",
            f"${r['maker_pnl']:+,.2f}",
            f"${r['taker_pnl']:+,.2f}",
            f"{r['t_stat']:+.2f}",
        )
    console.print(t_rv)


@app.command()
def init() -> None:
    """Initialize SQLite schema (WAL mode) and verify local data paths."""
    db = _get_db()
    db.init_schema()
    with db.connect() as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]

    console.print(f"[green]Initialized SQLite database[/green] at {settings.db_path} (journal_mode={mode})")
    console.print(f"Universe path: {settings.universe_path} ({'exists' if settings.universe_path.exists() else 'MISSING'})")
    console.print(f"Cross pairs path: {settings.cross_pairs_path} ({'exists' if settings.cross_pairs_path.exists() else 'MISSING'})")
    console.print(f"SEC identity: {settings.sec_identity}")


def _run_stocks_scan(
    db: Database,
    skip_edgar: bool,
    skip_congress: bool,
    skip_options: bool,
) -> None:
    recent_signal_tickers: list[str] = []

    if not skip_edgar:
        try:
            insiders = fetch_recent_insider_buys()
            ins_cnt = db.insert_ignore("insider_trades", insiders)
            recent_signal_tickers.extend(r["ticker"] for r in insiders)
            console.print(f"[cyan]SEC Form 4:[/cyan] fetched {len(insiders)} qualifying buys, inserted {ins_cnt} new")
        except Exception as exc:
            console.print(f"[red]SEC Form 4 failed:[/red] {exc}")

    if not skip_congress:
        try:
            cong = fetch_congress_purchases()
            cong_cnt = db.insert_ignore("congress_trades", cong)
            recent_signal_tickers.extend(r["ticker"] for r in cong if r["amount_mid_usd"] >= 15_000)
            console.print(f"[cyan]Congress STOCK Act:[/cyan] fetched {len(cong)} purchases, inserted {cong_cnt} new")
        except Exception as exc:
            console.print(f"[red]Congress scan failed:[/red] {exc}")

    universe = _load_universe(settings.universe_path)
    rvol_hits: list[dict[str, Any]] = []
    try:
        rvol_hits = scan_volume_anomalies(universe)
        rvol_cnt = db.insert_ignore("volume_anomalies", rvol_hits)
        console.print(
            f"[cyan]Stage 1 RVOL:[/cyan] scanned {len(universe)} tickers, {len(rvol_hits)} spikes, inserted {rvol_cnt} new"
        )
    except Exception as exc:
        console.print(f"[red]Stage 1 RVOL failed:[/red] {exc}")

    if skip_options:
        return

    cutoff_7d = (date.today() - timedelta(days=7)).isoformat()
    cutoff_14d = (date.today() - timedelta(days=14)).isoformat()
    with db.connect() as conn:
        db_ins = [
            r["ticker"]
            for r in conn.execute(
                "SELECT DISTINCT ticker FROM insider_trades WHERE filing_date >= ? AND UPPER(tx_code) = 'P' AND value_usd >= ?",
                (cutoff_7d, settings.insider_min_usd),
            ).fetchall()
        ]
        db_cong = [
            r["ticker"]
            for r in conn.execute(
                "SELECT DISTINCT ticker FROM congress_trades WHERE disclosure_date >= ? AND amount_mid_usd >= 15000",
                (cutoff_14d,),
            ).fetchall()
        ]

    stage2_pool: list[str] = []
    for sym in [r["ticker"] for r in rvol_hits] + recent_signal_tickers + db_ins + db_cong:
        if sym and sym not in stage2_pool:
            stage2_pool.append(sym)
    try:
        uoa_hits = scan_options_uoa(stage2_pool)
        uoa_cnt = db.insert_ignore("options_anomalies", uoa_hits)
        console.print(
            f"[cyan]Stage 2 Options UOA:[/cyan] checked {min(len(stage2_pool), settings.max_stage2_tickers)} candidates, "
            f"{len(uoa_hits)} contracts, inserted {uoa_cnt} new"
        )
    except Exception as exc:
        console.print(f"[red]Stage 2 UOA failed:[/red] {exc}")


# Feeds page back to the newest trade the previous scan saw, minus a minute of overlap (dedup handles repeats).
# The first scan, or one after a long outage, looks back at most WATERMARK_MAX_LOOKBACK_S.
WATERMARK_OVERLAP_S = 60
WATERMARK_MAX_LOOKBACK_S = 6 * 3600


def _since(db: Database, feed: str) -> int:
    now = int(datetime.now(timezone.utc).timestamp())
    last = db.get_watermark(feed)
    floor = now - WATERMARK_MAX_LOOKBACK_S
    return max(floor, last - WATERMARK_OVERLAP_S) if last else now - 3600


def _advance(db: Database, feed: str, timestamps: list[int]) -> None:
    newest = max((t for t in timestamps if t), default=0)
    if newest:
        db.set_watermark(feed, newest)


def _run_polymarket_scan(
    db: Database,
    client: httpx.Client | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    pm_arbs: list[dict[str, Any]] = []
    pm_whales: list[dict[str, Any]] = []
    try:
        pm_arbs = scan_polymarket_arbitrage(
            min_liquidity_usd=settings.pm_min_liquidity_usd,
            min_net_edge_pct=settings.pm_min_arb_edge_pct,
        )
        pm_arb_cnt = db.insert_ignore("polymarket_arbs", pm_arbs)
        console.print(f"[cyan]Polymarket Arbs:[/cyan] found {len(pm_arbs)}, inserted {pm_arb_cnt} new")
    except Exception as exc:
        console.print(f"[red]Polymarket Arb scan failed:[/red] {exc}")

    try:
        since = _since(db, "pm_whales")
        kw: dict[str, Any] = {"min_trade_usd": settings.pm_min_whale_usd, "since_ts": since}
        if client is not None and getattr(scan_polymarket_whales, "__module__", "") == "whale_tracker.collectors.polymarket":
            kw["client"] = client
            if prefetched_trades is not None:
                kw["prefetched_trades"] = prefetched_trades
        pm_whales = scan_polymarket_whales(**kw)
        _advance(db, "pm_whales", [trade_ts({"timestamp": w.get("trade_ts")}) for w in pm_whales])
        pm_w_cnt = db.insert_ignore("polymarket_whales", pm_whales)
        console.print(f"[cyan]Polymarket Whales:[/cyan] found {len(pm_whales)}, inserted {pm_w_cnt} new")
    except Exception as exc:
        console.print(f"[red]Polymarket Whale scan failed:[/red] {exc}")
    return pm_arbs, pm_whales


def _run_sharps_scan(
    db: Database,
    client: httpx.Client | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Grade wallets behind recent sports fills, store them, and return current sharp-consensus signals."""
    try:
        since = _since(db, "sports_sharps")
        if client is not None and getattr(scan_sports_sharps, "__module__", "") == "whale_tracker.collectors.sharp_wallets":
            rows = scan_sports_sharps(db, since_ts=since, client=client, prefetched_trades=prefetched_trades)
        else:
            rows = scan_sports_sharps(db, since_ts=since)
        _advance(db, "sports_sharps", [r["trade_ts"] for r in rows])
        cnt = db.insert_ignore("sports_sharp_trades", rows)
        n_sharp = sum(1 for r in rows if r["grade"] == "SHARP")
        console.print(
            f"[cyan]Sports Sharps:[/cyan] {len(rows)} graded sports fills ({n_sharp} by SHARP wallets), inserted {cnt} new"
        )
    except Exception as exc:
        console.print(f"[red]Sports sharp scan failed:[/red] {exc}")
    signals: list[dict[str, Any]] = []
    try:
        signals = compute_sharp_consensus(db, hours=24)
        new = record_consensus_signals(db, signals)
        console.print(f"[cyan]Sharp Consensus:[/cyan] {len(signals)} markets, {new} newly tracked")
    except Exception as exc:
        console.print(f"[red]Sharp consensus failed:[/red] {exc}")
    _update_sharp_record(db)
    return signals


def _update_sharp_record(db: Database) -> None:
    try:
        st = update_signal_outcomes(db)
        console.print(
            f"[cyan]Sharp Track Record:[/cyan] {st['pending']} pending checked, "
            f"{st['priced']} priced, {st['clv']} closing lines, {st['settled']} settled"
        )
    except Exception as exc:
        console.print(f"[red]Sharp track-record update failed:[/red] {exc}")


def _render_sharp_record_table(db: Database) -> None:
    t = Table(title="Sharp Consensus Track Record ($100 taker at signal price, 5% sports fee)")
    t.add_column("Group", style="bold cyan")
    t.add_column("Signals", justify="right")
    t.add_column("Pending", justify="right")
    t.add_column("W-L-V", justify="right")
    t.add_column("Hit %", justify="right")
    t.add_column("Avg Entry", justify="right")
    t.add_column("Luck z", justify="right")
    t.add_column("ROI", justify="right", style="bold")
    t.add_column("PnL", justify="right")
    t.add_column("Avg CLV", justify="right")
    for r in sharp_track_record(db):
        t.add_row(
            r["group"].upper(),
            str(r["signals"]),
            str(r["pending"]),
            f"{r['wins']}-{r['losses']}-{r['voids']}",
            f"{r['hit_rate']:.1f}%",
            f"{r['avg_entry']:.3f}",
            f"{r['luck_z']:+.2f}",
            f"{r['roi_pct']:+.1f}%",
            f"${r['pnl_usd']:+,.2f}",
            f"{r['avg_clv_cents']:+.1f}c (n={r['clv_n']})" if r["avg_clv_cents"] is not None else "-",
        )
    console.print(t)


def _run_weather_scan(db: Database) -> list[dict[str, Any]]:
    """Price daily-temperature buckets from forecasts, record edges, and settle closed ones."""
    signals: list[dict[str, Any]] = []
    try:
        signals, stats = scan_weather_edges()
        new = record_weather_signals(db, signals)
        console.print(
            f"[cyan]Weather Edges:[/cyan] {stats['markets']} temperature markets, priced {stats['priced']} "
            f"(ensemble {stats.get('priced_ensemble', 0)}), "
            f"{sum(1 for x in signals if x.get('model') == 'normal')} normal + "
            f"{sum(1 for x in signals if x.get('model') == 'ensemble')} ensemble edges, {new} newly tracked"
        )
        if stats["skipped"]:
            console.print(f"[cyan]Weather skipped:[/cyan] {stats['skipped']}")
        for stage, err in stats["errors"].items():
            console.print(f"[yellow]Weather {stage} error:[/yellow] {err}")
    except Exception as exc:
        console.print(f"[red]Weather scan failed:[/red] {exc}")
    try:
        settled = settle_weather_signals(db)
        console.print(f"[cyan]Weather Track Record:[/cyan] {settled} settled this run")
    except Exception as exc:
        console.print(f"[red]Weather settlement failed:[/red] {exc}")
    return signals


def _render_weather_tables(db: Database) -> None:
    for model, table in (("normal", "weather_signals"), ("ensemble", "weather_ensemble_signals")):
        with db.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT city, target_date, metric, bucket, side, entry_ask, model_prob_yes, model_mu, model_sigma, unit,
                       last_edge, depth_usd, result, pnl_per_100
                FROM {table} ORDER BY first_seen_ts DESC, net_edge DESC LIMIT 15
                """
            ).fetchall()
        t = Table(title=f"Weather Edges, {model} model (forecast vs ask, latest 15; unproven model)")
        for col in ("City", "Date", "Metric", "Bucket", "Buy", "Ask", "Model YES", "Forecast", "Edge", "Depth $", "Result", "PnL/$100"):
            t.add_column(col, justify="left" if col in ("City", "Date", "Metric", "Bucket", "Buy", "Result") else "right")
        for r in rows:
            t.add_row(
                r["city"], r["target_date"], r["metric"], r["bucket"], r["side"], f"{r['entry_ask']:.3f}",
                f"{r['model_prob_yes'] * 100:.1f}%", f"{r['model_mu']:.1f}±{r['model_sigma']:.1f}°{r['unit']}",
                f"{r['last_edge'] * 100:+.1f}c", f"${r['depth_usd']:,.0f}", r["result"],
                f"${r['pnl_per_100']:+,.2f}" if r["pnl_per_100"] is not None else "-",
            )
        console.print(t)
        rec = weather_track_record(db, model)
        if rec["wins"] + rec["losses"]:
            console.print(
                f"[bold]Weather {model} record:[/bold] {rec['wins']}-{rec['losses']} ({rec['hit_rate']}%), ROI {rec['roi_pct']:+.1f}%, "
                f"Brier model {rec['brier_model']} vs market {rec['brier_market']} (lower is better), {rec['pending']} pending"
            )
        else:
            console.print(f"[bold]Weather {model} record:[/bold] nothing settled yet, {rec['pending']} pending")


def _run_strategies_scan(
    db: Database,
    client: httpx.Client | None = None,
    prefetched_trades: list[dict[str, Any]] | None = None,
) -> None:
    """Resolution sniper, insider-timing and BTC 5m paper signals, then settle closed ones."""
    try:
        sigs, st = scan_sniper()
        new = record_strategy_signals(db, sigs)
        console.print(f"[cyan]Resolution Sniper:[/cyan] {st['markets']} markets near close, {len(sigs)} asks at 0.95-0.97, {new} new")
    except Exception as exc:
        console.print(f"[red]Sniper scan failed:[/red] {exc}")
    try:
        since_ins = _since(db, "insider_late")
        if client is not None and getattr(scan_insider_timing, "__module__", "") == "whale_tracker.collectors.insider_timing":
            sigs, st = scan_insider_timing(db, since_ts=since_ins, client=client, prefetched_trades=prefetched_trades)
        else:
            sigs, st = scan_insider_timing(db, since_ts=since_ins)
        if st.get("max_ts"):
            _advance(db, "insider_late", [st["max_ts"]])
        new = record_strategy_signals(db, sigs)
        console.print(
            f"[cyan]Insider Timing:[/cyan] {st['trades']} large fills, {st['late_large']} in the last hour before end, "
            f"{st['low_p']} by low-p wallets, {new} new signals"
        )
    except Exception as exc:
        console.print(f"[red]Insider-timing scan failed:[/red] {exc}")
    try:
        sigs, st = scan_btc5m()
        new = record_strategy_signals(db, sigs)
        console.print(f"[cyan]BTC 5m:[/cyan] votes {st.get('votes')}, decision {st.get('decision') or 'none'}, {new} new")
    except Exception as exc:
        console.print(f"[red]BTC 5m scan failed:[/red] {exc}")
    _settle_strategies(db)


def _settle_strategies(db: Database) -> None:
    try:
        console.print(f"[cyan]Strategy settlement:[/cyan] {settle_strategy_signals(db)} settled")
    except Exception as exc:
        console.print(f"[red]Strategy settlement failed:[/red] {exc}")


def _render_strategy_tables(db: Database) -> None:
    t = Table(title="Newer Paper Strategies (forward record, $100 taker per signal)")
    for col in ("Strategy", "Signals", "Pending", "W-L", "PnL", "Brier (entry px)"):
        t.add_column(col, justify="left" if col == "Strategy" else "right")
    for r in strategy_track_record(db):
        t.add_row(
            r["strategy"], str(r["signals"]), str(r["pending"]), f"{r['wins']}-{r['losses']}",
            f"${r['pnl_usd']:+,.2f}", "-" if r["brier_market"] is None else f"{r['brier_market']:.4f}",
        )
    console.print(t)
    runs = latest_backtests(db)
    if runs:
        b = Table(title="Latest Strategy Backtests (after fees and slippage)")
        for col in ("Strategy", "Trades", "Win %", "Break-even %", "ROI", "t", "Worst loss", "Run at"):
            b.add_column(col, justify="left" if col in ("Strategy", "Run at") else "right")
        for r in runs:
            sm = r["summary"]
            b.add_row(
                r["strategy"], str(r["trades"]), "-" if r["win_rate"] is None else f"{r['win_rate']:.1f}%",
                "-" if r["breakeven_rate"] is None else f"{r['breakeven_rate']:.1f}%",
                "-" if r["roi_pct"] is None else f"{r['roi_pct']:+.2f}%", "-" if r["t_stat"] is None else f"{r['t_stat']:+.2f}",
                "-" if sm.get("worst_loss") is None else f"${sm['worst_loss']:+.2f}", r["created_at"],
            )
        console.print(b)


def _run_kalshi_scan(db: Database) -> list[dict[str, Any]]:
    try:
        k_whales = scan_kalshi_whales(min_notional_usd=settings.kalshi_min_whale_usd)
        k_cnt = db.insert_ignore("kalshi_whales", k_whales)
        console.print(f"[cyan]Kalshi Whales:[/cyan] found {len(k_whales)}, inserted {k_cnt} new")
        return k_whales
    except Exception as exc:
        console.print(f"[red]Kalshi scan failed:[/red] {exc}")
        return []


def _run_cross_scan(db: Database, discover_pairs: bool) -> list[dict[str, Any]]:
    cross_arbs: list[dict[str, Any]] = []
    try:
        cross_arbs = evaluate_verified_cross_pairs(
            settings.cross_pairs_path,
            min_edge_pct=settings.cross_min_edge_pct,
            min_divergence_cents=settings.cross_min_divergence_cents,
        )
        c_cnt = db.insert_ignore("cross_venue_arbs", cross_arbs)
        console.print(f"[cyan]Cross-Venue Verified Pairs:[/cyan] evaluated {len(cross_arbs)} signals, inserted {c_cnt} new")
    except Exception as exc:
        console.print(f"[red]Cross-venue evaluation failed:[/red] {exc}")

    if discover_pairs:
        try:
            with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as client:
                p_resp = client.get(
                    f"{GAMMA_BASE}/markets",
                    params={"active": "true", "closed": "false", "limit": 250, "order": "volume24hr", "ascending": "false"},
                )
                p_resp.raise_for_status()
                poly_markets = p_resp.json()
            kalshi_markets = fetch_kalshi_open_markets()
            cands = discover_candidate_pairs(poly_markets, kalshi_markets)
            cand_cnt = db.insert_ignore("cross_candidates", cands)
            console.print(f"[cyan]Cross-Pair Discovery:[/cyan] found {len(cands)} candidates, inserted {cand_cnt} new")
        except Exception as exc:
            console.print(f"[red]Cross-pair discovery failed:[/red] {exc}")
    return cross_arbs


def _run_noise_desk_scan(db: Database) -> list[dict[str, Any]]:
    try:
        alerts, st = scan_noise_desk(db)
        console.print(
            f"[cyan]Noise Desk (MES):[/cyan] fetched {st['fetched']} bars "
            f"(sanitized {st['sanitized']}), synced {st['trades_synced']} trades ({st['dataset']})"
        )
        base_snap = (st.get("snapshots") or {}).get("base")
        if base_snap:
            console.print(
                f"  [dim]{base_snap['time_ny']} ET | {base_snap['bias']} | "
                f"band {base_snap['lower']}–{base_snap['upper']} | px {base_snap['price']} | "
                f"{base_snap['status']}[/dim]"
            )
        return alerts
    except Exception as exc:
        console.print(f"[red]Noise Desk scan failed:[/red] {exc}")
        return []


def _render_noise_desk_tables(db: Database) -> None:
    with db.connect() as conn:
        snaps = conn.execute("SELECT * FROM noise_desk_snapshots ORDER BY variant ASC").fetchall()
        runs = conn.execute(
            "SELECT * FROM noise_desk_backtest_runs ORDER BY created_at DESC, id DESC LIMIT 12"
        ).fetchall()
    if snaps:
        t = Table(title="Noise Desk Live Panel (MES=F, SPY-sanitized)")
        for col in ("Variant", "Time NY", "Bias", "Band", "VWAP", "Price", "Status", "Open R", "Challenge"):
            t.add_column(col, justify="right" if col in ("Band", "VWAP", "Price", "Open R") else "left")
        for s in snaps:
            band = f"{s['lower']:.2f}–{s['upper']:.2f}" if s["lower"] is not None and s["upper"] is not None else "-"
            t.add_row(
                s["variant"], s["time_ny"], s["bias"], band,
                f"{s['vwap']:.2f}" if s["vwap"] is not None else "-",
                f"{s['price']:.2f}" if s["price"] is not None else "-",
                s["status"], s["open_r"] or "-", s["challenge"] or "-",
            )
        console.print(t)
    if runs:
        b = Table(title="Noise Desk Backtests (1 MES, 1 tick slippage/side + $1.24 fees)")
        for col in ("Variant", "Dataset", "Window", "Trades", "Win %", "Net R", "PF", "Max DD", "1 MES P&L"):
            b.add_column(col, justify="left" if col in ("Variant", "Dataset", "Window") else "right")
        for r in runs:
            b.add_row(
                r["variant"], r["dataset"], f"{r['start_date']}..{r['end_date']}", str(r["trades"]),
                "-" if r["win_rate"] is None else f"{r['win_rate']:.1f}%",
                f"{r['net_r']:+.2f}R", "-" if r["profit_factor"] is None else f"{r['profit_factor']:.2f}",
                f"{r['max_dd_r']:.1f}R", f"${r['pnl_usd']:+,.2f}",
            )
        console.print(b)


def _dispatch_all_alerts(
    db: Database,
    run_stocks: bool,
    pm_arbs: list[dict[str, Any]],
    pm_whales: list[dict[str, Any]],
    k_whales: list[dict[str, Any]],
    cross_arbs: list[dict[str, Any]],
    dry_run: bool,
    sharp_signals: list[dict[str, Any]] | None = None,
    weather_signals: list[dict[str, Any]] | None = None,
    noise_desk_alerts: list[dict[str, Any]] | None = None,
) -> None:
    today_iso = date.today().isoformat()
    if settings.noise_desk_alerts:
        for nd in noise_desk_alerts or []:
            _dispatch_alert(
                db,
                alert_key=f"NOISE_DESK:{nd['variant']}:{nd['kind']}:{nd['time_ny']}:{nd['side']}",
                ticker=settings.noise_desk_symbol,
                score=100,
                summary=nd["line"],
                html_text=format_noise_desk_html(nd),
                dry_run=dry_run,
            )
    if settings.weather_alerts:
        for ws in weather_signals or []:
            if ws["net_edge"] < settings.weather_alert_min_edge:
                continue
            _dispatch_alert(
                db,
                alert_key=f"WEATHER:{ws['condition_id']}:{ws['side']}",
                ticker=f"{ws['city']} {ws['target_date']}"[:40],
                score=int(round(ws["net_edge"] * 100)),
                summary=f"Buy {ws['side']} {ws['bucket']} {ws['city']} {ws['target_date']} @ {ws['entry_ask']:.3f}, edge {ws['net_edge'] * 100:.1f}c",
                html_text=format_weather_edge_html(ws),
                dry_run=dry_run,
            )
    for sc in sharp_signals or []:
        _dispatch_alert(
            db,
            # Re-alert only when another sharp wallet joins the same side
            alert_key=f"SHARP:{sc['condition_id']}:{sc['outcome']}:{sc['sharp_wallets']}",
            ticker=sc["title"][:40],
            score=sc["sharp_wallets"],
            summary=f"{sc['sharp_wallets']} sharps long {sc['outcome']} ${sc['sharp_usd']:,.0f} on {sc['title']}",
            html_text=format_sharp_consensus_html(sc),
            dry_run=dry_run,
        )

    if run_stocks:
        for ts in compute_confluence_scores(db, lookback_days=7):
            if ts.score >= settings.alert_score_threshold:
                _dispatch_alert(
                    db,
                    alert_key=f"STOCK:{ts.ticker}:{today_iso}:{ts.score}",
                    ticker=ts.ticker,
                    score=ts.score,
                    summary=" | ".join(ts.reasons),
                    html_text=format_alert_html(ts),
                    dry_run=dry_run,
                )

    for arb in pm_arbs:
        if is_high_conviction_pm_arb(arb):
            _dispatch_alert(
                db,
                alert_key=f"PM_ARB:{arb['dedup_hash']}",
                ticker=arb["event_slug"],
                score=int(round(arb["net_edge_pct"] * 100)),
                summary=f"{arb['title']} ({arb['net_edge_pct']}% net, ${arb['max_usd_capacity']} depth)",
                html_text=format_pm_arb_html(arb),
                dry_run=dry_run,
            )

    for pw in pm_whales:
        if is_high_conviction_pm_whale(pw):
            _dispatch_alert(
                db,
                alert_key=f"PM_WHALE:{pw['dedup_hash']}",
                ticker=pw["title"][:40],
                score=int(round(pw["notional_usd"])),
                summary=f"{pw['wallet_tag']} {pw['side']} ${pw['notional_usd']:,.0f} on {pw['title']}",
                html_text=format_pm_whale_html(pw),
                dry_run=dry_run,
            )

    for kw in k_whales:
        if is_high_conviction_kalshi_whale(kw):
            _dispatch_alert(
                db,
                alert_key=f"KALSHI_WHALE:{kw['dedup_hash']}",
                ticker=kw["ticker"],
                score=int(round(kw["notional_usd"])),
                summary=f"{'BLOCK' if kw['is_block_trade'] else 'WHALE'} {kw['taker_side']} ${kw['notional_usd']:,.0f}",
                html_text=format_kalshi_whale_html(kw),
                dry_run=dry_run,
            )

    for ca in cross_arbs:
        if is_high_conviction_cross_arb(ca):
            _dispatch_alert(
                db,
                alert_key=f"CROSS:{ca['dedup_hash']}",
                ticker=ca["kalshi_ticker"],
                score=int(round(max(ca["net_edge_pct"] * 100, ca["divergence_cents"]))),
                summary=f"{ca['signal_mode']} {ca['label']} ({ca['net_edge_pct']}% / {ca['divergence_cents']}c)",
                html_text=format_cross_arb_html(ca),
                dry_run=dry_run,
            )


@app.command()
def scan(
    stocks_only: bool = typer.Option(False, "--stocks-only", help="Run only US Equities collectors."),
    polymarket_only: bool = typer.Option(False, "--polymarket-only", help="Run only Polymarket collectors."),
    kalshi_only: bool = typer.Option(False, "--kalshi-only", help="Run only Kalshi collectors."),
    cross_only: bool = typer.Option(False, "--cross-only", help="Run only Cross-Venue arb collectors."),
    sharps_only: bool = typer.Option(False, "--sharps-only", help="Run only the sports sharp-wallet scan."),
    weather_only: bool = typer.Option(False, "--weather-only", help="Run only the daily-temperature edge scan."),
    strategies_only: bool = typer.Option(
        False, "--strategies-only", help="Run only the sniper, insider-timing and BTC 5m paper strategies."
    ),
    noise_desk_only: bool = typer.Option(
        False, "--noise-desk-only", help="Run only the Noise Desk MES 5m scanner & paper ledger."
    ),
    discover_pairs: bool = typer.Option(False, "--discover-pairs", help="Fuzzy-discover candidate Poly x Kalshi pairs."),
    skip_edgar: bool = typer.Option(False, "--skip-edgar", help="Skip SEC EDGAR Form 4 scan."),
    skip_congress: bool = typer.Option(False, "--skip-congress", help="Skip Bargo Congress scan."),
    skip_options: bool = typer.Option(False, "--skip-options", help="Skip Stage 2 yfinance options UOA scan."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Print alert previews instead of sending Telegram alerts."),
) -> None:
    """Run selected market scanners, store signals in SQLite, and dispatch deduplicated alerts."""
    db = _get_db()
    db.init_schema()

    any_only = (
        stocks_only or polymarket_only or kalshi_only or cross_only
        or sharps_only or weather_only or strategies_only or noise_desk_only
    )
    run_strategies = strategies_only or polymarket_only or not any_only
    run_stocks = stocks_only or not any_only
    run_noise_desk = noise_desk_only or stocks_only or not any_only
    run_poly = polymarket_only or not any_only
    run_sharps = sharps_only or polymarket_only or not any_only
    run_weather = weather_only or polymarket_only or not any_only
    run_kalshi = kalshi_only or not any_only
    run_cross = cross_only or not any_only

    if run_stocks:
        _run_stocks_scan(db, skip_edgar=skip_edgar, skip_congress=skip_congress, skip_options=skip_options)

    noise_desk_alerts = _run_noise_desk_scan(db) if run_noise_desk else []
    shared_trades: list[dict[str, Any]] | None = None
    with httpx.Client(timeout=httpx.Timeout(20.0, connect=6.0)) as shared_client:
        # When sports_sharps runs alongside pm_whales or insider_timing, fetch the $500+ trade window once.
        if (
            run_sharps
            and (run_poly or run_strategies)
            and getattr(scan_sports_sharps, "__module__", "") == "whale_tracker.collectors.sharp_wallets"
        ):
            try:
                since_vals = [_since(db, "sports_sharps")]
                if run_poly:
                    since_vals.append(_since(db, "pm_whales"))
                if run_strategies:
                    since_vals.append(_since(db, "insider_late"))
                shared_trades = fetch_trades_since(shared_client, settings.sharp_min_trade_usd, min(since_vals))
            except Exception as exc:
                logger.debug("Shared Polymarket trade prefetch failed, falling back per collector: %s", exc)
                shared_trades = None

        pm_arbs, pm_whales = _run_polymarket_scan(db, client=shared_client, prefetched_trades=shared_trades) if run_poly else ([], [])
        sharp_signals = _run_sharps_scan(db, client=shared_client, prefetched_trades=shared_trades) if run_sharps else []
        weather_signals = _run_weather_scan(db) if run_weather else []
        if run_strategies:
            _run_strategies_scan(db, client=shared_client, prefetched_trades=shared_trades)
    k_whales = _run_kalshi_scan(db) if run_kalshi else []
    cross_arbs = _run_cross_scan(db, discover_pairs=discover_pairs) if run_cross else []

    _render_report_tables(db, days=7)
    _dispatch_all_alerts(
        db, run_stocks, pm_arbs, pm_whales, k_whales, cross_arbs, dry_run=dry_run,
        sharp_signals=sharp_signals, weather_signals=weather_signals,
        noise_desk_alerts=noise_desk_alerts,
    )


@app.command(name="backtest-sports")
def backtest_sports(
    sport: str = typer.Option("nba", "--sport", help="Sports tag slug (nba, tennis, cricket, esports)."),
    max_markets: int = typer.Option(80, "--max-markets", help="Maximum closed markets to inspect."),
    entry: float = typer.Option(0.35, "--entry", help="Pre-game favorite dip entry price."),
    hedge: float = typer.Option(0.45, "--hedge", help="Opponent dip (green-up hedge) price."),
    grid_search: bool = typer.Option(False, "--grid-search", help="Sweep entry x hedge parameter grid."),
) -> None:
    """Run Polymarket Sports Swing-Hedge ('Green-Up') historical backtest and save to SQLite."""
    db = _get_db()
    db.init_schema()

    runs = run_sports_backtest(
        sport=sport,
        max_markets=max_markets,
        entry_price=entry,
        hedge_price=hedge,
        grid_search=grid_search,
    )

    valid_runs = [r for r in runs if r["markets_scanned"] > 0]
    if valid_runs:
        with db.connect() as conn:
            conn.executemany(
                """
                INSERT INTO sports_backtest_runs (
                    sport, markets_scanned, trades_triggered, double_touch_rate,
                    entry_price, hedge_price, maker_pnl, taker_pnl
                ) VALUES (
                    :sport, :markets_scanned, :trades_triggered, :double_touch_rate,
                    :entry_price, :hedge_price, :maker_pnl, :taker_pnl
                )
                """,
                valid_runs,
            )

    table = Table(title=f"Polymarket Sports Swing-Hedge Backtest ({sport.upper()})")
    table.add_column("Entry", justify="right")
    table.add_column("Hedge", justify="right")
    table.add_column("Scanned", justify="right")
    table.add_column("Qual. Favs", justify="right")
    table.add_column("Triggered", justify="right")
    table.add_column("Double-Touch %", justify="right")
    table.add_column("Maker PnL (0%)", justify="right")
    table.add_column("Taker PnL (5%)", justify="right")
    for r in runs:
        table.add_row(
            f"${r['entry_price']:.2f}",
            f"${r['hedge_price']:.2f}",
            str(r["markets_scanned"]),
            str(r["qualified_favorites"]),
            str(r["trades_triggered"]),
            f"{r['double_touch_rate']:.1f}%",
            f"${r['maker_pnl']:+,.2f}",
            f"${r['taker_pnl']:+,.2f}",
        )
    console.print(table)


@app.command(name="backtest-reversion")
def backtest_reversion(
    sport: str = typer.Option("nba", "--sport", help="Sports tag slug (nba, nfl, nhl, mlb, epl, cs2, lol, ...)."),
    max_markets: int = typer.Option(40, "--max-markets", help="Maximum closed markets to inspect."),
    z_entry: float = typer.Option(3.0, "--z", help="Shock z-score threshold on 1-minute price moves."),
    window: int = typer.Option(10, "--window", help="Bars of prior moves used for the z-score."),
    hold: int = typer.Option(15, "--hold", help="Maximum bars (minutes) to hold before a timeout exit."),
    grid_search: bool = typer.Option(False, "--grid-search", help="Sweep z x hold grid (in-sample; beware overfitting)."),
) -> None:
    """Backtest fading in-game price shocks on closed Polymarket sports markets and save to SQLite."""
    db = _get_db()
    db.init_schema()

    runs = run_reversion_backtest(
        sport=sport,
        max_markets=max_markets,
        z_entry=z_entry,
        window_bars=window,
        hold_bars=hold,
        grid_search=grid_search,
    )
    with db.connect() as conn:
        conn.executemany(
            """
            INSERT INTO reversion_backtest_runs (
                sport, markets_scanned, in_game_markets, z_entry, window_bars, hold_bars,
                trades, win_rate, maker_pnl, taker_pnl, t_stat
            ) VALUES (
                :sport, :markets_scanned, :in_game_markets, :z_entry, :window_bars, :hold_bars,
                :trades, :win_rate, :maker_pnl, :taker_pnl, :t_stat
            )
            """,
            [{k: v for k, v in r.items() if k != "reverts"} for r in runs if r["markets_scanned"] > 0],
        )

    table = Table(title=f"Polymarket In-Game Shock-Reversion Backtest ({sport.upper()}, $100/trade)")
    table.add_column("z", justify="right")
    table.add_column("Hold", justify="right")
    table.add_column("Scanned", justify="right")
    table.add_column("In-Game", justify="right")
    table.add_column("Trades", justify="right")
    table.add_column("Reverted", justify="right")
    table.add_column("Win %", justify="right")
    table.add_column("Maker PnL (0%)", justify="right")
    table.add_column("Taker PnL (fee+1c)", justify="right")
    table.add_column("t (taker)", justify="right")
    for r in runs:
        table.add_row(
            f"{r['z_entry']:.1f}",
            f"{r['hold_bars']}m",
            str(r["markets_scanned"]),
            str(r["in_game_markets"]),
            str(r["trades"]),
            str(r["reverts"]),
            f"{r['win_rate']:.1f}%",
            f"${r['maker_pnl']:+,.2f}",
            f"${r['taker_pnl']:+,.2f}",
            f"{r['t_stat']:+.2f}",
        )
    console.print(table)
    if grid_search:
        console.print("[yellow]Grid results are in-sample: the best row is optimistic until confirmed on new games.[/yellow]")


def _render_backtest(name: str, res: dict[str, Any], groups: dict[str, dict[str, Any]]) -> None:
    t = Table(title=f"{name} backtest (after taker fee and slippage)")
    for col in ("Group", "Trades", "Wins", "Win %", "Break-even %", "PnL/$100 each", "ROI/trade", "t", "Worst loss", "Wins to cover it"):
        t.add_column(col, justify="left" if col == "Group" else "right")
    for label, st in groups.items():
        if not st["trades"]:
            t.add_row(label, "0", *["-"] * 8)
            continue
        t.add_row(
            label, str(st["trades"]), str(st["wins"]), f"{st['win_rate']:.1f}%", f"{st['breakeven_rate']:.1f}%",
            f"${st['pnl']:+,.2f}", f"{st['roi_pct']:+.2f}%", "-" if st["t_stat"] is None else f"{st['t_stat']:+.2f}",
            f"${st['worst_loss']:+.2f}", "-" if st["wins_to_cover_loss"] is None else f"{st['wins_to_cover_loss']:.1f}",
        )
    console.print(t)


def _verdict(st: dict[str, Any]) -> str:
    if st["trades"] < 30:
        return f"[yellow]Too few trades ({st['trades']}) to judge.[/yellow]"
    if st["roi_pct"] > 0 and (st["t_stat"] or 0) >= 2.0:
        return f"[green]Positive after costs (t={st['t_stat']:+.2f}, n={st['trades']}); confirm out of sample.[/green]"
    return f"[red]No edge after costs (ROI {st['roi_pct']:+.2f}%/trade, t={st['t_stat']}, n={st['trades']}).[/red]"


@app.command(name="backtest-sniper")
def backtest_sniper_cmd(
    days: int = typer.Option(14, "--days", help="Closed markets that ended in the last N days."),
    max_markets: int = typer.Option(600, "--max-markets", help="Highest-volume closed markets to test."),
    lead_min: int = typer.Option(60, "--lead-min", help="Minutes before close the entry price is taken."),
    slippage: float = typer.Option(0.005, "--slippage", help="Added to the history price (a mid is not an ask)."),
) -> None:
    """Backtest buying 0.95-0.99 outcomes shortly before close and holding to settlement."""
    db = _get_db()
    db.init_schema()
    res = backtest_sniper(days=days, max_markets=max_markets, lead_min=lead_min, slippage=slippage)
    console.print(f"Markets {res['markets']}, priced {res['priced']}, history errors {res['errors']}")
    _render_backtest("Resolution sniper", res, {"all": res["all"], **{f"band {k}": v for k, v in res["by_band"].items()}})
    for w in res["worst"]:
        console.print(f"  loss: {w['market'][:60]} -> {w['pick']} at {w['entry']:.3f}: ${w['pnl']:+.2f}")
    console.print(_verdict(res["all"]))
    store_backtest_run(db, "sniper", res["params"], res["all"])


@app.command(name="backtest-btc5m")
def backtest_btc5m_cmd(
    days: float = typer.Option(3.0, "--days", help="Past days of 5-minute rounds to replay."),
    slippage: float = typer.Option(0.01, "--slippage", help="Added to the opening price."),
    min_agree: int = typer.Option(2, "--min-agree", help="Indicators that must agree."),
) -> None:
    """Backtest the BTC 5-minute indicator vote on Coinbase candles and past Polymarket rounds."""
    db = _get_db()
    db.init_schema()
    res = backtest_btc5m(days=days, slippage=slippage, min_agree=min_agree)
    c = res["counts"]
    console.print(
        f"Rounds {c['rounds']}, markets found {c['markets']}, signals {c['signals']}, no price {c['no_price']}, "
        f"no fill {c['no_fill']}; Up won {res['base_rate_up_pct']}% of rounds"
    )
    _render_backtest("BTC 5m", res, {"all": res["all"], "Up": res["by_side"]["Up"], "Down": res["by_side"]["Down"],
                                     "all, zero slippage": res["zero_slippage"]})
    console.print(_verdict(res["all"]))
    store_backtest_run(db, "btc5m", res["params"], res["all"])


@app.command(name="backtest-noise-desk")
def backtest_noise_desk_cmd(
    days: int | None = typer.Option(None, "--days", help="Evaluate last N calendar days (default: full 10y + live)."),
    variant: str = typer.Option("all", "--variant", help="Variant to run: base, agree, vm15, or all."),
    no_seed: bool = typer.Option(False, "--no-seed", help="Only use live yfinance bars stored in SQLite."),
    no_fetch: bool = typer.Option(False, "--no-fetch", help="Skip fetching latest MES=F + SPY bars from yfinance."),
) -> None:
    """Backtest Noise Desk (MES 5m ORB x 14-day Noise Area) on 10y ES + live sanitized yfinance MES=F."""
    db = _get_db()
    db.init_schema()
    runs = backtest_noise_desk(db, days=days, variant=variant, use_seed=not no_seed, fetch=not no_fetch)
    if not runs:
        console.print("[red]No bars available to backtest.[/red]")
        raise typer.Exit(1)
    t = Table(title="Noise Desk Backtest (1 MES, 1 tick slippage/side + $1.24 fees)")
    for col in ("Variant", "Dataset", "Window", "Days", "Trades", "Win %", "Net R", "Avg R", "PF", "Max DD", "1 MES P&L", "$10 1+ dbl"):
        t.add_column(col, justify="left" if col in ("Variant", "Dataset", "Window") else "right")
    for r in runs:
        t.add_row(
            r["variant"], r["dataset"], f"{r['start_date']}..{r['end_date']}", str(r["days"]), str(r["trades"]),
            "-" if r["win_rate"] is None else f"{r['win_rate']:.1f}%", f"{r['net_r']:+.2f}R",
            "-" if r["avg_r"] is None else f"{r['avg_r']:+.3f}R",
            "-" if r["profit_factor"] is None else f"{r['profit_factor']:.2f}",
            f"{r['max_dd_r']:.1f}R", f"${r['pnl_usd']:+,.2f}",
            f"{r['challenge_one_plus']}/{r['challenge_starts']}",
        )
    console.print(t)


@app.command(name="export-site")
def export_site_cmd(
    out: Path = typer.Option(Path("site"), "--out", help="Output folder for the static site."),
    require_code: bool = typer.Option(
        False, "--require-code", help="Fail unless DASHBOARD_CODE is set, so an unencrypted snapshot is never built."
    ),
) -> None:
    """Write the dashboard as static HTML + JSON (for GitHub Pages).

    If the DASHBOARD_CODE environment variable is set, the data is encrypted with it and the page asks
    for it. Without it, the snapshot is readable by anyone once published."""
    import os

    from whale_tracker.site_export import export_site

    code = os.environ.get("DASHBOARD_CODE") or None
    if require_code and not code:
        console.print("[red]DASHBOARD_CODE is not set; refusing to build an unencrypted snapshot.[/red]")
        raise typer.Exit(1)
    db = _get_db()
    db.init_schema()
    sizes = export_site(db, out, code=code)
    console.print(
        f"[green]Exported[/green] {len(sizes)} files to {out} ({sum(sizes.values()) / 1024:.0f} KB), "
        f"{'encrypted with DASHBOARD_CODE' if code else 'NOT encrypted'}"
    )


@app.command()
def strategies() -> None:
    """Settle and show the sniper, insider-timing and BTC 5m forward records plus latest backtests."""
    db = _get_db()
    db.init_schema()
    _settle_strategies(db)
    _render_strategy_tables(db)


def _render_paper(db: Database, bankroll: float) -> None:
    s = paper_summary(db, bankroll=bankroll)
    tot = s["total"]
    console.print(
        f"[bold]Paper account:[/bold] start ${s['bankroll']:,.0f}, equity ${s['equity']:,.2f}, "
        f"cash ${s['cash']:,.2f}, {tot['open']} open (${tot['open_stake']:,.0f} staked), {tot['closed']} closed"
    )
    t = Table(title="Paper Trading by Strategy ($100 flat per signal, after fees)")
    for col in ("Strategy", "Signals", "Open", "Closed", "W-L", "Win %", "Break-even %", "PnL", "ROI", "Max DD"):
        t.add_column(col, justify="left" if col == "Strategy" else "right")
    for r in s["families"] + s["strategies"]:
        t.add_row(
            r["strategy"].upper() if ":" not in r["strategy"] else "  " + r["strategy"],
            str(r["positions"]), str(r["open"]), str(r["closed"]), f"{r['wins']}-{r['losses']}",
            "-" if r["win_rate"] is None else f"{r['win_rate']:.1f}%",
            "-" if r["breakeven_rate"] is None else f"{r['breakeven_rate']:.1f}%",
            f"${r['pnl']:+,.2f}", "-" if r["roi_pct"] is None else f"{r['roi_pct']:+.1f}%", f"${r['max_drawdown']:,.2f}",
        )
    console.print(t)


@app.command()
def sync(repo: str = typer.Option("", "--repo", help="GitHub repo owner/name (default: the git origin).")) -> None:
    """Replace the local database with the one from the latest GitHub Actions run (local copy is backed up)."""
    try:
        res = sync_from_github(settings.db_path, repo=repo or None)
    except SyncError as exc:
        console.print(f"[red]Sync failed:[/red] {exc}")
        raise typer.Exit(1)
    age_min = (datetime.now(timezone.utc) - res["created_at"]).total_seconds() / 60
    counts = ", ".join(f"{k} {v}" for k, v in res["counts"].items())
    console.print(
        f"[green]Synced[/green] {settings.db_path} from {res['repo']} run {res['run_id']} ({age_min:.0f} min old): {counts}"
    )
    console.print(f"Previous local database saved to {res['backup']}")


@app.command()
def paper(bankroll: float = typer.Option(10_000.0, "--bankroll", help="Starting paper bankroll in USD.")) -> None:
    """Show the paper-trading account: every strategy signal as a $100 position, settled after fees."""
    db = _get_db()
    db.init_schema()
    _update_sharp_record(db)
    try:
        console.print(f"[cyan]Weather settlement:[/cyan] {settle_weather_signals(db)} settled")
    except Exception as exc:
        console.print(f"[red]Weather settlement failed:[/red] {exc}")
    _settle_strategies(db)
    _render_paper(db, bankroll)


@app.command(name="reset-paper")
def reset_paper(
    bankroll: float = typer.Option(10_000.0, "--bankroll", help="Starting paper bankroll in USD."),
    at: int | None = typer.Option(None, "--at", help="Optional Unix timestamp cutoff in seconds (defaults to now)."),
) -> None:
    """Reset all paper trades back to 0 and restore original paper capital."""
    db = _get_db()
    db.init_schema()
    res = reset_paper_ledger(db, reset_ts=at)
    cleared = ", ".join(f"{k}: {v}" for k, v in res.items() if k != "reset_ts")
    console.print(f"[green]Paper ledger reset[/green] (cutoff={res['reset_ts']}): {cleared}")
    _render_paper(db, bankroll)


@app.command(name="sharp-record")
def sharp_record() -> None:
    """Update and show the forward track record of sports sharp-consensus signals (no new scan)."""
    db = _get_db()
    db.init_schema()
    _update_sharp_record(db)
    _render_sharp_record_table(db)
    with db.connect() as conn:
        rows = conn.execute(
            """
            SELECT sport, title, outcome, max_wallets, sharp_avg_price, signal_price, close_price, clv_cents,
                   in_game, result, pnl_per_100
            FROM sharp_signal_outcomes ORDER BY first_seen_ts DESC LIMIT 25
            """
        ).fetchall()
    t = Table(title="Tracked Sharp Consensus Signals (latest 25)")
    for col in ("Sport", "Market", "Outcome", "Sharps", "Sharp Px", "Signal Px", "Close Px", "CLV", "When", "Result", "PnL/$100"):
        t.add_column(col, justify="left" if col in ("Sport", "Market", "Outcome", "Result") else "right")
    for r in rows:
        fmt = lambda v, f: f.format(v) if v is not None else "-"  # noqa: E731
        t.add_row(
            r["sport"].upper(),
            r["title"][:40],
            r["outcome"],
            str(r["max_wallets"]),
            f"{r['sharp_avg_price']:.3f}",
            fmt(r["signal_price"], "{:.3f}"),
            fmt(r["close_price"], "{:.3f}"),
            fmt(r["clv_cents"], "{:+.1f}c"),
            "-" if r["in_game"] is None else ("in-game" if r["in_game"] else "pre-game"),
            r["result"],
            fmt(r["pnl_per_100"], "${:+,.2f}"),
        )
    console.print(t)


@app.command()
def report(days: int = typer.Option(7, "--days", help="Lookback window in days.")) -> None:
    """Display offline Rich summary tables from the local SQLite database."""
    db = _get_db()
    db.init_schema()
    _render_report_tables(db, days=days)


@app.command()
def serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host."),
    port: int = typer.Option(8000, "--port", help="Bind port."),
) -> None:
    """Launch the local FastAPI radar dashboard."""
    db = _get_db()
    db.init_schema()
    uvicorn.run("whale_tracker.dashboard:app", host=host, port=port, reload=False)


@app.command()
def doctor() -> None:
    """Run environment, database, and live free-API connectivity checks."""
    table = Table(title="us-whale-tracker Doctor")
    table.add_column("Check", style="bold")
    table.add_column("Status")
    table.add_column("Details")

    py_ok = sys.version_info >= (3, 12)
    table.add_row(
        "Python >= 3.12",
        "[green]PASS[/green]" if py_ok else "[red]FAIL[/red]",
        f"{sys.version.split()[0]}",
    )

    try:
        db = _get_db()
        db.init_schema()
        with db.connect() as conn:
            mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        wal_ok = str(mode).lower() == "wal"
        table.add_row(
            "SQLite WAL",
            "[green]PASS[/green]" if wal_ok else "[yellow]WARN[/yellow]",
            f"path={settings.db_path}, journal_mode={mode}",
        )
    except Exception as exc:
        table.add_row("SQLite WAL", "[red]FAIL[/red]", str(exc))

    id_ok = bool(settings.sec_identity and "@" in settings.sec_identity)
    table.add_row(
        "edgartools Identity",
        "[green]PASS[/green]" if id_ok else "[yellow]WARN[/yellow]",
        settings.sec_identity,
    )

    universe = _load_universe(settings.universe_path)
    pairs_exists = settings.cross_pairs_path.exists()
    table.add_row(
        "Config Data Files",
        "[green]PASS[/green]" if universe and pairs_exists else "[yellow]WARN[/yellow]",
        f"universe={len(universe)} tickers, cross_pairs={'exists' if pairs_exists else 'missing'}",
    )

    with httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0)) as client:
        for name, url in (
            ("Bargo Congress /health", f"{BARGO_BASE_URL}/health"),
            ("Polymarket Gamma API", f"{GAMMA_BASE}/events?limit=1&active=true"),
            ("Polymarket Data API v2", f"{DATA_V2_BASE}/trades?limit=1"),
            ("Kalshi API v2", f"{KALSHI_BASE}/markets?status=open&limit=1"),
        ):
            try:
                resp = client.get(url)
                ok = 200 <= resp.status_code < 300
                table.add_row(
                    name,
                    "[green]PASS[/green]" if ok else "[red]FAIL[/red]",
                    f"HTTP {resp.status_code}",
                )
            except Exception as exc:
                table.add_row(name, "[red]FAIL[/red]", str(exc))

    tg_configured = bool(settings.telegram_bot_token and settings.telegram_chat_id)
    table.add_row(
        "Telegram Alerts",
        "[green]CONFIGURED[/green]" if tg_configured else "[yellow]DRY-RUN[/yellow]",
        "Bot token & chat_id set" if tg_configured else "Empty env vars (terminal dry-run mode)",
    )
    table.add_row(
        "PMData L2 Key / Cache",
        "[green]CONFIGURED[/green]" if settings.pmdata_api_key else "[yellow]OPTIONAL[/yellow]",
        f"key={'set' if settings.pmdata_api_key else 'empty'}, cache={settings.l2_cache_dir}",
    )
    table.add_row(
        "Bargo API Key",
        "[green]CONFIGURED[/green]" if settings.bargo_api_key else "[yellow]KEYLESS[/yellow]",
        "X-Api-Key set" if settings.bargo_api_key else "Using keyless free tier",
    )
    console.print(table)
