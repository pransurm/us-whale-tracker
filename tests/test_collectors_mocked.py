from datetime import date
from types import SimpleNamespace

import httpx
import pandas as pd
import respx

from whale_tracker.collectors.congress import (
    BARGO_BASE_URL,
    fetch_congress_purchases,
    parse_amount_midpoint,
)
from whale_tracker.collectors.edgar_form4 import fetch_recent_insider_buys
from whale_tracker.collectors.kalshi import KALSHI_BASE, scan_kalshi_whales
from whale_tracker.collectors.market_uoa import scan_options_uoa, scan_volume_anomalies
from whale_tracker.collectors.polymarket import DATA_V2_BASE, scan_polymarket_whales


def test_parse_amount_midpoint() -> None:
    assert parse_amount_midpoint("$15,001 - $50,000") == 32500.5
    assert parse_amount_midpoint("$1,001 - $15,000") == 8000.5
    assert parse_amount_midpoint("$50,000") == 50000.0
    assert parse_amount_midpoint(None) == 0.0
    assert parse_amount_midpoint("unknown") == 0.0


@respx.mock
def test_fetch_congress_purchases_mocked() -> None:
    payload = {
        "trades": [
            {
                "member": "Rep Alpha",
                "chamber": "house",
                "ticker": "NVDA",
                "type": "purchase",
                "amount_range": "$15,001 - $50,000",
                "transaction_date": "2026-11-20",
                "disclosure_date": "2026-11-25",
                "perf_pct": 4.2,
            },
            {
                "member": "Rep Invalid",
                "chamber": "house",
                "ticker": "--",
                "type": "purchase",
                "amount_range": "$1,001 - $15,000",
                "transaction_date": "2026-11-20",
                "disclosure_date": "2026-11-25",
            },
        ]
    }
    respx.get(f"{BARGO_BASE_URL}/trades").mock(return_value=httpx.Response(200, json=payload))

    rows = fetch_congress_purchases(limit=50)
    assert len(rows) == 1
    assert rows[0]["ticker"] == "NVDA"
    assert rows[0]["amount_mid_usd"] == 32500.5
    assert rows[0]["tx_type"] == "purchase"
    assert rows[0]["perf_pct"] == 4.2


def test_fetch_recent_insider_buys_edgar_6x_schema(monkeypatch) -> None:
    # Mimics live edgartools 6.4.0 Form4 DataFrame schema where Ticker/Insider/Position are columns
    df_mixed = pd.DataFrame(
        [
            {
                "Transaction Type": "Purchase",
                "Code": "P",
                "Shares": 1000,
                "Price": 150.0,
                "Value": 150000.0,
                "Date": pd.Timestamp("2026-11-27"),
                "Ticker": "AAPL",
                "Insider": "Tim Cook",
                "Position": "CEO",
            },
            {
                "Transaction Type": "Award",
                "Code": "A",
                "Shares": 5000,
                "Price": 150.0,
                "Value": 750000.0,
                "Date": pd.Timestamp("2026-11-27"),
                "Ticker": "AAPL",
                "Insider": "Tim Cook",
                "Position": "CEO",
            },
            {
                "Transaction Type": "Purchase",
                "Code": "P",
                "Shares": 100,
                "Price": 50.0,
                "Value": 5000.0,
                "Date": pd.Timestamp("2026-11-27"),
                "Ticker": "SMALL",
                "Insider": "Junior VP",
                "Position": "VP",
            },
        ]
    )

    class GoodFiling:
        accession_no = "0001-26-000001"
        filing_date = date(2026, 11, 28)

        def obj(self):
            return SimpleNamespace(to_dataframe=lambda: df_mixed)

    class BrokenFiling:
        accession_no = "0001-26-000002"
        filing_date = date(2026, 11, 28)

        def obj(self):
            raise RuntimeError("Malformed XML")

    class FakeFilings:
        def head(self, n: int):
            return [GoodFiling(), BrokenFiling()]

    monkeypatch.setattr("whale_tracker.collectors.edgar_form4.set_identity", lambda x: None)
    monkeypatch.setattr("whale_tracker.collectors.edgar_form4.get_current_filings", lambda form="4": FakeFilings())

    rows = fetch_recent_insider_buys(limit=10)
    assert len(rows) == 1
    assert rows[0]["ticker"] == "AAPL"
    assert rows[0]["insider_name"] == "Tim Cook"
    assert rows[0]["role"] == "CEO"
    assert rows[0]["tx_code"] == "P"
    assert rows[0]["value_usd"] == 150000.0


