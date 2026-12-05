"""Add the size of the assistant's conversation to the settings row."""

from __future__ import annotations

import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(settings)").fetchall()}
    if columns and "assistant_context_tokens" not in columns:
        conn.execute("ALTER TABLE settings ADD COLUMN assistant_context_tokens INTEGER NOT NULL DEFAULT 20000")
