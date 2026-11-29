from pathlib import Path

import httpx
import respx

from whale_tracker import cli
from whale_tracker.collectors.polymarket import DATA_V2_BASE, fetch_trades_since, trade_ts
from whale_tracker.db import Database


def _page(ts_list: list[int], cursor: str | None) -> dict:
    return {
        "data": [{"timestamp": t, "transaction_hash": f"h{t}", "price": 0.5, "size": 100} for t in ts_list],
        "pagination": {"has_more": cursor is not None, "next_cursor": cursor},
    }


@respx.mock
def test_fetch_trades_since_pages_back_until_watermark() -> None:
    pages = {None: _page([1000, 990, 980], "c1"), "c1": _page([970, 960, 950], "c2"), "c2": _page([940, 930], None)}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["filter_type"] == "CASH" and request.url.params["filter_amount"] == "500"
        return httpx.Response(200, json=pages[request.url.params.get("cursor")])

    route = respx.get(f"{DATA_V2_BASE}/trades").mock(side_effect=handler)
    with httpx.Client() as client:
        got = fetch_trades_since(client, 500, since_ts=955)
    assert [t["timestamp"] for t in got] == [1000, 990, 980, 970, 960]
    assert route.call_count == 2  # stopped once a page reached past the watermark


@respx.mock
def test_fetch_trades_since_respects_page_cap() -> None:
    respx.get(f"{DATA_V2_BASE}/trades").mock(return_value=httpx.Response(200, json=_page([1000, 999], "again")))
    with httpx.Client() as client:
        got = fetch_trades_since(client, 500, since_ts=0, max_pages=3)
    assert len(got) == 6


def test_trade_ts_formats() -> None:
    assert trade_ts({"timestamp": 1795939995}) == 1795939995
    assert trade_ts({"timestamp": "1795939995"}) == 1795939995
    assert trade_ts({"timestamp": "2026-11-28T20:00:00Z"}) == 1795896000
    assert trade_ts({}) == 0


def test_watermark_advances_only_and_bounds_lookback(tmp_path: Path, monkeypatch) -> None:
    db = Database(tmp_path / "w.db")
    db.init_schema()
    assert db.get_watermark("pm_whales") is None
    db.set_watermark("pm_whales", 1_795_900_000)
    db.set_watermark("pm_whales", 1_795_800_000)  # never rewinds
    assert db.get_watermark("pm_whales") == 1_795_900_000

    class FakeNow:
        @staticmethod
        def now(tz=None):
            import datetime as dt
            return dt.datetime.fromtimestamp(1_795_900_600, tz=tz)

    monkeypatch.setattr(cli, "datetime", FakeNow)
    assert cli._since(db, "pm_whales") == 1_795_900_000 - cli.WATERMARK_OVERLAP_S
    assert cli._since(db, "never_seen") == 1_795_900_600 - 3600
    db.set_watermark("stale", 1_795_000_000)  # last seen long ago: capped at the max lookback
    assert cli._since(db, "stale") == 1_795_900_600 - cli.WATERMARK_MAX_LOOKBACK_S
