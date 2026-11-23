"""Pure state-fragment configuration, event folding, and operation handling."""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

STATE_FIELD_TYPE = "state"

# One current value or several entries.
STATE_MODES = ("value", "entries")
# After the reply, before the Writer, or manual only.
STATE_UPDATES = ("after_reply", "before_writer", "manual")
# Which passes receive the current state.
STATE_INJECTS = ("off", "director", "writer", "both")
STATE_COLUMNS = ("state_mode", "state_update", "state_inject")

DEFAULT_STATE_MODE = "value"
DEFAULT_STATE_UPDATE = "after_reply"
DEFAULT_STATE_INJECT = "both"

# Fixed limits; rejected adds are reported so full lists are visible.
MAX_STATE_TEXT_CHARS = 800
MAX_ACTIVE_ENTRIES = 12

# Fixed tool parameters that interactive fragment ids would overwrite: ``direct_scene``'s ``moods`` and group speaking plan, and
# ``update_state``'s ``retire``.
RESERVED_FRAGMENT_IDS = frozenset({"moods", "speaking_plan", "retire"})

AGENT_OPS_BY_MODE: Mapping[str, frozenset[str]] = {"value": frozenset({"set"}), "entries": frozenset({"add", "retire"})}
# The switches an entry carries: its field, the change kind that sets it and the one that clears it.
ENTRY_FLAGS: tuple[tuple[str, str, str], ...] = (
    ("hidden_director", "hide_director", "show_director"),
    ("hidden_writer", "hide_writer", "show_writer"),
    ("protected", "protect", "unprotect"),
)
_FLAG_OF_OP = {op: (flag, on) for flag, set_op, clear_op in ENTRY_FLAGS for op, on in ((set_op, True), (clear_op, False))}
USER_OPS_BY_MODE: Mapping[str, frozenset[str]] = {
    "value": frozenset({"set", "clear", "revise", "retire", *_FLAG_OF_OP}),
    "entries": frozenset({"add", "revise", "retire", "unretire", *_FLAG_OF_OP}),
}

# Legacy fragment types, mapped at the card read boundary and by the migration.
LEGACY_PROGRESSIVE = "progressive"
LEGACY_DIRECTION_NOTE = "direction_note"
LEGACY_TIMING_TO_UPDATE: Mapping[str, str] = {"pre_writer": "before_writer", "post_turn": "after_reply"}


def _choice(value: Any, allowed: Sequence[str], default: str) -> str:
    return value if isinstance(value, str) and value in allowed else default


def legacy_state_settings(field_type: str, direction_note_timing: Any = None) -> dict[str, str] | None:
    """Return the state settings for a legacy card fragment, if applicable."""
    if field_type == LEGACY_PROGRESSIVE:
        return {"state_mode": "value", "state_update": "before_writer", "state_inject": "both"}
    if field_type == LEGACY_DIRECTION_NOTE:
        timing = direction_note_timing if isinstance(direction_note_timing, str) else "post_turn"
        return {
            "state_mode": "entries",
            "state_update": LEGACY_TIMING_TO_UPDATE.get(timing, "after_reply"),
            "state_inject": "both",
        }
    return None


