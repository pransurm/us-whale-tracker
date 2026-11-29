from pathlib import Path
import sqlite3

import pytest

from whale_tracker import sync
from whale_tracker.db import Database


def _db(path: Path, marker: str) -> Path:
    d = Database(path)
    d.init_schema()
    with d.connect() as conn:
        conn.execute("INSERT INTO sent_alerts (alert_key, ticker, score, summary) VALUES (?, 'T', 1, 's')", (marker,))
    return path


def _marker(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT alert_key FROM sent_alerts").fetchone()[0]
    finally:
        conn.close()


def test_install_db_backs_up_and_replaces(tmp_path: Path) -> None:
    remote = _db(tmp_path / "remote.db", "REMOTE")
    local = _db(tmp_path / "data" / "tracker.db", "LOCAL")
    backup = tmp_path / "data" / "tracker.local-backup.db"
    counts = sync.install_db(remote, local, backup)
    assert counts["sent_alerts"] == 1
    assert _marker(local) == "REMOTE" and _marker(backup) == "LOCAL"


def test_install_db_rejects_bad_files_without_touching_local(tmp_path: Path) -> None:
    local = _db(tmp_path / "tracker.db", "LOCAL")
    junk = tmp_path / "junk.db"
    junk.write_bytes(b"not a database at all")
    with pytest.raises(sync.SyncError):
        sync.install_db(junk, local, tmp_path / "b.db")
    empty = tmp_path / "empty.db"
    sqlite3.connect(empty).close()
    with pytest.raises(sync.SyncError, match="missing tables"):
        sync.install_db(empty, local, tmp_path / "b.db")
    assert _marker(local) == "LOCAL" and not (tmp_path / "b.db").exists()


def test_sync_from_github_uses_latest_unexpired_artifact(tmp_path: Path, monkeypatch) -> None:
    remote = _db(tmp_path / "remote.db", "REMOTE")
    calls = []

    def fake_gh(*args: str) -> str:
        calls.append(args)
        if args[0] == "api":
            return (
                '{"artifacts": ['
                '{"expired": false, "created_at": "2026-11-29T08:00:00Z", "workflow_run": {"id": 1}},'
                '{"expired": false, "created_at": "2026-11-29T09:00:00Z", "workflow_run": {"id": 2}},'
                '{"expired": true, "created_at": "2026-11-29T10:00:00Z", "workflow_run": {"id": 3}}]}'
            )
        out_dir = Path(args[args.index("-D") + 1])
        (out_dir / "tracker.db").write_bytes(remote.read_bytes())
        return ""

    monkeypatch.setattr(sync, "_gh", fake_gh)
    local = _db(tmp_path / "tracker.db", "LOCAL")
    res = sync.sync_from_github(local, repo="me/repo")
    assert res["run_id"] == "2"
    assert calls[1][:3] == ("run", "download", "2")
    assert _marker(local) == "REMOTE"


def test_repo_from_git_parses_remotes(monkeypatch) -> None:
    class R:
        def __init__(self, out: str) -> None:
            self.stdout = out

    for url in ("https://github.com/pransurm/us-whale-tracker.git", "git@github.com:pransurm/us-whale-tracker.git"):
        monkeypatch.setattr(sync.subprocess, "run", lambda *a, url=url, **k: R(url + "\n"))
        assert sync.repo_from_git() == "pransurm/us-whale-tracker"
