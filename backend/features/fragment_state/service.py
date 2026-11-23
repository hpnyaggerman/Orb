"""The Inspector State tab's reads and the user's manual state operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ... import database as db
from ...core import (
    MAX_ACTIVE_ENTRIES,
    MAX_STATE_TEXT_CHARS,
    STATE_FIELD_TYPE,
    StateEntry,
    StateFragment,
    StateOp,
    StateRejection,
    draft_delta,
    fold_events,
    plan_state_ops,
    state_fragment_of,
)


class StateWriteError(ValueError):
    """A manual operation that cannot be applied; ``status`` is the HTTP status to report, and ``refusals`` is every
    operation the planner refused, when it was the planner that refused."""

    def __init__(self, message: str, *, status: int = 400, refusals: Sequence[StateRejection] = ()) -> None:
        super().__init__(message)
        self.status = status
        self.refusals = tuple(refusals)


@dataclass(frozen=True, slots=True)
class ConfiguredFragment:
    """A configured state fragment and its source."""

    fragment: StateFragment
    origin: str  # "global" | "card"


async def configured_state_fragments(conv: Mapping[str, Any]) -> list[ConfiguredFragment]:
    """Return global and card state fragments, with global ids taking precedence."""
    globals_ = [row for row in await db.get_interactive_fragments() if row.get("field_type") == STATE_FIELD_TYPE]
    card = await db.get_character_card(conv["character_card_id"]) if conv.get("character_card_id") else None
    _, card_rows, _ = await db.cast_embedded_fragments(card, await db.resolve_cast(conv))
    out: list[ConfiguredFragment] = []
    seen: set[str] = set()
    for rows, origin in ((globals_, "global"), (card_rows, "card")):
        for row in rows:
            fragment = state_fragment_of(row)
            if fragment is None or fragment.id in seen:
                continue
            seen.add(fragment.id)
            out.append(ConfiguredFragment(fragment, origin))
    return out


# As much of a message as tells the turns of a branch apart where one is picked.
_PREVIEW_CHARS = 60


def _entry_projection(entry: StateEntry, turns: Mapping[int, int]) -> dict[str, Any]:
    return {
        "entry_id": entry.entry_id,
        "text": entry.text,
        "source": entry.source,
        "message_id": entry.message_id,
        "turn_index": turns.get(entry.message_id) if entry.message_id is not None else None,
        "first_turn": entry.first_turn,
        "hidden_director": entry.hidden_director,
        "hidden_writer": entry.hidden_writer,
        "protected": entry.protected,
    }


async def state_panel(cid: str) -> dict[str, Any]:
    """Return configured state and saved state for deleted fragments."""
    conv = await db.get_conversation(cid)
    if conv is None:
        raise StateWriteError("Conversation not found", status=404)
    path = await db.get_active_path(cid)
    turns = {m["id"]: m["turn_index"] for m in path}
    events = await db.get_state_events_for_path(cid, list(turns))
    view = fold_events(events)
    cap = (await db.get_settings()).get("state_entry_cap", MAX_ACTIVE_ENTRIES)
    configured = await configured_state_fragments(conv)
    configured_ids = {item.fragment.id for item in configured}

    fragments: list[dict[str, Any]] = []
    for item in configured:
        fragment = item.fragment
        entries = view.active(fragment.id)
        fragments.append(
            {
                "fragment_id": fragment.id,
                "label": fragment.label,
                "mode": fragment.mode,
                "update": fragment.update,
                "inject": fragment.inject,
                "origin": item.origin,
                "enabled": fragment.enabled,
                "configured": True,
                "read_only": False,
                "full": fragment.mode == "entries" and cap is not None and len(entries) >= cap,
                "several_values": fragment.mode == "value" and len(entries) > 1,
                "entries": [_entry_projection(entry, turns) for entry in entries],
                # What Unretire can bring back: a list's retired entries. A value's former values are history only.
                "retired": [_entry_projection(entry, turns) for entry in view.retired.get(fragment.id, {}).values()]
                if fragment.mode == "entries"
                else [],
            }
        )
    with_history = list(dict.fromkeys(str(event["fragment_id"]) for event in events))
    for fid in with_history:
        if fid in configured_ids:
            continue
        entries = view.active(fid)
        fragments.append(
            {
                "fragment_id": fid,
                "label": view.labels.get(fid) or fid,
                "mode": None,
                "update": None,
                "inject": None,
                "origin": None,
                "enabled": False,
                "configured": False,
                "read_only": True,
                "full": False,
                "several_values": False,
                "entries": [_entry_projection(entry, turns) for entry in entries],
                "retired": [],
            }
        )
    return {
        "fragments": fragments,
        "has_state": bool(events),
        "limits": {"text": MAX_STATE_TEXT_CHARS, "entries": cap},
        # The branch's messages, oldest first: the turns an added entry can be recorded for.
        "turns": [
            {
                "turn_index": m["turn_index"],
                "role": m["role"],
                "preview": " ".join((m["content"] or "").split())[:_PREVIEW_CHARS],
            }
            for m in path
        ],
    }


async def state_history(cid: str, fragment_id: str) -> list[dict[str, Any]]:
    """One fragment's changes on the active branch, newest first."""
    path = await db.get_active_path(cid)
    turns = {m["id"]: m["turn_index"] for m in path}
    events = [e for e in await db.get_state_events_for_path(cid, list(turns)) if e["fragment_id"] == fragment_id]
    return [
        {
            "op": event["op"],
            "entry_id": event["entry_id"],
            "text": event["text"],
            "mode": event["mode"],
            "source": event["source"],
            "message_id": event["message_id"],
            "turn_index": turns.get(event["message_id"]),
            "created_at": event["created_at"],
        }
        for event in reversed(events)
    ]


