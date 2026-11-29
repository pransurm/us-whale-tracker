# Claude Code Handover — us-whale-tracker verification

**Project:** `/Users/pransurmishra/.gemini/antigravity/scratch/us-whale-tracker`
**Date:** 2026-11-29
**Status:** Sections 1–3 verified PASS. Section 4 and 5 verified offline only; live-network checks still to run on the Mac.

---

## 1. What's left for you (Claude Code)

Run these on the Mac, from the project root, with the existing macOS `.venv` (Homebrew Python 3.12.16):

```bash
cd /Users/pransurmishra/.gemini/antigravity/scratch/us-whale-tracker
./verify_live.sh          # runs everything below and writes verify_live.log
```

`verify_live.sh` (already in the project root) runs, in order:

1. `.venv/bin/pytest -q`
2. YAML parse of `.github/workflows/scan.yml`
3. `whale init`, `whale doctor`
4. `whale scan --kalshi-only --dry-run`
5. `whale scan --polymarket-only --dry-run`
6. `whale scan --cross-only --discover-pairs --dry-run`
7. `whale scan --stocks-only --dry-run`
8. `whale backtest-sports --sport nba --max-markets 25`
9. `whale report`
10. Checks `lsof -nP -iTCP:8000 -sTCP:LISTEN`; starts `whale serve` if nothing is listening, then curls `/`, `/api/overview`, `/api/feeds` and compares `counts` against `data/tracker.db`.

Then:

- Read `verify_live.log` and fill in the **NOT RUN** rows of the matrix in section 3.
- Fix any genuine defect, re-run the affected test/command, and report what changed.
- If the script started the server, it prints the PID to stop it with.
- Delete `verify_live.sh`, `verify_live.log` and `verify_serve.log` when done (they are not in `.gitignore`).

Expected network-dependent behaviour: `doctor` should show HTTP 200 for Bargo `/health`, Gamma `/events`, Data API v2 `/v2/trades` and Kalshi `/markets`. `backtest-sports` should report a non-zero "Scanned" count; zero means Gamma/CLOB fetches are silently failing (they are caught at debug level).

---

## 2. Why the earlier session couldn't finish

- The previous verifier (Claude, cloud session) could read/write the folder but its shells were a Linux VM and a cloud sandbox, both blocking outbound traffic to Kalshi, Polymarket, SEC, Bargo and Yahoo.
- The project's `.venv` is macOS-only (`.venv/bin/python3.12 -> /opt/homebrew/opt/python@3.12/bin/python3.12`), so it cannot run outside the Mac.
- Tests, `init`, `report` and the dashboard were therefore run in a fresh Linux Python 3.12.3 venv against a copy of the code and `tracker.db`.

---

## 3. Verification matrix so far

| # | Check | Result | Observed |
|---|---|---|---|
| 1 | Files & structure | PASS | All 27 expected files + `data/l2_cache/`. `universe.txt`: 60 tickers, 60 unique. |
| 2 | `db.py` | PASS | `PRAGMA journal_mode=WAL;`, 11 tables (incl. `sports_backtest_runs`, `sent_alerts`), `dedup_hash UNIQUE`, `insert_ignore()`. `tracker.db` reports `wal`. |
| 2 | US equities | PASS | Form 4: code `P` ≥ $100k, reads `Ticker`/`Insider`/`Position`/`Value`. Bargo `/trades` + optional `X-Api-Key`. yfinance Stage 1 MultiIndex → Stage 2 UOA capped at `MAX_STAGE2_TICKERS` (40). 7d/14d confluence + high-conviction filters. |
| 2 | Polymarket / Kalshi / cross-arb | PASS | Data API `/v2/trades` + `/v2/positions` (`total_pnl`/`unrealized_pnl`); Gamma `/events` + CLOB `POST /books`; Nov 2026 category fees, `TAKER_OK`/`MAKER_ONLY`; Kalshi `external-api.kalshi.com/trade-api/v2`, `mve_filter=exclude`, repeated `tickers` params, `1 - bid` asks, `Decimal(..., ROUND_CEILING)`; 504 on `is_block_trade=true` survives; two-direction arb + RapidFuzz discovery. |
| 2 | Sports backtester | PASS | `end_date_max`, moneyline preference, `closedTime` anchor, 1-min `/prices-history`, 0.62–0.85 favourite filter, Green-Up sim, `--grid-search`, optional PMData L2 download. |
| 2 | GitHub Actions | PASS (after fix) | Both crons, `workflow_dispatch` inputs, NY-time auto-routing, `cache/restore@v4` + `save@v4`, `wal_checkpoint(TRUNCATE)` under `if: always()`. README covers Secrets, cron/launchd, Task Scheduler. |
| 3 | `pytest -v` | PASS | 28 passed in 4.47s (Linux, Py 3.12.3). Re-run on Mac venv still pending. |
| 3 | YAML + TZ check | PASS | YAML parses. Nov weekday 14:29 UTC → PM only, 14:30 → full; Jul 13:30 UTC → full; weekends → PM only. |
| 4.1 | `whale init` | PASS | `journal_mode=wal`, universe and cross pairs found. |
| 4.1 | `whale doctor` | NOT RUN | Needs live APIs. |
| 4.2–4.6 | 4 scans + `backtest-sports` | NOT RUN | Need live APIs. |
| 4.7 | `whale report` | PASS | DDOG 35, ON 35 (options UOA). 3 PM arbs, best 5.83% net TAKER_OK. 1 NBA run: 24 scanned, 6 triggered, 33.3% double-touch, maker −$270.56. |
| 5 | Dashboard (copy) | PASS | `/` 200 HTML, all 8 tabs. `/api/overview` 200, exact 6 keys. `/api/feeds` 200, 7 keys, `counts` match DB (congress 87, options 3, pm_arbs 3, sports 1, rest 0). Must re-check on the Mac's real :8000. |

