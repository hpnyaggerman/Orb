"""Add the switch for outside content in messages to the settings row."""

from __future__ import annotations

import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(settings)").fetchall()}
    if columns and "message_remote_content" not in columns:
        conn.execute("ALTER TABLE settings ADD COLUMN message_remote_content INTEGER NOT NULL DEFAULT 0")