async def apply_manual_ops(
    cid: str, ops: Sequence[StateOp], *, keep_protected: bool = False, at_turn: int | None = None
) -> list[dict[str, Any]]:
    """Validate and commit operations on the active branch's leaf as the user's own: all of them, or none when one is refused.

    *keep_protected* is for a writer that acts for the user and is bound by protection, which the user's own hand is not.
    *at_turn* records added entries for an earlier turn of the branch: on that turn's message, so that the turn they were
    first recorded at is the one chosen, while a later edit, made on the latest message, still shows its own turn.
    """
    conv = await db.get_conversation(cid)
    if conv is None:
        raise StateWriteError("Conversation not found", status=404)
    leaf_id = conv.get("active_leaf_id")
    if not leaf_id:
        raise StateWriteError("There is no message on this branch to anchor the change to.", status=409)
    configured = {item.fragment.id: item.fragment for item in await configured_state_fragments(conv)}
    for op in ops:
        if op.fragment_id not in configured:
            raise StateWriteError("That fragment no longer exists; its saved state is read-only.", status=409)
        if op.op in ("set", "add", "revise") and not op.text.strip():
            raise StateWriteError("The text is empty.")
    touched = {op.fragment_id: configured[op.fragment_id] for op in ops}

    path = await db.get_active_path(cid)
    anchor = int(leaf_id)
    if at_turn is not None:
        if any(op.op != "add" for op in ops):
            raise StateWriteError("Only an entry added to a list takes a turn.", status=422)
        chosen = next((m["id"] for m in reversed(path) if m["turn_index"] == at_turn), None)
        if chosen is None:
            raise StateWriteError(f"This branch has no turn {at_turn}.", status=422)
        anchor = int(chosen)
    rows = await db.get_state_events_for_path(cid, [m["id"] for m in path])
    draft = {row["id"] for row in rows if row["message_id"] == int(leaf_id) and row["manual"] and row["fragment_id"] in touched}
    base = fold_events(row for row in rows if row["id"] not in draft)
    view = fold_events(rows)
    planned: list[StateOp] = []
    for op in ops:
        if op.op in ("hide_all", "show_all"):
            planned += [
                StateOp(f"{op.op[:4]}_{reader}", op.fragment_id, entry_id=entry.entry_id)
                for entry in view.active(op.fragment_id)
                for reader in ("director", "writer")
            ]
        else:
            planned.append(op)
    cap = (await db.get_settings()).get("state_entry_cap", MAX_ACTIVE_ENTRIES)
    events, rejections = plan_state_ops(planned, touched, view, source="user", cap=cap, keep_protected=keep_protected)
    if rejections:
        # Nothing has been written yet, so one refusal leaves every fragment as it was.
        raise StateWriteError(rejections[0].detail or rejections[0].reason, status=422, refusals=rejections)
    if anchor != int(leaf_id):
        # Only the latest message has a draft that merges changes; an earlier turn's message takes the entry as a row of its own.
        await db.add_state_events(cid, anchor, [{**event, "manual": 1} for event in events])
        return events
    drafts = {fragment.id: draft_delta(base, view, fragment) for fragment in touched.values()}
    await db.replace_manual_events(cid, int(leaf_id), drafts)
    return events


async def apply_manual_op(cid: str, op: StateOp, *, at_turn: int | None = None) -> list[dict[str, Any]]:
    """Validate and commit one user operation on the active branch's leaf, or an added entry on the message of *at_turn*."""
    return await apply_manual_ops(cid, [op], at_turn=at_turn)


async def delete_orphaned_state(cid: str, fragment_id: str) -> int:
    """Delete the saved state of a fragment that no longer exists, on every branch."""
    conv = await db.get_conversation(cid)
    if conv is None:
        raise StateWriteError("Conversation not found", status=404)
    if any(item.fragment.id == fragment_id for item in await configured_state_fragments(conv)):
        raise StateWriteError("That fragment still exists; clear or retire its state instead.", status=409)
    return await db.delete_fragment_state(cid, fragment_id)
