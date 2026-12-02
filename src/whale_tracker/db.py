import hashlib
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS insider_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    ticker TEXT NOT NULL,
    insider_name TEXT NOT NULL,
    role TEXT,
    tx_date TEXT NOT NULL,
    filing_date TEXT NOT NULL,
    tx_code TEXT NOT NULL,
    shares REAL NOT NULL,
    price REAL,
    value_usd REAL NOT NULL,
    accession_no TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS congress_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    ticker TEXT NOT NULL,
    member TEXT NOT NULL,
    chamber TEXT,
    tx_type TEXT NOT NULL,
    amount_range TEXT,
    amount_mid_usd REAL NOT NULL,
    tx_date TEXT,
    disclosure_date TEXT NOT NULL,
    perf_pct REAL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS volume_anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    ticker TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    close_price REAL NOT NULL,
    pct_change REAL NOT NULL,
    volume INTEGER NOT NULL,
    avg_vol_20d REAL NOT NULL,
    rvol REAL NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS options_anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    ticker TEXT NOT NULL,
    scan_date TEXT NOT NULL,
    contract_symbol TEXT NOT NULL,
    option_type TEXT NOT NULL,
    expiry TEXT NOT NULL,
    strike REAL NOT NULL,
    volume INTEGER NOT NULL,
    open_interest INTEGER NOT NULL,
    vol_oi_ratio REAL NOT NULL,
    est_premium_usd REAL NOT NULL,
    implied_volatility REAL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS polymarket_arbs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    arb_type TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    title TEXT NOT NULL,
    legs INTEGER NOT NULL,
    gross_cost REAL NOT NULL,
    taker_fee REAL NOT NULL,
    net_cost REAL NOT NULL,
    gross_edge_pct REAL NOT NULL,
    net_edge_pct REAL NOT NULL,
    max_usd_capacity REAL NOT NULL,
    execution_mode TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS polymarket_whales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    wallet TEXT NOT NULL,
    wallet_tag TEXT NOT NULL,
    wallet_pnl_usd REAL NOT NULL,
    wallet_positions INTEGER NOT NULL,
    condition_id TEXT,
    title TEXT NOT NULL,
    outcome TEXT,
    side TEXT NOT NULL,
    price REAL NOT NULL,
    notional_usd REAL NOT NULL,
    trade_ts TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS kalshi_whales (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    ticker TEXT NOT NULL,
    trade_id TEXT,
    taker_side TEXT NOT NULL,
    price REAL NOT NULL,
    contracts REAL NOT NULL,
    notional_usd REAL NOT NULL,
    is_block_trade INTEGER NOT NULL DEFAULT 0,
    trade_ts TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cross_venue_arbs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    label TEXT NOT NULL,
    kalshi_ticker TEXT NOT NULL,
    poly_slug TEXT NOT NULL,
    direction TEXT NOT NULL,
    poly_yes_ask REAL NOT NULL,
    kalshi_yes_ask REAL NOT NULL,
    divergence_cents REAL NOT NULL,
    gross_cost REAL NOT NULL,
    total_fee REAL NOT NULL,
    net_edge_pct REAL NOT NULL,
    max_usd_capacity REAL NOT NULL,
    signal_mode TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cross_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    kalshi_ticker TEXT NOT NULL,
    kalshi_title TEXT NOT NULL,
    poly_condition_id TEXT,
    poly_slug TEXT,
    poly_title TEXT NOT NULL,
    similarity REAL NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sports_backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sport TEXT NOT NULL,
    markets_scanned INTEGER NOT NULL,
    trades_triggered INTEGER NOT NULL,
    double_touch_rate REAL NOT NULL,
    entry_price REAL NOT NULL,
    hedge_price REAL NOT NULL,
    maker_pnl REAL NOT NULL,
    taker_pnl REAL NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS wallet_sport_grades (
    wallet TEXT NOT NULL,
    sport TEXT NOT NULL,
    n_bets INTEGER NOT NULL,
    n_resolved INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    pnl_usd REAL NOT NULL,
    roi REAL NOT NULL,
    shrunk_roi REAL NOT NULL,
    t_stat REAL NOT NULL,
    luck_z REAL NOT NULL,
    grade TEXT NOT NULL,
    graded_at TEXT NOT NULL,
    PRIMARY KEY (wallet, sport)
);

CREATE TABLE IF NOT EXISTS sports_sharp_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dedup_hash TEXT UNIQUE NOT NULL,
    wallet TEXT NOT NULL,
    sport TEXT NOT NULL,
    grade TEXT NOT NULL,
    n_bets INTEGER NOT NULL,
    shrunk_roi REAL NOT NULL,
    t_stat REAL NOT NULL,
    condition_id TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    title TEXT NOT NULL,
    outcome TEXT NOT NULL,
    side TEXT NOT NULL,
    price REAL NOT NULL,
    notional_usd REAL NOT NULL,
    trade_ts INTEGER NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sharp_signal_outcomes (
    condition_id TEXT NOT NULL,
    outcome TEXT NOT NULL,
    sport TEXT NOT NULL,
    title TEXT NOT NULL,
    first_seen_ts INTEGER NOT NULL,
    first_wallets INTEGER NOT NULL,
    max_wallets INTEGER NOT NULL,
    sharp_usd REAL NOT NULL,
    sharp_avg_price REAL NOT NULL,
    token_id TEXT,
    game_start_ts INTEGER,
    in_game INTEGER,
    signal_price REAL,
    close_price REAL,
    clv_cents REAL,
    result TEXT NOT NULL DEFAULT 'PENDING',
    pnl_per_100 REAL,
    resolved_at TEXT,
    PRIMARY KEY (condition_id, outcome)
);

CREATE TABLE IF NOT EXISTS weather_signals (
    condition_id TEXT NOT NULL,
    side TEXT NOT NULL,
    question TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    city TEXT NOT NULL,
    station TEXT NOT NULL,
    target_date TEXT NOT NULL,
    metric TEXT NOT NULL,
    bucket TEXT NOT NULL,
    unit TEXT NOT NULL,
    lead_hours REAL NOT NULL,
    model_mu REAL NOT NULL,
    model_sigma REAL NOT NULL,
    model_prob_yes REAL NOT NULL,
    market_yes_ask REAL,
    entry_ask REAL NOT NULL,
    net_edge REAL NOT NULL,
    last_edge REAL NOT NULL,
    depth_usd REAL NOT NULL,
    first_seen_ts INTEGER NOT NULL,
    result TEXT NOT NULL DEFAULT 'PENDING',
    pnl_per_100 REAL,
    brier_model REAL,
    brier_market REAL,
    resolved_at TEXT,
    PRIMARY KEY (condition_id, side)
);

CREATE TABLE IF NOT EXISTS weather_ensemble_signals (
    condition_id TEXT NOT NULL,
    side TEXT NOT NULL,
    question TEXT NOT NULL,
    event_slug TEXT NOT NULL,
    city TEXT NOT NULL,
    station TEXT NOT NULL,
    target_date TEXT NOT NULL,
    metric TEXT NOT NULL,
    bucket TEXT NOT NULL,
    unit TEXT NOT NULL,
    lead_hours REAL NOT NULL,
    model_mu REAL NOT NULL,
    model_sigma REAL NOT NULL,
    model_prob_yes REAL NOT NULL,
    market_yes_ask REAL,
    entry_ask REAL NOT NULL,
    net_edge REAL NOT NULL,
    last_edge REAL NOT NULL,
    depth_usd REAL NOT NULL,
    first_seen_ts INTEGER NOT NULL,
    result TEXT NOT NULL DEFAULT 'PENDING',
    pnl_per_100 REAL,
    brier_model REAL,
    brier_market REAL,
    resolved_at TEXT,
    PRIMARY KEY (condition_id, side)
);

CREATE TABLE IF NOT EXISTS reversion_backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sport TEXT NOT NULL,
    markets_scanned INTEGER NOT NULL,
    in_game_markets INTEGER NOT NULL,
    z_entry REAL NOT NULL,
    window_bars INTEGER NOT NULL,
    hold_bars INTEGER NOT NULL,
    trades INTEGER NOT NULL,
    win_rate REAL NOT NULL,
    maker_pnl REAL NOT NULL,
    taker_pnl REAL NOT NULL,
    t_stat REAL NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS feed_watermarks (
    feed TEXT PRIMARY KEY,
    last_ts INTEGER NOT NULL,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tracker_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sent_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    alert_key TEXT UNIQUE NOT NULL,
    ticker TEXT NOT NULL,
    score INTEGER NOT NULL,
    summary TEXT NOT NULL,
    sent_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS strategy_signals (
    strategy TEXT NOT NULL,
    family TEXT NOT NULL,
    signal_key TEXT NOT NULL,
    condition_id TEXT NOT NULL,
    token_id TEXT,
    market TEXT NOT NULL,
    pick TEXT NOT NULL,
    entry REAL NOT NULL,
    fee_coeff REAL NOT NULL,
    opened_ts INTEGER NOT NULL,
    end_ts INTEGER,
    model_prob REAL,
    detail TEXT,
    result TEXT NOT NULL DEFAULT 'PENDING',
    pnl_per_100 REAL,
    brier_model REAL,
    brier_market REAL,
    resolved_at TEXT,
    PRIMARY KEY (strategy, signal_key)
);

CREATE TABLE IF NOT EXISTS wallet_timing (
    wallet TEXT PRIMARY KEY,
    n_resolved INTEGER NOT NULL,
    wins INTEGER NOT NULL,
    expected_wins REAL NOT NULL,
    p_value REAL NOT NULL,
    late_large_bets INTEGER NOT NULL DEFAULT 0,
    truncated INTEGER NOT NULL DEFAULT 0,
    graded_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS strategy_backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy TEXT NOT NULL,
    params TEXT NOT NULL,
    trades INTEGER NOT NULL,
    win_rate REAL,
    breakeven_rate REAL,
    roi_pct REAL,
    t_stat REAL,
    summary TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS market_bars_5m (
    symbol TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume REAL NOT NULL DEFAULT 0,
    sanitized INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (symbol, ts_ms)
);

CREATE TABLE IF NOT EXISTS noise_desk_trades (
    variant TEXT NOT NULL,
    trade_key TEXT NOT NULL,
    symbol TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    side TEXT NOT NULL,
    is_override INTEGER NOT NULL DEFAULT 0,
    entry_ts INTEGER NOT NULL,
    entry_price REAL NOT NULL,
    stop_price REAL NOT NULL,
    target_price REAL NOT NULL,
    risk_pts REAL NOT NULL,
    fee_pct REAL NOT NULL,
    be_armed INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'OPEN',
    exit_ts INTEGER,
    exit_price REAL,
    exit_reason TEXT,
    r_net REAL,
    pnl_usd REAL,
    news_day INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    updated_at TEXT DEFAULT (datetime('now')),
    PRIMARY KEY (variant, trade_key)
);

CREATE TABLE IF NOT EXISTS noise_desk_snapshots (
    variant TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    time_ny TEXT NOT NULL,
    bias TEXT NOT NULL,
    or_high REAL,
    or_low REAL,
    sigma_pct REAL,
    upper REAL,
    lower REAL,
    vwap REAL,
    price REAL,
    next_check TEXT,
    news_day INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    ticket TEXT,
    risk_fees TEXT,
    open_r TEXT,
    challenge TEXT,
    alert_line TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS noise_desk_backtest_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    variant TEXT NOT NULL,
    dataset TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    days INTEGER NOT NULL,
    trades INTEGER NOT NULL,
    win_rate REAL,
    net_r REAL NOT NULL,
    avg_r REAL,
    profit_factor REAL,
    max_dd_r REAL NOT NULL,
    pnl_usd REAL NOT NULL,
    max_dd_usd REAL NOT NULL,
    target_10r_hits INTEGER NOT NULL DEFAULT 0,
    challenge_starts INTEGER NOT NULL DEFAULT 0,
    challenge_zero_doubles INTEGER NOT NULL DEFAULT 0,
    challenge_one_plus INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_strategy_signals_result ON strategy_signals(result);
CREATE INDEX IF NOT EXISTS idx_bars_5m_sym_ts ON market_bars_5m(symbol, ts_ms);
CREATE INDEX IF NOT EXISTS idx_noise_trades_status ON noise_desk_trades(variant, status);

CREATE INDEX IF NOT EXISTS idx_insider_ticker_date ON insider_trades(ticker, filing_date);
CREATE INDEX IF NOT EXISTS idx_congress_ticker_date ON congress_trades(ticker, disclosure_date);
CREATE INDEX IF NOT EXISTS idx_vol_ticker_date ON volume_anomalies(ticker, trade_date);
CREATE INDEX IF NOT EXISTS idx_uoa_ticker_date ON options_anomalies(ticker, scan_date);
CREATE INDEX IF NOT EXISTS idx_pm_arbs_created ON polymarket_arbs(created_at);
CREATE INDEX IF NOT EXISTS idx_pm_whales_created ON polymarket_whales(created_at);
CREATE INDEX IF NOT EXISTS idx_kalshi_whales_created ON kalshi_whales(created_at);
CREATE INDEX IF NOT EXISTS idx_cross_arbs_created ON cross_venue_arbs(created_at);
CREATE INDEX IF NOT EXISTS idx_sports_backtest_created ON sports_backtest_runs(created_at);
CREATE INDEX IF NOT EXISTS idx_sharp_trades_ts ON sports_sharp_trades(trade_ts);
CREATE INDEX IF NOT EXISTS idx_sharp_trades_market ON sports_sharp_trades(condition_id, outcome);
CREATE INDEX IF NOT EXISTS idx_wallet_grades_graded ON wallet_sport_grades(wallet, graded_at);
"""


# Columns added after a table first shipped: (table, column, declaration)
MIGRATIONS = (
    ("wallet_sport_grades", "p_value", "REAL"),
)


def make_hash(*parts: Any) -> str:
    raw = "|".join(str(p).strip().upper() for p in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class Database:
    def __init__(self, path: Path) -> None:
        self.path = path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            for table, col, decl in MIGRATIONS:
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if col not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")

    def insert_ignore(self, table: str, rows: list[dict[str, Any]]) -> int:
        if not rows:
            return 0
        cols = list(rows[0].keys())
        placeholders = ", ".join(f":{c}" for c in cols)
        sql = f"INSERT OR IGNORE INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
        with self.connect() as conn:
            cur = conn.executemany(sql, rows)
            return cur.rowcount

    def get_watermark(self, feed: str) -> int | None:
        with self.connect() as conn:
            row = conn.execute("SELECT last_ts FROM feed_watermarks WHERE feed = ?", (feed,)).fetchone()
            return int(row[0]) if row else None

    def set_watermark(self, feed: str, last_ts: int) -> None:
        """Advance (never rewind) the newest trade timestamp a feed has processed."""
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO feed_watermarks (feed, last_ts) VALUES (?, ?)
                   ON CONFLICT(feed) DO UPDATE SET last_ts = MAX(last_ts, excluded.last_ts), updated_at = datetime('now')""",
                (feed, last_ts),
            )

    def get_meta(self, key: str) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM tracker_meta WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row else None

    def set_meta(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """INSERT INTO tracker_meta (key, value) VALUES (?, ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = datetime('now')""",
                (key, value),
            )

    def has_sent_alert(self, alert_key: str) -> bool:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM sent_alerts WHERE alert_key = ? LIMIT 1",
                (alert_key,),
            ).fetchone()
            return row is not None

    def record_sent_alert(self, alert_key: str, ticker: str, score: int, summary: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO sent_alerts (alert_key, ticker, score, summary) VALUES (?, ?, ?, ?)",
                (alert_key, ticker, score, summary),
            )
