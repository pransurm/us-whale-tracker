"""Export the dashboard as a static site (HTML + JSON snapshots) for GitHub Pages.

The page is the same dashboard as ``whale serve``; its API calls are pointed at ``api/<name>.json``
files written next to it, so it works on any static host. The snapshot is read-only and public.
"""

from datetime import datetime, timezone
import json
from pathlib import Path

from whale_tracker import dashboard
from whale_tracker.db import Database
from whale_tracker.dashboard_ui import DASHBOARD_HTML

ENDPOINTS = {
    "overview": dashboard.get_overview,
    "feeds": dashboard.get_feeds,
    "sports": dashboard.get_sports,
    "weather": dashboard.get_weather,
    "paper": dashboard.get_paper,
    "strategies": dashboard.get_strategies,
}
LIVE_FETCH = ".map(u => fetch(u))"
STATIC_FETCH = ".map(u => fetch('.' + u + '.json', { cache: 'no-store' }))"


def static_html() -> str:
    if LIVE_FETCH not in DASHBOARD_HTML:
        raise RuntimeError("dashboard fetch call changed; update site_export.LIVE_FETCH")
    return DASHBOARD_HTML.replace(LIVE_FETCH, STATIC_FETCH).replace(
        "Could not reach the tracker API. Is whale serve running?", "Could not load the latest snapshot."
    )


def export_site(db: Database, out_dir: Path) -> dict[str, int]:
    """Write ``index.html`` and ``api/*.json``; returns bytes written per file."""
    dashboard.db = db
    api = out_dir / "api"
    api.mkdir(parents=True, exist_ok=True)
    sizes: dict[str, int] = {}
    for name, fn in ENDPOINTS.items():
        body = json.dumps(fn(), default=str, separators=(",", ":"))
        (api / f"{name}.json").write_text(body, encoding="utf-8")
        sizes[f"api/{name}.json"] = len(body)
    html = static_html()
    (out_dir / "index.html").write_text(html, encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    (out_dir / "snapshot.txt").write_text(stamp + "\n", encoding="utf-8")
    sizes["index.html"] = len(html)
    return sizes
