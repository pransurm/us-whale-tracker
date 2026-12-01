# us-whale-tracker ($0 US Stocks + Polymarket + Kalshi Scanner)

A local-first Python 3.12+ CLI and FastAPI dashboard tracking unusual whale activity and arbitrage across three domains strictly using $0/month keyless or free-tier APIs:

1. **US Equities**: SEC Form 4 open-market insider buys (`edgartools`, Code `P`), Congressional STOCK Act purchases (Bargo free REST API), and a two-stage `yfinance` funnel (Stage 1 batch RVOL spikes -> Stage 2 throttled Unusual Options Activity).
2. **Polymarket**: Binary YES+NO and NegRisk multi-outcome orderbook arbitrage (CLOB `POST /books` ask depth + Nov 2026 category taker fees) and Data API v2 `SMART_WHALE` / `FRESH_WALLET` entries.
3. **Kalshi & Cross-Venue Arbitrage**: Kalshi institutional block prints (`is_block_trade=true`), large fills, Polymarket x Kalshi net-of-fees cross-venue arbitrage (both directions + lead/lag divergence), and fuzzy auto-discovery of candidate pairs.

## Quickstart

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

cp .env.example .env
# Edit .env with your SEC_IDENTITY="Name email@domain.com" (and optional Telegram / Bargo keys)

whale init
whale doctor
```

## CLI Commands

```bash
# Run individual domains in dry-run mode (terminal output, no Telegram sends)
whale scan --kalshi-only --dry-run
whale scan --polymarket-only --dry-run
whale scan --cross-only --discover-pairs --dry-run
whale scan --stocks-only --dry-run

# Run full multi-domain scan (or skip slow US equity sub-stages)
whale scan --dry-run
whale scan --stocks-only --skip-edgar --skip-options

# View offline Rich tables from SQLite (data/tracker.db)
whale report --days 7

# Run Polymarket Sports Swing-Hedge ("Green-Up") Backtester
whale backtest-sports --sport nba --max-markets 80 --entry 0.35 --hedge 0.45
whale backtest-sports --sport nba --max-markets 50 --grid-search

# Grade the wallets behind recent sports fills per sport and show sharp consensus
# (also runs inside --polymarket-only and the full scan)
whale scan --sharps-only --dry-run

# Backtest fading in-game price shocks (1-minute bars, gameStartTime -> close)
whale backtest-reversion --sport nba --max-markets 40 --z 3 --window 10 --hold 15
whale backtest-reversion --sport nba --max-markets 60 --grid-search

# Price Polymarket daily-temperature buckets from ECMWF/GFS/ICON forecasts and track the edges
# (also runs inside --polymarket-only and the full scan)
whale scan --weather-only --dry-run

# Resolution sniper, insider-timing and BTC 5m paper strategies (also inside --polymarket-only and the full scan)
whale scan --strategies-only --dry-run
whale strategies               # settle and show their forward records plus the latest backtests

# Heavy backtests: run on demand, never inside the 5-minute scan. On GitHub they run daily at 03:17 UTC
# (.github/workflows/backtest.yml), or on demand: gh workflow run backtest.yml -f btc_days=7
# Results land in the run's job summary and its backtest-results artifact.
whale backtest-sniper --days 14 --max-markets 800 --lead-min 60 --slippage 0.005
whale backtest-btc5m --days 3 --slippage 0.01 --min-agree 2

# Noise Desk (MES 5m Opening Range x 14-day Noise Area): live paper ledger & 10y + yfinance backtests
# Fetches RTH 5m MES=F + SPY bars from yfinance, cross-sanitizes Yahoo tick glitches against SPY,
# and tracks base / agree / vm15 variants side-by-side in SQLite + Paper Trading.
whale scan --noise-desk-only --dry-run
whale backtest-noise-desk                      # full 10y ES seed + live sanitized yfinance MES=F
whale backtest-noise-desk --days 60 --no-seed  # pure live 60-day yfinance MES=F validation

# Paper account across every strategy ($100 flat per signal, $10,000 bankroll + MES futures P&L)
whale paper

