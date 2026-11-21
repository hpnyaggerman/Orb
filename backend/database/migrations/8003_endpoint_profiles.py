"""Kept so that databases and presets that recorded this id stay known to this build; its reshaping is superseded."""

from __future__ import annotations

import sqlite3


def migrate(conn: sqlite3.Connection) -> None:
    return None