def test_market_uoa_stage1_and_stage2_mocked(monkeypatch) -> None:
    dates = pd.date_range("2026-11-01", periods=15, freq="B")
    vols_nvda = [1_000_000] * 14 + [3_500_000]  # 3.5x RVOL
    vols_aapl = [1_000_000] * 14 + [1_100_000]  # 1.1x RVOL (below 2.0)

    df_multi = pd.DataFrame(
        {
            ("NVDA", "Close"): [140.0] * 14 + [147.0],
            ("NVDA", "Volume"): vols_nvda,
            ("AAPL", "Close"): [230.0] * 14 + [231.0],
            ("AAPL", "Volume"): vols_aapl,
        },
        index=dates,
    )
    df_multi.columns = pd.MultiIndex.from_tuples(df_multi.columns)

    monkeypatch.setattr("whale_tracker.collectors.market_uoa.yf.download", lambda **kwargs: df_multi)

    rvol_rows = scan_volume_anomalies(["NVDA", "AAPL"])
    assert len(rvol_rows) == 1
    assert rvol_rows[0]["ticker"] == "NVDA"
    assert rvol_rows[0]["rvol"] == 3.5
    assert rvol_rows[0]["pct_change"] == 5.0

    # Stage 2 options chain
    calls_df = pd.DataFrame(
        [
            {
                "contractSymbol": "NVDA261218C00150000",
                "strike": 150.0,
                "volume": 1000,
                "openInterest": 200,
                "bid": 1.9,
                "ask": 2.1,
                "lastPrice": 2.0,
                "impliedVolatility": 0.45,
            },
            {
                "contractSymbol": "NVDA261218C00200000",
                "strike": 200.0,
                "volume": 100,  # below 500
                "openInterest": 10,
                "bid": 0.5,
                "ask": 0.6,
                "lastPrice": 0.55,
                "impliedVolatility": 0.40,
            },
        ]
    )
    puts_df = pd.DataFrame()

    class FakeTicker:
        options = ["2026-12-18"]

        def option_chain(self, exp: str):
            return SimpleNamespace(calls=calls_df, puts=puts_df)

    monkeypatch.setattr("whale_tracker.collectors.market_uoa.yf.Ticker", lambda sym: FakeTicker())
    monkeypatch.setattr("whale_tracker.collectors.market_uoa.time.sleep", lambda s: None)

    uoa_rows = scan_options_uoa(["NVDA"])
    assert len(uoa_rows) == 1
    assert uoa_rows[0]["contract_symbol"] == "NVDA261218C00150000"
    assert uoa_rows[0]["vol_oi_ratio"] == 5.0
    assert uoa_rows[0]["est_premium_usd"] == 200_000.0


