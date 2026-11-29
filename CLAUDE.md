# CLAUDE.md — us-whale-tracker ($0 US Stocks + Polymarket + Kalshi Scanner)

## Role & Project Objective

`us-whale-tracker` is a local-first Python 3.12 CLI + FastAPI dashboard running strictly on $0/month keyless or free-tier APIs, backed by a unified SQLite database (WAL mode) and deduplicated Telegram alerts.

The system tracks three domains:

1. **US Equities**: SEC Form 4 open-market insider buys (`edgartools`), US Congressional STOCK Act purchases (Bargo free REST API), and a two-stage `yfinance` funnel (Stage 1 batch RVOL spikes -> Stage 2 throttled Unusual Options Activity).
2. **Polymarket**: Binary YES+NO and NegRisk multi-outcome arbitrage (live CLOB orderbook ask depth + Nov 2026 fee math) and Smart-Whale / Fresh-Wallet entries (Data API v2).
3. **Kalshi & Cross-Venue Arbitrage**: Kalshi institutional block trades (`is_block_trade=true`), large fills, Polymarket x Kalshi exact-pair arbitrage (both directions net of fees + lead/lag price divergence), and fuzzy auto-discovery of candidate pairs.

## Hard Constraints & 2026 API Rules

- **Runtime & Packaging**: Python 3.12+, `pyproject.toml` with console script `whale` (`typer`, `rich`, `fastapi`, `uvicorn`, `httpx`, `pydantic-settings`, `edgartools`, `yfinance`, `pandas`, `rapidfuzz`).
- **Zero Paid APIs**: Never require a paid key. If Telegram env vars are empty, default cleanly to dry-run terminal output.
- **Resilience**: Never crash an entire scan if a single ticker, Form 4 filing, orderbook, or HTTP call fails. Log and continue.
- **Polymarket API v2 Compliance**:
  - Data API v1 is retired (HTTP 410). Use ONLY:
    - Gamma API: `https://gamma-api.polymarket.com` (`negRisk`, `clobTokenIds` / `positionIds`)
    - CLOB API: `https://clob.polymarket.com` (`POST /books` batched up to 200-500 tokens for real asks depth)
    - Data API v2: `https://data-api.polymarket.com/v2/trades` and `/v2/positions` (`{ data, pagination }` envelope, snake_case fields)
  - Nov 2026 Polymarket International Taker Fee Formula: `fee = coeff * p * (1 - p)` per share
    - Geopolitics: `coeff = 0.00`
    - Economics, Culture, Weather, Mentions, Non-5m/15m Crypto: `coeff = 0.01`
    - Sports, Elections, Politics (default), Finance, Tech, Combos: `coeff = 0.05`
    - Makers pay 0%. Distinguish `TAKER_OK` (net edge meets threshold) vs. `MAKER_ONLY` (gross edge meets threshold).
- **Kalshi API Compliance**:
  - Base URL: `https://external-api.kalshi.com/trade-api/v2`
  - Endpoints: `GET /markets?status=open&limit=200`, `GET /markets/orderbooks?tickers=...` (max 100/call), `GET /markets/trades?is_block_trade=true&limit=500`.
  - Bids-Only Orderbook: `orderbook_fp.yes_dollars` and `orderbook_fp.no_dollars` return bids sorted ascending (best bid is last element). Executable asks:
    - `best_yes_ask = 1.00 - best_no_bid` (available size = best NO bid size)
    - `best_no_ask = 1.00 - best_yes_bid` (available size = best YES bid size)
  - July 2026 Kalshi Taker Fee Formula: `ceil(multiplier * 0.07 * p * (1 - p) * 10000) / 10000` (rounded up to nearest `$0.0001`).
- **US Stocks Two-Stage Funnel**:
  - `edgartools`: Filter Form 4 strictly to Transaction Code `P` (open-market purchases). Requires `SEC_IDENTITY` from `.env`.
  - Bargo Congress REST API (`https://www.bargo.ai/free-apis/congress/v1/trades`): Optional free `BARGO_API_KEY` via `X-Api-Key` header.
  - `yfinance`: Stage 1 batch OHLCV RVOL scan on `data/universe.txt`; Stage 2 options chains (nearest 4 expiries, 0.35s throttle) ONLY on Stage 1 hits + recent insider/congress tickers (capped at `MAX_STAGE2_TICKERS`).

## Confluence Scoring & Alert Rules

### US Stocks (7-day rolling window, default alert threshold >= 50)
- Insider Open-Market Buy (Code P >= `$100,000`): `+30`
- Insider Cluster Bonus (>= 2 distinct insiders within 7 days): `+25`
- Congressional Purchase (midpoint >= `$15,000`, 14d window): `+20`
- Multi-Member Bonus (>= 2 distinct lawmakers within 14 days): `+15`
- Equity Volume Anomaly (Daily RVOL >= 2.0x 20-day avg): `+20`
- Unusual Options Activity (Contract vol >= 500, Vol/OI >= 2.0x, est. premium >= `$50,000`): `+35`

### Prediction Markets Telegram Triggers
- **Polymarket Arb**: `TAKER_OK` with net edge >= 1.0% and executable depth >= `$500`.
- **Polymarket Whale**: `SMART_WHALE` or `FRESH_WALLET` taker fill >= `$15,000`.
- **Kalshi Whale**: Institutional `is_block_trade=1` or single print >= `$15,000`.
- **Cross-Venue (Poly x Kalshi)**: `TAKER_ARB` >= 0.5% net edge, or `LEAD_LAG_SIGNAL` >= 4c YES-ask divergence on a verified pair.
