"""SQLite storage for hfmirror-web: user accounts and download tracking.

Replaces the earlier flat downloaded.json — SQLite gives us per-model size/file
counts and a queryable "who pulled what, when" history for basically free.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT,                       -- null for Jellyfin-only accounts
    source TEXT NOT NULL DEFAULT 'local',      -- 'local' | 'jellyfin'
    jellyfin_user_id TEXT UNIQUE,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS downloads (
    repo_id TEXT PRIMARY KEY,
    sha TEXT,
    path TEXT,
    size_bytes INTEGER DEFAULT 0,
    file_count INTEGER DEFAULT 0,
    pulled_at TEXT,
    pulled_by TEXT
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

_db_path: Optional[str] = None


def init_db(data_dir: str) -> None:
    global _db_path
    Path(data_dir).mkdir(parents=True, exist_ok=True)
    _db_path = str(Path(data_dir) / "hfmirror.db")
    with _connect() as conn:
        conn.executescript(_SCHEMA)


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(_db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def seed_local_admin(username: str, password_hash: str) -> None:
    """Idempotent: creates the admin account if missing, updates the password
    hash if it already exists (so rotating ADMIN_PASSWORD in the env takes
    effect on next restart)."""
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        existing = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE users SET password_hash = ?, is_admin = 1, source = 'local' WHERE username = ?",
                (password_hash, username),
            )
        else:
            conn.execute(
                "INSERT INTO users (username, password_hash, source, is_admin, created_at) "
                "VALUES (?, ?, 'local', 1, ?)",
                (username, password_hash, now),
            )


def get_user_by_username(username: str) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()


def get_user_by_jellyfin_id(jellyfin_user_id: str) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute(
            "SELECT * FROM users WHERE jellyfin_user_id = ?", (jellyfin_user_id,)
        ).fetchone()


def get_user_by_id(user_id: int) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def upsert_jellyfin_user(username: str, jellyfin_user_id: str, is_admin: bool) -> sqlite3.Row:
    """Auto-provision or update a local account for a Jellyfin login, syncing
    the admin flag from Jellyfin's policy on every login (bidirectional)."""
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE jellyfin_user_id = ?", (jellyfin_user_id,)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE users SET username = ?, is_admin = ?, last_login_at = ? WHERE jellyfin_user_id = ?",
                (username, int(is_admin), now, jellyfin_user_id),
            )
        else:
            conn.execute(
                "INSERT INTO users (username, source, jellyfin_user_id, is_admin, created_at, last_login_at) "
                "VALUES (?, 'jellyfin', ?, ?, ?, ?)",
                (username, jellyfin_user_id, int(is_admin), now, now),
            )
    return get_user_by_jellyfin_id(jellyfin_user_id)


def touch_last_login(user_id: int) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE users SET last_login_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), user_id),
        )


# --- download tracking ---------------------------------------------------

def get_download(repo_id: str) -> Optional[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM downloads WHERE repo_id = ?", (repo_id,)).fetchone()


def record_download(
    repo_id: str,
    sha: str,
    path: str,
    size_bytes: int,
    file_count: int,
    pulled_by: str,
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO downloads (repo_id, sha, path, size_bytes, file_count, pulled_at, pulled_by) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(repo_id) DO UPDATE SET "
            "sha=excluded.sha, path=excluded.path, size_bytes=excluded.size_bytes, "
            "file_count=excluded.file_count, pulled_at=excluded.pulled_at, pulled_by=excluded.pulled_by",
            (repo_id, sha, path, size_bytes, file_count, now, pulled_by),
        )


def list_downloads() -> list[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM downloads ORDER BY pulled_at DESC").fetchall()


def delete_download(repo_id: str) -> Optional[sqlite3.Row]:
    """Removes the download record and returns the row that was deleted (so
    the caller has the on-disk path to clean up) — or None if it wasn't
    tracked in the first place."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM downloads WHERE repo_id = ?", (repo_id,)).fetchone()
        if row:
            conn.execute("DELETE FROM downloads WHERE repo_id = ?", (repo_id,))
        return row


def total_size_bytes() -> int:
    with _connect() as conn:
        row = conn.execute("SELECT COALESCE(SUM(size_bytes), 0) AS total FROM downloads").fetchone()
        return row["total"]


# --- settings (key-value) -------------------------------------------------

def get_setting(key: str, default: Optional[str] = None) -> Optional[str]:
    with _connect() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default


def set_setting(key: str, value: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