@respx.mock
def test_polymarket_whales_v2_mocked() -> None:
    trades_payload = {
        "data": [
            {
                "proxy_wallet": "0xSmart123",
                "condition_id": "cond_a",
                "token_id": "tok_a",
                "title": "Market A",
                "outcome": "Yes",
                "side": "buy",
                "price": "0.50",
                "size": "40000",
                "transaction_hash": "0xtx1",
                "timestamp": "2026-11-28T20:00:00Z",
            },
            {
                "proxy_wallet": "0xSmall",
                "condition_id": "cond_b",
                "token_id": "tok_b",
                "title": "Market B",
                "outcome": "No",
                "side": "buy",
                "price": "0.50",
                "size": "100",  # $50 < $10,000
                "transaction_hash": "0xtx2",
                "timestamp": "2026-11-28T20:00:00Z",
            },
        ],
        "pagination": {"has_more": False},
    }
    positions_payload = {
        "data": [
            {"realized_pnl": -4.0, "unrealized_pnl": 12004.0, "total_pnl": 12000.0},
            {"realized_pnl": 4000.0, "unrealized_pnl": 0.0, "total_pnl": 4000.0},
        ],
        "pagination": {"has_more": False},
    }

    respx.get(f"{DATA_V2_BASE}/trades").mock(return_value=httpx.Response(200, json=trades_payload))
    respx.get(f"{DATA_V2_BASE}/positions").mock(return_value=httpx.Response(200, json=positions_payload))

    whales = scan_polymarket_whales(min_trade_usd=10_000.0, since_ts=0)
    assert len(whales) == 1
    assert whales[0]["wallet"] == "0xsmart123"
    assert whales[0]["wallet_tag"] == "SMART_WHALE"
    assert whales[0]["wallet_pnl_usd"] == 16000.0
    assert whales[0]["notional_usd"] == 20000.0


