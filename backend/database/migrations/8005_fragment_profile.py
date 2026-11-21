"""Point a fragment's override at the profile's endpoint and drop the earlier reference to a model config."""

from __future__ import annotations

import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(interactive_fragments)").fetchall()}
    if not columns:
        return
    if "profile_endpoint_id" not in columns:
        conn.execute(
            "ALTER TABLE interactive_fragments ADD COLUMN profile_endpoint_id INTEGER REFERENCES endpoints(id) ON DELETE SET NULL"
        )
    if "model_config_id" in columns:
        conn.execute(
            "UPDATE interactive_fragments SET profile_endpoint_id = "
            "(SELECT endpoint_id FROM model_configs WHERE id = interactive_fragments.model_config_id) "
            "WHERE model_config_id IS NOT NULL"
        )
        conn.execute("ALTER TABLE interactive_fragments DROP COLUMN model_config_id")
        print("[migrations] 8005: moved fragment overrides to their profile's endpoint")