# Read-only dashboard: every scan on GitHub Actions publishes an encrypted snapshot to
# https://pransurm.github.io/us-whale-tracker/ and the page asks for a passcode.
# The passcode lives only in the DASHBOARD_CODE GitHub Secret (gh secret set DASHBOARD_CODE);
# without that secret nothing is published. Data is AES-256-GCM encrypted (PBKDF2, 600k rounds),
# but a short numeric code can be brute-forced from the public files, so prefer a long phrase.
DASHBOARD_CODE=... whale export-site --out site   # build the same snapshot locally

# Launch local FastAPI dashboard (http://127.0.0.1:8000)
whale serve --host 127.0.0.1 --port 8000
```

## Confluence & Alert Rules

### US Stocks (7-day rolling window, default alert threshold >= 50)
- **Insider Open-Market Buy** (Form 4 Code `P` >= `$100,000`): `+30`
- **Insider Cluster Bonus** (>= 2 distinct insiders within 7 days): `+25`
- **Congressional Purchase** (midpoint >= `$15,000`, 14d window): `+20`
- **Multi-Member Bonus** (>= 2 distinct lawmakers within 14 days): `+15`
- **Equity Volume Anomaly** (RVOL >= 2.0x 20-day avg): `+20`
- **Unusual Options Activity** (Contract vol >= 500, Vol/OI >= 2.0x, est. premium >= `$50,000`): `+35`

### Prediction Markets Telegram Triggers
- **Polymarket Arb**: `TAKER_OK` with net edge >= 1.0% and executable depth >= `$500`
- **Polymarket Whale**: `SMART_WHALE` or `FRESH_WALLET` taker fill >= `$15,000`
- **Kalshi Whale**: Institutional `is_block_trade=1` or single print >= `$15,000`
- **Cross-Venue**: `TAKER_ARB` >= 0.5% net edge, or `LEAD_LAG_SIGNAL` >= 4c YES-ask divergence
- **Sports Sharp Consensus**: >= 3 `SHARP` wallets net long the same outcome within 24h, >= `$2,000` combined, opposing sharp money <= 25%. Re-alerts only when another sharp joins.

### Weather Edge (daily temperature markets)
Adapted from [windgeek/polymarket-weather](https://github.com/windgeek/polymarket-weather) (MIT). That bot traded live and was shut down after losing money (111 trades, 51.4% wins, -$62.51), so this port only **scans and tracks**: it never holds keys or places orders.
- Settlement station comes from each market's resolution URL (aviationweather.gov METAR `ids=`); coordinates from aviationweather.gov station info
- Forecast `mu` is the mean of ECMWF, GFS and ICON daily high/low from Open-Meteo (free, keyless) in the station's local day; `sigma` is the larger of a lead-time RMSE table (1.0-5.5°F) and the spread between models
- Buckets use whole-degree rounding (`80-81°F` resolves YES on [79.5, 81.5)); markets under 2h or over 96h from the expected extreme are skipped
- A signal is the better of YES/NO when model probability minus ask minus the 1% weather fee is >= 5c with >= `$25` at the ask
- Each signal is settled from Gamma and scored for P&L and Brier score against the market's own price, so you can see whether the forecast beats the crowd
- Telegram alerts are **off** by default; set `WEATHER_ALERTS=true` (and optionally `WEATHER_ALERT_MIN_EDGE`) once the record justifies it

### Paper Strategies (scan and paper-trade only: no keys, no orders)
Every strategy below is a flat `$100` taker paper bet per signal, settled from Gamma after that market's own taker fee (`feeSchedule.rate * p * (1 - p)` per share). Entries outside 0.03-0.97 count as `NO_FILL`. They appear in `whale paper`, `whale report`, `whale strategies` and the dashboard's Paper Trading, Weather Edge and Sports Sharps tabs.

| Strategy | Signal | Source of idea |
|---|---|---|
| `weather-normal:<bucket>:<side>` | Normal model above | windgeek/polymarket-weather |
| `weather-ensemble:<bucket>:<side>` | Share of 82 Open-Meteo ensemble members (31 GFS + 51 ECMWF) whose whole-degree value lands in the bucket, add-0.5 smoothed so 0 and 1 never appear | suislanchez/polymarket-kalshi-weather-bot |
| `sniper:95-97` / `sniper:97-99` | Outcome asked at 0.95-0.97 on a market ending within 3h (or ended in the last 6h and still open), held to settlement | common resolution-sniping idea |
| `insider-late:all` | Copy a taker BUY of >= `$5,000` placed in the last 60 minutes before the market's `endDate`, at 0.05-0.95, one tick above the fill | suislanchez/polymarket-insider-detector |
| `insider-late:lowp` | Same, only when the wallet's win record has p < 0.05 over 10+ resolved bets | same |
| `btc5m:up` / `btc5m:down` | BTC 5-minute Up/Down when 2+ of RSI(14), 1/5/15m momentum, 30m VWAP deviation and SMA(5/20) agree on Coinbase 1-minute candles | — |

Notes:
- Both weather models price every market; each keeps its own table (`weather_signals`, `weather_ensemble_signals`) and Brier score against the market. Ensemble requests are batched (25 stations per call) with a 30s connect timeout and retries.
- **Win-record p-value**: exact Poisson-binomial probability of winning at least as often as the wallet did if each bet won at its entry price. It is shown on sharp grades (`wallet_sport_grades.p_value`) and on the wallets behind late bets (`wallet_timing`). Histories that hit the Data API page cap (500 per status) are marked `truncated`: the kept pages over-represent unredeemed winners, so those p-values come out near zero and are never used for `lowp`.
- Grouping wallets by a shared USDC funding source is **not** built: free public Polygon RPCs cap `eth_getLogs` ranges far below what tracing first deposits needs, so it would need a paid indexer.
- For sports, `endDate` is near kickoff, so "late" there means just before the game.
- The 5-minute BTC markets use the 0.05 crypto taker rate for 5m/15m Up/Down (other crypto is 0.01), read from each market's `feeSchedule`.

### Sports Sharp Grading
A wallet is graded **per sport** on its resolved Data API v2 positions (`CLOSED` + `REDEEMABLE`, so unredeemed losers count; positions under `$20` cost are ignored). League comes from the event-slug prefix matched against Gamma `/sports`.
- `SHARP`: >= 25 bets, shrunk ROI (`roi * n / (n + 25)`) >= 3%, and t-stat on per-bet returns >= 2.0
- `NO_EDGE`: >= 25 bets but fails either bar. `UNPROVEN`: fewer than 25 bets
- Grades are cached in `wallet_sport_grades` for 24h; at most 25 new wallets are graded per run (`SHARP_*` settings in `config.py`)
- This grades the record, not the future: walk-forward studies of copying past-profit wallets lost money, so treat consensus as a signal to verify, not a bet to copy

## Verified Cross-Venue Pairs (`data/cross_pairs.json`)

Use `whale scan --cross-only --discover-pairs --dry-run` to populate `cross_candidates` in SQLite. Manually inspect both venues' resolution rules before adding verified pairs into `data/cross_pairs.json`.

## 24/7 Cloud Execution (GitHub Actions)

The included [scan.yml](.github/workflows/scan.yml) workflow runs 24/7 on GitHub Actions. Each run takes about 75 seconds and is billed as 2 minutes, so the full schedule uses roughly 3,700 minutes a month: free and unlimited in a **public** repository, but over the 2,000-minute free allowance of a private one. Secrets stay private either way, though run logs of a public repo are readable by anyone. GitHub disables scheduled workflows in a public repo after 60 days with no commits, so push something or re-enable the workflow if alerts stop.

- **Schedule**: Every 30 minutes 24/7 (`7,37 * * * *`) plus every 15 minutes during US market hours (`22,52 13-21 * * 1-5`), off the busy :00/:30 slots.
- **Auto Market-Hours Routing**: Checks `TZ="America/New_York"` (`Mon-Fri 09:20-17:00 ET`, auto-handling EST/EDT and cron drift) to run full `whale scan` (including equities + `Noise Desk (MES)` live 5m paper ledger) when US markets are open and `--polymarket-only --kalshi-only --cross-only` off-hours.
- **SQLite Persistence**: Restores `data/tracker.db` via `actions/cache/restore@v4`, bootstraps `noise_desk_backtest_runs` if empty, executes `PRAGMA wal_checkpoint(TRUNCATE);` in `if: always()`, saves via `actions/cache/save@v4`, and writes live Noise Desk + Paper Trading tables to the run's Job Summary.
- **Manual Triggers & Tests**: Run anytime from GitHub **Actions -> Whale Tracker 24/7 Scan -> Run workflow** with `mode` (`auto`, `all`, `stocks-only`, `noise-desk-only`, `polymarket-only`, `kalshi-only`, `cross-only`) and `dry_run`. Daily backtests ([backtest.yml](.github/workflows/backtest.yml)) also run `whale backtest-noise-desk`, and [test.yml](.github/workflows/test.yml) runs `pytest -v` on every push/PR to `main`.

### GitHub Secrets Setup

In your GitHub repository go to **Settings -> Secrets and variables -> Actions** and add:

| Secret | Required? | Description |
| --- | --- | --- |
| `SEC_IDENTITY` | Recommended | SEC EDGAR fair-access User-Agent (`Your Name you@example.com`) |
| `DASHBOARD_CODE` | Required for Pages | Passcode used to AES-256-GCM encrypt static snapshots for GitHub Pages (Pages deploy is skipped cleanly when unset) |
| `TELEGRAM_BOT_TOKEN` | Optional | Bot token from `@BotFather` (leave unset for dry-run logs) |
| `TELEGRAM_CHAT_ID` | Optional | Target chat/channel ID for Telegram alerts |
| `BARGO_API_KEY` | Optional | Free key from Bargo for higher Congress STOCK Act rate limits |
| `PMDATA_API_KEY` | Optional | Key for PMData L2 Parquet caching |

## Automated Local Scheduling

Run Polymarket/Kalshi/Cross-Venue every 5-15 minutes 24/7, and US Stocks during US market hours (09:30-16:30 ET Mon-Fri).

### macOS (`cron` or `launchd`)

`crontab -e` example:
```cron
# Polymarket + Kalshi + Cross-Venue every 10 minutes 24/7
*/10 * * * * cd /path/to/us-whale-tracker && .venv/bin/whale scan --polymarket-only >> /tmp/whale-pm.log 2>&1
*/10 * * * * cd /path/to/us-whale-tracker && .venv/bin/whale scan --kalshi-only --cross-only >> /tmp/whale-kalshi.log 2>&1

