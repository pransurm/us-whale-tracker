"""Pull the database from the latest GitHub Actions run so the local dashboard shows the 24/7 record.

The workflow uploads ``data/tracker.db`` as the ``tracker-db`` artifact after every run. ``whale sync``
downloads the newest one with the GitHub CLI (``gh``, using its existing login), checks it is a valid
tracker database, backs up the local database, then copies the downloaded one over it with SQLite's
backup API, which is safe while the dashboard has the file open.
"""

from datetime import datetime
import json
from pathlib import Path
import sqlite3
import subprocess
import tempfile
from typing import Any

ARTIFACT_NAME = "tracker-db"
REQUIRED_TABLES = {"sharp_signal_outcomes", "weather_signals", "polymarket_arbs", "sent_alerts"}


class SyncError(RuntimeError):
    pass


def _gh(*args: str) -> str:
    try:
        out = subprocess.run(["gh", *args], check=True, capture_output=True, text=True, timeout=120)
    except FileNotFoundError as exc:
        raise SyncError("GitHub CLI (gh) is not installed") from exc
    except subprocess.CalledProcessError as exc:
        raise SyncError(f"gh {' '.join(args[:2])} failed: {(exc.stderr or exc.stdout).strip()[:300]}") from exc
    return out.stdout


def repo_from_git(cwd: Path | None = None) -> str:
    """'owner/name' from the origin remote (https or ssh form)."""
    try:
        url = subprocess.run(
            ["git", "remote", "get-url", "origin"], check=True, capture_output=True, text=True, cwd=cwd
        ).stdout.strip()
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise SyncError("No git origin remote; pass --repo owner/name") from exc
    tail = url.split("github.com", 1)[-1].lstrip(":/").removesuffix(".git")
    if tail.count("/") != 1:
        raise SyncError(f"Origin is not a GitHub repo: {url}")
    return tail


def latest_artifact(repo: str) -> dict[str, Any]:
    body = json.loads(_gh("api", f"repos/{repo}/actions/artifacts?name={ARTIFACT_NAME}&per_page=10"))
    live = [a for a in body.get("artifacts") or [] if not a.get("expired")]
    if not live:
        raise SyncError(f"No unexpired '{ARTIFACT_NAME}' artifact in {repo} yet; wait for a workflow run to finish")
    return max(live, key=lambda a: a["created_at"])


def validate_db(path: Path) -> dict[str, int]:
    """Row counts of key tables; raises SyncError if the file is not a usable tracker database."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise SyncError("Downloaded database failed SQLite quick_check")
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            missing = REQUIRED_TABLES - tables
            if missing:
                raise SyncError(f"Downloaded database is missing tables: {sorted(missing)}")
            return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in sorted(REQUIRED_TABLES)}
        finally:
            conn.close()
    except sqlite3.DatabaseError as exc:
        raise SyncError(f"Downloaded file is not a SQLite database: {exc}") from exc


def _copy_db(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def install_db(downloaded: Path, local: Path, backup: Path) -> dict[str, int]:
    """Validate, back up the local database (if any), then overwrite it with the downloaded one."""
    counts = validate_db(downloaded)
    if local.exists():
        _copy_db(local, backup)
    _copy_db(downloaded, local)
    return counts


def sync_from_github(local: Path, repo: str | None = None) -> dict[str, Any]:
    repo = repo or repo_from_git()
    art = latest_artifact(repo)
    run_id = str((art.get("workflow_run") or {}).get("id") or "")
    if not run_id:
        raise SyncError("Artifact has no workflow run id")
    backup = local.with_name(local.stem + ".local-backup.db")
    with tempfile.TemporaryDirectory() as tmp:
        _gh("run", "download", run_id, "-R", repo, "-n", ARTIFACT_NAME, "-D", tmp)
        downloaded = Path(tmp) / "tracker.db"
        if not downloaded.exists():
            raise SyncError("Artifact did not contain tracker.db")
        counts = install_db(downloaded, local, backup)
    created = datetime.fromisoformat(art["created_at"].replace("Z", "+00:00"))
    return {"repo": repo, "run_id": run_id, "created_at": created, "backup": backup, "counts": counts}