---

## 4. Change already made

**`.github/workflows/scan.yml`** — both cache keys changed from
`tracker-db-${{ github.run_id }}` to `tracker-db-${{ github.run_id }}-${{ github.run_attempt }}`.
Reason: on a workflow re-run the save step hit an existing key and failed, so that run's DB changes were lost. YAML re-validated after the edit. `restore-keys: tracker-db-` is unchanged and still matches.

---

## 5. Open observations (not changed — spec doesn't decide them)

1. **Polymarket fee tag order** (`polymarket.py::_infer_fee_coeff`): the first matching tag wins. An event tagged `politics` before `geopolitics` gets 0.05 instead of 0.00. Possible fix: prefer the lowest-fee or most specific category match.
2. **Short crypto markets:** 5m/15m crypto markets also get the 0.01 "non-5m/15m crypto" coefficient; the spec doesn't say what they should get.
3. **NegRisk dedup:** the hash includes `round(net_cost, 3)`, so the same event appears once per distinct price (e.g. two "Presidential Election Winner 2028" rows). Probably intended; confirm.
4. **`backtest-sports` offline:** with no network it records an all-zero run in `sports_backtest_runs`. Consider skipping the insert when `markets_scanned == 0`.

---

## 6. Original prompt (verbatim)

```text
You are a principal Python systems reviewer verifying an existing handover implementation in `/Users/pransurmishra/.gemini/antigravity/scratch/us-whale-tracker`.

Do NOT assume anything works until you inspect the files and run the commands yourself. Work strictly inside `/Users/pransurmishra/.gemini/antigravity/scratch/us-whale-tracker` using `.venv/bin/...`.

### 1. Local File & Structure Audit
Verify all expected files and directories exist and match `ANTIGRAVITY_HANDOVER.md`:
- Root: `ANTIGRAVITY_HANDOVER.md`, `CLAUDE.md`, `pyproject.toml`, `.env.example`, `.gitignore`, `README.md`, `.github/workflows/scan.yml`
- Data: `data/universe.txt` (verify 60 unique US tickers), `data/cross_pairs.json`, `data/l2_cache/`, `data/tracker.db`
- Source (`src/whale_tracker/`): `config.py`, `db.py`, `scoring.py`, `sports_backtest.py`, `dashboard.py`, `dashboard_ui.py`, `cli.py`, `alerts/telegram.py`, and `collectors/{edgar_form4.py,congress.py,market_uoa.py,polymarket.py,kalshi.py,cross_arb.py}`
- Tests (`tests/`): `test_db.py`, `test_scoring.py`, `test_collectors_mocked.py`, `test_polymarket_kalshi.py`, `test_sports_backtest.py`, `test_dashboard.py`

### 2. Code & 2026 API Compliance Review
Read the critical modules and verify:
- **SQLite (`db.py`)**: `PRAGMA journal_mode=WAL;`, all 11 tables (including `sports_backtest_runs` and `sent_alerts`), `dedup_hash UNIQUE`, and `insert_ignore()`.
- **US Equities (`edgar_form4.py`, `congress.py`, `market_uoa.py`, `scoring.py`)**: Form 4 filters strictly to Code `P` >= `$100,000` (reading DataFrame columns `Ticker`/`Insider`/`Position`/`Value`), Bargo Congress REST `/trades` with optional `X-Api-Key`, `yfinance` Stage 1 `MultiIndex` handling -> Stage 2 options UOA capped at `MAX_STAGE2_TICKERS`, and 7d/14d confluence scoring + high-conviction alert filters.
- **Polymarket & Kalshi & Cross-Arb (`polymarket.py`, `kalshi.py`, `cross_arb.py`)**: Data API v2 `/v2/trades` and `/v2/positions` (`total_pnl` / `unrealized_pnl`), Gamma `/events` + CLOB `POST /books` with Nov 2026 category taker fees (`TAKER_OK` vs `MAKER_ONLY`), Kalshi `external-api.kalshi.com/trade-api/v2` with `mve_filter=exclude`, repeated `tickers` params on `/markets/orderbooks`, reciprocal bids-to-asks conversion, `Decimal(..., ROUND_CEILING)` July 2026 Kalshi fee rounding, 504 resilience on `is_block_trade=true`, and two-direction cross-venue arb + RapidFuzz candidate discovery.
- **Sports Backtester (`sports_backtest.py`)**: Gamma closed sports markets (`end_date_max`, `sportsMarketType == "moneyline"` preference, `closedTime` anchor), CLOB 1-min `/prices-history`, pre-game favorite filter (`0.62–0.85`), Green-Up simulation, `--grid-search`, and optional `PMDATA_API_KEY` L2 Parquet downloader.
- **GitHub Actions (`.github/workflows/scan.yml`)**: `0,30 * * * *` + `15,45 13-21 * * 1-5`, `workflow_dispatch` inputs, `TZ="America/New_York"` Mon–Fri 09:30–16:30 ET auto-routing, `actions/cache/restore@v4` & `save@v4`, `PRAGMA wal_checkpoint(TRUNCATE);` in `if: always()`, and `README.md` Secrets/cron/Task Scheduler docs.

### 3. Automated Tests & Workflow Validation
Run from `/Users/pransurmishra/.gemini/antigravity/scratch/us-whale-tracker`:
1. `.venv/bin/pytest -v` (100% pass required)
2. Validate `.github/workflows/scan.yml` YAML syntax (via `yaml` or `ruby -ryaml`) and test the `TZ="America/New_York"` bash time check.

### 4. Live CLI Smoke Verification
Run and report observed outputs:
1. `.venv/bin/whale init && .venv/bin/whale doctor`
2. `.venv/bin/whale scan --kalshi-only --dry-run`
3. `.venv/bin/whale scan --polymarket-only --dry-run`
4. `.venv/bin/whale scan --cross-only --discover-pairs --dry-run`
5. `.venv/bin/whale scan --stocks-only --dry-run`
6. `.venv/bin/whale backtest-sports --sport nba --max-markets 25`
7. `.venv/bin/whale report`

### 5. Live Local Server Verification (`http://127.0.0.1:8000`)
1. Check if `127.0.0.1:8000` is currently listening (`lsof -nP -iTCP:8000 -sTCP:LISTEN`); if not, start `.venv/bin/whale serve --host 127.0.0.1 --port 8000`.
2. Curl and verify:
   - `GET http://127.0.0.1:8000/` returns HTTP `200` HTML with the dashboard UI tabs (`Radar Overview`, `US Stock Whales`, `US Equity Feeds`, `Polymarket Arbs`, `Polymarket Whales`, `Kalshi Whales`, `Poly x Kalshi Arb`, `Sports Backtest`).
   - `GET http://127.0.0.1:8000/api/overview` returns HTTP `200` JSON containing exact keys `stocks`, `pm_arbs`, `pm_whales`, `kalshi_whales`, `cross_arbs`, `cross_candidates`.
   - `GET http://127.0.0.1:8000/api/feeds` returns HTTP `200` JSON with `insiders`, `congress`, `rvol`, `uoa`, `alerts`, `sports_backtests`, `counts` consistent with `data/tracker.db`.

### Output Format
Return a concise PASS/FAIL verification matrix covering Sections 1–5 with exact observed numbers/outputs. If you find any genuine defect or mismatch, fix it, re-run the affected tests/checks, and report what changed.
```