def upgrade_legacy_fragment(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Rewrite a legacy card fragment as a state fragment, returning a copy."""
    out = dict(entry)
    settings = legacy_state_settings(str(entry.get("field_type") or ""), entry.get("direction_note_timing"))
    if settings is None:
        return out
    out["field_type"] = STATE_FIELD_TYPE
    out.update(settings)
    out.pop("direction_note_timing", None)
    return out


@dataclass(frozen=True, slots=True)
class StateFragment:
    """A state fragment's configuration captured for one operation or turn."""

    id: str
    label: str
    # Model-facing heading, falling back to the label.
    heading: str
    description: str
    mode: str = DEFAULT_STATE_MODE
    update: str = DEFAULT_STATE_UPDATE
    inject: str = DEFAULT_STATE_INJECT
    cooldown_turns: int = 0
    enabled: bool = True

    @property
    def injects_director(self) -> bool:
        return self.inject in ("director", "both")

    @property
    def injects_writer(self) -> bool:
        return self.inject in ("writer", "both")

    @property
    def rides_direct_scene(self) -> bool:
        return self.update == "before_writer" and self.mode == "value"

    @property
    def uses_state_tool(self) -> bool:
        return self.update == "after_reply" or (self.update == "before_writer" and self.mode == "entries")


def state_fragment_of(row: Mapping[str, Any]) -> StateFragment | None:
    """Parse a state fragment row; unknown settings fall back to the defaults."""
    if row.get("field_type") != STATE_FIELD_TYPE:
        return None
    fid = str(row.get("id") or "")
    if not fid:
        return None
    label = str(row.get("label") or "").strip() or fid
    heading = str(row.get("injection_label") or "").strip() or label
    return StateFragment(
        id=fid,
        label=label,
        heading=heading,
        description=str(row.get("description") or ""),
        mode=_choice(row.get("state_mode"), STATE_MODES, DEFAULT_STATE_MODE),
        update=_choice(row.get("state_update"), STATE_UPDATES, DEFAULT_STATE_UPDATE),
        inject=_choice(row.get("state_inject"), STATE_INJECTS, DEFAULT_STATE_INJECT),
        cooldown_turns=int(row.get("cooldown_turns") or 0),
        enabled=bool(row.get("enabled", 1)),
    )


def state_fragments_of(rows: Iterable[Mapping[str, Any]]) -> tuple[StateFragment, ...]:
    """Parse state fragments from rows, preserving their order."""
    return tuple(fragment for row in rows if (fragment := state_fragment_of(row)) is not None)


# -- The fold -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StateEntry:
    """One active entry: its stable id, text, and the change that last wrote it."""

    entry_id: str
    text: str
    message_id: int | None = None
    source: str = "agent"
    hidden_director: bool = False
    hidden_writer: bool = False
    protected: bool = False
    # The turn of the message that first recorded the entry and of the one that last changed its text; None until saved.
    first_turn: int | None = None
    turn: int | None = None

    def hidden_from(self, reader: str) -> bool:
        """Whether *reader* ("director" or "writer") is not sent this entry."""
        return self.hidden_director if reader == "director" else self.hidden_writer

    @property
    def agent_locked(self) -> bool:
        """Whether no Agent call may change the entry: it is protected, or hidden from the Director, and a call cannot
        rewrite what it is not shown."""
        return self.protected or self.hidden_director


@dataclass(slots=True)
class StateView:
    """Active entries and saved labels, folded in branch order."""

    entries: dict[str, dict[str, StateEntry]] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    retired: dict[str, dict[str, StateEntry]] = field(default_factory=dict)

    def copy(self) -> StateView:
        return StateView(
            {fid: dict(active) for fid, active in self.entries.items()},
            dict(self.labels),
            {fid: dict(gone) for fid, gone in self.retired.items()},
        )

    def knows(self, fragment_id: str, entry_id: str) -> bool:
        return entry_id in self.entries.get(fragment_id, {}) or entry_id in self.retired.get(fragment_id, {})

    def active(self, fragment_id: str) -> list[StateEntry]:
        return list(self.entries.get(fragment_id, {}).values())

    def has_entry(self, fragment_id: str, entry_id: str) -> bool:
        return entry_id in self.entries.get(fragment_id, {})

    def apply(self, event: Mapping[str, Any]) -> None:
        """Apply one explicit event. Unknown ops and missing entries are no-ops."""
        fid = str(event.get("fragment_id") or "")
        entry_id = str(event.get("entry_id") or "")
        if not fid or not entry_id:
            return
        label = event.get("fragment_label")
        if isinstance(label, str) and label:
            self.labels[fid] = label
        op = event.get("op")
        active = self.entries.setdefault(fid, {})
        message_id = event.get("message_id")
        turn = event.get("turn_index")
        source = str(event.get("source") or "agent")
        retired = self.retired.setdefault(fid, {})
        if op == "add":
            active[entry_id] = StateEntry(
                entry_id, str(event.get("text") or ""), message_id, source, first_turn=turn, turn=turn
            )
            retired.pop(entry_id, None)
        elif op == "revise":
            pool = active if entry_id in active else retired if entry_id in retired else None
            if pool is not None:
                pool[entry_id] = replace(
                    pool[entry_id], text=str(event.get("text") or ""), message_id=message_id, source=source, turn=turn
                )
        elif op == "retire":
            if entry_id in active:
                retired[entry_id] = active.pop(entry_id)
        elif op == "unretire":
            if entry_id in retired:
                active[entry_id] = retired.pop(entry_id)
        elif op in _FLAG_OF_OP:
            flag, on = _FLAG_OF_OP[op]
            pool = active if entry_id in active else retired if entry_id in retired else None
            if pool is not None:
                pool[entry_id] = replace(pool[entry_id], **{flag: on})
        if not active:
            self.entries.pop(fid, None)
        if not retired:
            self.retired.pop(fid, None)


def fold_events(events: Iterable[Mapping[str, Any]], base: StateView | None = None) -> StateView:
    """Fold ordered events into a copy of *base*, or a new view."""
    view = base.copy() if base is not None else StateView()
    for event in events:
        view.apply(event)
    return view


def value_text(entries: Sequence[StateEntry]) -> str:
    """Render active entries as one value; several entries render as a list."""
    if not entries:
        return ""
    if len(entries) == 1:
        return entries[0].text
    return "\n" + "\n".join(f"- {entry.text}" for entry in entries)


def turn_tag(entry: StateEntry, which: str | None) -> str:
    """The suffix naming the turn an entry was first recorded ("first") or last edited ("edit"); empty when *which* is unset."""
    if not which:
        return ""
    turn = entry.first_turn if which == "first" else entry.turn
    return " (this turn)" if turn is None else f" (turn {turn})"


# -- The operation contract ---------------------------------------------------


@dataclass(frozen=True, slots=True)
class StateOp:
    """A public operation on one fragment, before validation."""

    op: str
    fragment_id: str
    text: str = ""
    entry_id: str = ""
    # The model-facing alias an entry was listed under, for reports.
    alias: str = ""


@dataclass(frozen=True, slots=True)
class StateRejection:
    """An operation that was not applied, with a machine reason and a sentence."""

    fragment_id: str
    op: str
    reason: str
    detail: str
    text: str = ""
    entry: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "fragment_id": self.fragment_id,
            "op": self.op,
            "reason": self.reason,
            "detail": self.detail,
            "text": self.text,
            "entry": self.entry,
        }


