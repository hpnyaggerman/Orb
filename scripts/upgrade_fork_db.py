"""Carry a database of the fork's previous line onto this one, keeping what upstream's migrations would lose.

Upstream's migrations drop the names of connection profiles and turn every direction note into a visible state entry before a
fork migration can run. This script reads both first, takes a copy of the database through the pending migrations, writes the
names and the hide rows onto the copy, checks its own work, and only then puts the copy in the database's place, leaving a
backup beside it. It assumes a database as the previous line's last commit leaves it.

Usage: python scripts/upgrade_fork_db.py <database file>
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.database.migrations import run_pending  # noqa: E402

BACKUP_SUFFIX = ".before-nyagman-dev-3.bak"
WORK_SUFFIX = ".upgrading"
_KEPT_TABLES = ("conversations", "messages", "character_cards", "user_personas", "mood_fragments", "interactive_fragments")
_HIDE = (
    "INSERT INTO fragment_state_events "
    "(conversation_id, message_id, fragment_id, entry_id, op, text, mode, fragment_label, source, created_at, manual) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'user', ?, 0)"
)


class UpgradeFailed(Exception):
    """The upgraded copy did not check out; the database is untouched."""

    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


def _profile_names(src: sqlite3.Connection) -> dict[int, str]:
    """Each endpoint's name: its writer pointer's config's, else its agent pointer's, else the label an unnamed profile had."""
    names: dict[int, str] = {}
    endpoints = src.execute("SELECT id, url, active_model_config_id, agent_active_model_config_id FROM endpoints").fetchall()
    for endpoint_id, url, writer, agent in endpoints:
        pointed = [
            row
            for pointer in (writer, agent)
            if pointer is not None
            and (row := src.execute("SELECT name, model_name, role FROM model_configs WHERE id = ?", (pointer,)).fetchone())
        ]
        if not pointed:
            continue
        named = next((name.strip() for name, _, _ in pointed if (name or "").strip()), None)
        if named is None:
            _, model, role = pointed[0]
            named = f"{model or 'default'}{' (agent)' if role == 'agent' else ''} @ {urlsplit(url).netloc or url}"
        names[endpoint_id] = named
    return names


def _note_text(fragment_id: str, label: str | None, content: str) -> tuple[str, str]:
    """The entry text and source upstream's note migration gives a note with text."""
    if fragment_id != "human":
        return content, "agent"
    label = (label or "").strip()
    return (f"{label}: {content}" if label and label != "Note" else content), "user"


def _remove(*paths: str) -> None:
    for path in paths:
        if os.path.exists(path):
            os.remove(path)


def upgrade(path: str) -> str:
    """Upgrade the database file at *path* in place of itself; return the summary, or raise UpgradeFailed."""
    backup, work_path = path + BACKUP_SUFFIX, path + WORK_SUFFIX

    # What the migrations will destroy, and what must still be there afterwards.
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        names = _profile_names(src)
        notes = src.execute(
            "SELECT id, conversation_id, message_id, interactive_fragment_id, interactive_fragment_label, content, enabled "
            "FROM direction_notes ORDER BY id"
        ).fetchall()
        before = {table: {row[0] for row in src.execute(f"SELECT id FROM {table}")} for table in _KEPT_TABLES}
        # A copy, replacing one an interrupted run left behind, taken through the migrations.
        _remove(work_path, work_path + "-wal", work_path + "-shm")
        work = sqlite3.connect(work_path)
        src.backup(work)
        work.close()
    finally:
        src.close()
    applied = run_pending(work_path)

    work = sqlite3.connect(work_path)
    work.row_factory = sqlite3.Row
    problems: list[str] = []
    try:
        for endpoint_id, name in names.items():
            work.execute("UPDATE endpoints SET name = ? WHERE id = ?", (name, endpoint_id))
        # The note migration made one list entry per note with text, in note order, and nothing else writes list entries on
        # a database that had no state before, so notes and entries pair by position; each pair is then verified.
        with_text = [note for note in notes if (note[5] or "").strip()]
        entries = work.execute("SELECT * FROM fragment_state_events WHERE mode = 'entries' ORDER BY id").fetchall()
        if len(entries) != len(with_text):
            problems.append(f"{len(with_text)} notes with text but {len(entries)} list entries after the migrations")
        hidden_before = sum(1 for note in with_text if not note[6])
        hidden = 0
        for (note_id, cid, mid, fid, label, content, enabled), entry in zip(with_text, entries, strict=False):
            text, source = _note_text(fid, label, content.strip())
            made = (entry["conversation_id"], entry["message_id"], entry["text"], entry["source"], entry["op"])
            if made != (cid, mid, text, source, "add") or (source == "agent" and entry["fragment_id"] != fid):
                problems.append(f"note {note_id} does not match the entry at its position")
                continue
            if not enabled:
                # A note hidden on the previous line reached no model at all.
                for op in ("hide_director", "hide_writer"):
                    work.execute(
                        _HIDE,
                        (
                            cid,
                            mid,
                            entry["fragment_id"],
                            entry["entry_id"],
                            op,
                            entry["text"],
                            entry["mode"],
                            entry["fragment_label"],
                            entry["created_at"],
                        ),
                    )
                hidden += 1
        work.commit()
        for table, ids in before.items():
            lost = ids - {row[0] for row in work.execute(f"SELECT id FROM {table}")}
            if lost:
                problems.append(f"{table} lost {len(lost)} row(s)")
        # A copy moved while its own -wal still holds changes loses them without an error.
        work.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        work.close()
    if problems:
        _remove(work_path, work_path + "-wal", work_path + "-shm")
        raise UpgradeFailed(problems)

    # One backup file, written through SQLite, so it holds whatever the original still kept in its -wal.
    _remove(backup)
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    target = sqlite3.connect(backup)
    src.backup(target)
    target.close()
    src.close()
    # Nothing of the old database may lie beside the path when the copy takes it.
    original = sqlite3.connect(path)
    original.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    original.close()
    os.replace(work_path, path)
    lines = [f"migrations applied: {applied}"]
    lines += [f"profile {endpoint_id}: {name}" for endpoint_id, name in sorted(names.items())]
    lines.append(f"notes hidden before: {hidden_before}; entries hidden for them: {hidden}")
    lines.append(f"backup: {backup}")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: python scripts/upgrade_fork_db.py <database file>")
        return 2
    try:
        print(upgrade(argv[1]))
    except UpgradeFailed as failure:
        print("NOT UPGRADED, the database is untouched:", failure)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
