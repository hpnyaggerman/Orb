"""Rebuild the state event table for the wider set of change kinds and the manual marker."""

from __future__ import annotations

import sqlite3

from ..schema import table_create_sql


def migrate(conn: sqlite3.Connection) -> None:
    settings = {row[1] for row in conn.execute("PRAGMA table_info(settings)").fetchall()}
    if settings and "state_entry_cap" not in settings:
        conn.execute("ALTER TABLE settings ADD COLUMN state_entry_cap INTEGER DEFAULT 12")
    if settings and "state_turn_tag" not in settings:
        conn.execute("ALTER TABLE settings ADD COLUMN state_turn_tag TEXT NOT NULL DEFAULT 'first'")
    columns = [row[1] for row in conn.execute("PRAGMA table_info(fragment_state_events)").fetchall()]
    if not columns or "manual" in columns:
        return
    conn.commit()
    foreign_keys = conn.execute("PRAGMA foreign_keys").fetchone()[0]
    conn.execute("PRAGMA foreign_keys = OFF")
    try:
        block = table_create_sql("fragment_state_events")
        conn.execute(
            block.replace("CREATE TABLE IF NOT EXISTS fragment_state_events", "CREATE TABLE fragment_state_events_8006", 1)
        )
        shared = ", ".join(columns)
        conn.execute(f"INSERT INTO fragment_state_events_8006 ({shared}) SELECT {shared} FROM fragment_state_events")
        conn.execute("DROP TABLE fragment_state_events")
        conn.execute("ALTER TABLE fragment_state_events_8006 RENAME TO fragment_state_events")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_state_event_message ON fragment_state_events(message_id)")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_state_event_conversation ON fragment_state_events(conversation_id, fragment_id)"
        )
        conn.commit()
    finally:
        conn.execute(f"PRAGMA foreign_keys = {foreign_keys}")
    print("[migrations] 8006: rebuilt fragment_state_events")