def new_entry_id() -> str:
    return uuid.uuid4().hex[:12]


def _normalized(text: str) -> str:
    return " ".join(text.split()).casefold()


def plan_state_ops(
    ops: Iterable[StateOp],
    fragments: Mapping[str, StateFragment],
    view: StateView,
    *,
    source: str,
    new_id: Callable[[], str] = new_entry_id,
    cap: int | None = MAX_ACTIVE_ENTRIES,
    keep_protected: bool = False,
) -> tuple[list[dict[str, Any]], list[StateRejection]]:
    """Validate operations, mutate *view* in order, and return events and refusals.

    The Agent changes no entry that is protected or hidden from the Director. *keep_protected* binds another writer to
    protection as well; the user's own hand is bound by neither.
    """
    allowed_by_mode = AGENT_OPS_BY_MODE if source == "agent" else USER_OPS_BY_MODE
    events: list[dict[str, Any]] = []
    rejections: list[StateRejection] = []

    def held(entry: StateEntry) -> str:
        """Why this writer may not change *entry*, or "" when it may."""
        if source == "agent":
            return "protected" if entry.protected else "hidden" if entry.hidden_director else ""
        return "protected" if keep_protected and entry.protected else ""

    def reject(op: StateOp, reason: str, detail: str) -> None:
        rejections.append(StateRejection(op.fragment_id, op.op, reason, detail, op.text, op.alias or op.entry_id))

    def emit(fragment: StateFragment, op: str, entry_id: str, text: str | None = None) -> None:
        if op == "retire" and text is None:
            # Preserve retired text for history and the Inspector.
            retired = view.entries.get(fragment.id, {}).get(entry_id)
            text = retired.text if retired else None
        event: dict[str, Any] = {
            "fragment_id": fragment.id,
            "entry_id": entry_id,
            "op": op,
            "text": text,
            "mode": fragment.mode,
            "fragment_label": fragment.label,
            "source": source,
        }
        view.apply(event)
        events.append(event)

    for op in ops:
        fragment = fragments.get(op.fragment_id)
        if fragment is None:
            reject(op, "unknown_fragment", f"No state fragment named {op.fragment_id!r}.")
            continue
        if op.op not in allowed_by_mode[fragment.mode]:
            reject(op, "wrong_mode", f"{op.op!r} does not apply to {fragment.label} in its current mode.")
            continue
        text = op.text.strip()
        active = view.active(fragment.id)

        if op.op in ("set", "add", "revise"):
            if not text:
                if op.op == "revise":
                    reject(op, "empty", "A revision needs text; retire the entry to remove it.")
                continue  # Empty means keep.
            if len(text) > MAX_STATE_TEXT_CHARS:
                reject(op, "too_long", f"Longer than {MAX_STATE_TEXT_CHARS} characters.")
                continue

        if op.op in ("set", "clear"):
            reason = next((why for entry in active if (why := held(entry))), "")
            if reason:
                reject(
                    op, reason, f"{fragment.label} is {'protected' if reason == 'protected' else 'hidden from the Director'}."
                )
                continue

        if op.op == "set":
            if len(active) == 1:
                if active[0].text != text:
                    emit(fragment, "revise", active[0].entry_id, text)
                continue
            # A mode switch can leave several values active.
            for entry in active:
                emit(fragment, "retire", entry.entry_id)
            emit(fragment, "add", new_id(), text)
        elif op.op == "clear":
            for entry in active:
                emit(fragment, "retire", entry.entry_id)
        elif op.op == "add":
            if any(_normalized(entry.text) == _normalized(text) for entry in active):
                reject(op, "duplicate", "Already an active entry.")
                continue
            if cap is not None and len(active) >= cap:
                reject(op, "full", f"{fragment.label} already holds {cap} entries; retire some first.")
                continue
            emit(fragment, "add", new_id(), text)
        elif op.op in ("revise", "retire"):
            if not view.has_entry(fragment.id, op.entry_id):
                reject(op, "unknown_entry", f"No active entry {op.alias or op.entry_id!r} in {fragment.label}.")
                continue
            current = next(entry for entry in active if entry.entry_id == op.entry_id)
            if reason := held(current):
                reject(op, reason, f"That entry of {fragment.label} is {reason}.")
            elif op.op == "retire":
                emit(fragment, "retire", op.entry_id)
            elif current.text != text:
                emit(fragment, "revise", op.entry_id, text)
        elif op.op == "unretire":
            gone = view.retired.get(fragment.id, {}).get(op.entry_id)
            if gone is None:
                reject(op, "unknown_entry", f"No retired entry {op.entry_id!r} in {fragment.label}.")
            elif any(_normalized(entry.text) == _normalized(gone.text) for entry in active):
                reject(op, "duplicate", "Already an active entry.")
            elif cap is not None and len(active) >= cap:
                reject(op, "full", f"{fragment.label} already holds {cap} entries; retire some first.")
            else:
                emit(fragment, "unretire", op.entry_id, gone.text)
        elif op.op in _FLAG_OF_OP:
            flag, on = _FLAG_OF_OP[op.op]
            current = view.entries.get(fragment.id, {}).get(op.entry_id)
            # Protection stays with a retired entry; who is shown an entry only matters while it is active.
            if current is None and flag == "protected":
                current = view.retired.get(fragment.id, {}).get(op.entry_id)
            if current is None:
                which = "entry" if flag == "protected" else "active entry"
                reject(op, "unknown_entry", f"No {which} {op.entry_id!r} in {fragment.label}.")
            elif getattr(current, flag) != on:
                emit(fragment, op.op, op.entry_id, current.text)
    return events, rejections


