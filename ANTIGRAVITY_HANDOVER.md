# ANTIGRAVITY HANDOVER — us-whale-tracker

Stack: Python 3.12+ | Typer + Rich | FastAPI + Uvicorn | SQLite (WAL) | HTTPX | Pandas | RapidFuzz | GitHub Actions

## 1. Role & Objective

`us-whale-tracker` is a local-first Python 3.12 CLI + FastAPI dashboard + 24/7 GitHub Actions runner operating strictly on $0/month keyless or free-tier APIs, backed by a unified SQLite database (WAL mode) and deduplicated Telegram alerts across five deliverables:

1. **US Equities Whale & Confluence Tracker**: SEC Form 4 open-market insider buys (`edgartools`), Congressional STOCK Act purchases (Bargo free REST API), and a two-stage `yfinance` funnel (Stage 1 batch RVOL -> Stage 2 throttled Unusual Options Activity).
2. **Polymarket Arbitrage & Whale Scanner**: Binary YES+NO & NegRisk multi-outcome arbitrage (live CLOB ask depth + Nov 2026 fee math) and Smart-Whale / Fresh-Wallet trade detection (Data API v2).
3. **Kalshi & Cross-Venue Arbitrage**: Kalshi institutional block prints (`is_block_trade=true`), large fills, Polymarket x Kalshi exact-pair arbitrage (two-way net of fees + lead/lag price divergence), and fuzzy auto-discovery of candidate pairs.
4. **Polymarket Sports Swing-Hedge ("Green-Up") Backtester**: Historical backtesting engine across NBA, Tennis, Cricket, and Esports using Polymarket's keyless 1-minute CLOB `/prices-history` (plus optional `PMDATA_API_KEY` for tick-level L2 Parquet files) to measure Double-Touch Rates, Maker vs. Taker PnL, and parameter grid-search sweeps.
5. **24/7 Cloud Execution (`.github/workflows/scan.yml`)**: Free-tier GitHub Actions workflow (~1,790 mins/mo) running Polymarket/Kalshi 24/7, adding US stocks automatically during NY market hours (`America/New_York`, auto-handling EST/EDT), and persisting `data/tracker.db` via rolling `actions/cache` with SQLite WAL checkpointing.

## 2. Hard Constraints & 2026 API Rules

- **Zero Paid APIs**: Never require a paid key. Blank Telegram env vars default to dry-run terminal output.
- **Resilience**: Never crash a full scan if a single ticker, Form 4 filing, orderbook, or HTTP request fails.
- **Polymarket API v2 Compliance**:
  - Gamma API: `https://gamma-api.polymarket.com` (`negRisk`, `clobTokenIds` / `positionIds`)
  - CLOB API: `https://clob.polymarket.com` (`POST /books` batched up to 200 tokens; `GET /prices-history` for 1-minute bars)
  - Data API v2: `https://data-api.polymarket.com/v2/trades` and `/v2/positions` (`{ data, pagination }`, snake_case)
  - Nov 2026 Taker Fee Formula: `fee = coeff * p * (1 - p)`
    - Geopolitics: `0.00`
    - Economics, Culture, Weather, Mentions, Non-5m/15m Crypto: `0.01`
    - Sports, Elections, Politics (default), Finance, Tech, Combos: `0.05`
    - Makers pay 0%. Distinguish `TAKER_OK` vs. `MAKER_ONLY`.
- **Kalshi API Compliance**:
  - Base URL: `https://external-api.kalshi.com/trade-api/v2`
  - Endpoints: `GET /markets?status=open&limit=200`, `GET /markets/orderbooks?tickers=...`, `GET /markets/trades?is_block_trade=true&limit=500`
  - Bids-Only Orderbook: `best_yes_ask = 1.00 - best_no_bid`, `best_no_ask = 1.00 - best_yes_bid`
  - July 2026 Taker Fee Formula: `ceil(multiplier * 0.07 * p * (1 - p) * 10000) / 10000`

## 3. CLI Commands

- `whale init`
- `whale scan [--stocks-only] [--polymarket-only] [--kalshi-only] [--cross-only] [--discover-pairs] [--skip-edgar] [--skip-congress] [--skip-options] [--dry-run]`
- `whale backtest-sports [--sport nba] [--max-markets 80] [--entry 0.35] [--hedge 0.45] [--grid-search]`
- `whale report [--days 7]`
- `whale serve [--host 127.0.0.1] [--port 8000]`
- `whale doctor`