@respx.mock
def test_kalshi_whales_mocked() -> None:
    block_trades = {
        "trades": [
            {
                "trade_id": "t_block",
                "ticker": "KXFED-26DEC",
                "taker_side": "yes",
                "yes_price_dollars": "0.45",
                "no_price_dollars": "0.55",
                "count_fp": "10000",
                "is_block_trade": True,
                "created_time": "2026-11-28T21:00:00Z",
            }
        ]
    }
    all_trades = {
        "trades": [
            block_trades["trades"][0],
            {
                "trade_id": "t_whale",
                "ticker": "KXBTC-26NOV",
                "taker_side": "no",
                "yes_price_dollars": "0.30",
                "no_price_dollars": "0.70",
                "count_fp": "25000",  # $17,500
                "is_block_trade": False,
                "created_time": "2026-11-28T21:01:00Z",
            },
            {
                "trade_id": "t_tiny",
                "ticker": "KXTINY",
                "taker_side": "yes",
                "yes_price_dollars": "0.50",
                "no_price_dollars": "0.50",
                "count_fp": "100",  # $50 ignored
                "is_block_trade": False,
                "created_time": "2026-11-28T21:02:00Z",
            },
        ]
    }

    def handle_trades(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("is_block_trade") == "true":
            return httpx.Response(200, json=block_trades)
        return httpx.Response(200, json=all_trades)

    respx.get(f"{KALSHI_BASE}/markets/trades").mock(side_effect=handle_trades)

    whales = scan_kalshi_whales(min_notional_usd=10_000.0)
    assert len(whales) == 2
    assert whales[0]["trade_id"] == "t_block"
    assert whales[0]["is_block_trade"] == 1
    assert whales[0]["notional_usd"] == 4500.0
    assert whales[1]["trade_id"] == "t_whale"
    assert whales[1]["taker_side"] == "NO"
    assert whales[1]["notional_usd"] == 17500.0


@respx.mock
def test_kalshi_whales_survives_block_trade_504() -> None:
    def handle_trades(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("is_block_trade") == "true":
            return httpx.Response(504, json={"error": {"code": "context_deadline_exceeded"}})
        return httpx.Response(
            200,
            json={
                "trades": [
                    {
                        "trade_id": "t_ok",
                        "ticker": "KXTEST",
                        "taker_side": "yes",
                        "yes_price_dollars": "0.50",
                        "count_fp": "30000",
                        "is_block_trade": False,
                        "created_time": "2026-11-29T05:00:00Z",
                    }
                ]
            },
        )

    respx.get(f"{KALSHI_BASE}/markets/trades").mock(side_effect=handle_trades)
    whales = scan_kalshi_whales(min_notional_usd=10_000.0)
    assert len(whales) == 1
    assert whales[0]["notional_usd"] == 15000.0


def test_market_uoa_single_ticker_multiindex(monkeypatch) -> None:
    dates = pd.date_range("2026-11-01", periods=15, freq="B")
    df_single_mi = pd.DataFrame(
        {
            ("SPY", "Close"): [590.0] * 14 + [601.8],
            ("SPY", "Volume"): [50_000_000] * 14 + [125_000_000],  # 2.5x RVOL
        },
        index=dates,
    )
    df_single_mi.columns = pd.MultiIndex.from_tuples(df_single_mi.columns)
    monkeypatch.setattr("whale_tracker.collectors.market_uoa.yf.download", lambda **kwargs: df_single_mi)

    rows = scan_volume_anomalies(["SPY"])
    assert len(rows) == 1
    assert rows[0]["ticker"] == "SPY"
    assert rows[0]["rvol"] == 2.5


def test_cli_init_scan_resilience_and_report(tmp_path, monkeypatch) -> None:
    from typer.testing import CliRunner
    from whale_tracker import cli
    from whale_tracker.config import settings

    monkeypatch.setattr(settings, "db_path", tmp_path / "cli_test.db")
    monkeypatch.setattr(settings, "universe_path", tmp_path / "universe.txt")
    (tmp_path / "universe.txt").write_text("NVDA\n", encoding="utf-8")

    # Simulate partial failures: edgar raises, kalshi raises, while congress succeeds
    monkeypatch.setattr(cli, "fetch_recent_insider_buys", lambda: (_ for _ in ()).throw(RuntimeError("EDGAR 503")))
    monkeypatch.setattr(
        cli,
        "fetch_congress_purchases",
        lambda: [
            {
                "dedup_hash": "cong_1",
                "ticker": "NVDA",
                "member": "Rep Test",
                "chamber": "House",
                "tx_type": "purchase",
                "amount_range": "$50,001 - $100,000",
                "amount_mid_usd": 75000.5,
                "tx_date": date.today().isoformat(),
                "disclosure_date": date.today().isoformat(),
                "perf_pct": 2.0,
            }
        ],
    )
    monkeypatch.setattr(cli, "scan_volume_anomalies", lambda u: [])
    monkeypatch.setattr(cli, "scan_options_uoa", lambda c: [])
    monkeypatch.setattr(cli, "scan_polymarket_arbitrage", lambda **kw: [])
    monkeypatch.setattr(cli, "scan_polymarket_whales", lambda **kw: [])
    monkeypatch.setattr(cli, "scan_sports_sharps", lambda db: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")))
    monkeypatch.setattr(cli, "scan_weather_edges", lambda: ([], {"markets": 0, "priced": 0, "skipped": {}, "errors": {}}))
    monkeypatch.setattr(cli, "scan_kalshi_whales", lambda **kw: (_ for _ in ()).throw(httpx.ConnectTimeout("timeout")))
    monkeypatch.setattr(cli, "evaluate_verified_cross_pairs", lambda *a, **kw: [])
    monkeypatch.setattr(cli, "scan_sniper", lambda: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")))
    monkeypatch.setattr(cli, "scan_insider_timing", lambda db, since_ts=None: ([], {"trades": 0, "late_large": 0, "low_p": 0, "max_ts": None}))
    monkeypatch.setattr(cli, "scan_btc5m", lambda: ([], {"votes": {}, "decision": None}))
    monkeypatch.setattr(
        cli,
        "scan_noise_desk",
        lambda db: ([], {"bars": 0, "trades_synced": 0, "dataset": "mock", "fetched": 0, "sanitized": 0, "snapshots": {}}),
    )
    monkeypatch.setattr(cli, "settle_strategy_signals", lambda db: 0)

    runner = CliRunner()
    res_init = runner.invoke(cli.app, ["init"])
    assert res_init.exit_code == 0

    res_scan = runner.invoke(cli.app, ["scan", "--dry-run"])
    assert res_scan.exit_code == 0
    assert "SEC Form 4 failed" in res_scan.output
    assert "Kalshi scan failed" in res_scan.output
    assert "Sports sharp scan failed" in res_scan.output
    assert "Sharp Consensus" in res_scan.output

    res_rep = runner.invoke(cli.app, ["report", "--days", "7"])
    assert res_rep.exit_code == 0
    assert "NVDA" in res_rep.output