def draft_delta(base: StateView, wanted: StateView, fragment: StateFragment) -> list[dict[str, Any]]:
    """The fewest user rows that turn *base* into *wanted* for one fragment, in an order the replay accepts."""
    fid = fragment.id
    base_active, base_retired = base.entries.get(fid, {}), base.retired.get(fid, {})
    want_active, want_retired = wanted.entries.get(fid, {}), wanted.retired.get(fid, {})
    rows: list[dict[str, Any]] = []

    def row(entry_id: str, op: str, text: str) -> None:
        rows.append(
            {
                "fragment_id": fid,
                "entry_id": entry_id,
                "op": op,
                "text": text,
                "mode": fragment.mode,
                "fragment_label": fragment.label,
                "source": "user",
            }
        )

    def changes(before: StateEntry, after: StateEntry) -> None:
        if before.text != after.text:
            row(after.entry_id, "revise", after.text)
        for flag, set_op, clear_op in ENTRY_FLAGS:
            if getattr(before, flag) != getattr(after, flag):
                row(after.entry_id, set_op if getattr(after, flag) else clear_op, after.text)

    for entry_id, after in want_active.items():
        if entry_id in base_active:
            continue
        before = base_retired.get(entry_id)
        if before is not None:
            row(entry_id, "unretire", before.text)
            changes(before, after)
        else:
            row(entry_id, "add", after.text)
            changes(StateEntry(entry_id, after.text), after)
    for entry_id, before in [*base_active.items(), *base_retired.items()]:
        if entry_id in want_active and entry_id not in base_active:
            continue
        after = want_active.get(entry_id) or want_retired.get(entry_id)
        if after is None:
            continue
        changes(before, after)
        if entry_id in base_active and entry_id in want_retired:
            row(entry_id, "retire", after.text)
    return rows


def carry_events(events: Iterable[Mapping[str, Any]], view: StateView) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply user events to *view*, dropping edits to entries absent on the parent branch."""
    applied: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for event in events:
        copy = {key: event.get(key) for key in ("fragment_id", "entry_id", "op", "text", "mode", "fragment_label", "source")}
        if copy["op"] != "add" and not view.knows(str(copy["fragment_id"]), str(copy["entry_id"])):
            dropped.append(copy)
            continue
        view.apply(copy)
        applied.append(copy)
    return applied, dropped