# US Stocks every 30 mins Mon-Fri (adjust hours to your local timezone vs US Eastern)
*/30 9-16 * * 1-5 cd /path/to/us-whale-tracker && .venv/bin/whale scan --stocks-only >> /tmp/whale-stocks.log 2>&1
```

Or a `launchd` plist (`~/Library/LaunchAgents/com.whaletracker.pm.plist`):
```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.whaletracker.pm</string>
  <key>WorkingDirectory</key><string>/path/to/us-whale-tracker</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/us-whale-tracker/.venv/bin/whale</string>
    <string>scan</string>
    <string>--polymarket-only</string>
    <string>--kalshi-only</string>
  </array>
  <key>StartInterval</key><integer>600</integer>
  <key>StandardOutPath</key><string>/tmp/whale-pm.log</string>
  <key>StandardErrorPath</key><string>/tmp/whale-pm.err.log</string>
</dict>
</plist>
```

### Windows Task Scheduler

Create two scheduled tasks via PowerShell or Task Scheduler GUI:

1. **Prediction Markets (24/7 every 10 mins)**:
   - Program/script: `C:\path\to\us-whale-tracker\.venv\Scripts\whale.exe`
   - Arguments: `scan --polymarket-only --kalshi-only --cross-only`
   - Start in: `C:\path\to\us-whale-tracker`
   - Trigger: Daily, repeat every 10 minutes indefinitely.

2. **US Equities (Market hours)**:
   - Program/script: `C:\path\to\us-whale-tracker\.venv\Scripts\whale.exe`
   - Arguments: `scan --stocks-only`
   - Start in: `C:\path\to\us-whale-tracker`
   - Trigger: Weekly Mon-Fri starting 09:30 ET, repeat every 30 minutes for duration 7 hours.

## Testing

```bash
pytest -v
```
