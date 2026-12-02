from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    sec_identity: str = "WhaleTracker dev@example.com"
    bargo_api_key: str = ""
    pmdata_api_key: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    db_path: Path = Path("./data/tracker.db")
    universe_path: Path = Path("./data/universe.txt")
    cross_pairs_path: Path = Path("./data/cross_pairs.json")
    l2_cache_dir: Path = Path("./data/l2_cache")
    es_seed_path: Path = Path("./data/es_5m_seed.json.gz")
    news_days_path: Path = Path("./data/news_days.json")

    alert_score_threshold: int = 50
    max_stage2_tickers: int = 40
    rvol_threshold: float = 2.0
    uoa_min_volume: int = 500
    uoa_min_vol_oi: float = 2.0
    uoa_min_premium_usd: float = 50_000.0
    insider_min_usd: float = 100_000.0

    pm_min_liquidity_usd: float = 5_000.0
    pm_min_arb_edge_pct: float = 0.5
    pm_min_whale_usd: float = 10_000.0
    kalshi_min_whale_usd: float = 10_000.0
    cross_min_edge_pct: float = 0.5
    cross_min_divergence_cents: float = 4.0

    # Sports sharp-wallet grading (per-sport resolved record, not total P&L)
    sharp_min_trade_usd: float = 500.0
    sharp_min_bets: int = 25
    sharp_min_shrunk_roi: float = 0.03
    sharp_min_t: float = 2.0
    sharp_max_new_wallets: int = 25
    sharp_grade_ttl_hours: float = 24.0
    sharp_consensus_min_wallets: int = 3
    sharp_consensus_min_usd: float = 2_000.0

    # Polymarket daily-temperature edge (Open-Meteo forecast vs CLOB ask). Alerts are opt-in:
    # the bot this model is adapted from lost money live, so verify the track record first.
    weather_min_edge: float = 0.05
    weather_min_depth_usd: float = 25.0
    weather_alerts: bool = False
    weather_alert_min_edge: float = 0.10

    # Noise Desk (MES1! 5m Opening Range x 14-day Noise Area)
    noise_desk_symbol: str = "MES=F"
    noise_desk_vm: float = 1.0
    noise_desk_lookback: int = 14
    noise_desk_use_override: bool = True
    noise_desk_alerts: bool = True

    # Optional Unix timestamp floor (seconds) for unified paper-trading positions
    paper_reset_ts: int = 0


settings = Settings()
