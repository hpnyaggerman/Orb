"""Name chat endpoints, and give a lane whose pointer names a config of the other role a config of its own."""

from __future__ import annotations

import sqlite3

_LANES = (("active_model_config_id", "writer"), ("agent_active_model_config_id", "agent"))
_COPIED = (
    "model_name",
    "system_prompt",
    "temperature",
    "min_p",
    "top_k",
    "top_p",
    "repetition_penalty",
    "max_tokens",
    "reasoning_effort",
    "reasoning_effort_param",
    "reasoning_effort_value",
    "extra_headers",
    "extra_body",
)


def migrate(conn: sqlite3.Connection) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(endpoints)").fetchall()}
    if not columns:
        return
    if "name" not in columns:
        conn.execute("ALTER TABLE endpoints ADD COLUMN name TEXT NOT NULL DEFAULT ''")
    config_columns = {row[1] for row in conn.execute("PRAGMA table_info(model_configs)").fetchall()}
    if "role" not in config_columns:
        return
    copied = ", ".join(column for column in _COPIED if column in config_columns)
    where = " WHERE kind = 'chat'" if "kind" in columns else ""
    split = 0
    for endpoint_id, *pointers in conn.execute(
        f"SELECT id, active_model_config_id, agent_active_model_config_id FROM endpoints{where}"
    ).fetchall():
        for (field, role), config_id in zip(_LANES, pointers, strict=True):
            if config_id is None:
                continue
            row = conn.execute("SELECT endpoint_id, role FROM model_configs WHERE id = ?", (config_id,)).fetchone()
            if row is None or row[0] != endpoint_id or row[1] == role:
                continue
            new_id = conn.execute(
                f"INSERT INTO model_configs (endpoint_id, role, {copied}) SELECT endpoint_id, ?, {copied} FROM model_configs WHERE id = ?",
                (role, config_id),
            ).lastrowid
            conn.execute(f"UPDATE endpoints SET {field} = ? WHERE id = ?", (new_id, endpoint_id))
            split += 1
    if split:
        print(f"[migrations] 8004: gave {split} lane(s) a model config of their own role")
