"""Add the global proxy switch and its address to the settings row."""

from __future__ import annotations

import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(settings)").fetchall()}
    if not columns:
        return
    if "global_proxy_enabled" not in columns:
        conn.execute("ALTER TABLE settings ADD COLUMN global_proxy_enabled INTEGER NOT NULL DEFAULT 0")
    if "global_proxy_url" not in columns:
        conn.execute("ALTER TABLE settings ADD COLUMN global_proxy_url TEXT NOT NULL DEFAULT ''")
